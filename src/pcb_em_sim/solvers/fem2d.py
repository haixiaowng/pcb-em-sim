"""Tier 1: 2D cross-section FEM (scikit-fem P2 Lagrange on gmsh triangles).

Cleaned and generalised from the J1 trial ``fem2d-skfem/run_fem2d.py`` (``electrostatic_energy``, ``two_wire``
flux recovery, ``wire_ac``):

* :func:`capacitance_matrix` - multi-conductor electrostatics with and without the dielectric: Maxwell C matrix,
  air matrix C0, L = mu0 eps0 C0^-1, and from them Z0, eps_eff, even/odd-mode Z0 and the NEXT/FEXT coupling
  coefficients (:func:`line_parameters`).
* :func:`peak_surface_field` - clearance E: conductors at given voltages, peak |E| on each conductor surface by
  consistent flux recovery (boundary-mass projection of the FE residual), its location and the local cell size.
* :func:`ac_resistance` - 2D eddy-current A_z formulation in the frequency domain with an imposed total current
  per conductor (go-return pairs, trace over plane, isolated conductors): per-conductor Rac, Rdc, Rac/Rdc and the
  loop impedance.

A cross-section is described by a :class:`CrossSection`: an outer boundary (open box, disc or half disc for a
symmetric half problem), dielectric regions and conductors (rectangles with optional edge rounding, circles,
zero-thickness strips). Coordinates in metres; y up.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field, replace
from typing import Sequence

import numpy as np
import scipy.sparse as sp
from scipy.sparse.linalg import splu, spsolve
from skfem import Basis, BilinearForm, ElementTriP2, FacetBasis, LinearForm, asm
from skfem.helpers import dot, grad

from ..constants import C0 as C0_LIGHT
from ..constants import EPS0, MU0
from .mesh2d import FemMesh, SizeField, mesh_from_gmsh, p0

__all__ = ["Conductor", "Region", "CrossSection", "MeshSpec", "build_mesh", "capacitance_matrix",
           "line_parameters", "peak_surface_field", "ac_resistance"]


# ---------------------------------------------------------------------------------------------
# geometry description
# ---------------------------------------------------------------------------------------------
@dataclass
class Conductor:
    """A conductor cross-section.

    ``shape``: ``rect`` (lower-left ``x``, ``y``, width ``w``, thickness ``t``, corner radius ``r``; r = t/2
    gives fully rounded edges), ``strip`` (zero thickness: line from (x, y) to (x + w, y)) or ``circle``
    (centre ``x``, ``y``, radius ``r``). ``sigma`` is used by the eddy-current solver.
    """

    name: str
    shape: str
    x: float
    y: float
    w: float = 0.0
    t: float = 0.0
    r: float = 0.0
    sigma: float = 1 / 1.72e-8

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        if self.shape == "circle":
            return (self.x - self.r, self.y - self.r, self.x + self.r, self.y + self.r)
        return (self.x, self.y, self.x + self.w, self.y + self.t)

    @property
    def area(self) -> float:
        if self.shape == "circle":
            return math.pi * self.r**2
        if self.shape == "strip":
            return 0.0
        return self.w * self.t - (4 - math.pi) * self.r**2


@dataclass
class Region:
    """A material region: ``rect`` (x0, y0, x1, y1) or ``disk`` (xc, yc, r). Later regions win where they
    overlap earlier ones; conductors win over every region."""

    name: str
    shape: str
    params: tuple[float, ...]
    er: float = 1.0


@dataclass
class CrossSection:
    """Outer boundary + regions + conductors.

    ``outer``: ``("box", x0, y0, x1, y1)``, ``("disk", R)`` (centred at the origin) or ``("half_disk", R)``
    (x >= 0, centre at the origin). ``ground_curves``: which outer sides are grounded conductors (always 0 V);
    every outer side is held at 0 V anyway (open-box truncation) except the symmetry line x = 0 of a half
    problem, whose condition is ``symmetry``: ``"odd"`` (0 V, antisymmetric excitation) or ``"even"``
    (natural Neumann).
    """

    outer: tuple
    conductors: list[Conductor]
    regions: list[Region] = field(default_factory=list)
    symmetry: str | None = None
    description: str = ""

    def conductor(self, name: str) -> Conductor:
        return next(c for c in self.conductors if c.name == name)


@dataclass
class MeshSpec:
    """Mesh grading: element size ``lc_min`` within ``d_min`` of conductor surfaces growing to ``lc_max`` at
    ``d_max``; ``lc_inside`` caps the size inside meshed conductors (eddy currents); ``extra`` holds more
    :class:`SizeField` callbacks ``f(tags) -> SizeField``."""

    lc_min: float
    lc_max: float
    d_min: float
    d_max: float
    lc_inside: float | None = None
    region_lc: dict[str, float] = field(default_factory=dict)
    balls: list[tuple[float, float, float, float]] = field(default_factory=list)   # (x, y, radius, lc)
    algorithm: int = 5   # gmsh 2D Delaunay: Frontal-Delaunay (6) silently produces needle triangles in long thin
                         # regions with 1e4 size ratios (laminate under rounded copper edges)

    def scaled(self, s: float) -> "MeshSpec":
        """The same grading with every element size multiplied by ``s`` (distances unchanged)."""
        return MeshSpec(self.lc_min * s, self.lc_max * s, self.d_min, self.d_max,
                        None if self.lc_inside is None else self.lc_inside * s,
                        {k: v * s for k, v in self.region_lc.items()},
                        [(x, y, r, lc * s) for x, y, r, lc in self.balls], self.algorithm)

    def to_dict(self) -> dict:
        return {"lc_min_m": self.lc_min, "lc_max_m": self.lc_max, "d_min_m": self.d_min, "d_max_m": self.d_max,
                "lc_inside_m": self.lc_inside, "balls": [list(b) for b in self.balls]}


def with_corner_balls(spec: MeshSpec, xs: CrossSection, *, radius: float | None = None,
                      lc: float | None = None) -> MeshSpec:
    """``spec`` plus graded refinement balls at every sharp copper corner (rect conductors without rounding)
    and at both edges of zero-thickness strips. The field is singular there; without local grading P2 converges
    at order ~0.7 instead of ~2 and the Richardson extrapolation is weak. Defaults: radius d_min/5, size
    lc_min/20 (both scale with the level through :meth:`MeshSpec.scaled`)."""
    radius = spec.d_min / 5 if radius is None else radius
    lc = spec.lc_min / 20 if lc is None else lc
    pts = []
    for c in xs.conductors:
        if c.shape == "rect" and not (c.r and c.r > 0):
            pts += [(x, y) for x in (c.x, c.x + c.w) for y in (c.y, c.y + c.t)]
        elif c.shape == "strip":
            pts += [(c.x, c.y), (c.x + c.w, c.y)]
    return replace(spec, balls=list(spec.balls) + [(x, y, radius, lc) for x, y in pts])


# ---------------------------------------------------------------------------------------------
# meshing
# ---------------------------------------------------------------------------------------------
def build_mesh(xs: CrossSection, spec: MeshSpec, *, mesh_conductors: bool = False) -> FemMesh:
    """Mesh the cross-section. Boundaries: ``cond:<name>`` (conductor surface or strip), ``outer``,
    ``symmetry``; subdomains: ``reg:<name>``, ``air`` and (``mesh_conductors``) ``cond:<name>``."""

    def build():
        import gmsh
        occ = gmsh.model.occ
        kind = xs.outer[0]
        if kind == "box":
            _, x0, y0, x1, y1 = xs.outer
            outer = occ.addRectangle(x0, y0, 0, x1 - x0, y1 - y0)
        elif kind == "disk":
            outer = occ.addDisk(0, 0, 0, xs.outer[1], xs.outer[1])
        elif kind == "half_disk":
            R = xs.outer[1]
            d = occ.addDisk(0, 0, 0, R, R)
            b = occ.addRectangle(0, -R, 0, R, 2 * R)
            outer = occ.intersect([(2, d)], [(2, b)])[0][0][1]
        else:
            raise ValueError(f"unknown outer boundary {kind}")
        inputs: list[tuple[str, str, tuple[int, int]]] = [("air", "air", (2, outer))]
        for reg in xs.regions:
            if reg.shape == "rect":
                x0, y0, x1, y1 = reg.params
                tag = occ.addRectangle(x0, y0, 0, x1 - x0, y1 - y0)
            elif reg.shape == "disk":
                tag = occ.addDisk(reg.params[0], reg.params[1], 0, reg.params[2], reg.params[2])
            else:
                raise ValueError(reg.shape)
            inputs.append(("reg", reg.name, (2, tag)))
        for c in xs.conductors:
            if c.shape == "rect":
                if c.r >= 0.4999 * min(c.w, c.t):
                    # fully rounded edges (stadium): OCC's roundedRadius fails at r = t/2
                    # one closed loop of 2 lines + 4 quarter arcs (a boolean fuse of rectangle and disks leaves
                    # tiny edges at the tangent points that wreck the surface field)
                    tag = _stadium(occ, c.x, c.y, c.w, c.t)
                elif c.r > 0:
                    tag = occ.addRectangle(c.x, c.y, 0, c.w, c.t, roundedRadius=c.r)
                else:
                    tag = occ.addRectangle(c.x, c.y, 0, c.w, c.t)
                inputs.append(("cond", c.name, (2, tag)))
            elif c.shape == "circle":
                inputs.append(("cond", c.name, (2, occ.addDisk(c.x, c.y, 0, c.r, c.r))))
            elif c.shape == "strip":
                p1, p2 = occ.addPoint(c.x, c.y, 0), occ.addPoint(c.x + c.w, c.y, 0)
                inputs.append(("cond", c.name, (1, occ.addLine(p1, p2))))
            else:
                raise ValueError(c.shape)
        dimtags = [d for _, _, d in inputs]
        _, omap = occ.fragment(dimtags[:1], dimtags[1:])
        occ.synchronize()
        owner: dict[int, tuple[int, str, str]] = {}   # surface tag -> (priority, kind, name)
        cond_lines: dict[str, list[int]] = {}
        for i, ((kind_, name, dt), outs) in enumerate(zip(inputs, omap)):
            prio = 0 if kind_ == "air" else (i if kind_ == "reg" else 1000 + i)
            for d, t in outs:
                if d == 2:
                    if t not in owner or owner[t][0] < prio:
                        owner[t] = (prio, kind_, name)
                elif d == 1 and kind_ == "cond":
                    cond_lines.setdefault(name, []).append(t)
        # surfaces outside the outer boundary: only those produced by the air input belong to the domain
        air_surfs = {t for d, t in omap[0] if d == 2}
        stray = [(2, t) for t in owner if t not in air_surfs and owner[t][1] != "cond"]
        cond_surfs: dict[str, list[int]] = {}
        for t, (_, k, n) in owner.items():
            if k == "cond":
                cond_surfs.setdefault(n, []).append(t)
        cond_curves: dict[str, set[int]] = {n: set(v) for n, v in cond_lines.items()}
        for n, ts in cond_surfs.items():
            bnd = gmsh.model.getBoundary([(2, t) for t in ts], combined=True, oriented=False)
            cond_curves.setdefault(n, set()).update(abs(t) for d, t in bnd if d == 1)
        domain_surfs = [t for t in air_surfs if owner.get(t, (0, "air", ""))[1] != "cond" or mesh_conductors]
        outer_b = gmsh.model.getBoundary([(2, t) for t in air_surfs], combined=True, oriented=False)
        outer_curves, sym_curves = [], []
        for d, t in outer_b:
            t = abs(t)
            if any(t in cs for cs in cond_curves.values()):
                continue
            x0, y0, _, x1, y1, _ = gmsh.model.getBoundingBox(1, t)
            if xs.outer[0] == "half_disk" and abs(x0) < 1e-12 and abs(x1) < 1e-12:
                sym_curves.append(t)
            else:
                outer_curves.append(t)
        if not mesh_conductors:
            rm = [(2, t) for ts in cond_surfs.values() for t in ts]
            if rm:
                occ.remove(rm)
        if stray:
            occ.remove(stray, recursive=True)
        occ.synchronize()
        for n, cs in cond_curves.items():
            g = gmsh.model.addPhysicalGroup(1, sorted(cs))
            gmsh.model.setPhysicalName(1, g, f"cond:{n}")
        if outer_curves:
            gmsh.model.setPhysicalName(1, gmsh.model.addPhysicalGroup(1, outer_curves), "outer")
        if sym_curves:
            gmsh.model.setPhysicalName(1, gmsh.model.addPhysicalGroup(1, sym_curves), "symmetry")
        by_name: dict[str, list[int]] = {}
        for t in domain_surfs:
            _, k, n = owner.get(t, (0, "air", "air"))
            key = "air" if k == "air" else f"{'reg' if k == 'reg' else 'cond'}:{n}"
            by_name.setdefault(key, []).append(t)
        for key, ts in by_name.items():
            gmsh.model.setPhysicalName(2, gmsh.model.addPhysicalGroup(2, ts), key)
        allc = sorted({c for cs in cond_curves.values() for c in cs})
        fields = [SizeField(spec.lc_min, spec.lc_max, spec.d_min, spec.d_max, curves=allc)]
        if mesh_conductors and spec.lc_inside:
            # cap the size inside conductors: distance from their boundary, flat inside the skin region
            fields.append(SizeField(spec.lc_inside, spec.lc_max, 0.0, spec.d_max, curves=allc))
        for x, y, r, lc in spec.balls:
            fields.append(SizeField(lc, spec.lc_max, 0.0, 20 * r, ball=(x, y, r)))
        for rname, lc in spec.region_lc.items():
            ts = by_name.get(f"reg:{rname}", []) + by_name.get(f"cond:{rname}", [])
            cur = gmsh.model.getBoundary([(2, t) for t in ts], combined=False, oriented=False)
            fields.append(SizeField(lc, spec.lc_max, 0.0, spec.d_max, curves=[abs(t) for d, t in cur if d == 1]))
        return fields

    return mesh_from_gmsh(build, size_max=spec.lc_max, algorithm=spec.algorithm)


def _stadium(occ, x: float, y: float, w: float, t: float) -> int:
    """OCC surface of a w x t rectangle with fully rounded ends (radius min(w, t) / 2), built from lines and
    quarter arcs with vertices at the tangent points and the extreme points of each end."""
    if w >= t:
        r = t / 2
        xl, xr, yc = x + r, x + w - r, y + r
        P = [occ.addPoint(xl, y, 0), occ.addPoint(xr, y, 0), occ.addPoint(x + w, yc, 0), occ.addPoint(xr, y + t, 0),
             occ.addPoint(xl, y + t, 0), occ.addPoint(x, yc, 0)]
        cl, cr = occ.addPoint(xl, yc, 0), occ.addPoint(xr, yc, 0)
        curves = [occ.addLine(P[0], P[1]), occ.addCircleArc(P[1], cr, P[2]), occ.addCircleArc(P[2], cr, P[3]),
                  occ.addLine(P[3], P[4]), occ.addCircleArc(P[4], cl, P[5]), occ.addCircleArc(P[5], cl, P[0])]
    else:
        r = w / 2
        yb, yt, xc = y + r, y + t - r, x + r
        P = [occ.addPoint(x + w, yb, 0), occ.addPoint(x + w, yt, 0), occ.addPoint(xc, y + t, 0), occ.addPoint(x, yt, 0),
             occ.addPoint(x, yb, 0), occ.addPoint(xc, y, 0)]
        cb, ct = occ.addPoint(xc, yb, 0), occ.addPoint(xc, yt, 0)
        curves = [occ.addLine(P[0], P[1]), occ.addCircleArc(P[1], ct, P[2]), occ.addCircleArc(P[2], ct, P[3]),
                  occ.addLine(P[3], P[4]), occ.addCircleArc(P[4], cb, P[5]), occ.addCircleArc(P[5], cb, P[0])]
    loop = occ.addCurveLoop(curves)
    return occ.addPlaneSurface([loop])


def _dofs(basis: Basis, fm: FemMesh, names: Sequence[str]) -> np.ndarray:
    fac = [fm.boundaries[n] for n in names if n in fm.boundaries and len(fm.boundaries[n])]
    if not fac:
        return np.zeros(0, dtype=np.int64)
    return basis.get_dofs(np.unique(np.concatenate(fac))).all()


# ---------------------------------------------------------------------------------------------
# electrostatics
# ---------------------------------------------------------------------------------------------
def _er_elements(xs: CrossSection, fm: FemMesh, use_dielectric: bool) -> np.ndarray:
    vals = {f"reg:{r.name}": (r.er if use_dielectric else 1.0) for r in xs.regions}
    return fm.element_values(vals, 1.0)


def _laplace_solves(K: sp.csr_matrix, n: int, D: np.ndarray, excitations: list[np.ndarray]) -> list[np.ndarray]:
    """Solve K u = 0 with Dirichlet values ``excitations[k][D]`` on dofs D, one LU for all excitations."""
    free = np.setdiff1d(np.arange(n), D)
    lu = splu(K[free][:, free].tocsc())
    KfD = K[free][:, D]
    out = []
    for e in excitations:
        u = np.zeros(n)
        u[D] = e[D]
        u[free] = lu.solve(-(KfD @ e[D]))
        out.append(u)
    return out


def capacitance_matrix(xs: CrossSection, spec: MeshSpec, *, fm: FemMesh | None = None,
                       ground_names: Sequence[str] = ()) -> dict:
    """Maxwell capacitance matrices per unit length with (``C``) and without (``C0``) the dielectric.

    Every conductor not in ``ground_names`` is a signal conductor (one excitation each); conductors in
    ``ground_names``, the open-box boundary and (``symmetry == "odd"``) the symmetry line are at 0 V.
    C_ij = eps0 u_i^T K u_j (energy form, symmetric by construction). Returns
    ``{"C", "C0", "L", "names", "dofs", "mesh", "fm", "runtime_s"}`` (SI, per metre)."""
    t0 = time.perf_counter()
    fm = fm or build_mesh(xs, spec)
    basis = Basis(fm.mesh, ElementTriP2())
    sig = [c.name for c in xs.conductors if c.name not in ground_names]
    zero_names = ["outer"] + [f"cond:{g}" for g in ground_names] + (["symmetry"] if xs.symmetry == "odd" else [])
    D_sig = {n: _dofs(basis, fm, [f"cond:{n}"]) for n in sig}
    D = np.unique(np.concatenate([_dofs(basis, fm, zero_names)] + list(D_sig.values())))
    exc = []
    for n in sig:
        e = np.zeros(basis.N)
        e[D_sig[n]] = 1.0
        exc.append(e)
    mats, pots = {}, {}
    for key, diel in (("C", True), ("C0", False)):
        er = p0(basis, _er_elements(xs, fm, diel))
        K = asm(BilinearForm(lambda u, v, w: w.er * dot(grad(u), grad(v))), basis, er=er).tocsr()
        us = _laplace_solves(K, basis.N, D, exc)
        mats[key] = EPS0 * np.array([[ui @ (K @ uj) for uj in us] for ui in us])
        if diel:
            pots = dict(zip(sig, us))
    if xs.symmetry is not None:
        mats = {k: 2 * v for k, v in mats.items()}    # half domain -> full structure
    L = MU0 * EPS0 * np.linalg.inv(mats["C0"])
    return {"C": mats["C"], "C0": mats["C0"], "L": L, "names": sig, "dofs": int(basis.N),
            "mesh": fm.describe(), "fm": fm, "runtime_s": time.perf_counter() - t0,
            "fields": {"basis": basis, "potential": pots, "er_el": _er_elements(xs, fm, True)}}


def line_parameters(C: np.ndarray, C0: np.ndarray) -> dict:
    """Transmission-line parameters from the Maxwell matrices (per unit length).

    One conductor: ``Z0`` = 1 / (c sqrt(C C0)), ``eeff`` = C / C0. Two (symmetric) conductors additionally:
    even/odd-mode Z0 and eps_eff (C_e = C11 + C12, C_o = C11 - C12), the inductance matrix L = mu0 eps0 C0^-1,
    ``NEXT`` = Kb = (L12/L11 - C12/C11) / 4 (saturated backward-crosstalk coefficient) and
    ``FEXT`` = Kf = -(L12/L11 + C12/C11) / 2 (forward-crosstalk coefficient; the far-end amplitude is
    Kf x flight time / rise time)."""
    C, C0 = np.atleast_2d(C), np.atleast_2d(C0)
    out: dict = {}
    if C.shape == (1, 1):
        c, c0 = C[0, 0], C0[0, 0]
        out["Z0"] = 1 / (C0_LIGHT * math.sqrt(c * c0))
        out["eeff"] = c / c0
        return out
    L = MU0 * EPS0 * np.linalg.inv(C0)
    ce, co = C[0, 0] + C[0, 1], C[0, 0] - C[0, 1]
    c0e, c0o = C0[0, 0] + C0[0, 1], C0[0, 0] - C0[0, 1]
    out.update(Z0_even=1 / (C0_LIGHT * math.sqrt(ce * c0e)), Z0_odd=1 / (C0_LIGHT * math.sqrt(co * c0o)),
               eeff_even=ce / c0e, eeff_odd=co / c0o, C11=C[0, 0], C12=C[0, 1], C22=C[1, 1],
               L11=L[0, 0], L12=L[0, 1], L22=L[1, 1],
               NEXT=(L[0, 1] / L[0, 0] - C[0, 1] / C[0, 0]) / 4,
               FEXT=-(L[0, 1] / L[0, 0] + C[0, 1] / C[0, 0]) / 2)
    return out


# ---------------------------------------------------------------------------------------------
# clearance: peak surface field
# ---------------------------------------------------------------------------------------------
def peak_surface_field(xs: CrossSection, spec: MeshSpec, voltages: dict[str, float], *,
                       fm: FemMesh | None = None) -> dict:
    """Solve the electrostatic problem with conductor ``voltages`` (others and the box at 0 V, symmetry line
    per ``xs.symmetry``) and recover the normal field on every conductor surface by consistent flux recovery:
    the FE residual r = K u at a conductor's dofs is the weak normal flux eps_r dU/dn; solving with the
    (consistent, not lumped) boundary mass matrix gives the nodal normal flux, divided by the local eps_r of the
    adjacent elements (the smaller one at material junctions: conservative). On a conductor |E| = |E_n|.

    Returns ``{"per_conductor": {name: {"E_peak", "location", "h_cell"}}, "E_peak", "location", "conductor",
    "h_cell", "dofs", "mesh", "runtime_s"}``.
    """
    t0 = time.perf_counter()
    fm = fm or build_mesh(xs, spec)
    m = fm.mesh
    basis = Basis(m, ElementTriP2())
    er_el = _er_elements(xs, fm, True)
    K = asm(BilinearForm(lambda u, v, w: w.er * dot(grad(u), grad(v))), basis, er=p0(basis, er_el)).tocsr()
    zero = ["outer"] + (["symmetry"] if xs.symmetry == "odd" else [])
    cond_d = {c.name: _dofs(basis, fm, [f"cond:{c.name}"]) for c in xs.conductors}
    D = np.unique(np.concatenate([_dofs(basis, fm, zero)] + list(cond_d.values())))
    e = np.zeros(basis.N)
    for n, d in cond_d.items():
        e[d] = voltages.get(n, 0.0)
    u = _laplace_solves(K, basis.N, D, [e])[0]
    res = K @ u
    per = {}
    for c in xs.conductors:
        fac = fm.boundaries.get(f"cond:{c.name}")
        if fac is None or not len(fac) or c.shape == "strip":
            continue
        # eps_r of the domain element next to each conductor facet
        f2t = m.f2t[:, fac]
        er_f = er_el[np.where(f2t[0] >= 0, f2t[0], f2t[1])]
        # continuous E_n on the surface, D_n = eps_r E_n facet by facet: eps-weighted boundary mass matrix
        Mb = None
        for er_g in np.unique(er_f):
            fb = FacetBasis(m, ElementTriP2(), facets=fac[er_f == er_g])
            Mg = asm(BilinearForm(lambda uu, v, w: uu * v), fb).tocsr() * float(er_g)
            Mb = Mg if Mb is None else Mb + Mg
        dofs = basis.get_dofs(fac).all()
        En_all = np.abs(spsolve(Mb[dofs][:, dofs].tocsc(), res[dofs]))
        vert = dofs < m.p.shape[1]
        nodes, En = dofs[vert], En_all[vert]
        i = int(np.argmax(En))
        node = nodes[i]
        touching = (m.facets[0, fac] == node) | (m.facets[1, fac] == node)
        h = float(fm.facet_sizes(fac[touching]).mean()) if touching.any() else float("nan")
        per[c.name] = {"E_peak": float(En[i]), "location": [float(m.p[0, node]), float(m.p[1, node])],
                       "h_cell": h, "er_at_peak": float(er_f[touching].min()) if touching.any() else None}
    best = max(per, key=lambda k: per[k]["E_peak"])
    return {"per_conductor": per, "E_peak": per[best]["E_peak"], "location": per[best]["location"],
            "conductor": best, "h_cell": per[best]["h_cell"], "dofs": int(basis.N), "mesh": fm.describe(),
            "runtime_s": time.perf_counter() - t0, "fm": fm,
            "fields": {"basis": basis, "potential": {"solution": u}, "er_el": er_el}}


# ---------------------------------------------------------------------------------------------
# AC resistance: 2D eddy currents (A_z), imposed currents
# ---------------------------------------------------------------------------------------------
def ac_resistance(xs: CrossSection, spec: MeshSpec, frequency: float, currents: dict[str, complex], *,
                  fm: FemMesh | None = None) -> dict:
    """Frequency-domain magneto-quasi-static A_z solve with an imposed total current per conductor.

    Unknowns: A_z (P2, A = 0 on the outer boundary) and one uniform driving field E0_k per conductor:
    (K + j w M) A - sum_k F_k E0_k = 0 and sigma_k area_k E0_k - j w F_k^T A = I_k, with K = int grad.grad / mu0,
    M = int sigma u v and F_k = int_k sigma v. Per-conductor loss P_k = int_k |J|^2 / sigma (J = sigma (E0 - j w
    A)) gives R_k = P_k / |I_k|^2 (peak phasors), compared with R_dc,k = 1 / (sigma_k area_k) of the same mesh.
    The net current may be non-zero (an isolated conductor) when the outer boundary is a coaxial return.

    Returns ``{"per_conductor": {name: {"R_ac", "R_dc", "Rac_Rdc", "area"}}, "Z_loop" (sum_k E0_k conj(I_k) /
    |I|^2 over the driven conductors, complex), "R_loop", "Rdc_loop", "dofs", "mesh", "skin_depth", ...}``.
    """
    t0 = time.perf_counter()
    fm = fm or build_mesh(xs, spec, mesh_conductors=True)
    m = fm.mesh
    basis = Basis(m, ElementTriP2())
    w = 2 * math.pi * frequency
    names = [c.name for c in xs.conductors]
    sig_el = fm.element_values({f"cond:{c.name}": c.sigma for c in xs.conductors}, 0.0)
    K = asm(BilinearForm(lambda u, v, p: dot(grad(u), grad(v)) / MU0), basis)
    M = asm(BilinearForm(lambda u, v, p: p.s * u * v), basis, s=p0(basis, sig_el))
    F, Mk, area = [], [], []
    for c in xs.conductors:
        ind = fm.element_values({f"cond:{c.name}": 1.0}, 0.0)
        cf = p0(basis, ind)
        F.append(asm(LinearForm(lambda v, p: c.sigma * p.c * v), basis, c=cf))
        Mk.append(asm(BilinearForm(lambda u, v, p: c.sigma * p.c * u * v), basis, c=cf).tocsr())
        area.append(float(asm(LinearForm(lambda v, p: p.c * v), basis, c=cf).sum()))  # partition of unity
    D = _dofs(basis, fm, ["outer"])
    free = np.setdiff1d(np.arange(basis.N), D)
    nc = len(names)
    A_ff = (K + 1j * w * M).tocsr()[free][:, free].tocsc()
    Fm = np.column_stack([f[free] for f in F]).astype(complex)
    # Schur complement: A_ff a = Fm e  ->  a = X e;  (diag(sigma area) - j w Fm^T X) e = I
    X = splu(A_ff).solve(Fm)
    S = np.diag([xs.conductors[k].sigma * area[k] for k in range(nc)]).astype(complex) - 1j * w * (Fm.T @ X)
    I = np.array([complex(currents.get(n, 0.0)) for n in names])
    E0 = np.linalg.solve(S, I)
    A = np.zeros(basis.N, complex)
    A[free] = X @ E0
    per = {}
    for k, c in enumerate(xs.conductors):
        P = (c.sigma * area[k] * abs(E0[k]) ** 2
             - 2 * np.real(np.conj(E0[k]) * 1j * w * (F[k] @ A))
             + w**2 * np.real(np.conj(A) @ (Mk[k] @ A)))
        rdc = 1 / (c.sigma * area[k])
        if abs(I[k]) > 0:
            per[c.name] = {"R_ac": float(P / abs(I[k]) ** 2), "R_dc": rdc, "Rac_Rdc": float(P / abs(I[k]) ** 2 / rdc),
                           "area": area[k], "E0": complex(E0[k])}
        else:
            per[c.name] = {"R_ac": None, "R_dc": rdc, "Rac_Rdc": None, "area": area[k], "loss_W_per_m": float(P),
                           "E0": complex(E0[k])}
    driven = [k for k in range(nc) if abs(I[k]) > 0]
    i_ref = abs(I[driven[0]])
    Z = complex(sum(E0[k] * np.conj(I[k]) for k in driven) / i_ref**2)
    Rdc_loop = sum(per[names[k]]["R_dc"] * abs(I[k]) ** 2 for k in driven) / i_ref**2
    delta = math.sqrt(1 / (math.pi * frequency * MU0 * max(c.sigma for c in xs.conductors)))
    return {"per_conductor": per, "Z_loop": Z, "R_loop": Z.real, "Rdc_loop": Rdc_loop,
            "L_loop_per_m": Z.imag / w, "Rac_Rdc_loop": Z.real / Rdc_loop, "dofs": int(basis.N) + nc,
            "mesh": fm.describe(), "skin_depth": delta, "runtime_s": time.perf_counter() - t0, "fm": fm,
            "fields": {"basis": basis, "A": A, "E0": dict(zip(names, E0)), "sigma_el": sig_el, "omega": w}}
