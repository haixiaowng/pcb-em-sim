"""gmsh -> scikit-fem triangle meshes with named boundaries and subdomains.

Cleaned from ``mesh_from_gmsh`` of the J1 trial ``fem2d-skfem/run_fem2d.py``: the geometry is built with the
gmsh API inside a callback, graded by Distance/Threshold size fields, meshed in 2D and converted to a
:class:`skfem.MeshTri`. New here: gmsh *physical groups* become named skfem boundaries (facet indices) and
subdomains (element indices), so solvers select conductors and materials by name instead of by coordinate tests
(the trial's curved-boundary and interior-facet selection bugs cannot recur).

gmsh keeps global state, so one process meshes one model at a time; the benchmark runner parallelises with
processes, not threads.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from typing import Callable, Iterator, Sequence

import math

import numpy as np
from skfem import MeshTri


@dataclass
class SizeField:
    """Distance/Threshold refinement: size ``size_min`` within ``dist_min`` of the curves (or points), growing
    linearly to ``size_max`` at ``dist_max``."""

    size_min: float
    size_max: float
    dist_min: float
    dist_max: float
    curves: Sequence[int] = ()
    points: Sequence[int] = ()
    sampling: int = 200
    ball: tuple[float, float, float] | None = None   # (x, y, radius): size_min inside, size_max beyond
                                                      # radius + dist_max (no geometry entity needed)


@dataclass
class FemMesh:
    """A scikit-fem triangle mesh plus named boundaries (facet indices) and subdomains (element indices)."""

    mesh: MeshTri
    boundaries: dict[str, np.ndarray] = field(default_factory=dict)
    subdomains: dict[str, np.ndarray] = field(default_factory=dict)
    gmsh_version: str = ""

    @property
    def n_triangles(self) -> int:
        return int(self.mesh.t.shape[1])

    def describe(self) -> str:
        return f"gmsh {self.gmsh_version} triangles: {self.n_triangles} elements, {self.mesh.p.shape[1]} vertices"

    def element_values(self, values: dict[str, float], default: float = 1.0) -> np.ndarray:
        """Per-element array: ``values[subdomain]`` on each named subdomain, ``default`` elsewhere."""
        out = np.full(self.n_triangles, float(default))
        for name, v in values.items():
            if name in self.subdomains:
                out[self.subdomains[name]] = v
        return out

    def facet_sizes(self, facets: np.ndarray) -> np.ndarray:
        """Lengths of the given facets."""
        p = self.mesh.p[:, self.mesh.facets[:, facets]]
        return np.hypot(p[0, 0] - p[0, 1], p[1, 0] - p[1, 1])


@contextlib.contextmanager
def gmsh_session(name: str = "m") -> Iterator[object]:
    """Initialise gmsh quietly for one model and always finalise it."""
    import gmsh
    gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.add(name)
        yield gmsh
    finally:
        gmsh.finalize()


def mesh_from_gmsh(build: Callable[[], Sequence[SizeField]], *, size_max: float, algorithm: int = 6,
                   threads: int = 1, validate: bool = True) -> FemMesh:
    """Build, mesh and convert a 2D gmsh model.

    ``build()`` creates the geometry with the gmsh API (OCC or built-in kernel), synchronises, adds physical
    groups (curves = boundaries, surfaces = subdomains, named with ``setPhysicalName``) and returns the list of
    :class:`SizeField` refinements. Every surface must belong to the mesh; points not used by any triangle are
    dropped. Returns a :class:`FemMesh`.
    """
    import gmsh
    with gmsh_session() as g:
        fields_spec = list(build() or [])
        fids = []
        for sf in fields_spec:
            if sf.ball is not None:
                b = g.model.mesh.field.add("Ball")
                g.model.mesh.field.setNumber(b, "XCenter", sf.ball[0])
                g.model.mesh.field.setNumber(b, "YCenter", sf.ball[1])
                g.model.mesh.field.setNumber(b, "Radius", sf.ball[2])
                g.model.mesh.field.setNumber(b, "Thickness", sf.dist_max)
                g.model.mesh.field.setNumber(b, "VIn", sf.size_min)
                g.model.mesh.field.setNumber(b, "VOut", sf.size_max)
                fids.append(b)
                continue
            d = g.model.mesh.field.add("Distance")
            if sf.curves:
                g.model.mesh.field.setNumbers(d, "CurvesList", sorted(set(int(c) for c in sf.curves)))
                # enough samples that their spacing stays below the refinement distance on the longest curve,
                # otherwise the distance (and the size) oscillates along long edges and Delaunay makes slivers
                span = max(math.dist(bb[:2], bb[3:5]) for bb in (g.model.getBoundingBox(1, int(c)) for c in sf.curves))
                res_ = 2 * max(sf.dist_min, sf.size_min)      # every curve point within dist_min of a sample
                g.model.mesh.field.setNumber(d, "Sampling", int(min(20000, max(sf.sampling, math.ceil(span / res_)))))
            if sf.points:
                g.model.mesh.field.setNumbers(d, "PointsList", sorted(set(int(p) for p in sf.points)))
            t = g.model.mesh.field.add("Threshold")
            g.model.mesh.field.setNumber(t, "InField", d)
            g.model.mesh.field.setNumber(t, "SizeMin", sf.size_min)
            g.model.mesh.field.setNumber(t, "SizeMax", sf.size_max)
            g.model.mesh.field.setNumber(t, "DistMin", sf.dist_min)
            g.model.mesh.field.setNumber(t, "DistMax", sf.dist_max)
            fids.append(t)
        if fids:
            if len(fids) > 1:
                m = g.model.mesh.field.add("Min")
                g.model.mesh.field.setNumbers(m, "FieldsList", fids)
                fids = [m]
            g.model.mesh.field.setAsBackgroundMesh(fids[0])
        for opt in ("Mesh.MeshSizeExtendFromBoundary", "Mesh.MeshSizeFromPoints", "Mesh.MeshSizeFromCurvature"):
            g.option.setNumber(opt, 0)
        g.option.setNumber("Mesh.MeshSizeMax", size_max)
        g.option.setNumber("Mesh.Algorithm", algorithm)
        if threads > 1:
            g.option.setNumber("General.NumThreads", threads)
        g.model.mesh.generate(2)

        tags, xyz, _ = g.model.mesh.getNodes()
        idx = np.zeros(int(tags.max()) + 1, dtype=np.int64)
        idx[tags.astype(np.int64)] = np.arange(len(tags))
        pts = xyz.reshape(-1, 3)[:, :2]

        # triangles surface by surface (to know each surface's element range)
        tri_blocks, surf_range, start = [], {}, 0
        for _, stag in g.model.getEntities(2):
            etypes, _, enodes = g.model.mesh.getElements(2, stag)
            blk = [idx[n.astype(np.int64)].reshape(-1, 3) for et, n in zip(etypes, enodes) if et == 2]
            if not blk:
                continue
            b = np.vstack(blk)
            tri_blocks.append(b)
            surf_range[stag] = (start, start + len(b))
            start += len(b)
        tri = np.vstack(tri_blocks)

        # physical groups
        phys_surf: dict[str, list[int]] = {}
        phys_curve_edges: dict[str, list[np.ndarray]] = {}
        for dim, ptag in g.model.getPhysicalGroups():
            name = g.model.getPhysicalName(dim, ptag) or f"{dim}:{ptag}"
            ents = g.model.getEntitiesForPhysicalGroup(dim, ptag)
            if dim == 2:
                phys_surf.setdefault(name, []).extend(int(e) for e in ents)
            elif dim == 1:
                for e in ents:
                    etypes, _, enodes = g.model.mesh.getElements(1, int(e))
                    for et, n in zip(etypes, enodes):
                        if et == 1:
                            phys_curve_edges.setdefault(name, []).append(idx[n.astype(np.int64)].reshape(-1, 2))
        version = gmsh.__version__

    used = np.unique(tri)
    remap = -np.ones(len(pts), dtype=np.int64)
    remap[used] = np.arange(len(used))
    mesh = MeshTri(pts[used].T.copy(), remap[tri].T.copy(), validate=validate)

    # map gmsh line elements to skfem facets
    nn = mesh.p.shape[1]
    fa = np.sort(mesh.facets, axis=0)
    fkey = fa[0].astype(np.int64) * nn + fa[1]
    order = np.argsort(fkey)
    skey = fkey[order]
    boundaries = {}
    for name, blocks in phys_curve_edges.items():
        e = remap[np.vstack(blocks)]
        e = np.sort(e, axis=1)
        k = e[:, 0].astype(np.int64) * nn + e[:, 1]
        pos = np.searchsorted(skey, k)
        ok = (pos < len(skey)) & (skey[np.minimum(pos, len(skey) - 1)] == k)
        boundaries[name] = np.unique(order[pos[ok]])
    subdomains = {}
    for name, stags in phys_surf.items():
        el = [np.arange(*surf_range[s]) for s in stags if s in surf_range]
        subdomains[name] = np.concatenate(el) if el else np.zeros(0, dtype=np.int64)
    return FemMesh(mesh, boundaries, subdomains, version)


def p0(basis, values: np.ndarray):
    """Per-element constant field (DiscreteField) from one value per element, for use in forms."""
    from skfem import ElementTriP0
    return basis.with_element(ElementTriP0()).interpolate(np.asarray(values, float))
