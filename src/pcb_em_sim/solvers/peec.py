"""Tier-1 in-house filament PEEC (FastHenry-style): loop inductance L(f), resistance R(f), current
distribution and Biot-Savart H of high-di/dt loops.

Model (the approaches report, Approach 7, and the engine/port decision of the peec-window / fenicsx-uloop
trials):

* Conductors are straight rectangular **bars** between **nodes**. A bar is split into ``nw x nt`` parallel
  filaments across its width and thickness (skin and proximity effect); a round wire becomes a bundle of square
  filaments filling its circle (area preserved). Copper sheets (traces, pours, return planes) are meshed as a grid
  of cells whose centres are nodes and whose neighbour links are bars (:mod:`pcb_em_sim.solvers.peec_board`).
* Every filament has its DC resistance ``l / (sigma w t)`` and a dense **partial inductance** matrix from the exact
  Hoer-Love/Ruehli bar formulas (near pairs) and Grover's filament formula (far pairs)
  (:mod:`pcb_em_sim.solvers.inductance`).
* **Mesh (loop) formulation**: ``(M (R + j w Lp) M^T) I_m = M_port V``. The mesh basis is the set of bounded
  faces of each planar sheet (4-branch meshes, found by planar face tracing, holes included), fundamental cycles
  of a spanning tree for the non-planar links (vias, contacts, the port), and one 2-cycle per extra parallel
  filament. The system is dense and solved by LU (a few thousand meshes solve in well under a second).
* **Port** (report decision): a lumped 1 V source between two nodes that stand for the component's pads; pads are
  made equipotential (their internal links get a conductivity x1e4), so the port is sized to the pad footprint,
  not a point. A vertical port (trace end to plane) can carry its own current column (``column``), as in the
  DOLFINx cross-check, so its field is counted.
* Loop ``L(f) = Im(Z)/omega``, ``R(f) = Re(Z)``; at DC ``L = I^T Lp I`` with the resistive current distribution.
  ``H`` maps by Biot-Savart from the filament currents (:mod:`pcb_em_sim.solvers.biot_savart`).
"""
from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Iterable, Sequence

import numpy as np
import scipy.linalg as sla
import scipy.sparse as sp

from ..constants import RHO_CU
from . import biot_savart as bs
from .inductance import partial_inductance_matrix

SIGMA_CU = 1.0 / RHO_CU
PAD_SIGMA_FACTOR = 1e4


@dataclass
class Connection:
    n0: int
    n1: int
    fils: list[int]                 # filament indices (empty: zero-impedance contact / ideal port)
    kind: str = "bar"               # bar | via | wire | contact | port | short
    group: int | None = None        # planar sheet group (faces are traced inside a group)
    name: str = ""


@dataclass
class PeecModel:
    """Nodes, filaments and connections of a PEEC model (SI)."""

    description: str = ""
    nodes: list[tuple[float, float, float]] = field(default_factory=list)
    node_group: list[int | None] = field(default_factory=list)
    # filament arrays (lists while building)
    f_p0: list = field(default_factory=list)
    f_p1: list = field(default_factory=list)
    f_w: list = field(default_factory=list)
    f_t: list = field(default_factory=list)
    f_wdir: list = field(default_factory=list)
    f_R: list = field(default_factory=list)
    f_conn: list = field(default_factory=list)
    connections: list[Connection] = field(default_factory=list)
    port: int | None = None          # index of the port connection
    groups: dict[int, str] = field(default_factory=dict)
    meta: dict = field(default_factory=dict)

    # ------------------------------------------------------------------ building
    def add_node(self, xyz: Sequence[float], group: int | None = None) -> int:
        self.nodes.append(tuple(float(v) for v in xyz))
        self.node_group.append(group)
        return len(self.nodes) - 1

    def _add_fil(self, p0, p1, w, t, wdir, R, conn) -> int:
        self.f_p0.append(np.asarray(p0, float))
        self.f_p1.append(np.asarray(p1, float))
        self.f_w.append(float(w))
        self.f_t.append(float(t))
        self.f_wdir.append(np.asarray(wdir, float))
        self.f_R.append(float(R))
        self.f_conn.append(conn)
        return len(self.f_p0) - 1

    def add_bar(self, n0: int, n1: int, width: float, thickness: float, *, wdir: Sequence[float] | None = None,
                sigma: float = SIGMA_CU, nw: int = 1, nt: int = 1, group: int | None = None, kind: str = "bar",
                p0: Sequence[float] | None = None, p1: Sequence[float] | None = None, name: str = "") -> int:
        """A rectangular bar from node n0 to n1 (centre line), split into nw x nt equal filaments."""
        a = np.asarray(self.nodes[n0] if p0 is None else p0, float)
        b = np.asarray(self.nodes[n1] if p1 is None else p1, float)
        ax = b - a
        ln = float(np.linalg.norm(ax))
        if ln <= 0:
            raise ValueError("zero-length bar")
        ax /= ln
        if wdir is None:
            wdir = np.cross([0, 0, 1.0], ax) if abs(ax[2]) < 0.9 else np.array([1.0, 0, 0])
        wdir = np.asarray(wdir, float)
        wdir = wdir - ax * np.dot(wdir, ax)
        wdir /= np.linalg.norm(wdir)
        tdir = np.cross(ax, wdir)
        ci = len(self.connections)
        fils = []
        dw, dt = width / nw, thickness / nt
        for i in range(nw):
            for k in range(nt):
                off = wdir * ((i + 0.5) * dw - width / 2) + tdir * ((k + 0.5) * dt - thickness / 2)
                fils.append(self._add_fil(a + off, b + off, dw, dt, wdir, ln / (sigma * dw * dt), ci))
        self.connections.append(Connection(n0, n1, fils, kind, group, name))
        return ci

    def add_wire(self, n0: int, n1: int, radius: float, *, sigma: float = SIGMA_CU, nsub: int = 8,
                 p0: Sequence[float] | None = None, p1: Sequence[float] | None = None, name: str = "") -> int:
        """A round wire as a bundle of square filaments filling its circle (nsub across the diameter; the
        filament side is scaled so the copper area equals pi r^2)."""
        a = np.asarray(self.nodes[n0] if p0 is None else p0, float)
        b = np.asarray(self.nodes[n1] if p1 is None else p1, float)
        ax = b - a
        ln = float(np.linalg.norm(ax))
        ax /= ln
        e1 = np.cross([0, 0, 1.0], ax) if abs(ax[2]) < 0.9 else np.array([1.0, 0, 0])
        e1 /= np.linalg.norm(e1)
        e2 = np.cross(ax, e1)
        h = 2 * radius / nsub
        cs = (np.arange(nsub) + 0.5) * h - radius
        U, V = np.meshgrid(cs, cs)
        inside = U ** 2 + V ** 2 < radius ** 2
        n = int(inside.sum())
        s = h * math.sqrt(math.pi * radius ** 2 / (n * h * h))
        ci = len(self.connections)
        fils = []
        for u, v in zip(U[inside], V[inside]):
            off = e1 * u + e2 * v
            fils.append(self._add_fil(a + off, b + off, s, s, e1, ln / (sigma * s * s), ci))
        self.connections.append(Connection(n0, n1, fils, "wire", None, name))
        return ci

    def add_contact(self, n0: int, n1: int, kind: str = "contact", name: str = "") -> int:
        """Zero-impedance link (pad contact, closed switch)."""
        self.connections.append(Connection(n0, n1, [], kind, None, name))
        return len(self.connections) - 1

    def set_port(self, n_plus: int, n_minus: int, *, column: dict | None = None, name: str = "port") -> int:
        """The loop's port: a 1 V source from n_minus to n_plus. ``column`` = {p0, p1, width, thickness} adds a
        zero-resistance current column (its partial inductance is counted, e.g. a port across a vertical gap)."""
        ci = len(self.connections)
        fils = []
        if column is not None:
            fils.append(self._add_fil(column["p0"], column["p1"], column["width"], column["thickness"],
                                      column.get("wdir", [1.0, 0, 0]), 0.0, ci))
        self.connections.append(Connection(n_minus, n_plus, fils, "port", None, name))
        self.port = ci
        return ci

    # ------------------------------------------------------------------ arrays
    @property
    def n_filaments(self) -> int:
        return len(self.f_p0)

    def arrays(self) -> dict:
        return {"p0": np.array(self.f_p0).reshape(-1, 3), "p1": np.array(self.f_p1).reshape(-1, 3),
                "w": np.array(self.f_w), "t": np.array(self.f_t), "wdir": np.array(self.f_wdir).reshape(-1, 3),
                "R": np.array(self.f_R), "conn": np.array(self.f_conn, int)}


# ---------------------------------------------------------------------------------------------
# mesh (loop) basis
# ---------------------------------------------------------------------------------------------
def _find(parent: list[int], a: int) -> int:
    while parent[a] != a:
        parent[a] = parent[parent[a]]
        a = parent[a]
    return a


def _faces(model: PeecModel, conns: list[int]) -> list[dict[int, int]]:
    """Bounded faces of a planar sheet group as {connection: +-1} cycles (planar face tracing)."""
    xy = np.array(model.nodes)[:, :2]
    out_he: dict[int, list[tuple[float, int]]] = {}
    he_to: list[int] = []
    he_from: list[int] = []
    he_conn: list[tuple[int, int]] = []
    for c in conns:
        cn = model.connections[c]
        for (u, v, s) in ((cn.n0, cn.n1, 1), (cn.n1, cn.n0, -1)):
            h = len(he_to)
            he_from.append(u)
            he_to.append(v)
            he_conn.append((c, s))
            ang = math.atan2(xy[v, 1] - xy[u, 1], xy[v, 0] - xy[u, 0])
            out_he.setdefault(u, []).append((ang, h))
    pos: dict[int, int] = {}
    order: dict[int, list[int]] = {}
    for u, lst in out_he.items():
        lst.sort()
        order[u] = [h for _, h in lst]
        for k, h in enumerate(order[u]):
            pos[h] = k
    nhe = len(he_to)
    seen = np.zeros(nhe, bool)
    faces = []
    for h0 in range(nhe):
        if seen[h0]:
            continue
        cyc: dict[int, int] = {}
        area = 0.0
        h = h0
        while not seen[h]:
            seen[h] = True
            c, s = he_conn[h]
            cyc[c] = cyc.get(c, 0) + s
            u, v = he_from[h], he_to[h]
            area += xy[u, 0] * xy[v, 1] - xy[v, 0] * xy[u, 1]
            twin = h ^ 1
            lst = order[v]
            h = lst[(pos[twin] - 1) % len(lst)]
        cyc = {c: s for c, s in cyc.items() if s != 0}
        if area > 1e-30 and cyc:
            faces.append(cyc)
    return faces


def mesh_matrix(model: PeecModel) -> tuple[sp.csr_matrix, dict]:
    """Mesh incidence matrix (meshes x branches; a branch is a filament, or a zero-impedance connection)."""
    nn = len(model.nodes)
    conns = model.connections
    # branches: filaments first (index = filament index), then filament-less connections
    nb_f = model.n_filaments
    extra_branch: dict[int, int] = {}
    for ci, c in enumerate(conns):
        if not c.fils:
            extra_branch[ci] = nb_f + len(extra_branch)
    nb = nb_f + len(extra_branch)

    def rep(ci: int) -> int:
        c = conns[ci]
        return c.fils[0] if c.fils else extra_branch[ci]

    parent = list(range(nn))
    tree: set[int] = set()
    adj: dict[int, list[tuple[int, int]]] = {}
    by_group: dict[int, list[int]] = {}
    for ci, c in enumerate(conns):
        if c.group is not None:
            by_group.setdefault(c.group, []).append(ci)
    # 1. BFS forest inside each planar group
    for g, cl in by_group.items():
        gadj: dict[int, list[tuple[int, int]]] = {}
        for ci in cl:
            c = conns[ci]
            gadj.setdefault(c.n0, []).append((c.n1, ci))
            gadj.setdefault(c.n1, []).append((c.n0, ci))
        reached: set[int] = set()
        for start in gadj:
            if start in reached:
                continue
            reached.add(start)
            dq = deque([start])
            while dq:
                u = dq.popleft()
                for v, ci in gadj[u]:
                    if v not in reached:
                        reached.add(v)
                        parent[_find(parent, v)] = _find(parent, u)
                        tree.add(ci)
                        dq.append(v)
    # 2. non-group links (Kruskal); the port last and never in the tree
    others = [ci for ci, c in enumerate(conns) if c.group is None and ci != model.port]
    for ci in others:
        c = conns[ci]
        ra, rb = _find(parent, c.n0), _find(parent, c.n1)
        if ra != rb:
            parent[rb] = ra
            tree.add(ci)
    if model.port is not None:
        c = conns[model.port]
        if _find(parent, c.n0) != _find(parent, c.n1):
            raise ValueError("the loop is open: the port's two terminals are not connected through copper "
                             "inside the window (check the nets, the closed-switch shorts and the window size)")
    ncomp = len({_find(parent, i) for i in range(nn)})
    # rooted tree for paths
    for ci in tree:
        c = conns[ci]
        adj.setdefault(c.n0, []).append((c.n1, ci))
        adj.setdefault(c.n1, []).append((c.n0, ci))
    par = np.full(nn, -1)
    par_c = np.full(nn, -1)
    depth = np.zeros(nn, int)
    visited = np.zeros(nn, bool)
    for r in range(nn):
        if visited[r]:
            continue
        visited[r] = True
        dq = deque([r])
        while dq:
            u = dq.popleft()
            for v, ci in adj.get(u, []):
                if not visited[v]:
                    visited[v] = True
                    par[v], par_c[v], depth[v] = u, ci, depth[u] + 1
                    dq.append(v)

    def path(a: int, b: int) -> dict[int, int]:
        """Tree path a -> b as {connection: +-1}."""
        out: dict[int, int] = {}
        up_a, up_b = [], []
        while depth[a] > depth[b]:
            up_a.append(a)
            a = par[a]
        while depth[b] > depth[a]:
            up_b.append(b)
            b = par[b]
        while a != b:
            up_a.append(a)
            up_b.append(b)
            a, b = par[a], par[b]
        for x in up_a:              # moving from x to its parent
            c = conns[par_c[x]]
            out[par_c[x]] = out.get(par_c[x], 0) + (1 if c.n0 == x else -1)
        for x in up_b:              # moving from parent to x
            c = conns[par_c[x]]
            out[par_c[x]] = out.get(par_c[x], 0) + (1 if c.n1 == x else -1)
        return out

    meshes: list[dict[int, int]] = []           # in connection space
    for g, cl in by_group.items():
        meshes.extend(_faces(model, cl))
    port_mesh = None
    for ci, c in enumerate(conns):
        if c.group is None and ci not in tree:
            cyc = path(c.n1, c.n0)
            cyc[ci] = cyc.get(ci, 0) + 1
            if ci == model.port:
                port_mesh = len(meshes)
            meshes.append(cyc)
    rows, cols, vals = [], [], []
    for m, cyc in enumerate(meshes):
        for ci, s in cyc.items():
            if s:
                rows.append(m)
                cols.append(rep(ci))
                vals.append(float(s))
    nm = len(meshes)
    for ci, c in enumerate(conns):          # parallel filaments: f_k - f_0
        for f in c.fils[1:]:
            rows += [nm, nm]
            cols += [f, c.fils[0]]
            vals += [1.0, -1.0]
            nm += 1
    expected = nb - nn + ncomp
    if nm != expected:
        raise RuntimeError(f"PEEC mesh basis has {nm} meshes, expected {expected} (non-planar sheet group?)")
    M = sp.csr_matrix((vals, (rows, cols)), shape=(nm, nb))
    return M, {"n_meshes": nm, "n_branches": nb, "n_nodes": nn, "components": ncomp, "port_mesh": port_mesh,
               "n_extra": len(extra_branch), "extra_branch": extra_branch}


# ---------------------------------------------------------------------------------------------
# solve
# ---------------------------------------------------------------------------------------------
@dataclass
class PeecResult:
    model: PeecModel
    freqs: np.ndarray
    Z: np.ndarray                    # port impedance per frequency
    L: np.ndarray                    # loop inductance per frequency (H)
    R: np.ndarray                    # loop resistance per frequency (ohm)
    currents: np.ndarray             # (n_freq, n_filaments) filament currents for 1 A at the port
    info: dict

    def field(self, points: np.ndarray, freq_index: int = 0, *, subdivide_near: bool = True) -> np.ndarray:
        """H (A/m) at points for 1 A port current (complex phasor at AC, real at DC)."""
        a = self.model.arrays()
        I = self.currents[freq_index]
        if self.freqs[freq_index] == 0:
            I = I.real
        p0, p1 = a["p0"], a["p1"]
        if subdivide_near:
            zmin = float(np.min(np.abs(points[:, 2][:, None] - np.r_[p0[:, 2], p1[:, 2]][None, :]))) \
                if len(points) < 5000 else 0.0
            wmax = float(np.max(a["w"])) if len(a["w"]) else 0.0
            if wmax > 0 and zmin < 2.5 * wmax:
                # only filaments wider than 0.4 x the closest point distance are split across their width
                nsub = int(min(5, max(2, math.ceil(2.5 * wmax / max(zmin, 1e-9)))))
                wide = a["w"] > 0.4 * zmin
                q0, q1, qi = bs.split_across_width(p0[wide], p1[wide], a["w"][wide], a["wdir"][wide], I[wide], nsub)
                p0, p1, I = np.r_[q0, p0[~wide]], np.r_[q1, p1[~wide]], np.r_[qi, I[~wide]]
        return bs.field_of_segments(points, p0, p1, I)

    def conductor_distance(self, points: np.ndarray) -> np.ndarray:
        a = self.model.arrays()
        return bs.point_segment_distance(points, a["p0"], a["p1"])


def solve(model: PeecModel, freqs: Iterable[float] = (0.0,)) -> PeecResult:
    """Assemble and solve the PEEC model at the given frequencies (Hz; 0 = DC)."""
    t0 = time.perf_counter()
    if model.port is None:
        raise ValueError("PEEC model has no port")
    freqs = np.array(list(freqs), float)
    a = model.arrays()
    M, info = mesh_matrix(model)
    nf = model.n_filaments
    t1 = time.perf_counter()
    Lp = partial_inductance_matrix(a["p0"], a["p1"], a["w"], a["t"], a["wdir"])
    t2 = time.perf_counter()
    Mf = M[:, :nf].tocsr()
    Rm = (Mf @ sp.diags(a["R"]) @ Mf.T).toarray()
    MLp = np.asarray(Mf @ Lp)
    Lm = np.asarray((Mf @ MLp.T).T) if MLp.size else np.zeros((M.shape[0], M.shape[0]))
    Lm = 0.5 * (Lm + Lm.T)
    pm = info["port_mesh"]
    rhs = np.zeros(M.shape[0])
    rhs[pm] = 1.0
    Zs, Ls, Rs, cur = [], [], [], []
    for f in freqs:
        w = 2 * math.pi * f
        if f == 0:
            Im = sla.solve(Rm, rhs, assume_a="gen")
        else:
            Im = sla.solve(Rm + 1j * w * Lm, rhs.astype(complex), assume_a="gen")
        Iport = Im[pm]
        Ifil = np.asarray(Mf.T @ Im) / Iport
        if f == 0:
            Ifil = Ifil.real
            Rv = float(Ifil @ (a["R"] * Ifil))
            Lv = float(Ifil @ Lp @ Ifil)
            Z = complex(Rv, 0.0)
        else:
            Z = 1.0 / Iport
            Rv, Lv = Z.real, Z.imag / w
        Zs.append(Z)
        Ls.append(Lv)
        Rs.append(Rv)
        cur.append(Ifil.astype(complex))
    info.update(n_filaments=nf, t_basis_s=t1 - t0, t_lp_s=t2 - t1, t_solve_s=time.perf_counter() - t2,
                runtime_s=time.perf_counter() - t0, lp_bytes=int(Lp.nbytes))
    return PeecResult(model, freqs, np.array(Zs), np.array(Ls), np.array(Rs), np.array(cur), info)


# ---------------------------------------------------------------------------------------------
# simple builders
# ---------------------------------------------------------------------------------------------
def wire_loop(corners: Sequence[Sequence[float]], radius: float, *, sigma: float = SIGMA_CU, nsub: int = 8,
              description: str = "") -> PeecModel:
    """Closed polygonal loop of round wire (centre-line corners), port across a zero-length gap at corner 0."""
    m = PeecModel(description or f"round-wire loop, {len(corners)} segments, r = {radius * 1e3:g} mm")
    c = [np.asarray(p, float) for p in corners]
    ids = [m.add_node(p) for p in c]
    start = m.add_node(c[0])                         # the port splits corner 0
    n = len(c)
    for k in range(n):
        a = start if k == 0 else ids[k]
        b = ids[(k + 1) % n]
        m.add_wire(a, b, radius, sigma=sigma, nsub=nsub, name=f"side{k + 1}")
    m.set_port(start, ids[0])
    return m


def filament_loop(corners: Sequence[Sequence[float]], *, radius: float = 1e-5, sigma: float = SIGMA_CU,
                  description: str = "") -> PeecModel:
    """Closed polygonal loop of thin single filaments (field benchmarks: currents are uniform)."""
    m = PeecModel(description or f"filament loop, {len(corners)} segments")
    c = [np.asarray(p, float) for p in corners]
    ids = [m.add_node(p) for p in c]
    start = m.add_node(c[0])
    n = len(c)
    s = radius * math.sqrt(math.pi)
    for k in range(n):
        a = start if k == 0 else ids[k]
        b = ids[(k + 1) % n]
        m.add_bar(a, b, s, s, sigma=sigma, kind="wire", name=f"seg{k + 1}")
    m.set_port(start, ids[0])
    return m
