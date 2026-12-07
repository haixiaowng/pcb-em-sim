"""Tier 2: 3D FEM of a cut region of copper (DOLFINx), used by ``analyse --refine`` and benchmark V5b.

Geometry (:class:`RegionGeometry`): copper polygons per (layer, net) with their real z and thickness, via and
through-hole barrels, the port component and closed switches as conducting bodies (posts + bridge above the pads,
or a column between two layers as in V5b), inside a graded air box.

Mesh: a graded tensor-product grid with lines on the forward-path copper edges, pads, via squares and every copper
surface, each hexahedron split into six conforming tetrahedra (Kuhn split; tetrahedral N1curl + hypre AMS is
~4x faster per DOF than hexahedral on this stack, see the J5 notes). Copper with Manhattan edges is exact, other
edges follow the grid as a staircase within one edge cell. A full gmsh/OCC model (extruded pours, cylindrical
vias) was tried first and abandoned: the boolean fragmentation of real pours with hundreds of features failed
reproducibly (overlapping facets, PLC intersections).

Cells of different nets never touch, not even at an edge or a corner (P1 conduction couples every cell sharing a
vertex): where the grid cannot resolve a clearance the copper cell of the larger-area net (normally the return
plane) is cleared, and copper of other nets is cleared around via columns (antipads). The counts are reported.

Physics per mesh level:

1. DC conduction (P1 Lagrange on the conductor submesh, CG + BoomerAMG), 1 V / 0 V on the two port terminal faces:
   R_dc, the current density for 1 A, |J| per layer (max and location) and the potential at every body terminal
   (IR drop along the loop, V per A).
2. The port body carries the 1 A back from the minus to the plus terminal (own Laplace solve, so the total current
   is solenoidal).
3. Magnetostatics on the whole box (tetrahedral N1curl, CG + hypre AMS, tiny eps gauge), L = 2 W / I^2.
4. Optional electrostatics (P1, CG + BoomerAMG): conductor nets at given potentials, laminate eps_r between the
   outer copper layers: peak |E| in the dielectric/air with its location. On the staircase grid copper corners are
   sharp, so the peak grows under refinement; it is a screening value (the tier-1 2D cross-section FEM with
   rounded edges is the validated peak-field path).

Two mesh levels (coarse = 1.6 x the cell sizes) give the ``convergence`` block.
"""
from __future__ import annotations

import itertools
import math
import os
import time
from dataclasses import dataclass, field

import numpy as np

from ..constants import MU0
from ..env import import_dolfinx

EPS0 = 8.8541878128e-12


@dataclass
class Body:
    """A lumped conductor (port component or closed switch): ``boxes`` = [(polygon, z_lo, z_hi)], terminals =
    (polygon, z) faces where it meets the copper (``term_a`` is the plus side of a port)."""
    name: str
    kind: str                                   # "port" | "short"
    boxes: list
    term_a: tuple
    term_b: tuple
    net_a: str | None = None
    net_b: str | None = None
    names: tuple = ("a", "b")


@dataclass
class RegionGeometry:
    layers: dict                                # name -> (z centre, thickness), any order
    copper: dict                                # (layer, net) -> shapely geometry
    vias: list                                  # (x, y, drill, [layers], net)
    port: Body
    shorts: list = field(default_factory=list)
    region: tuple = (0.0, 0.0, 0.0, 0.0)        # x0, y0, x1, y1 of the copper cut
    keys: tuple = ((), ())                      # extra grid lines (x, y)
    sigma: float = 1 / 1.72e-8
    via_plating: float = 25e-6
    eps_r: float = 4.4
    dielectric_z: tuple | None = None           # (z_lo, z_hi) of the laminate (default: outer copper planes)
    name: str = "region"
    notes: list = field(default_factory=list)


#: in-plane cell size at the forward-path copper edges / largest in-plane copper cell / air growth / air extent
REGION_PROFILES = {"smoke": {"h_min": 0.4e-3, "h_max": 2.0e-3, "growth": 1.8, "field_level": None, "rtol": 1e-7},
                   "full": {"h_min": 0.35e-3, "h_max": 1.75e-3, "growth": 1.7, "field_level": 0, "rtol": 1e-7}}
#: the coarse level's cell sizes relative to the profile's (two levels -> provenance.convergence)
COARSE_FACTOR = 1.6
METHOD = ("tier-2 3D FEM on a graded tensor grid split into tetrahedra (DOLFINx): P1 DC conduction (CG + "
          "BoomerAMG) for R, IR drop and the 3D current density of 1 A; L = 2W/I^2 with W the exact magnetic energy "
          "of that current (cell-wise J as rectangular bars, Hoer-Love/Ruehli partial inductances); full profile: "
          "N1curl magnetostatic field solve (CG + hypre AMS) on the coarse level as a cross-check")


def _grow(a: float, b: float, h0: float, growth: float, h_cap: float) -> list[float]:
    out, x, h, sgn = [], a, h0, 1.0 if b > a else -1.0
    while abs(b - x) > 1.5 * h:
        x += sgn * h
        out.append(x)
        h = min(h * growth, h_cap)
    out.append(b)
    return out


def tet_grid_mesh(xl: np.ndarray, yl: np.ndarray, zl: np.ndarray):
    """Conforming tetrahedral mesh of a tensor grid: every hexahedron split into the six Kuhn tetrahedra along
    its main diagonal. Tetrahedron ``p * n_hex + h`` belongs to hexahedron ``h`` (lexicographic i, j, k)."""
    import basix.ufl
    import ufl
    from dolfinx import mesh as dmesh
    from mpi4py import MPI
    n = (len(xl) - 1, len(yl) - 1, len(zl) - 1)
    X, Y, Z = np.meshgrid(xl, yl, zl, indexing="ij")
    pts = np.column_stack([X.ravel(), Y.ravel(), Z.ravel()])
    vid = np.arange(pts.shape[0]).reshape(len(xl), len(yl), len(zl))
    corner = {(a, b, c): vid[a:a + n[0], b:b + n[1], c:c + n[2]].ravel()
              for a in (0, 1) for b in (0, 1) for c in (0, 1)}
    tets = []
    for perm in itertools.permutations(range(3)):
        p = [0, 0, 0]
        seq = [tuple(p)]
        for ax in perm:
            p[ax] = 1
            seq.append(tuple(p))
        tets.append(np.stack([corner[s] for s in seq], axis=1))
    cells = np.concatenate(tets).astype(np.int64)
    el = ufl.Mesh(basix.ufl.element("Lagrange", "tetrahedron", 1, shape=(3,)))
    msh = dmesh.create_mesh(MPI.COMM_SELF, cells, el, pts)
    return msh, n[0] * n[1] * n[2]


# ---------------------------------------------------------------------------------------------
# grid and cell classification
# ---------------------------------------------------------------------------------------------
def _grid(geom: RegionGeometry, h_min: float, h_max: float, growth: float):
    from .peec_board import _edge_keys, graded_lines
    R = geom.region
    size = max(R[2] - R[0], R[3] - R[1])
    area: dict[str, float] = {}
    for (lay, net), g in geom.copper.items():
        area[net] = area.get(net, 0.0) + g.area
    ret = max(area, key=area.get) if len(area) > 1 else None
    fwd = [g.simplify(h_max / 2, preserve_topology=False) for (lay, net), g in geom.copper.items() if net != ret]
    polys = fwd[:]
    for b in [geom.port] + list(geom.shorts):
        polys += [b.term_a[0].envelope, b.term_b[0].envelope] + [bx[0].envelope for bx in b.boxes]
    kx, ky = _edge_keys(polys, h_min / 2)
    kx, ky = list(kx) + list(geom.keys[0]), list(ky) + list(geom.keys[1])
    for b in [geom.port] + list(geom.shorts):
        for pp in (b.term_a[0], b.term_b[0]):
            c = pp.centroid
            kx.append(c.x)
            ky.append(c.y)
    for x, y, d, ls, net in geom.vias:
        r = (d / 2 + geom.via_plating) * math.sqrt(math.pi) / 2
        if 2 * r >= 0.8 * h_min:
            kx += [x - r, x + r]
            ky += [y - r, y + r]
    xin = graded_lines(kx, R[0], R[2], h_min, h_max, 1.6)
    yin = graded_lines(ky, R[1], R[3], h_min, h_max, 1.6)
    h_air = 8 * h_max
    xl = np.unique(np.array(_grow(R[0], R[0] - size, xin[1] - xin[0], growth, h_air)[::-1] + list(xin)
                            + _grow(R[2], R[2] + size, xin[-1] - xin[-2], growth, h_air)))
    yl = np.unique(np.array(_grow(R[1], R[1] - size, yin[1] - yin[0], growth, h_air)[::-1] + list(yin)
                            + _grow(R[3], R[3] + size, yin[-1] - yin[-2], growth, h_air)))
    zk = []
    for z, t in geom.layers.values():
        zk += [z - t / 2, z + t / 2]
    for b in [geom.port] + list(geom.shorts):
        for _, lo, hi in b.boxes:
            zk += [lo, hi]
    zk = np.unique(np.round(zk, 10))
    zin = [zk[0]]
    for za, zb in zip(zk[:-1], zk[1:]):
        n = max(1, int(math.ceil((zb - za) / max(h_min, 1e-9))))
        zin += list(za + (zb - za) * np.arange(1, n + 1) / n)
    zl = np.unique(np.array(_grow(zin[0], zin[0] - size, h_min, growth, h_air)[::-1] + list(zin)
                            + _grow(zin[-1], zin[-1] + size, h_min, growth, h_air)))
    return xl, yl, zl, area


def _classify(geom: RegionGeometry, xl, yl, zl, area):
    """Cell roles (0 air, 10+i copper of layer i, 2 via, 3 switch body, 4 port body) and net ids."""
    import shapely
    nx, ny, nz = len(xl) - 1, len(yl) - 1, len(zl) - 1
    cx, cy, cz = (xl[:-1] + xl[1:]) / 2, (yl[:-1] + yl[1:]) / 2, (zl[:-1] + zl[1:]) / 2
    CX, CY = np.meshgrid(cx, cy, indexing="ij")
    role = np.zeros((nx, ny, nz), np.int32)
    netc = np.zeros((nx, ny, nz), np.int32)
    nets = sorted({n for (_, n) in geom.copper} | {v[4] for v in geom.vias}, key=lambda n: area.get(n, 0.0))
    net_id = {n: i + 1 for i, n in enumerate(nets)}                 # larger area -> larger id
    lay_names = list(geom.layers)
    lay_tag = {lay: 10 + i for i, lay in enumerate(lay_names)}
    stats = {"net_separation_cells": 0, "antipad_cells": 0, "corner_separation_cells": 0}
    ids_by_layer = {}

    def kslab(z, t):
        return np.flatnonzero((cz > z - t / 2) & (cz < z + t / 2))

    for lay in lay_names:
        ids = np.zeros(CX.shape, np.int32)
        for (l2, net), g in geom.copper.items():
            if l2 == lay:
                ids[shapely.contains_xy(g, CX, CY) & (ids == 0)] = net_id[net]
        ids_by_layer[lay] = ids
    # via columns (and antipads around them on the layers they pass)
    via_cols = []
    for x, y, d, ls, vnet in geom.vias:
        r = (d / 2 + geom.via_plating) * math.sqrt(math.pi) / 2
        m2 = (np.abs(CX - x) < r) & (np.abs(CY - y) < r)
        if not m2.any():
            i = int(np.clip(np.searchsorted(xl, x) - 1, 0, nx - 1))
            j = int(np.clip(np.searchsorted(yl, y) - 1, 0, ny - 1))
            m2 = np.zeros(CX.shape, bool)
            m2[i, j] = True
        zz = [geom.layers[l][0] for l in ls]
        tl = max(geom.layers[l][1] for l in ls)
        zlo, zhi = min(zz) - tl / 2, max(zz) + tl / 2
        dil = m2.copy()
        dil[1:, :] |= m2[:-1, :]
        dil[:-1, :] |= m2[1:, :]
        dil[:, 1:] |= m2[:, :-1]
        dil[:, :-1] |= m2[:, 1:]
        for lay in lay_names:
            z2 = geom.layers[lay][0]
            if zlo <= z2 <= zhi:
                lid = ids_by_layer[lay]
                clear = dil & (lid > 0) & (lid != net_id[vnet])
                stats["antipad_cells"] += int(clear.sum())
                lid[clear] = 0
        dxy = np.outer(np.diff(xl), np.diff(yl))
        barrel = math.pi * ((d / 2 + geom.via_plating) ** 2 - (d / 2) ** 2)
        via_cols.append((m2, zlo, zhi, net_id[vnet], barrel / float(dxy[m2].sum())))
    for lay in lay_names:
        ids = ids_by_layer[lay]
        for k in kslab(*geom.layers[lay]):
            role[:, :, k][ids > 0] = lay_tag[lay]
            netc[:, :, k][ids > 0] = ids[ids > 0]
    via_frac = np.zeros((nx, ny, nz))                 # barrel area / column area of the via in each via cell
    for m2, zlo, zhi, nid, frac in via_cols:
        for k in np.flatnonzero((cz > zlo) & (cz < zhi)):
            sl, nsl = role[:, :, k], netc[:, :, k]
            free = m2 & (sl == 0)
            sl[free] = 2
            nsl[free] = nid
            via_frac[:, :, k][free] = frac
    # bodies: posts carry the net of their pad (so other nets are kept off them), the bridge is net-less
    for b in [geom.port] + list(geom.shorts):
        code = 4 if b.kind == "port" else 3
        for poly, lo, hi in b.boxes:
            m2 = shapely.contains_xy(poly, CX, CY)
            pa_ = shapely.contains_xy(b.term_a[0], CX, CY)
            pb_ = shapely.contains_xy(b.term_b[0], CX, CY)
            for k in np.flatnonzero((cz > lo) & (cz < hi)):
                sl, nsl = role[:, :, k], netc[:, :, k]
                free = m2 & (sl == 0)
                sl[free] = code
                if code == 3:
                    if b.net_a:
                        nsl[free & pa_] = -net_id.get(b.net_a, 0)
                    if b.net_b:
                        nsl[free & pb_] = -net_id.get(b.net_b, 0)
    # different nets must not share a vertex: clear the copper cell of the larger-area net (never a via column or
    # a body; negative ids mark switch posts)
    protected = (role == 2) | (role == 3) | (role == 4)
    for _ in range(4):
        changed = 0
        for off in [o for o in itertools.product((-1, 0, 1), repeat=3) if o > (0, 0, 0)]:
            a_ = tuple(slice(max(0, -o), n_ - max(0, o)) for o, n_ in zip(off, role.shape))
            b_ = tuple(slice(max(0, o), n_ - max(0, -o)) for o, n_ in zip(off, role.shape))
            A_, B_ = np.abs(netc[a_]), np.abs(netc[b_])
            clash = (A_ > 0) & (B_ > 0) & (A_ != B_)
            if not clash.any():
                continue
            pa, pb = protected[a_], protected[b_]
            ca = clash & ~pa & ((A_ > B_) | pb)
            cb = clash & ~pb & ((B_ > A_) | pa) & ~ca
            for sl_, cm in ((a_, ca), (b_, cb)):
                r_, n_ = role[sl_], netc[sl_]
                r_[cm] = 0
                n_[cm] = 0
            changed += int(ca.sum() + cb.sum())
        stats["corner_separation_cells"] += changed
        if not changed:
            break
    stats["via_frac"] = via_frac
    return role, netc, net_id, lay_tag, stats, (cx, cy, cz)


# ---------------------------------------------------------------------------------------------
# one mesh level
# ---------------------------------------------------------------------------------------------
def _lin_solve(a, L, bcs, prefix, pc="boomeramg", rtol=1e-10):
    from dolfinx.fem.petsc import LinearProblem
    prob = LinearProblem(a, L, bcs=bcs, petsc_options_prefix=prefix,
                         petsc_options={"ksp_type": "cg", "ksp_rtol": rtol, "pc_type": "hypre",
                                        "pc_hypre_type": pc, "ksp_max_it": 5000})
    u = prob.solve()
    return u, prob.solver.getIterationNumber(), prob.solver.getConvergedReason()


def _bar_energy(c: np.ndarray, ln: np.ndarray, wa: np.ndarray, wb: np.ndarray, I: np.ndarray, *,
                near_ratio: float = 1.0, mid_ratio: float = 5.0, point_ratio: float = 8.0,
                block: int = 1500) -> float:
    """sum_ij I_i M_ij I_j of parallel rectangular bars along local axis 0 (``c`` centres in local coordinates,
    ``ln`` lengths, ``wa``/``wb`` cross-section extents along local axes 1/2), without storing the matrix: exact
    Hoer-Love bars within ``near_ratio`` x the larger cross-section, 2-point Gauss sub-filaments up to
    ``mid_ratio`` x, Grover filaments up to ``point_ratio`` x the larger length, then the point-current term mu0/(4 pi) l1 l2 / r (relative error < (l/r)^2 / 12 < 0.13 %)."""
    from .inductance import K, mutual_parallel_bars, mutual_parallel_filaments, mutual_parallel_gauss2
    n = len(I)
    sm = np.maximum(wa, wb)
    tot = 0.0
    for s0 in range(0, n, block):
        r = slice(s0, min(n, s0 + block))
        cs = slice(s0, n)                               # symmetric: this row block against columns >= s0
        cc, lc, wac, wbc, smc, Ic = c[cs], ln[cs], wa[cs], wb[cs], sm[cs], I[cs]
        dv = cc[None, :, :] - c[r, None, :]
        dist = np.sqrt(np.einsum("ijk,ijk->ij", dv, dv))
        lmax = np.maximum(ln[r, None], lc[None, :])
        M = np.zeros(dist.shape)
        pt = dist > point_ratio * lmax
        with np.errstate(divide="ignore"):
            M[pt] = K * (ln[r, None] * lc[None, :])[pt] / dist[pt]
        smp = np.maximum(sm[r, None], smc[None, :])
        near = ~pt & (dist <= near_ratio * smp)
        mid = ~pt & ~near & (dist <= mid_ratio * smp)
        fil = ~pt & ~near & ~mid
        if mid.any():
            ii, jj = np.nonzero(mid)
            M[ii, jj] = mutual_parallel_gauss2(dv[ii, jj], ln[r][ii], lc[jj], wa[r][ii], wac[jj], wb[r][ii], wbc[jj])
        if fil.any():
            ii, jj = np.nonzero(fil)
            M[ii, jj] = mutual_parallel_filaments(np.zeros((len(ii), 3)), dv[ii, jj], ln[r][ii], lc[jj])
        if near.any():
            ii, jj = np.nonzero(near)
            M[ii, jj] = mutual_parallel_bars(np.zeros((len(ii), 3)), dv[ii, jj], ln[r][ii], lc[jj], wa[r][ii],
                                             wac[jj], wb[r][ii], wbc[jj])
        # weights: diagonal block counted once, the part right of it twice (mirror)
        nb_ = r.stop - r.start
        Mi = I[r] @ M
        tot += float(Mi[:nb_] @ I[r]) + 2.0 * float(Mi[nb_:] @ Ic[nb_:])
    return tot


def _integral_inductance(arr, hex_of, nhex, shape, xl, yl, zl, rel_cut: float = 1e-5):
    """L = sum I^T Lp I of the cell-wise constant current density: every grid hexahedron carries its mean J
    (the mean of its six tetrahedra) as three rectangular bars (x, y, z components) of the cell's size, with
    exact partial inductances near and filament / point-current terms far (perpendicular pairs are 0, so the
    three components are independent). Currents below ``rel_cut`` x the largest bar are dropped (no change in
    five digits on the MPPT loop)."""
    Jh = np.zeros((nhex, 3))
    np.add.at(Jh, hex_of[:len(arr)], arr)
    Jh /= 6.0
    nz_ = np.flatnonzero(np.abs(Jh).max(axis=1) > 0)
    ii, jj, kk = np.unravel_index(nz_, shape)
    d = np.c_[np.diff(xl)[ii], np.diff(yl)[jj], np.diff(zl)[kk]]
    c = np.c_[(xl[:-1] + xl[1:])[ii] / 2, (yl[:-1] + yl[1:])[jj] / 2, (zl[:-1] + zl[1:])[kk] / 2]
    Imax = max(float(np.abs(Jh[nz_] * (d.prod(axis=1)[:, None] / d)).max()), 1e-300)
    L, nb = 0.0, 0
    bars = {"p0": [], "p1": [], "w": [], "wdir": [], "I": []}
    for ax in range(3):
        I = Jh[nz_, ax] * (d.prod(axis=1) / d[:, ax])
        keep = np.abs(I) > rel_cut * Imax
        if not keep.any():
            continue
        a1, a2 = (ax + 1) % 3, (ax + 2) % 3
        cl = c[keep][:, [ax, a1, a2]]
        L += _bar_energy(cl, d[keep, ax], d[keep, a1], d[keep, a2], I[keep],
                         mid_ratio=5.0)
        nb += int(keep.sum())
        e = np.zeros(3)
        e[ax] = 1.0
        wd = np.zeros(3)
        wd[a1] = 1.0
        bars["p0"].append(c[keep] - 0.5 * d[keep, ax][:, None] * e)
        bars["p1"].append(c[keep] + 0.5 * d[keep, ax][:, None] * e)
        bars["w"].append(d[keep, a1])
        bars["wdir"].append(np.tile(wd, (int(keep.sum()), 1)))
        bars["I"].append(I[keep])
    bars = {k: (np.concatenate(v) if v else np.zeros((0, 3) if k in ("p0", "p1", "wdir") else 0))
            for k, v in bars.items()}
    return float(L), nb, bars


def solve_level(geom: RegionGeometry, h_min: float, h_max: float, growth: float, *, rtol: float = 1e-8,
                voltages: dict | None = None, magnetics: bool = True) -> dict:
    """Solve one mesh level (see the module docstring). ``voltages`` = {net: V} enables the electrostatic step."""
    dolfinx = import_dolfinx()
    import shapely
    import ufl
    from dolfinx import fem
    from dolfinx import mesh as dmesh

    from .fem3d import _facets_where, magnetostatic

    t0 = time.perf_counter()
    xl, yl, zl, area = _grid(geom, h_min, h_max, growth)
    role, netc, net_id, lay_tag, stats, (cx, cy, cz) = _classify(geom, xl, yl, zl, area)
    nx, ny, nz = role.shape
    msh, nhex = tet_grid_mesh(xl, yl, zl)
    flat, nflat = role.ravel(), netc.ravel()
    hex_of = msh.topology.original_cell_index % nhex          # dolfinx cell -> grid hexahedron
    role_d = flat[hex_of]
    t_mesh = time.perf_counter() - t0
    if not np.any(role_d == 4):
        raise RuntimeError(f"tier 2 ({geom.name}): the port body is not resolved by the region grid")
    # ---- step 1: DC conduction in copper + vias + switch bodies
    cond = np.flatnonzero((role_d >= 10) | (role_d == 2) | (role_d == 3)).astype(np.int32)
    sub, emap, _, _ = dmesh.create_submesh(msh, 3, cond)
    nsub = sub.topology.index_map(3).size_local
    parent = emap.sub_topology_to_topology(np.arange(nsub, dtype=np.int32), False)
    sig_h = np.zeros(len(flat))
    sig_h[flat >= 10] = geom.sigma
    via_frac = stats.pop("via_frac").ravel()
    sig_h[flat == 2] = geom.sigma * np.minimum(via_frac[flat == 2], 1.0)   # each column: its own barrel conductance
    sig_h[flat == 3] = geom.sigma * 1e3
    S0 = fem.functionspace(sub, ("DG", 0))
    sig = fem.Function(S0)
    sig.x.array[:nsub] = sig_h[hex_of][parent]
    Vs = fem.functionspace(sub, ("Lagrange", 1))
    ztol = 1e-10

    def on_face(poly, z):
        pb = poly.buffer(1e-7)
        return lambda x: (np.abs(x[2] - z) < ztol) & shapely.contains_xy(pb, x[0], x[1])

    pa, za = geom.port.term_a
    pb, zb = geom.port.term_b
    d_hi = fem.locate_dofs_geometrical(Vs, on_face(pa, za))
    d_lo = fem.locate_dofs_geometrical(Vs, on_face(pb, zb))
    if len(d_hi) < 1 or len(d_lo) < 1:
        raise RuntimeError(f"tier 2 ({geom.name}): port terminals not on the copper ({len(d_hi)}, {len(d_lo)} nodes)")
    one = fem.Function(Vs)
    one.x.array[:] = 1.0
    u, v = ufl.TrialFunction(Vs), ufl.TestFunction(Vs)
    Vh, cond_its, _ = _lin_solve(sig * ufl.inner(ufl.grad(u), ufl.grad(v)) * ufl.dx,
                                 ufl.inner(fem.Function(Vs), v) * ufl.dx,
                                 [fem.dirichletbc(one, d_hi), fem.dirichletbc(fem.Function(Vs), d_lo)],
                                 f"pcbem_rc{id(sub)}_", rtol=1e-12)
    P = fem.assemble_scalar(fem.form(sig * ufl.inner(ufl.grad(Vh), ufl.grad(Vh)) * ufl.dx))
    if not P > 0:
        raise RuntimeError(f"tier 2 ({geom.name}): no conducting path between the port terminals")
    R_dc = 1.0 / P
    D3 = fem.functionspace(sub, ("DG", 0, (3,)))
    Js = fem.Function(D3)
    Js.interpolate(fem.Expression(-sig * ufl.grad(Vh) / P, D3.element.interpolation_points))
    js = Js.x.array.reshape(-1, 3)[:nsub]
    # |J| per layer (per A): max and its location; potential at the body terminals (IR drop along the loop)
    mids = dmesh.compute_midpoints(msh, 3, parent.astype(np.int32))
    jmag = np.linalg.norm(js, axis=1)
    rsub = role_d[parent]
    jstats = {}
    for lay, tag in lay_tag.items():
        s = rsub == tag
        if s.any() and jmag[s].max() > 0:
            k = int(np.argmax(np.where(s, jmag, -1)))
            jstats[lay] = {"J_max_A_per_m2_per_A": float(jmag[k]), "location_m": mids[k].tolist(),
                           "J_mean_A_per_m2_per_A": float(jmag[s & (jmag > 1e-3 * jmag[k])].mean())}
    xs = Vs.tabulate_dof_coordinates()

    def face_potential(poly, z):
        dd = fem.locate_dofs_geometrical(Vs, on_face(poly, z))
        return float(np.mean(Vh.x.array[dd])) / P if len(dd) else None     # V per A relative to the minus side

    terminals = [{"terminal": f"{geom.port.name}.{geom.port.names[0]}", "V_per_A": face_potential(pa, za)},
                 {"terminal": f"{geom.port.name}.{geom.port.names[1]}", "V_per_A": face_potential(pb, zb)}]
    for b in geom.shorts:
        va, vb = face_potential(*b.term_a), face_potential(*b.term_b)
        terminals += [{"terminal": f"{b.name}.{b.names[0]}", "V_per_A": va},
                      {"terminal": f"{b.name}.{b.names[1]}", "V_per_A": vb}]
    del xs
    out = {"R_dc": float(R_dc), "dofs_conduction": int(Vs.dofmap.index_map.size_global),
           "cond_iterations": int(cond_its), "J_per_layer": jstats, "terminals": terminals}
    # ---- step 2: the port body carries the 1 A back
    DG = fem.functionspace(msh, ("DG", 0, (3,)))
    J = fem.Function(DG)
    arr = J.x.array.reshape(-1, 3)
    arr[parent] = js
    pcells = np.flatnonzero(role_d == 4).astype(np.int32)
    psub, pmap, _, _ = dmesh.create_submesh(msh, 3, pcells)
    npsub = psub.topology.index_map(3).size_local
    pparent = pmap.sub_topology_to_topology(np.arange(npsub, dtype=np.int32), False)
    Vp = fem.functionspace(psub, ("Lagrange", 1))
    e_hi = fem.locate_dofs_geometrical(Vp, on_face(pb, zb))
    e_lo = fem.locate_dofs_geometrical(Vp, on_face(pa, za))
    if len(e_hi) < 1 or len(e_lo) < 1:
        raise RuntimeError(f"tier 2 ({geom.name}): the port body does not reach its terminals")
    onep = fem.Function(Vp)
    onep.x.array[:] = 1.0
    up, vp = ufl.TrialFunction(Vp), ufl.TestFunction(Vp)
    Vph, _, _ = _lin_solve(ufl.inner(ufl.grad(up), ufl.grad(vp)) * ufl.dx, ufl.inner(fem.Function(Vp), vp) * ufl.dx,
                           [fem.dirichletbc(onep, e_hi), fem.dirichletbc(fem.Function(Vp), e_lo)],
                           f"pcbem_rp{id(psub)}_", rtol=1e-12)
    Pp = fem.assemble_scalar(fem.form(ufl.inner(ufl.grad(Vph), ufl.grad(Vph)) * ufl.dx))
    Dp = fem.functionspace(psub, ("DG", 0, (3,)))
    Jp = fem.Function(Dp)
    Jp.interpolate(fem.Expression(-ufl.grad(Vph) / Pp, Dp.element.interpolation_points))
    arr[pparent] = Jp.x.array.reshape(-1, 3)[:npsub]
    J.x.scatter_forward()
    x0, x1, y0, y1, z0, z1 = xl[0], xl[-1], yl[0], yl[-1], zl[0], zl[-1]
    tb = 1e-9
    box_facets = _facets_where(msh, lambda x: (np.abs(x[0] - x0) < tb) | (np.abs(x[0] - x1) < tb)
                               | (np.abs(x[1] - y0) < tb) | (np.abs(x[1] - y1) < tb)
                               | (np.abs(x[2] - z0) < tb) | (np.abs(x[2] - z1) < tb))
    t_cond = time.perf_counter() - t0 - t_mesh
    # ---- exact magnetic energy of the FEM current distribution (cell-wise constant J as rectangular bars)
    ti = time.perf_counter()
    Lint, nbars, bars = _integral_inductance(arr, hex_of, nhex, (nx, ny, nz), xl, yl, zl)
    out.update(L_dc_integral=Lint, bars=nbars, t_integral_s=time.perf_counter() - ti, _bars=bars)
    if magnetics:
        mag = magnetostatic(msh, J, box_facets, eps_gauge=1e-6 / (MU0 * (10e-3) ** 2), rtol=rtol)
        out.update(L_dc_field=mag["two_W"], dofs=mag["dofs"], iterations=mag["iterations"],
                   converged_reason=mag["converged_reason"], t_magnetostatic_s=mag["t_solve_s"])
    # ---- step 4: electrostatics (optional)
    if voltages:
        W = fem.functionspace(msh, ("Lagrange", 1))
        bcs = []
        for net, V in voltages.items():
            nid = net_id.get(net)
            if nid is None:
                continue
            cells_n = np.flatnonzero(((role_d >= 10) | (role_d == 2)) & (np.abs(nflat[hex_of]) == nid)).astype(np.int32)
            if len(cells_n):
                dofs = fem.locate_dofs_topological(W, 3, cells_n)
                f = fem.Function(W)
                f.x.array[:] = float(V)
                bcs.append(fem.dirichletbc(f, dofs))
        if bcs:
            zd = geom.dielectric_z or (min(z for z, t in geom.layers.values()),
                                       max(z for z, t in geom.layers.values()))
            ccz = cz[np.unravel_index(hex_of, (nx, ny, nz))[2]]
            eps = fem.Function(fem.functionspace(msh, ("DG", 0)))
            eps.x.array[:len(hex_of)] = np.where((ccz > zd[0]) & (ccz < zd[1]), geom.eps_r, 1.0)
            uu, ww = ufl.TrialFunction(W), ufl.TestFunction(W)
            Ve, its_e, _ = _lin_solve(eps * ufl.inner(ufl.grad(uu), ufl.grad(ww)) * ufl.dx,
                                      ufl.inner(fem.Function(W), ww) * ufl.dx, bcs, f"pcbem_re{id(msh)}_",
                                      rtol=1e-10)
            Ef = fem.Function(DG)
            Ef.interpolate(fem.Expression(-ufl.grad(Ve), DG.element.interpolation_points))
            em = np.linalg.norm(Ef.x.array.reshape(-1, 3), axis=1)
            diel = (role_d == 0)
            em = np.where(diel, em, 0.0)
            k = int(np.argmax(em))
            out.update(E_peak_v_per_m=float(em[k]),
                       E_peak_location_m=dmesh.compute_midpoints(msh, 3, np.array([k], np.int32))[0].tolist(),
                       E_voltages=dict(voltages), E_iterations=int(its_e))
    out.update(cells=int(msh.topology.index_map(3).size_global), hexahedra=int(nhex), grid=[nx, ny, nz],
               h_min_m=h_min, h_max_m=h_max, t_mesh_s=t_mesh, t_conduction_s=t_cond,
               runtime_s=time.perf_counter() - t0, air_box_m=[float(v) for v in (x0, y0, z0, x1, y1, z1)],
               dolfinx=dolfinx.__version__, copper_cells=int(np.sum(flat >= 10)), **stats)
    if os.environ.get("PCBEM_FEM3D_DEBUG"):
        print(f"[fem3d_region] {geom.name} h_min {h_min * 1e3:.3g} mm: grid {nx}x{ny}x{nz}, "
              f"L {Lint * 1e9:.4g} nH (field {out.get('L_dc_field', float('nan')) * 1e9:.4g}), R {R_dc * 1e3:.4g} mOhm, "
              f"{out.get('dofs')} dofs, {out['runtime_s']:.1f} s (mesh {t_mesh:.1f}, conduction {t_cond:.1f}, "
              f"integral {out['t_integral_s']:.1f}, {nbars} bars)", flush=True)
    return out


def solve_region(geom: RegionGeometry, profile: str = "smoke", *, voltages: dict | None = None,
                 map_height: float | None = 1e-3, map_n: int = 41, maps_dir=None, map_name: str | None = None) -> dict:
    """Two mesh levels (coarse = COARSE_FACTOR x the cell sizes, then the profile's), the convergence blocks, the N1curl
    field cross-check (full profile, coarse level) and an |H| map from the fine level's current (Biot-Savart)."""
    from pathlib import Path

    from . import biot_savart as bs
    from .convergence import richardson
    from .fem3d import versions
    prof = REGION_PROFILES.get(profile, REGION_PROFILES["smoke"])
    t0 = time.perf_counter()
    scales = [COARSE_FACTOR, 1.0]
    lv = [solve_level(geom, prof["h_min"] * s, prof["h_max"] * s, prof["growth"], rtol=prof["rtol"],
                      voltages=voltages, magnetics=(prof["field_level"] == k)) for k, s in enumerate(scales)]
    fine = lv[-1]
    conv = {}
    for q, key in (("L_dc", "L_dc_integral"), ("R_dc", "R_dc"), ("E_peak_v_per_m", "E_peak_v_per_m")):
        if all(key in o for o in lv):
            c = richardson([o[key] for o in lv], scales, [o["dofs_conduction"] for o in lv])
            c["note"] = "two mesh levels: error estimate = last change (no extrapolation)"
            conv[q] = c
    # |H| map above the top copper from the fine level's current bars
    mp = None
    bars = fine.pop("_bars")
    for o in lv[:-1]:
        o.pop("_bars", None)
    if map_height is not None and len(bars["I"]):
        ztop = max(z + t / 2 for z, t in geom.layers.values())
        x0, y0, x1, y1 = geom.region
        pts = bs.grid((x0, x1), (y0, y1), ztop + map_height, (map_n, map_n))
        tm = time.perf_counter()
        # bars wider than half the map height are split into 3 sub-lines across their width
        wide = bars["w"] > 0.5 * map_height
        q0, q1, qi = bs.split_across_width(bars["p0"][wide], bars["p1"][wide], bars["w"][wide],
                                           bars["wdir"][wide], bars["I"][wide], 3)
        H = bs.field_of_segments(pts, np.r_[q0, bars["p0"][~wide]], np.r_[q1, bars["p1"][~wide]],
                                 np.r_[qi, bars["I"][~wide]])
        if os.environ.get("PCBEM_FEM3D_DEBUG"):
            print(f"[fem3d_region] map {time.perf_counter() - tm:.1f} s", flush=True)
        mag = np.linalg.norm(H, axis=1)
        k = int(np.argmax(mag))
        mp = {"height_m": map_height, "z_m": float(pts[0, 2]), "n": [map_n, map_n], "min": float(mag.min()),
              "max": float(mag.max()), "peak_location_m": pts[k].tolist(), "unit": "A/m", "per_ampere": True,
              "frequency_hz": 0.0, "file": None,
              "method": "Biot-Savart of the tier-2 DC current density (bars wider than half the map height split "
                        "into 3 sub-lines across their width)"}
        if maps_dir is not None:
            safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in (map_name or geom.name))
            mp["file"] = str(bs.write_map_csv(Path(maps_dir) / f"{safe}_tier2_H.csv", pts, H))
    field = next((o for o in lv if "L_dc_field" in o), None)
    rt = time.perf_counter() - t0
    cross = []
    if field is not None:
        cross.append({"method": "N1curl magnetostatic field energy on the coarse level (lower bound: with a given "
                                "current the conforming A-formulation underestimates W; converges at first order "
                                "near thin-copper edges)", "value": field["L_dc_field"], "dofs": field["dofs"],
                      "iterations": field["iterations"], "t_solve_s": field["t_magnetostatic_s"]})
    ran = ["DOLFINx P1 conduction (PETSc CG/BoomerAMG)",
           "exact magnetic energy integral of the FEM current (Hoer-Love/Ruehli bars, in-house)"]
    if field is not None:
        ran.append("N1curl magnetostatic cross-check (PETSc CG/hypre AMS, coarse level)")
    if voltages:
        ran.append("P1 electrostatics (PETSc CG/BoomerAMG)")
    solver_ran = " + ".join(ran)
    prov = {"tier": 2, "method": METHOD, "solver": solver_ran, "solver_version": versions(),
            "mesh": (f"tensor grid {fine['grid'][0]} x {fine['grid'][1]} x {fine['grid'][2]} hexahedra -> "
                     f"{fine['cells']} tetrahedra (Kuhn split), {fine['h_min_m'] * 1e3:.3g} mm at the forward-path "
                     f"copper edges graded to {fine['h_max_m'] * 1e3:.3g} mm in the copper and "
                     f"{8 * fine['h_max_m'] * 1e3:.3g} mm in the air"),
            "dofs": fine["dofs_conduction"],
            "dofs_note": "P1 conduction DOFs of the fine level (L comes from the energy integral of that current; "
                         + ("the N1curl field DOFs are in dofs_magnetostatic)" if field else
                            "no field solve ran in this profile)"),
            "dofs_magnetostatic": field["dofs"] if field else None,
            "cells": fine["cells"], "frequency_hz": 0.0, "convergence": conv.get("L_dc"),
            "convergence_per_quantity": conv,
            "levels": [{k: o[k] for k in ("h_min_m", "cells", "dofs_conduction", "bars", "runtime_s", "L_dc_integral",
                                          "R_dc") if k in o} for o in lv],
            "boundary_conditions": ("conduction: 1 V / 0 V on the port terminal faces, insulated elsewhere; "
                                    "magnetic energy: open space (exact integral); field cross-check: n x A = 0 on "
                                    "the air box one region size beyond the cut, eps A gauge 1e-6/(mu0 (10 mm)^2); "
                                    "electrostatics: given net potentials, eps_r in the laminate, natural boundary"),
            "solver_detail": {"conduction": "CG + BoomerAMG, rtol 1e-12",
                              "magnetostatics": (f"CG + hypre AMS, rtol {prof['rtol']:g}" if field else
                                                 "not run in the smoke profile (energy from the exact integral)"),
                              "electrostatics": "CG + BoomerAMG, rtol 1e-10" if voltages else "not requested"},
            "cross_checks": cross, "runtime_s": rt,
            "separation": {k: fine[k] for k in ("net_separation_cells", "antipad_cells", "corner_separation_cells")},
            "notes": list(geom.notes) + [
                "copper follows the grid (Manhattan edges exact, others as a staircase within one edge cell)",
                "vias and through-hole barrels: cell columns carrying each barrel's conductance (25 um plating)",
                "peak |E| is at sharp staircase corners and grows under refinement: screening value only"]}
    return {"L_dc": fine["L_dc_integral"], "R_dc": fine["R_dc"], "E_peak_v_per_m": fine.get("E_peak_v_per_m"),
            "E_peak_location_m": fine.get("E_peak_location_m"), "E_voltages": fine.get("E_voltages"),
            "J_per_layer": fine["J_per_layer"], "terminals": fine["terminals"], "ir_drop_V_per_A": fine["R_dc"],
            "L_dc_field": field["L_dc_field"] if field else None, "map": mp, "provenance": prov, "levels": lv,
            "dofs": fine["dofs_conduction"], "cells": fine["cells"], "runtime_s": rt, "tier": 2, "solver": solver_ran,
            "method": METHOD, "status": "ok"}


# ---------------------------------------------------------------------------------------------
# builders
# ---------------------------------------------------------------------------------------------
def u_loop_geometry(p: dict) -> RegionGeometry:
    """V5b: trace U-loop over a return plane, closed by a via, port column at the open end."""
    from shapely.geometry import box
    from shapely.ops import unary_union
    xw, yh, w = p["loop_w"] / 2, p["loop_h"] / 2, p["trace_w"] / 2
    t, g = p["t"], p["gap"]
    trace = unary_union([box(-xw - w, -yh - w, -xw + w, yh + w), box(-xw - w, yh - w, xw + w, yh + w),
                         box(xw - w, -yh - w, xw + w, yh + w)])
    plane = box(-p["plane_x"] / 2, -p["plane_y"] / 2, p["plane_x"] / 2, p["plane_y"] / 2)
    s = p["port_size"] / 2
    port = box(-xw - s, -yh - s, -xw + s, -yh + s)
    body = Body("port", "port", [(port, -g + t / 2, -t / 2)], (port, -t / 2), (port, -g + t / 2),
                names=("trace", "plane"))
    return RegionGeometry(layers={"trace": (0.0, t), "plane": (-g, t)},
                          copper={("trace", "loop"): trace, ("plane", "loop"): plane},
                          vias=[(xw, -yh, p["via_drill"], ["trace", "plane"], "loop")], port=body,
                          region=(-p["plane_x"] / 2, -p["plane_y"] / 2, p["plane_x"] / 2, p["plane_y"] / 2),
                          keys=([-xw, xw], [-yh, yh]), sigma=1 / p["rho"], name="V5b",
                          notes=["V5b U-loop: port column between the trace end and the plane"])


def board_region_geometry(board, loop, *, bbox=None, body_height: float | None = None) -> RegionGeometry:
    """Region of a board hot loop: ``bbox`` (default the loop's pads) grown by 3 x the board thickness."""
    import shapely
    from shapely.geometry import box as sbox

    from .peec_board import BODY_HEIGHT_M, VIA_PLATING_M, _pad_poly, _side_layer, loop_window
    from .sheet_dc import _board_layer_names, _copper_z
    body_height = BODY_HEIGHT_M if body_height is None else body_height
    stack = board.thickness_m or 1.6e-3
    margin = 3 * stack
    if bbox is None:
        bbox = loop_window(board, loop, side_min=0.0, side_max=0.0, margin=0.0)
    R = (bbox[0] - margin, bbox[1] - margin, bbox[2] + margin, bbox[3] + margin)
    Rg = sbox(*R)
    nets = list(loop.nets or [])
    for ref, *pads in [loop.port] + list(loop.shorts):
        for n in pads:
            net = board.pad(ref, n).net
            if net and net not in nets:
                nets.append(net)
    zt = _copper_z(board)
    layers = {lay: (-(zt.get(lay, (0.0, 35e-6))[0] or 0.0), zt.get(lay, (0.0, 35e-6))[1] or 35e-6)
              for lay in board.copper_layer_names}
    zmid = 0.5 * (max(z for z, _ in layers.values()) + min(z for z, _ in layers.values()))
    copper = {}
    for lay in board.copper_layer_names:
        geo = board.net_geometry(lay)
        for net in nets:
            g = geo.get(net)
            if g is not None and not g.is_empty:
                g = g.intersection(Rg)
                if not g.is_empty:
                    copper[(lay, net)] = g
    vias = []
    for net in nets:
        for v in board.vias_of_net(net):
            if Rg.contains(shapely.Point(*v.at)):
                ls = [l for l in _board_layer_names(board, v.layers) if (l, net) in copper]
                if len(ls) >= 2:
                    vias.append((v.at[0], v.at[1], v.drill, ls, net))
        for p in board.pads_of_net(net):
            if p.kind == "thru_hole" and p.drill and p.drill[0] > 0 and Rg.contains(shapely.Point(*p.at)):
                ls = [l for l in _board_layer_names(board, p.layers) if (l, net) in copper]
                if len(ls) >= 2:
                    vias.append((p.at[0], p.at[1], min(p.drill), ls, net))
    bodies = []
    for kind, (ref, a, b) in [("port", loop.port)] + [("short", sh) for sh in loop.shorts]:
        lay = _side_layer(board, ref)
        z, t = layers[lay]
        sgn = 1.0 if z >= zmid else -1.0
        surf = z + sgn * t / 2
        pa, pb = _pad_poly(board.pad(ref, a)), _pad_poly(board.pad(ref, b))
        ca, cb = pa.centroid, pb.centroid
        ba, bb = pa.bounds, pb.bounds
        wbr = max(min(ba[2] - ba[0], ba[3] - ba[1], bb[2] - bb[0], bb[3] - bb[1]), 0.2e-3)
        bridge = shapely.LineString([(ca.x, ca.y), (cb.x, cb.y)]).buffer(wbr / 2, cap_style="flat").union(
            shapely.Point(ca.x, ca.y).buffer(wbr / 2)).union(shapely.Point(cb.x, cb.y).buffer(wbr / 2))
        # the 0.1 mm thick bridge is centred on body_height, where tier 1 puts its bridge bar
        top = surf + sgn * (body_height + 0.05e-3)
        mid = surf + sgn * (body_height - 0.05e-3)
        boxes = [(pa, *sorted([surf, top])), (pb, *sorted([surf, top])), (bridge, *sorted([mid, top]))]
        bodies.append(Body(ref, kind, boxes, (pa, surf), (pb, surf), board.pad(ref, a).net, board.pad(ref, b).net,
                           names=(a, b)))
    return RegionGeometry(layers=layers, copper=copper, vias=vias, port=bodies[0], shorts=bodies[1:], region=R,
                          sigma=1 / 1.72e-8, via_plating=VIA_PLATING_M, name=f"{loop.name} region",
                          notes=[f"region: loop pads bbox + {margin * 1e3:.2g} mm (3 x board thickness); copper "
                                 "outside is ignored",
                                 f"port component and switches: post + bridge bodies {body_height * 1e3:g} mm "
                                 "above the pads (same as tier 1)"])


def refine_loop(board, loop, *, bbox=None, profile: str = "smoke", body_height: float | None = None,
                voltages: dict | None = None, map_height: float | None = 1e-3, maps_dir=None) -> dict:
    """Tier-2 DC loop inductance, resistance, current density, IR drop (and optional peak |E| for ``voltages``
    = {net: V}) of a board hot loop in a cut region. See the module docstring."""
    geom = board_region_geometry(board, loop, bbox=bbox, body_height=body_height)
    if voltages is None:                         # per volt: the port's plus net at 1 V, the other nets at 0 V
        plus = geom.port.net_a
        voltages = {n: (1.0 if n == plus else 0.0) for n in sorted({n for (_, n) in geom.copper})}
    out = solve_region(geom, profile, voltages=voltages or None, map_height=map_height, maps_dir=maps_dir,
                       map_name=loop.name)
    out.update(region_m=list(geom.region), nets=sorted({n for (_, n) in geom.copper}), vias=len(geom.vias),
               margin_m=3 * (board.thickness_m or 1.6e-3))
    out["provenance"]["entities"] = [{"loop": loop.name, "port": list(loop.port),
                                      "shorts": [list(s) for s in loop.shorts]}]
    # independent R_dc: the J3 sheet-DC FEM on the true copper polygons of the same cut (also what tier 1 reports)
    out["R_dc_check"] = None
    try:
        from .peec_board import dc_resistance_fem
        rd = dc_resistance_fem(board, loop, window=tuple(geom.region), h=0.5e-3, plating=geom.via_plating)
    except Exception as e:  # noqa: BLE001 - a cross-check only
        rd = None
        out["provenance"].setdefault("warnings", []).append(f"sheet-DC FEM R_dc cross-check failed: {e}")
    if rd is not None:
        d = 100 * (out["R_dc"] - rd["R_dc"]) / rd["R_dc"]
        out["R_dc_check"] = {"method": rd["method"], "value": rd["R_dc"], "diff_pct": d, "tolerance_pct": 3.0,
                             "status": "agrees" if abs(d) <= 3.0 else "UNRESOLVED", "per_net": rd["per_net"],
                             "note": "tier-2 R_dc vs the conforming sheet-DC FEM of the same copper cut; beyond 3 % "
                                     "the tier-2 grid has not resolved the copper (see the R_dc convergence)"}
        out["provenance"]["cross_checks"].append({"method": rd["method"] + " (same copper cut)", "quantity": "R_dc",
                                                  "value": rd["R_dc"], "diff_pct_tool_vs_this": d})
    return out
