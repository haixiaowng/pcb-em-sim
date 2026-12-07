"""Tier 1: 2.5D multilayer DC sheet FEM (IR drop and current density), scikit-fem P1/P2 on gmsh meshes.

Cleaned and generalised from the J1 trial ``fem2d-skfem/run_dc_sheet.py`` (``annulus``, ``board4``):

* every copper layer of a net is a conducting sheet of conductance t / rho, meshed from its Shapely polygons;
* via barrels (and plated through-hole pads) join the layers: the barrel's hole rim on each layer is one
  equipotential node, consecutive layers are linked by the barrel resistance rho dz / (pi (r^2 - (r - t_p)^2));
* terminals (pads or vias) are equipotential: a pad is cut out of the copper and its rim tied to one node, which
  is exactly an ideal (zero-resistance) pad; terminals either inject a current (A, positive into the copper) or
  are held at a voltage. At least one voltage terminal fixes the potential; with current terminals only, the
  last sink becomes the 0 V reference and its current is checked against the balance;
* outputs: nodal potential per layer, sheet current density J = -grad(V) / rho (recovered by L2 projection to a
  continuous field), IR drop per terminal, total current balance (relative residual, must be < 1e-9).

Coordinates are metres in the board (KiCad) frame. The analysis job decides which pads are sources and loads;
this module only takes the injections and extractions (:class:`Terminal`).
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Iterable, Sequence

import numpy as np
import scipy.sparse as sp
from scipy.sparse.linalg import spsolve
from shapely import contains_xy, intersects_xy
from shapely.geometry import MultiPolygon, Point, Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from skfem import Basis, BilinearForm, ElementTriP1, ElementTriP2, LinearForm, asm
from skfem.helpers import dot, grad

from ..constants import RHO_CU
from ..provenance import provenance
from .mesh2d import FemMesh, SizeField, mesh_from_gmsh

__all__ = ["SheetLayer", "ViaLink", "Terminal", "SheetDCModel", "SheetDCResult", "solve_sheet_dc", "model_from_board",
           "pad_terminal", "grid_points", "exclude_near", "DEFAULT_PLATING_M"]

DEFAULT_PLATING_M = 25e-6   # IPC-6012 class 2 average barrel plating (flagged as an assumption when used)


@dataclass
class SheetLayer:
    """One copper layer of the conductor: polygons (Shapely, metres), thickness, resistivity, z of its mid-plane
    (z grows downwards through the stack: only differences matter, they give the barrel lengths)."""

    name: str
    geometry: BaseGeometry
    thickness: float
    z: float
    rho: float = RHO_CU


@dataclass
class ViaLink:
    """A plated barrel at (x, y) joining ``layers`` (names, any order). ``drill`` is the finished hole diameter
    (the barrel's outer radius is drill / 2 where it meets the layer copper)."""

    x: float
    y: float
    drill: float
    layers: list[str]
    plating: float = DEFAULT_PLATING_M
    rho: float = RHO_CU
    name: str = ""


@dataclass
class Terminal:
    """A current injection/extraction or a voltage-held pad. Exactly one of ``current`` (A, positive = into the
    copper) and ``voltage`` (V) is set. The terminal is either a pad polygon ``shape`` on ``layer`` or a via
    (``via`` = name or index of a :class:`ViaLink`, entering on ``layer`` or the via's first layer)."""

    name: str
    layer: str | None = None
    shape: BaseGeometry | None = None
    via: str | int | None = None
    current: float | None = None
    voltage: float | None = None
    entities: list = field(default_factory=list)


@dataclass
class SheetDCModel:
    """The 2.5D model: layers, barrels and terminals plus the mesh settings."""

    layers: list[SheetLayer]
    vias: list[ViaLink] = field(default_factory=list)
    terminals: list[Terminal] = field(default_factory=list)
    h: float = 0.4e-3              # element size on the copper
    h_terminal: float | None = None  # element size near terminals and barrels (default h / 4)
    order: int = 1                 # 1 = P1 (boards), 2 = P2 (benchmarks)
    circle_segments: int = 16      # polygon resolution of drill circles
    description: str = ""

    def layer(self, name: str) -> SheetLayer:
        return next(L for L in self.layers if L.name == name)


@dataclass
class _LayerMesh:
    layer: SheetLayer
    fm: FemMesh
    basis: Basis
    offset: int = 0


@dataclass
class SheetDCResult:
    """Solution of :func:`solve_sheet_dc`."""

    model: SheetDCModel
    meshes: list[_LayerMesh]
    potential: list[np.ndarray]            # nodal (basis-dof) potentials per layer
    terminal_voltage: dict[str, float]
    terminal_current: dict[str, float]     # A into the copper (voltage terminals: computed)
    via_current: dict[str, list[float]]    # barrel current per segment (A, from the upper to the lower layer)
    balance_rel: float
    dofs: int
    timings: dict[str, float]
    _jcache: dict = field(default_factory=dict, repr=False)

    # ---- sampling --------------------------------------------------------------------------------
    def _lm(self, layer: str) -> tuple[int, _LayerMesh]:
        for i, lm in enumerate(self.meshes):
            if lm.layer.name == layer:
                return i, lm
        raise KeyError(layer)

    def current_density_field(self, layer: str) -> tuple[np.ndarray, np.ndarray]:
        """Continuous (L2-projected) Jx, Jy dof vectors (A/m^2) of ``layer``."""
        if layer in self._jcache:
            return self._jcache[layer]
        i, lm = self._lm(layer)
        b, u, rho = lm.basis, self.potential[i], lm.layer.rho
        M = asm(BilinearForm(lambda a, v, w: a * v), b).tocsc()
        uh = b.interpolate(u)
        gx = asm(LinearForm(lambda v, w: -w.uh.grad[0] / rho * v), b, uh=uh)
        gy = asm(LinearForm(lambda v, w: -w.uh.grad[1] / rho * v), b, uh=uh)
        from scipy.sparse.linalg import splu
        lu = splu(M)
        out = (lu.solve(gx), lu.solve(gy))
        self._jcache[layer] = out
        return out

    def sample(self, layer: str, points: np.ndarray) -> dict[str, np.ndarray]:
        """Potential V and current density (Jx, Jy, |J|) at ``points`` (N x 2, metres) on ``layer``. Points
        outside the copper get NaN."""
        i, lm = self._lm(layer)
        pts = np.asarray(points, float).reshape(-1, 2)
        inside = intersects_xy(lm.layer.geometry, pts[:, 0], pts[:, 1])       # copper edges count as inside
        out = {k: np.full(len(pts), np.nan) for k in ("V", "Jx", "Jy", "J")}
        if not inside.any():
            return out
        idx = np.flatnonzero(inside)
        P, found = _probe_matrix(lm.basis, pts[idx].T)
        inside = np.zeros(len(pts), bool)
        inside[idx[found]] = True
        if not inside.any():
            return out
        jx, jy = self.current_density_field(layer)
        out["V"][inside] = P @ self.potential[i]
        out["Jx"][inside] = P @ jx
        out["Jy"][inside] = P @ jy
        out["J"][inside] = np.hypot(out["Jx"][inside], out["Jy"][inside])
        return out

    def ir_drop(self, reference: str | None = None) -> dict[str, float]:
        """Voltage of every terminal relative to ``reference`` (default: the highest-potential voltage terminal,
        i.e. the source): drop = V_ref - V_terminal (V)."""
        if reference is None:
            vt = [t for t in self.model.terminals if t.voltage is not None] or self.model.terminals
            reference = max(vt, key=lambda t: self.terminal_voltage[t.name]).name
        v0 = self.terminal_voltage[reference]
        return {n: v0 - v for n, v in self.terminal_voltage.items()}

    def layer_stats(self) -> list[dict]:
        """Per layer: min/max potential and max |J| (from the element gradients)."""
        out = []
        for i, lm in enumerate(self.meshes):
            u = self.potential[i]
            jx, jy = self.current_density_field(lm.layer.name)
            out.append({"layer": lm.layer.name, "V_min": float(u.min()), "V_max": float(u.max()),
                        "J_max": float(np.hypot(jx, jy).max()), "dofs": int(lm.basis.N),
                        "triangles": lm.fm.n_triangles})
        return out

    def provenance(self, **extra) -> dict:
        nt = sum(lm.fm.n_triangles for lm in self.meshes)
        return provenance(
            1, "2.5D multilayer DC sheet FEM (in-plane conduction t/rho per layer, via barrels as resistors)",
            solver="pcb-em-sim sheet_dc (scikit-fem P%d + gmsh + SciPy SuperLU)" % self.model.order,
            mesh=f"{len(self.meshes)} layer meshes, {nt} triangles, h = {self.model.h * 1e3:.3g} mm "
                 f"(near terminals {(self.model.h_terminal or self.model.h / 4) * 1e3:.3g} mm)",
            dofs=self.dofs, frequency_hz=0.0,
            boundary_conditions="equipotential terminals (current or voltage), insulating copper edges, "
                                "barrel resistances between layers",
            current_balance_rel=self.balance_rel, **extra)


# ---------------------------------------------------------------------------------------------
# meshing
# ---------------------------------------------------------------------------------------------
def _polys(g: BaseGeometry) -> list[Polygon]:
    if g is None or g.is_empty:
        return []
    if isinstance(g, Polygon):
        return [g]
    if isinstance(g, MultiPolygon):
        return list(g.geoms)
    return [p for p in getattr(g, "geoms", []) if isinstance(p, Polygon)]


def _mesh_layer(geom: BaseGeometry, h: float, h_fine: float, fine_shapes: Sequence[BaseGeometry]) -> FemMesh:
    """Mesh polygons with the gmsh built-in kernel; refine to ``h_fine`` around ``fine_shapes``."""
    import gmsh

    def build():
        geo = gmsh.model.geo
        surfs, fine_curves = [], []
        fine_union = unary_union([s.buffer(h_fine * 0.5) for s in fine_shapes]) if fine_shapes else None
        for poly in _polys(geom):
            loops = []
            for ring in [poly.exterior, *poly.interiors]:
                xy = np.asarray(ring.coords)[:-1]
                if len(xy) < 3:
                    continue
                pts = [geo.addPoint(float(x), float(y), 0.0) for x, y in xy]
                lines = [geo.addLine(pts[k], pts[(k + 1) % len(pts)]) for k in range(len(pts))]
                loops.append(geo.addCurveLoop(lines))
                if fine_union is not None:
                    mid = (xy + np.roll(xy, -1, axis=0)) / 2
                    hit = contains_xy(fine_union, mid[:, 0], mid[:, 1])
                    fine_curves += [lines[k] for k in np.flatnonzero(hit)]
            if loops:
                surfs.append(geo.addPlaneSurface(loops))
        geo.synchronize()
        g = gmsh.model.addPhysicalGroup(2, surfs)
        gmsh.model.setPhysicalName(2, g, "copper")
        if fine_curves and h_fine < h:
            return [SizeField(h_fine, h, h_fine, 8 * h, curves=fine_curves)]
        return []

    return mesh_from_gmsh(build, size_max=h, algorithm=6, validate=False)


def clean_geometry(g: BaseGeometry, h: float) -> BaseGeometry:
    """Make polygons safe to mesh: snap to a 0.1 um grid, drop repeated and nearly collinear vertices
    (tolerance min(h / 50, 0.2 um), far below any drill circle sagitta) and specks smaller than (h / 4)^2. Without this, near-duplicate vertices from
    boolean operations give gmsh zero-area triangles that destroy the current balance."""
    import shapely
    if g is None or g.is_empty:
        return g
    g = shapely.set_precision(g, 1e-7)
    g = shapely.remove_repeated_points(g, 1e-7)
    g = g.simplify(min(h / 50, 0.2e-6), preserve_topology=True)
    if not g.is_valid:
        g = g.buffer(0)
    keep = [q for q in _polys(g) if q.area > (h / 4) ** 2]
    return MultiPolygon(keep) if len(keep) != 1 else keep[0]


def _circle(x: float, y: float, d: float, n: int) -> Polygon:
    return Point(x, y).buffer(d / 2, quad_segs=max(2, n // 4))


# ---------------------------------------------------------------------------------------------
# solver
# ---------------------------------------------------------------------------------------------
def solve_sheet_dc(model: SheetDCModel) -> SheetDCResult:
    """Mesh every layer, couple them through the barrels, apply the terminals and solve (one sparse LU).

    Raises ValueError for inconsistent input (no terminal, terminal outside copper, ...)."""
    t0 = time.perf_counter()
    if not model.terminals:
        raise ValueError("sheet DC model has no terminals (current injections/extractions or voltage pads)")
    h_t = model.h_terminal or model.h / 4
    names = [L.name for L in model.layers]
    via_by = {(v.name or str(i)): i for i, v in enumerate(model.vias)}

    def via_index(t: Terminal) -> int:
        if isinstance(t.via, int):
            return t.via
        if t.via in via_by:
            return via_by[t.via]
        raise ValueError(f"terminal {t.name}: unknown via {t.via!r}")

    # cut-outs per layer: via drills and pad terminals
    holes = {n: [] for n in names}           # (kind, key, shape)
    for i, v in enumerate(model.vias):
        c = _circle(v.x, v.y, v.drill, model.circle_segments)
        for n in v.layers:
            if n in holes:
                holes[n].append(("via", i, c))
    for t in model.terminals:
        if t.shape is not None:
            if t.layer not in holes:
                raise ValueError(f"terminal {t.name}: unknown layer {t.layer!r}")
            holes[t.layer].append(("term", t.name, t.shape))
    meshes: list[_LayerMesh] = []
    t_mesh = 0.0
    for L in model.layers:
        cut = unary_union([s for _, _, s in holes[L.name]]) if holes[L.name] else None
        g = L.geometry.difference(cut) if cut is not None else L.geometry
        g = clean_geometry(g, model.h)
        ts = time.perf_counter()
        fm = _mesh_layer(g, model.h, h_t, [s for _, _, s in holes[L.name]])
        t_mesh += time.perf_counter() - ts
        el = ElementTriP2() if model.order == 2 else ElementTriP1()
        meshes.append(_LayerMesh(L, fm, Basis(fm.mesh, el)))
    t1 = time.perf_counter()
    off = 0
    blocks = []
    for lm in meshes:
        lm.offset = off
        K = asm(BilinearForm(lambda u, v, w: dot(grad(u), grad(v))), lm.basis)
        blocks.append(K * (lm.layer.thickness / lm.layer.rho))
        off += lm.basis.N
    n_full = off
    Kfull = sp.block_diag(blocks, format="csr")

    # equipotential groups: rim dofs of each hole on each layer
    rep = np.arange(n_full)
    group_dof: dict[tuple, int] = {}
    tol = max(1e-7, 0.02 * h_t)
    for li, lm in enumerate(meshes):
        m = lm.fm.mesh
        bdofs = lm.basis.get_dofs(m.boundary_facets()).all()
        xy = lm.basis.doflocs[:, bdofs]
        for kind, key, shape in holes[lm.layer.name]:
            sel = bdofs[contains_xy(shape.buffer(tol), xy[0], xy[1])]
            if not len(sel):
                continue
            # a via inside a pad terminal joins the terminal's node
            if kind == "via":
                inside_term = [k for kk, k, s in holes[lm.layer.name]
                               if kk == "term" and s.contains(Point(model.vias[key].x, model.vias[key].y))]
                if inside_term:
                    continue
            g = sel + lm.offset
            rep[g] = g[0]
            group_dof[(kind, key, lm.layer.name)] = int(g[0])
    for li, lm in enumerate(meshes):   # vias inside pad terminals
        for kind, key, shape in holes[lm.layer.name]:
            if kind != "via" or (kind, key, lm.layer.name) in group_dof:
                continue
            for kk, k, s in holes[lm.layer.name]:
                if kk == "term" and s.contains(Point(model.vias[key].x, model.vias[key].y)) and \
                        ("term", k, lm.layer.name) in group_dof:
                    group_dof[("via", key, lm.layer.name)] = group_dof[("term", k, lm.layer.name)]
    uniq, red = np.unique(rep, return_inverse=True)
    nr = len(uniq)
    Pm = sp.csr_matrix((np.ones(n_full), (np.arange(n_full), red)), shape=(n_full, nr))
    Kr = (Pm.T @ Kfull @ Pm).tocsr()

    # barrels
    zs = {L.name: L.z for L in model.layers}
    rows, cols, vals = [], [], []
    via_segments: dict[str, list[tuple[int, int, float]]] = {}
    for i, v in enumerate(model.vias):
        conn = sorted([n for n in v.layers if ("via", i, n) in group_dof], key=lambda n: zs[n])
        r = v.drill / 2
        area = math.pi * (r**2 - max(r - v.plating, 0.0) ** 2)
        segs = []
        for a, b in zip(conn[:-1], conn[1:]):
            dz = abs(zs[b] - zs[a])
            gcond = area / (v.rho * dz) if dz > 0 else 1e6
            ia, ib = int(red[group_dof[("via", i, a)]]), int(red[group_dof[("via", i, b)]])
            if ia == ib:
                continue
            rows += [ia, ib, ia, ib]
            cols += [ia, ib, ib, ia]
            vals += [gcond, gcond, -gcond, -gcond]
            segs.append((ia, ib, gcond))
        via_segments[v.name or str(i)] = segs
    if rows:
        Kr = (Kr + sp.csr_matrix((vals, (rows, cols)), shape=(nr, nr))).tocsr()

    # terminals -> reduced dofs
    tdof: dict[str, int] = {}
    for t in model.terminals:
        if t.shape is not None:
            key = ("term", t.name, t.layer)
        else:
            vi = via_index(t)
            lay = t.layer or model.vias[vi].layers[0]
            key = ("via", vi, lay)
        if key not in group_dof:
            raise ValueError(f"terminal {t.name}: no copper of this conductor touches it on layer "
                             f"{key[2]} (pad or via outside the polygons?)")
        tdof[t.name] = int(red[group_dof[key]])
        if (t.current is None) == (t.voltage is None):
            raise ValueError(f"terminal {t.name}: give exactly one of current and voltage")
    f = np.zeros(nr)
    for t in model.terminals:
        if t.current is not None:
            f[tdof[t.name]] += t.current
    vterms = [t for t in model.terminals if t.voltage is not None]
    auto_ref = None
    if not vterms:
        sinks = [t for t in model.terminals if (t.current or 0) < 0]
        if not sinks:
            raise ValueError("sheet DC model needs a voltage terminal or at least one current sink")
        auto_ref = sinks[-1]
        f[tdof[auto_ref.name]] -= auto_ref.current     # its current becomes the unknown balancing current
        D = np.array([tdof[auto_ref.name]])
        uD = np.zeros(1)
    else:
        D = np.array(sorted({tdof[t.name] for t in vterms}))
        vmap = {tdof[t.name]: t.voltage for t in vterms}
        uD = np.array([vmap[d] for d in D])
    free = np.setdiff1d(np.arange(nr), D)
    u = np.zeros(nr)
    u[D] = uD
    t_asm = time.perf_counter() - t1
    t2 = time.perf_counter()
    # connectivity check: every free dof must reach a fixed dof (floating islands make K singular)
    ncomp, lab = sp.csgraph.connected_components(Kr, directed=False)
    if ncomp > 1:
        fixed_labels = set(lab[D])
        floating = ~np.isin(lab, list(fixed_labels))
        if floating.any():
            # islands without a fixed potential: pin them to their own mean (0 V) only if no current enters
            if np.abs(f[floating]).max() > 0:
                raise ValueError("current injected into copper that is not connected to any voltage reference")
            keep = ~floating
            free = np.setdiff1d(np.flatnonzero(keep), D)
    rhs = f[free] - Kr[free][:, D] @ uD
    u[free] = spsolve(Kr[free][:, free].tocsc(), rhs)
    t_solve = time.perf_counter() - t2

    # terminal currents and balance
    resid = Kr @ u            # = net current injected at each dof
    tv, tc = {}, {}
    for t in model.terminals:
        d = tdof[t.name]
        tv[t.name] = float(u[d])
        tc[t.name] = float(resid[d]) if (t.voltage is not None or t is auto_ref) else float(t.current)
    i_in = sum(c for c in tc.values() if c > 0)
    balance = abs(sum(tc.values())) / i_in if i_in > 0 else 0.0
    # also: no current leaks anywhere else (free dofs must have zero residual up to round-off)
    leak = float(np.abs(resid[free] - f[free]).max()) if len(free) else 0.0
    ufull = Pm @ u
    pot = [ufull[lm.offset:lm.offset + lm.basis.N].copy() for lm in meshes]
    vcur = {k: [float(g * (u[a] - u[b])) for a, b, g in segs] for k, segs in via_segments.items()}
    res = SheetDCResult(model, meshes, pot, tv, tc, vcur, max(balance, leak / i_in if i_in else 0.0), int(nr),
                        {"mesh_s": t_mesh, "assemble_s": t_asm, "solve_s": t_solve,
                         "total_s": time.perf_counter() - t0})
    return res



def _locate(mesh, x: np.ndarray, k: int = 12, tol: float = 1e-9) -> np.ndarray:
    """Element index containing each point (columns of ``x``), -1 when none of the ``k`` nearest elements
    (by centroid) contains it. Bounded memory, unlike skfem's finder, which falls back to testing every
    element against every point."""
    from scipy.spatial import cKDTree
    if not hasattr(mesh, "_pcbem_tree"):
        mesh._pcbem_tree = cKDTree(mesh.p[:, mesh.t].mean(axis=1).T)
    k = min(k, mesh.t.shape[1])
    _, cand = mesh._pcbem_tree.query(x.T, k)
    cand = cand.reshape(x.shape[1], k)
    p0, p1, p2 = (mesh.p[:, mesh.t[i, cand]] for i in range(3))           # 2 x N x k
    d = x[:, :, None] - p0
    e1, e2 = p1 - p0, p2 - p0
    det = e1[0] * e2[1] - e1[1] * e2[0]
    l1 = (d[0] * e2[1] - d[1] * e2[0]) / det
    l2 = (e1[0] * d[1] - e1[1] * d[0]) / det
    worst = np.minimum(np.minimum(l1, l2), 1 - l1 - l2)                  # >= 0 inside
    j = worst.argmax(axis=1)
    cell = cand[np.arange(x.shape[1]), j]
    return np.where(worst[np.arange(x.shape[1]), j] >= -tol, cell, -1)


def _probe_matrix(basis, x: np.ndarray):
    """Sparse matrix evaluating a ``basis`` function at the points ``x`` (2 x N) that lie in the mesh, and
    the boolean mask of those points (rows of the matrix follow the found points)."""
    from scipy.sparse import coo_matrix
    cells = _locate(basis.mesh, x)
    found = cells >= 0
    xf, cf = x[:, found], cells[found]
    if not found.any():
        return sp.csr_matrix((0, basis.N)), found
    loc = basis.mapping.invF(xf[:, :, None], tind=cf)
    phis = np.array([basis.elem.gbasis(basis.mapping, loc, k, tind=cf)[0] for k in range(basis.Nbfun)]).flatten()
    rows = np.tile(np.arange(xf.shape[1], dtype=np.int64), basis.Nbfun)
    cols = basis.element_dofs[:, cf].flatten()
    return coo_matrix((phis, (rows, cols)), shape=(xf.shape[1], basis.N)).tocsr(), found

def grid_points(bbox: Sequence[float], n: Sequence[int] = (41, 41)) -> np.ndarray:
    """Regular nx x ny grid over bbox (x0, y0, x1, y1), x fastest; returns (nx*ny, 2)."""
    x = np.linspace(bbox[0], bbox[2], n[0])
    y = np.linspace(bbox[1], bbox[3], n[1])
    X, Y = np.meshgrid(x, y)
    return np.column_stack([X.ravel(), Y.ravel()])


def exclude_near(points: np.ndarray, shapes: Iterable[BaseGeometry], dist: float) -> np.ndarray:
    """Mask of points farther than ``dist`` from every shape (and inside none)."""
    u = unary_union(list(shapes)).buffer(dist)
    return ~contains_xy(u, points[:, 0], points[:, 1])


# ---------------------------------------------------------------------------------------------
# board -> model
# ---------------------------------------------------------------------------------------------
def _copper_z(board) -> dict[str, tuple[float, float]]:
    """Mid-plane z (m, downwards from the top surface) and thickness of every copper layer of the stackup."""
    z, out = 0.0, {}
    for s in board.stackup:
        t = s.thickness_m or 0.0
        if s.type == "copper":
            try:
                name = board.layer(s.name).name
            except KeyError:
                name = s.name
            out[name] = (z + t / 2, t)
        z += t
    return out


def _board_layer_names(board, names) -> list[str]:
    out = []
    for n in names or []:
        if "*" in n:
            return list(board.copper_layer_names)
        try:
            out.append(board.layer(n).name)
        except KeyError:
            continue
    return out


def model_from_board(board, net: str, *, h: float = 0.4e-3, h_terminal: float | None = None,
                     plating: float = DEFAULT_PLATING_M, rho: float = RHO_CU, order: int = 1,
                     layers: Sequence[str] | None = None, simplify: float | None = None
                     ) -> tuple[SheetDCModel, list[dict]]:
    """Sheet-DC model of ``net`` on ``board`` (no terminals yet: add them with :func:`pad_terminal`).

    Layers = every copper layer carrying the net (or ``layers``); barrels = the net's vias and plated
    through-hole pads. Returns the model and the assumptions it made (barrel plating, resistivity, missing
    thicknesses), each ``{"field", "value", "unit", "reason", "category": "solver"}``."""
    zt = _copper_z(board)
    assumptions = [
        {"field": "via_plating_thickness", "value": plating, "unit": "m", "category": "solver",
         "reason": "barrel plating is not in the board files; IPC-6012 class 2 average 25 um assumed"},
        {"field": "copper_resistivity", "value": rho, "unit": "ohm m", "category": "solver",
         "reason": "annealed copper at 20 C (no temperature rise modelled)"},
    ]
    names = list(layers) if layers else board.net_layers(net)
    tol = simplify if simplify is not None else h / 20
    sl = []
    for n in names:
        g = board.net_geometry(n).get(net)
        if g is None or g.is_empty:
            continue
        if tol > 0:
            g = g.simplify(tol, preserve_topology=True)
        z, t = zt.get(n, (None, None))
        if not t:
            t = 35e-6
            assumptions.append({"field": f"copper_thickness[{n}]", "value": t, "unit": "m", "category": "solver",
                                "reason": "no copper thickness for this layer in the stackup; 1 oz assumed"})
        if z is None:
            z = float(len(sl))
        sl.append(SheetLayer(n, g, t, z, rho))
    lnames = {L.name for L in sl}
    vias = []
    for i, v in enumerate(board.vias_of_net(net)):
        ls = [n for n in _board_layer_names(board, v.layers) if n in lnames]
        if len(ls) >= 1:
            vias.append(ViaLink(v.at[0], v.at[1], v.drill, ls, plating, rho, name=f"via{i}"))
    for p in board.pads_of_net(net):
        if p.kind == "thru_hole" and p.drill and p.drill[0] > 0:
            ls = [n for n in _board_layer_names(board, p.layers) if n in lnames]
            if ls:
                x = p.at[0] + (p.drill_offset[0] if p.drill_offset else 0.0)
                y = p.at[1] + (p.drill_offset[1] if p.drill_offset else 0.0)
                vias.append(ViaLink(x, y, min(p.drill), ls, plating, rho, name=f"{p.footprint}.{p.number}"))
    model = SheetDCModel(sl, vias, [], h=h, h_terminal=h_terminal, order=order,
                         description=f"net {net}: {len(sl)} layers, {len(vias)} barrels")
    return model, assumptions


def pad_terminal(board, model: SheetDCModel, ref: str, number: str, *, current: float | None = None,
                 voltage: float | None = None, layer: str | None = None) -> Terminal:
    """Terminal on a footprint pad: through-hole pads enter through their barrel (on ``layer`` or the
    footprint side), SMD pads are equipotential pad polygons on their copper layer."""
    p = board.pad(ref, number)
    if p is None:
        raise ValueError(f"pad {ref}.{number} not found on the board")
    ents = [{"kind": "pad", "ref": ref, "number": number, "net": p.net}]
    vname = f"{ref}.{number}"
    if any(v.name == vname for v in model.vias):
        fp = board.footprint(ref)
        side = board.copper_layer_names[-1] if fp is not None and fp.side == "bottom" else board.copper_layer_names[0]
        via = next(v for v in model.vias if v.name == vname)
        lay = layer or (side if side in via.layers else via.layers[0])
        return Terminal(vname, layer=lay, via=vname, current=current, voltage=voltage, entities=ents)
    ls = [n for n in _board_layer_names(board, p.layers) if any(L.name == n for L in model.layers)]
    if not ls:
        raise ValueError(f"pad {ref}.{number} is not on any copper layer of the model")
    lay = layer or ls[0]
    shape = Polygon(p.outline) if len(p.outline) >= 3 else Point(*p.at).buffer(min(p.size) / 2)
    return Terminal(vname, layer=lay, shape=shape, current=current, voltage=voltage, entities=ents)
