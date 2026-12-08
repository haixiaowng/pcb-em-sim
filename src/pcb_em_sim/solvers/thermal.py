"""Tier 1: 2.5D multilayer heat spreading (Joule heating of the DC solution), scikit-fem P1/P2 on gmsh meshes.

The same scikit-fem / gmsh machinery as the sheet-DC FEM (:mod:`pcb_em_sim.solvers.sheet_dc`):

* every copper layer of the stack is one temperature sheet over the whole board outline; its in-plane thermal
  conductance (W/K per square) is ``k_cu t_cu f_cu(x, y) + k_xy t_diel`` (copper fill fraction ``f_cu`` from the
  layer's copper, plus that layer's share of the laminate with the in-plane FR-4 conductivity: an anisotropic
  board, ``k_xy`` != ``k_z``);
* consecutive sheets are coupled through the dielectric between them by ``g = k_z / d`` (W/m^2 K) and, at every
  plated barrel, by the barrel's axial conductance ``k_cu A_barrel / dz`` (W/K);
* the outer sheets lose heat to ambient by convection ``h`` and by grey-body radiation
  ``eps sigma (T^4 - T_amb^4)`` (Picard-linearised, iterated to convergence); board edges are adiabatic;
* heat sources: Joule heat per area (W/m^2) on each sheet, optionally scaled with the copper temperature
  coefficient of resistivity ``rho(T) = rho_20 (1 + alpha (T - 20 C))`` at fixed current (iterated together
  with the radiation: the coupled DC-thermal passes), plus fixed sources (component dissipation);
* optional fixed-temperature (rise 0) boundary parts for the benchmarks.

The unknown is the temperature rise ``theta = T - T_amb`` (K). Coordinates are metres in the board frame.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Sequence

import numpy as np
import scipy.sparse as sp
from scipy.sparse.linalg import spsolve
from shapely import contains_xy, intersects_xy
from shapely.geometry.base import BaseGeometry
from skfem import Basis, BilinearForm, ElementTriP1, ElementTriP2, Functional, LinearForm, asm
from skfem.helpers import dot, grad

from ..provenance import fem_versions, provenance

__all__ = ["K_CU", "K_FR4_XY", "K_FR4_Z", "SIGMA_SB", "ALPHA_CU", "ThermalLayer", "ThermalLink", "ThermalModel",
           "ThermalResult", "solve_thermal", "grid_field"]

K_CU = 390.0          # W/(m K), electrolytic copper (ED/RA foil 385-400)
K_FR4_XY = 0.8        # W/(m K), FR-4 in-plane (glass weave direction; 0.6-1.0 typical)
K_FR4_Z = 0.3         # W/(m K), FR-4 through-plane (0.25-0.35 typical)
SIGMA_SB = 5.670374419e-8   # W/(m^2 K^4), Stefan-Boltzmann (CODATA 2018, exact)
ALPHA_CU = 3.93e-3    # 1/K, copper temperature coefficient of resistivity at 20 C (IEC 60028)
T_REF_RHO = 293.15    # K, temperature of the copper resistivity the DC solve used (20 C)

Field = float | Callable[[np.ndarray, np.ndarray], np.ndarray] | None


def _eval(f: Field, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    if f is None:
        return np.zeros_like(x)
    if callable(f):
        return np.asarray(f(x, y), float).reshape(x.shape)
    return np.full_like(x, float(f))


@dataclass
class ThermalLayer:
    """One temperature sheet. ``conductance`` = in-plane k t (W/K per square), ``source`` = Joule heat per area
    (W/m^2, scaled with the copper TCR), ``source_fixed`` = heat per area not scaled (component dissipation).
    Fields are constants or callables ``f(x, y)`` on arrays (metres)."""

    name: str
    conductance: Field
    source: Field = None
    source_fixed: Field = None
    z: float = 0.0


@dataclass
class ThermalLink:
    """A lumped conductance ``G`` (W/K) between sheets ``a`` and ``b`` at ``(x, y)`` (a plated barrel)."""

    x: float
    y: float
    a: str
    b: str
    G: float
    name: str = ""


@dataclass
class ThermalModel:
    """The 2.5D thermal model. ``couplings[i]`` couples ``layers[i]`` and ``layers[i + 1]`` (W/m^2 K, constant or
    field). ``h_top`` / ``h_bottom`` (W/m^2 K) and ``emissivity_top`` / ``emissivity_bottom`` act on the first /
    last sheet (both on a single sheet). ``dirichlet``: layer -> geometry; the boundary nodes of that sheet inside
    the geometry are held at the ambient temperature (benchmarks). ``tcr``: scale ``source`` with
    ``1 + alpha (T - 20 C)``."""

    domain: BaseGeometry
    layers: list[ThermalLayer]
    couplings: list[Field] = field(default_factory=list)
    links: list[ThermalLink] = field(default_factory=list)
    h_top: float = 10.0
    h_bottom: float = 5.0
    emissivity_top: float = 0.0
    emissivity_bottom: float = 0.0
    t_ambient: float = 298.15
    tcr: bool = False
    alpha: float = ALPHA_CU
    dirichlet: dict[str, BaseGeometry] = field(default_factory=dict)
    h: float = 1.0e-3
    order: int = 1
    max_iter: int = 30
    rtol: float = 1e-5
    description: str = ""


@dataclass
class ThermalResult:
    """Solution of :func:`solve_thermal`: nodal temperature rise per sheet and the heat balance."""

    model: ThermalModel
    basis: Basis
    n_triangles: int
    theta: list[np.ndarray]
    dofs: int
    iterations: int
    last_change_rel: float
    heat_in_w: float
    heat_out_w: dict[str, float]
    balance_rel: float
    timings: dict[str, float]

    def layer_index(self, name: str) -> int:
        return next(i for i, L in enumerate(self.model.layers) if L.name == name)

    def sample(self, layer: str, points: np.ndarray) -> np.ndarray:
        """Temperature rise (K) at ``points`` (N x 2, m) on ``layer``; NaN outside the board."""
        from .sheet_dc import _probe_matrix
        pts = np.asarray(points, float).reshape(-1, 2)
        out = np.full(len(pts), np.nan)
        inside = intersects_xy(self.model.domain, pts[:, 0], pts[:, 1])
        if not inside.any():
            return out
        idx = np.flatnonzero(inside)
        P, found = _probe_matrix(self.basis, pts[idx].T)
        out[idx[found]] = P @ self.theta[self.layer_index(layer)]
        return out

    def layer_max(self, layer: str) -> tuple[float, tuple[float, float]]:
        """Maximum nodal rise of a sheet and where (m)."""
        th = self.theta[self.layer_index(layer)]
        k = int(np.argmax(th))
        xy = self.basis.doflocs[:, k]
        return float(th[k]), (float(xy[0]), float(xy[1]))

    def provenance(self, **extra) -> dict:
        m = self.model
        bcs = (f"convection h = {m.h_top:g} W/m^2K on {m.layers[0].name} and {m.h_bottom:g} W/m^2K on "
               f"{m.layers[-1].name}, grey-body radiation eps = {m.emissivity_top:g} / {m.emissivity_bottom:g} "
               f"to T_amb = {m.t_ambient - 273.15:g} C; adiabatic board edges")
        if m.dirichlet:
            bcs += "; fixed temperature (rise 0) on " + ", ".join(m.dirichlet)
        return provenance(
            1, "2.5D multilayer heat-spreading FEM (in-plane conduction per copper layer incl. its laminate share, "
               "through-plane FR-4 and barrel conductances, convection + radiation on both faces)"
               + ("; copper TCR coupled (rho(T) at fixed current, Picard)" if m.tcr else ""),
            solver=f"pcb-em-sim thermal (scikit-fem P{m.order} + gmsh + SciPy SuperLU)",
            solver_version=fem_versions(),
            mesh=f"{len(m.layers)} sheets on one board mesh, {self.n_triangles} triangles, h = {m.h * 1e3:.3g} mm",
            dofs=self.dofs, frequency_hz=0.0, boundary_conditions=bcs,
            convergence=extra.pop("convergence", None) or {
                "method": "Picard iteration (radiation and copper TCR); single mesh", "iterations": self.iterations,
                "last_change_rel": self.last_change_rel, "heat_balance_rel": self.balance_rel},
            heat_in_w=self.heat_in_w, heat_out_w=self.heat_out_w, **extra)


def grid_field(x0: float, y0: float, step: float, values: np.ndarray, *, fill: float = 0.0) -> Callable:
    """Piecewise-constant field from a cell-centred grid (``values`` ny x nx, cell (i, j) centred at
    (x0 + i step, y0 + j step)); points outside the grid get ``fill``."""
    v = np.asarray(values, float)
    ny, nx = v.shape

    def f(x, y):
        i = np.rint((np.asarray(x) - x0) / step).astype(int)
        j = np.rint((np.asarray(y) - y0) / step).astype(int)
        ok = (i >= 0) & (i < nx) & (j >= 0) & (j < ny)
        out = np.full(np.shape(x), fill, float)
        out[ok] = v[j[ok], i[ok]]
        return out
    return f


def _mesh(model: ThermalModel):
    from .sheet_dc import _mesh_layer, clean_geometry
    g = clean_geometry(model.domain, model.h)
    return _mesh_layer(g, model.h, model.h, [])


def solve_thermal(model: ThermalModel) -> ThermalResult:
    """Assemble and solve the coupled sheets (one sparse LU per Picard iteration)."""
    t0 = time.perf_counter()
    if not model.layers:
        raise ValueError("thermal model has no layers")
    nL = len(model.layers)
    if len(model.couplings) != nL - 1:
        raise ValueError(f"thermal model: {nL} layers need {nL - 1} couplings, got {len(model.couplings)}")
    fm = _mesh(model)
    t_mesh = time.perf_counter() - t0
    el = ElementTriP2() if model.order == 2 else ElementTriP1()
    b = Basis(fm.mesh, el, intorder=4)
    N = b.N
    X = np.asarray(b.global_coordinates())              # (2, nelem, nqp)
    qx, qy = X[0], X[1]
    lap = BilinearForm(lambda u, v, w: w.c * dot(grad(u), grad(v)))
    mass = BilinearForm(lambda u, v, w: w.c * u * v)
    load = LinearForm(lambda v, w: w.c * v)
    blocks = [[None] * nL for _ in range(nL)]
    for i, L in enumerate(model.layers):
        kt = _eval(L.conductance, qx, qy)
        if np.any(kt < 0):
            raise ValueError(f"thermal layer {L.name}: negative conductance")
        blocks[i][i] = asm(lap, b, c=kt)
    for i, g in enumerate(model.couplings):
        gv = _eval(g, qx, qy)
        Mg = asm(mass, b, c=gv)
        blocks[i][i] = blocks[i][i] + Mg
        blocks[i + 1][i + 1] = blocks[i + 1][i + 1] + Mg
        blocks[i][i + 1] = -Mg
        blocks[i + 1][i] = -Mg
    K0 = sp.bmat([[blk if blk is not None else None for blk in row] for row in blocks], format="csr")
    # barrels
    if model.links:
        from .sheet_dc import _probe_matrix
        names = [L.name for L in model.layers]
        pts = np.array([[lk.x, lk.y] for lk in model.links]).T
        P, found = _probe_matrix(b, pts)
        links = [lk for lk, ok in zip(model.links, found) if ok]
        rows, cols, vals = [], [], []
        for r, lk in enumerate(links):
            ia, ib = names.index(lk.a), names.index(lk.b)
            row = P.getrow(r)
            d, w = row.indices, row.data
            for (oa, sa), (ob, sb) in (((ia, 1), (ia, 1)), ((ib, 1), (ib, 1)), ((ia, 1), (ib, -1)),
                                       ((ib, 1), (ia, -1))):
                sgn = sa * sb
                rr = np.repeat(d + oa * N, len(d))
                cc = np.tile(d + ob * N, len(d))
                rows.append(rr)
                cols.append(cc)
                vals.append(sgn * lk.G * np.outer(w, w).ravel())
        if rows:
            K0 = K0 + sp.csr_matrix((np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
                                    shape=(nL * N, nL * N))
    # convection faces
    faces = [(0, model.h_top, model.emissivity_top)]
    if nL > 1:
        faces.append((nL - 1, model.h_bottom, model.emissivity_bottom))
    else:
        faces = [(0, model.h_top + model.h_bottom, None)]
        eps_single = model.emissivity_top + model.emissivity_bottom
    Mface = asm(mass, b, c=np.ones_like(qx))
    for li, hc, _ in faces:
        if hc:
            K0 = K0 + sp.kron(sp.csr_matrix(([1.0], ([li], [li])), shape=(nL, nL)), Mface * hc, format="csr")
    # sources
    q_j = [_eval(L.source, qx, qy) for L in model.layers]
    q_f = [_eval(L.source_fixed, qx, qy) for L in model.layers]
    F_fixed = np.concatenate([asm(load, b, c=q) for q in q_f])
    # fixed-temperature dofs
    fixed = []
    if model.dirichlet:
        bd = b.get_dofs(fm.mesh.boundary_facets()).all()
        xy = b.doflocs[:, bd]
        for i, L in enumerate(model.layers):
            g = model.dirichlet.get(L.name)
            if g is not None:
                fixed.append(bd[contains_xy(g, xy[0], xy[1])] + i * N)
    D = np.unique(np.concatenate(fixed)) if fixed else np.zeros(0, int)
    free = np.setdiff1d(np.arange(nL * N), D)
    eps_of = {li: (eps if eps is not None else eps_single) for li, _, eps in faces}
    Ta = model.t_ambient
    theta = np.zeros(nL * N)
    t_asm = time.perf_counter() - t0 - t_mesh
    it, change = 0, 0.0
    rad = any(eps_of[li] > 0 for li, _, _ in faces)
    t_solve = 0.0
    Kc = K0
    for it in range(1, model.max_iter + 1):
        K = K0
        F = F_fixed.copy()
        for i in range(nL):
            th_q = np.asarray(b.interpolate(theta[i * N:(i + 1) * N]))
            scale = (1.0 + model.alpha * (Ta + th_q - T_REF_RHO)) if model.tcr else 1.0
            F[i * N:(i + 1) * N] += asm(load, b, c=q_j[i] * scale)
        if rad:
            for li, _, _ in faces:
                eps = eps_of[li]
                if eps <= 0:
                    continue
                T = Ta + np.maximum(np.asarray(b.interpolate(theta[li * N:(li + 1) * N])), -Ta + 1.0)
                hr = eps * SIGMA_SB * (T ** 2 + Ta ** 2) * (T + Ta)     # exact secant: hr (T - Ta) = eps s (T^4-Ta^4)
                K = K + sp.kron(sp.csr_matrix(([1.0], ([li], [li])), shape=(nL, nL)), asm(mass, b, c=hr), format="csr")
        ts = time.perf_counter()
        new = np.zeros(nL * N)
        Kf = K.tocsr()
        new[free] = spsolve(Kf[free][:, free].tocsc(), F[free])
        t_solve += time.perf_counter() - ts
        scale_ = max(float(np.abs(new).max()), 1e-30)
        change = float(np.abs(new - theta).max()) / scale_
        theta = new
        Kc, Fc = Kf, F
        if not (rad or model.tcr) or change < model.rtol:
            break
    # heat balance: sources in, convection + radiation + fixed-temperature flux out
    heat_in = float(Fc.sum())
    out: dict[str, float] = {}
    one = Functional(lambda w: w.c * w.u)
    for li, hc, _ in faces:
        th_q = np.asarray(b.interpolate(theta[li * N:(li + 1) * N]))
        name = model.layers[li].name
        out[f"convection {name}"] = float(asm(one, b, c=np.full_like(qx, hc), u=th_q))
        eps = eps_of[li]
        if eps > 0:
            T = Ta + th_q
            out[f"radiation {name}"] = float(asm(one, b, c=np.full_like(qx, eps * SIGMA_SB), u=T ** 4 - Ta ** 4))
    if len(D):
        out["fixed-temperature boundary"] = float(-(Kc @ theta - Fc)[D].sum())
    tot_out = sum(out.values())
    bal = abs(heat_in - tot_out) / heat_in if heat_in > 0 else 0.0
    th = [theta[i * N:(i + 1) * N].copy() for i in range(nL)]
    return ThermalResult(model, b, fm.n_triangles, th, int(nL * N), it, change, heat_in, out, bal,
                         {"mesh_s": t_mesh, "assemble_s": t_asm, "solve_s": t_solve,
                          "total_s": time.perf_counter() - t0})


def fin_center_rise(q: float, kt: float, h_total: float, length: float) -> float:
    """Exact centre rise of a uniformly heated strip (1D fin) with both ends at ambient:
    ``q / H (1 - 1 / cosh(m L / 2))``, ``m = sqrt(H / (k t))`` (H = h_top + h_bottom)."""
    m = np.sqrt(h_total / kt)
    return float(q / h_total * (1.0 - 1.0 / np.cosh(m * length / 2)))


def two_layer_fin(q_top: float, kt: Sequence[float], g: float, h_bottom: float, length: float, x: float = 0.0
                  ) -> tuple[float, float]:
    """Exact rise of two coupled strips (top heated with ``q_top``, coupled by ``g``, bottom convecting with
    ``h_bottom``, all four ends at ambient) at ``x`` (0 = centre): eigen-decomposition of the 2 x 2 ODE system
    ``k_i theta_i'' = A theta - q``."""
    k1, k2 = kt
    A = np.array([[g / k1, -g / k1], [-g / k2, (g + h_bottom) / k2]])
    s = np.array([q_top / k1, 0.0])
    tp = np.linalg.solve(A, s)                       # particular (uniform) solution
    lam, V = np.linalg.eig(A)
    lam, V = lam.real, V.real
    c = np.linalg.solve(V * np.cosh(np.sqrt(lam) * length / 2)[None, :], -tp)
    th = tp + V @ (c * np.cosh(np.sqrt(lam) * x))
    return float(th[0]), float(th[1])
