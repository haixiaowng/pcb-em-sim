"""DC IR drop on copper sheets (2.5D: in-plane conduction, sheet resistance rho/t) with scikit-fem P1/P2.

B11  via in a plane: annulus a = 0.15 mm (via barrel), b = 10 mm (outer rim held at 0 V), 35 um Cu
     -> R = rho ln(b/a) / (2 pi t), exact.  Convergence over 3 meshes.
B13  board-scale timing: a 100 x 100 mm plane with 64 via holes (0.3 mm), a 2 x 2 mm source pad at 1 V and 16
     sink vias at 0 V, mesh h = 0.4 / 0.2 mm -> DOFs and wall-clock, to size the whole-board DC tier
     (4 layers = 4 such solves coupled through vias; estimate given in the report).

B14  coupled 4-layer 100 x 100 mm board (one net on all layers, 35/17.5/17.5/35 um), 50 plated vias linking the
     layers through their barrel resistance, VRM pad on L1 at 0 V, four 2.5 A loads on L4: one coupled sparse solve.

Run:  python run_dc_sheet.py              -> results_dc_sheet.json  (B11, B13)
      python run_dc_sheet.py --board4 [h_mm ...]   -> results_dc_board4.json  (B14; default h 0.8 0.4 0.2 mm)
"""
import json
import math
import sys
import time
from pathlib import Path

import gmsh
import numpy as np
from skfem import Basis, BilinearForm, ElementTriP1, ElementTriP2, asm, condense, solve
from skfem.helpers import dot, grad

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import benchmarks as B  # noqa: E402
from run_fem2d import mesh_from_gmsh  # noqa: E402

HERE = Path(__file__).resolve().parent
occ = lambda: gmsh.model.occ  # noqa: E731


def annulus(scale, elem=ElementTriP2):
    a, b, t, rho = B.ANNULUS["a"], B.ANNULUS["b"], B.ANNULUS["t"], B.ANNULUS["rho"]

    def build():
        o = occ().addDisk(0, 0, 0, b, b)
        i = occ().addDisk(0, 0, 0, a, a)
        occ().cut([(2, o)], [(2, i)])
        occ().synchronize()

    t0 = time.perf_counter()
    m = mesh_from_gmsh(build, [(-a * 1.1, -a * 1.1, -1, a * 1.1, a * 1.1, 1)], lc_min=a / 8 * scale, lc_max=b / 10 * scale,
                       dmin=a / 2, dmax=b / 2)
    basis = Basis(m, elem())
    K = asm(BilinearForm(lambda u, v, w: (t / rho) * dot(grad(u), grad(v))), basis)
    u = basis.zeros()
    inner = basis.get_dofs(m.facets_satisfying(lambda x: np.hypot(x[0], x[1]) < a * 1.01, boundaries_only=True)).all()
    outer = basis.get_dofs(m.facets_satisfying(lambda x: np.hypot(x[0], x[1]) > b * 0.98, boundaries_only=True)).all()
    u[inner] = 1.0
    u = solve(*condense(K, x=u, D=np.concatenate([inner, outer])))
    P = float(u @ (K @ u))          # power at 1 V = V^2 / R
    return 1.0 / P, basis.N, time.perf_counter() - t0


def board_plane(h):
    L, t, rho = 0.1, 35e-6, B.RHO_CU
    vias = [((i + 0.5) * L / 8 - L / 2, (j + 0.5) * L / 8 - L / 2) for i in range(8) for j in range(8)]

    def build():
        s = occ().addRectangle(-L / 2, -L / 2, 0, L, L)
        holes = [(2, occ().addDisk(x, y, 0, 0.15e-3, 0.15e-3)) for x, y in vias]
        pad = occ().addRectangle(-1e-3 + 0.003, -1e-3 + 0.003, 0, 2e-3, 2e-3)
        occ().cut([(2, s)], holes)
        occ().fragment(occ().getEntities(2), [(2, pad)])
        occ().synchronize()

    t0 = time.perf_counter()
    m = mesh_from_gmsh(build, [(-1e-3 + 0.003 - 1e-5, -1e-3 + 0.003 - 1e-5, -1, 1e-3 + 0.003 + 1e-5, 1e-3 + 0.003 + 1e-5, 1)],
                       lc_min=h / 2, lc_max=h, dmin=0.5e-3, dmax=3e-3)
    t_mesh = time.perf_counter() - t0
    basis = Basis(m, ElementTriP1())
    K = asm(BilinearForm(lambda u, v, w: (t / rho) * dot(grad(u), grad(v))), basis)
    u = basis.zeros()
    padd = basis.get_dofs(m.facets_satisfying(lambda x: (np.abs(x[0] - 0.003) <= 1e-3 + 1e-9) & (np.abs(x[1] - 0.003) <= 1e-3 + 1e-9))).all()
    sinks = vias[::4]
    sinkd = basis.get_dofs(m.facets_satisfying(
        lambda x: np.min([np.hypot(x[0] - sx, x[1] - sy) for sx, sy in sinks], axis=0) < 0.16e-3)).all()
    u[padd] = 1.0
    t1 = time.perf_counter()
    u = solve(*condense(K, x=u, D=np.concatenate([padd, sinkd])))
    t_solve = time.perf_counter() - t1
    return dict(h_mm=h * 1e3, ndofs=int(basis.N), t_mesh_s=t_mesh, t_solve_s=t_solve, runtime_s=time.perf_counter() - t0,
                R_pad_to_sinks_mohm=1e3 / float(u @ (K @ u)))


# ---------------- B14: coupled 4-layer board, 50 via links ----------------
BOARD4 = dict(
    L=0.1, t=(35e-6, 17.5e-6, 17.5e-6, 35e-6),          # 1 oz outer, 0.5 oz inner layers (all on the same net)
    gaps=(0.2e-3, 1.2e-3, 0.2e-3),                       # L1-L2, L2-L3, L3-L4 dielectric thickness (1.6 mm board)
    drill=0.3e-3, plating=25e-6,
    vias=[(-33e-3 + 11e-3 * i, -33e-3 + 11e-3 * j) for i in range(7) for j in range(7)] + [(40e-3, 33e-3)],   # 50
    vrm=((-40e-3, -40e-3), 4e-3),                        # source pad on L1 held at 0 V (reference)
    loads=[((40e-3, 40e-3), 3e-3), ((40e-3, -5e-3), 3e-3), ((-5e-3, 40e-3), 3e-3), ((5.5e-3, 5.5e-3), 3e-3)],  # on L4
    I_load=2.5,                                          # A per load, 10 A total
)


def board4(h):
    """4 copper layers of the same net sharing one P1 mesh; via barrels tie the hole rims of each layer to one node per
    layer, consecutive layer nodes are joined by the barrel resistance; pads are equipotential (one DOF each).
    The VRM pad on L1 is the 0 V reference; each load pad on L4 sinks I_load. Output: load-pad IR drops."""
    import scipy.sparse as sp
    from scipy.sparse.linalg import spsolve
    P = BOARD4
    L, rho, r = P["L"], B.RHO_CU, P["drill"] / 2
    pads = [P["vrm"]] + P["loads"]

    def build():
        s = occ().addRectangle(-L / 2, -L / 2, 0, L, L)
        holes = [(2, occ().addDisk(x, y, 0, r, r)) for x, y in P["vias"]]
        occ().cut([(2, s)], holes)
        sq = [(2, occ().addRectangle(cx - a / 2, cy - a / 2, 0, a, a)) for (cx, cy), a in pads]
        occ().fragment(occ().getEntities(2), sq)
        occ().synchronize()

    boxes = [(x - 2 * r, y - 2 * r, -1, x + 2 * r, y + 2 * r, 1) for x, y in P["vias"]]
    boxes += [(cx - a / 2 - 1e-5, cy - a / 2 - 1e-5, -1, cx + a / 2 + 1e-5, cy + a / 2 + 1e-5, 1) for (cx, cy), a in pads]
    t0 = time.perf_counter()
    m = mesh_from_gmsh(build, boxes, lc_min=h / 2, lc_max=h, dmin=0.5e-3, dmax=3e-3)
    t_mesh = time.perf_counter() - t0

    t1 = time.perf_counter()
    basis = Basis(m, ElementTriP1())
    K1 = asm(BilinearForm(lambda u, v, w: dot(grad(u), grad(v))), basis).tocsr()
    N = basis.N
    nl = len(P["t"])
    Kfull = sp.block_diag([K1 * (t / rho) for t in P["t"]], format="csr")
    # equipotential groups -> one DOF each (prolongation P: reduced -> full)
    rep = np.arange(nl * N)
    via_rep = np.zeros((nl, len(P["vias"])), dtype=np.int64)
    for v, (x, y) in enumerate(P["vias"]):
        rim = basis.get_dofs(m.facets_satisfying(lambda X, x=x, y=y: np.hypot(X[0] - x, X[1] - y) < r * 1.05)).all()
        assert len(rim) > 4, f"via {v}: no rim nodes"
        for l in range(nl):
            rep[l * N + rim] = l * N + rim[0]
            via_rep[l, v] = l * N + rim[0]

    def pad_nodes(c, a):
        return np.flatnonzero((np.abs(m.p[0] - c[0]) <= a / 2 + 1e-9) & (np.abs(m.p[1] - c[1]) <= a / 2 + 1e-9))

    vrm_nodes = pad_nodes(*P["vrm"])
    rep[vrm_nodes] = vrm_nodes[0]                                   # layer 1
    load_rep = []
    for c, a in P["loads"]:
        nd = pad_nodes(c, a) + (nl - 1) * N                          # layer 4
        rep[nd] = nd[0]
        load_rep.append(nd[0])
    uniq, red = np.unique(rep, return_inverse=True)
    Pm = sp.csr_matrix((np.ones(nl * N), (np.arange(nl * N), red)), shape=(nl * N, len(uniq)))
    Kr = (Pm.T @ Kfull @ Pm).tolil()
    area = math.pi * (r ** 2 - (r - P["plating"]) ** 2)
    for v in range(len(P["vias"])):
        for l in range(nl - 1):
            g = area / (rho * P["gaps"][l])
            i, j = red[via_rep[l, v]], red[via_rep[l + 1, v]]
            Kr[i, i] += g
            Kr[j, j] += g
            Kr[i, j] -= g
            Kr[j, i] -= g
    Kr = Kr.tocsr()
    f = np.zeros(len(uniq))
    for d in load_rep:
        f[red[d]] -= P["I_load"]
    D = np.array([red[vrm_nodes[0]]])
    free = np.setdiff1d(np.arange(len(uniq)), D)
    t_asm = time.perf_counter() - t1
    t2 = time.perf_counter()
    u = np.zeros(len(uniq))
    u[free] = spsolve(Kr[free][:, free].tocsc(), f[free])
    t_solve = time.perf_counter() - t2
    drops = [float(-u[red[d]]) * 1e3 for d in load_rep]
    ufull = Pm @ u
    layer_max = [float(-ufull[l * N:(l + 1) * N].min()) * 1e3 for l in range(nl)]
    # current balance check: current delivered by the VRM node equals the total load current
    I_vrm = float((Kr @ u)[D[0]])
    return dict(h_mm=h * 1e3, nodes_per_layer=int(N), ndofs_total=int(len(uniq)), n_vias=len(P["vias"]), n_layers=nl,
                load_drop_mV=drops, layer_max_drop_mV=layer_max, I_vrm_A=I_vrm,
                t_mesh_s=t_mesh, t_assemble_s=t_asm, t_solve_s=t_solve, runtime_s=time.perf_counter() - t0)


def main():
    if "--board4" in sys.argv:
        hs = [float(x) * 1e-3 for x in sys.argv[2:]] or [0.8e-3, 0.4e-3, 0.2e-3]
        runs = []
        for h in hs:
            r = board4(h)
            runs.append(r)
            print(json.dumps(r), flush=True)
        (HERE / "results_dc_board4.json").write_text(json.dumps(dict(
            model={k: v for k, v in BOARD4.items()}, solver="scikit-fem P1 + scipy SuperLU (spsolve)", runs=runs), indent=1))
        return
    ref = B.references()["annulus_R"][0]
    conv = []
    for s in (2.0, 1.0, 0.5):
        R, n, dt = annulus(s)
        conv.append(dict(scale=s, ndofs=int(n), R=R, err_pct=100 * (R / ref - 1), runtime_s=dt))
        print(conv[-1], flush=True)
    boards = []
    for h in (0.4e-3, 0.2e-3):
        r = board_plane(h)
        boards.append(r)
        print(r, flush=True)
    (HERE / "results_dc_sheet.json").write_text(json.dumps(dict(reference_R=ref, annulus=conv, board_plane=boards), indent=1))


if __name__ == "__main__":
    main()
