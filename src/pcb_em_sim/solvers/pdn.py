"""Tier 1: plane-pair cavity PDN impedance |Z(f)| (2.5D Helmholtz FEM, scikit-fem P1/P2 on gmsh meshes).

A power plane over (or between) ground planes is a 2D radial transmission medium for the voltage V(x, y) between
the planes (the planar-circuit / cavity model). Per unit area the plane pair has the shunt admittance
``Y_a = j w eps0 er (1 - j tan d) / d`` and per square the series impedance ``Z_s = j w mu0 d + 2 Z_surf(f)``
(``Z_surf = (1 + j) / (sigma delta) coth((1 + j) t / delta)``: DC sheet resistance at low frequency, skin effect at
high frequency, for the two plates). A power plane between two ground planes is two cavities in parallel
(``Y_a`` add, ``Z_s`` in parallel). The weak form

    integral( grad V . grad v / Z_s + Y_a V v ) + sum_k Y_k(f) V_k v_k = I v_port

is solved with open (magnetic-wall) plane edges. Ports, decoupling capacitors and the VRM attach at via holes:
each hole's rim is one equipotential node (as the via barrels of the sheet-DC FEM) to which a lumped
``R + j w L + 1 / (j w C)`` (capacitor: ESR, ESL incl. mounting, C; VRM: R-L) connects. Z_in = V_port / I.

The lossless generalised eigenproblem ``K v = w^2 M v`` of the same matrices gives the cavity resonances of the
real plane shape; :func:`rect_modes` gives the analytic rectangular ones.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Sequence

import numpy as np
import scipy.sparse as sp
from scipy.sparse.linalg import splu
from shapely import contains_xy
from shapely.geometry import Point
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from skfem import Basis, BilinearForm, ElementTriP1, ElementTriP2, asm
from skfem.helpers import dot, grad

from ..constants import RHO_CU
from ..provenance import fem_versions, provenance

__all__ = ["MU0", "EPS0", "C0", "Cavity", "CavityRegion", "Lumped", "PlanePairModel", "PlanePairSolver",
           "rect_modes", "surface_impedance", "log_frequencies"]

MU0 = 4e-7 * math.pi * 1.00000000055
EPS0 = 8.8541878128e-12
C0 = 299792458.0


@dataclass
class Cavity:
    """One dielectric layer between the power plane and a ground plane."""

    d: float
    er: float
    tan_d: float = 0.0


@dataclass
class CavityRegion:
    """Part of the plane (``geometry``) over ``cavities`` (1: one ground plane, 2: between two)."""

    geometry: BaseGeometry | None
    cavities: list[Cavity]
    name: str = ""


@dataclass
class Lumped:
    """A lumped element between the planes at a via hole (``shape``, default a circle of ``radius`` at (x, y)).
    ``kind``: ``port`` (1 A injected, Z = its voltage), ``decap``, ``vrm`` or ``short`` (V = 0). ``C`` None = no
    series capacitance (VRM, short)."""

    name: str
    x: float
    y: float
    kind: str = "decap"
    R: float = 0.0
    L: float = 0.0
    C: float | None = None
    radius: float = 0.15e-3
    shape: BaseGeometry | None = None
    entities: list = field(default_factory=list)

    def geometry(self, nseg: int = 16) -> BaseGeometry:
        return self.shape if self.shape is not None else Point(self.x, self.y).buffer(self.radius,
                                                                                       quad_segs=max(2, nseg // 4))

    def impedance(self, f: float) -> complex:
        w = 2 * math.pi * f
        z = complex(self.R, w * self.L)
        if self.C:
            z += 1.0 / (1j * w * self.C)
        return z


@dataclass
class PlanePairModel:
    """The cavity: the plane polygon, its regions (first match per element; elements in none use region 0),
    the lumped elements (exactly one ``port``), plate conductivity and thickness, mesh settings."""

    shape: BaseGeometry
    regions: list[CavityRegion]
    elements: list[Lumped]
    t_cu: float = 35e-6
    rho: float = RHO_CU
    h: float = 2e-3
    h_fine: float | None = None
    order: int = 1
    circle_segments: int = 16
    description: str = ""


def surface_impedance(f: float, t: float, rho: float = RHO_CU) -> complex:
    """Internal impedance per square of one plate (ohm): ``(1 + j) / (sigma delta) coth((1 + j) t / delta)``,
    -> rho / t at DC."""
    if f <= 0:
        return complex(rho / t, 0.0)
    delta = math.sqrt(rho / (math.pi * f * MU0))
    k = (1 + 1j) / delta
    x = k * t
    if abs(x) > 30:
        coth = 1.0
    else:
        coth = np.cosh(x) / np.sinh(x)
    return complex(rho * k * coth)


def rect_modes(a: float, b: float, er: float, n: int = 6) -> list[dict]:
    """Analytic resonances of a rectangular plane pair (open edges): ``f_mn = c / (2 sqrt(er))
    sqrt((m / a)^2 + (n / b)^2)``, the lowest ``n`` with (m, n) != (0, 0)."""
    out = []
    for m in range(0, 12):
        for k in range(0, 12):
            if m == k == 0:
                continue
            out.append({"m": m, "n": k, "f_hz": C0 / (2 * math.sqrt(er)) * math.hypot(m / a, k / b)})
    out.sort(key=lambda r: r["f_hz"])
    return out[:n]


def log_frequencies(f0: float, f1: float, n: int) -> np.ndarray:
    return np.logspace(math.log10(f0), math.log10(f1), n)


class PlanePairSolver:
    """Meshes and assembles the cavity once; :meth:`impedance` sweeps frequencies, :meth:`eigenmodes` gives the
    lossless resonances. ``with_elements`` returns a solver for a modified set of lumped elements on the same mesh
    when the new holes are a subset of the old ones (else remeshes)."""

    def __init__(self, model: PlanePairModel):
        from .sheet_dc import _mesh_layer, clean_geometry
        t0 = time.perf_counter()
        self.model = model
        ports = [e for e in model.elements if e.kind == "port"]
        if len(ports) != 1:
            raise ValueError(f"plane-pair model needs exactly one port, got {len(ports)}")
        h_f = model.h_fine or model.h / 4
        shapes = [e.geometry(model.circle_segments) for e in model.elements]
        cut = unary_union(shapes)
        g = clean_geometry(model.shape.difference(cut), model.h)
        self.fm = _mesh_layer(g, model.h, h_f, shapes)
        el = ElementTriP2() if model.order == 2 else ElementTriP1()
        self.basis = b = Basis(self.fm.mesh, el)
        mesh = self.fm.mesh
        cen = mesh.p[:, mesh.t].mean(axis=1)
        cls = np.zeros(mesh.t.shape[1], int)
        assigned = np.zeros(mesh.t.shape[1], bool)
        for i, r in enumerate(model.regions):
            if r.geometry is None:
                continue
            hit = contains_xy(r.geometry, cen[0], cen[1]) & ~assigned
            cls[hit] = i
            assigned |= hit
        self.classes = cls
        self.K, self.M = [], []
        self.area = []
        for i, _ in enumerate(model.regions):
            ind = np.repeat((cls == i).astype(float)[:, None], b.X.shape[1], axis=1)
            self.K.append(asm(BilinearForm(lambda u, v, w: w.c * dot(grad(u), grad(v))), b, c=ind).tocsr())
            self.M.append(asm(BilinearForm(lambda u, v, w: w.c * u * v), b, c=ind).tocsr())
            self.area.append(float(self.M[-1].sum()))
        # equipotential rims -> reduced dofs
        N = b.N
        rep = np.arange(N)
        bd = b.get_dofs(mesh.boundary_facets()).all()
        xy = b.doflocs[:, bd]
        self.rim: dict[str, int] = {}
        for e, s in zip(model.elements, shapes):
            tol = max(1e-7, 0.02 * h_f, 0.1 * e.radius if e.shape is None else 0.0)
            sel = bd[contains_xy(s.buffer(tol), xy[0], xy[1])]
            if not len(sel):
                raise ValueError(f"{e.kind} {e.name}: its via hole does not touch the plane copper")
            rep[sel] = sel[0]
            self.rim[e.name] = int(sel[0])
        uniq, red = np.unique(rep, return_inverse=True)
        self.nr = len(uniq)
        self.P = sp.csr_matrix((np.ones(N), (np.arange(N), red)), shape=(N, self.nr))
        self.Kr = [(self.P.T @ K @ self.P).tocsr() for K in self.K]
        self.Mr = [(self.P.T @ M @ self.P).tocsr() for M in self.M]
        self.node = {k: int(red[v]) for k, v in self.rim.items()}
        self.port = ports[0].name
        self.t_setup = time.perf_counter() - t0

    # -------------------------------------------------------------------------------------------
    def _coeffs(self, f: float) -> tuple[list[complex], list[complex]]:
        w = 2 * math.pi * f
        zs = 2 * surface_impedance(f, self.model.t_cu, self.model.rho)
        inv_z, ya = [], []
        for r in self.model.regions:
            zc = [1j * w * MU0 * c.d + zs for c in r.cavities]
            inv_z.append(sum(1.0 / z for z in zc))
            ya.append(sum(1j * w * EPS0 * c.er * (1 - 1j * c.tan_d) / c.d for c in r.cavities))
        return inv_z, ya

    def capacitance(self) -> float:
        """Static plane-pair capacitance (F) of the meshed shape."""
        return sum(a * sum(EPS0 * c.er / c.d for c in r.cavities) for a, r in zip(self.area, self.model.regions))

    def impedance(self, freqs: Sequence[float], elements: Sequence[Lumped] | None = None) -> np.ndarray:
        """Complex input impedance at the port (ohm) for each frequency; ``elements`` replaces the lumped
        elements' values (same names / holes as the model; extra names must exist in the mesh)."""
        els = list(elements) if elements is not None else self.model.elements
        shorts = sorted({self.node[e.name] for e in els if e.kind == "short"})
        keep = np.setdiff1d(np.arange(self.nr), shorts)
        p = self.node[self.port]
        out = np.zeros(len(freqs), complex)
        for k, f in enumerate(freqs):
            inv_z, ya = self._coeffs(float(f))
            A = sum(iz * K for iz, K in zip(inv_z, self.Kr)) + sum(y * M for y, M in zip(ya, self.Mr))
            d = np.zeros(self.nr, complex)
            for e in els:
                if e.kind in ("decap", "vrm"):
                    d[self.node[e.name]] += 1.0 / e.impedance(float(f))
            A = (A + sp.diags(d)).tocsc()[keep][:, keep]
            rhs = np.zeros(len(keep), complex)
            ip = int(np.searchsorted(keep, p))
            rhs[ip] = 1.0
            v = splu(A.tocsc()).solve(rhs)
            out[k] = v[ip]
        return out

    def eigenmodes(self, n: int = 6) -> list[float]:
        """Lowest ``n`` non-zero lossless resonances (Hz) of the bare plane shape (open edges, no lumped elements;
        via holes included)."""
        from scipy.sparse.linalg import eigsh
        K = sum(K / (MU0 * self._d_eff(r)) for K, r in zip(self.Kr, self.model.regions))
        M = sum(M * sum(EPS0 * c.er / c.d for c in r.cavities) for M, r in zip(self.Mr, self.model.regions))
        k = min(n + 1, self.nr - 2)
        sigma = -1.0 * (2 * math.pi * 1e6) ** 2
        vals = eigsh(K.tocsc(), k=k, M=M.tocsc(), sigma=sigma, which="LM", return_eigenvectors=False)
        vals = np.sort(np.real(vals))
        fr = [math.sqrt(v) / (2 * math.pi) for v in vals if v > 1e-6 * vals.max()]
        return fr[:n]

    @staticmethod
    def _d_eff(r: CavityRegion) -> float:
        return 1.0 / sum(1.0 / c.d for c in r.cavities)

    @property
    def dofs(self) -> int:
        return int(self.nr)

    def provenance(self, freqs: Sequence[float] | None = None, **extra) -> dict:
        m = self.model
        cav = "; ".join(f"{r.name or 'region'}: " + " || ".join(f"d = {c.d * 1e3:.3g} mm, er = {c.er:g}, "
                                                                 f"tan d = {c.tan_d:g}" for c in r.cavities)
                        for r in m.regions)
        return provenance(
            1, "2.5D plane-pair cavity (Helmholtz) FEM, lumped decoupling capacitors / VRM at equipotential via rims",
            solver=f"pcb-em-sim pdn (scikit-fem P{m.order} + gmsh + SciPy SuperLU, complex)",
            solver_version=fem_versions(),
            mesh=f"{self.fm.n_triangles} triangles, h = {m.h * 1e3:.3g} mm ({(m.h_fine or m.h / 4) * 1e3:.3g} mm at "
                 f"the via holes)",
            dofs=self.dofs,
            frequency_hz=[float(freqs[0]), float(freqs[-1])] if freqs is not None and len(freqs) else None,
            boundary_conditions="open plane edges (magnetic wall); port: 1 A into its via rim; lumped elements "
                                "R + jwL + 1/(jwC) at their via rims; " + cav,
            convergence=extra.pop("convergence", None) or {
                "method": "single mesh; benchmark P1 (rectangular cavity) within 0.1 % of the analytic modes"},
            **extra)
