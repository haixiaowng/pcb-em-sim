"""Partial inductances of straight rectangular bars and filaments (the PEEC kernel).

Formulas (SI, ``mu0 / 4 pi`` prefactor):

* **Parallel rectangular bars, exact** (Hoer & Love 1965, Ruehli 1972): the volume-averaged Neumann integral
  ``M = mu0/(4 pi S1 S2) int int dV dV' / |r - r'|`` for uniform current density. In every axis the double
  integral of a function of ``x - x'`` over two intervals is ``G(b1-a2) - G(a1-a2) - G(b1-b2) + G(a1-b2)`` with
  ``G'' = g``; :func:`_hoer_love_f` is the triple second antiderivative of ``1/r`` (``d2/dx2 d2/dy2 d2/dz2 f = 1/r``,
  checked numerically in ``tests/unit/test_peec.py``), so the bar-bar mutual is a 64-term sum. It is used for
  near pairs only: the terms grow like ``r^5`` while the result falls like ``1/r``, so far pairs lose digits.
* **Parallel filaments** (Grover): two coaxial-direction line segments at perpendicular distance ``d``:
  ``M = mu0/4pi sum (+-) [u asinh(u/d) - sqrt(u^2 + d^2)]`` over the same four corner differences. Used when the
  centre distance exceeds ``FAR_RATIO`` times the largest cross-section dimension (relative error of that pair's mutual < ~5e-4).
* **Skew filaments**: Neumann's formula ``cos(theta) mu0/4pi int int dl dl' / r`` with the inner integral in
  closed form (``asinh``) and Gauss-Legendre quadrature for the outer one.
* **Perpendicular segments** have zero partial mutual inductance.
"""
from __future__ import annotations

import math

import numpy as np

from ..constants import MU0

K = MU0 / (4 * np.pi)
#: centre distance / largest cross-section dimension above which the filament formula replaces the exact one
FAR_RATIO = 5.0
#: below this ratio the exact 64-term formula is used; between NEAR_RATIO and FAR_RATIO each bar is replaced by
#: 2-point Gauss sub-filaments across its cross-section (relative error < 6e-4 at 2, < 1e-4 from 3 on)
NEAR_RATIO = 2.0
#: beyond this ratio of centre distance to the longer bar length a pair is two point currents (l1 l2 / r):
#: relative error < (l / r)^2 / 12 = 0.13 % per pair, far pairs only (0.01 % on the MPPT loop L)
POINT_RATIO = 8.0
_SIGNS = np.array([1.0, -1.0, -1.0, 1.0])


def _hoer_love_f(x: np.ndarray, y: np.ndarray, z: np.ndarray) -> np.ndarray:
    """Triple second antiderivative of 1/r (even in every argument)."""
    x, y, z = np.abs(x), np.abs(y), np.abs(z)
    x2, y2, z2 = x * x, y * y, z * z
    r = np.sqrt(x2 + y2 + z2)
    with np.errstate(divide="ignore", invalid="ignore"):
        ryz, rxz, rxy = np.sqrt(y2 + z2), np.sqrt(x2 + z2), np.sqrt(x2 + y2)
        t1 = np.where(ryz > 0, (y2 * z2 / 4 - y2 * y2 / 24 - z2 * z2 / 24) * x * np.arcsinh(x / ryz), 0.0)
        t2 = np.where(rxz > 0, (x2 * z2 / 4 - x2 * x2 / 24 - z2 * z2 / 24) * y * np.arcsinh(y / rxz), 0.0)
        t3 = np.where(rxy > 0, (x2 * y2 / 4 - x2 * x2 / 24 - y2 * y2 / 24) * z * np.arcsinh(z / rxy), 0.0)
        t4 = (x2 * x2 + y2 * y2 + z2 * z2 - 3 * x2 * y2 - 3 * y2 * z2 - 3 * x2 * z2) * r / 60
        t5 = -x * y * z * z2 / 6 * np.arctan2(x * y, z * r)
        t6 = -x * y2 * y * z / 6 * np.arctan2(x * z, y * r)
        t7 = -x2 * x * y * z / 6 * np.arctan2(y * z, x * r)
    out = t1 + t2 + t3 + t4 + t5 + t6 + t7
    return np.where(r > 0, out, 0.0)


def _corner_diffs(a1, b1, a2, b2):
    """The four differences (b1-a2, a1-a2, b1-b2, a1-b2) stacked on a new last axis (signs +, -, -, +)."""
    return np.stack([b1 - a2, a1 - a2, b1 - b2, a1 - b2], axis=-1)


def mutual_parallel_bars(c1: np.ndarray, c2: np.ndarray, l1, l2, w1, w2, t1, t2) -> np.ndarray:
    """Exact mutual (or self) partial inductance of parallel rectangular bars, vectorised.

    Coordinates are local: axis 0 = current direction, axis 1 = width direction, axis 2 = thickness direction.
    ``c1, c2`` (..., 3) are bar centres; ``l, w, t`` the extents along the three axes.
    """
    c1, c2 = np.asarray(c1, float), np.asarray(c2, float)
    d = c2 - c1
    u = _corner_diffs(-l1 / 2, l1 / 2, d[..., 0] - l2 / 2, d[..., 0] + l2 / 2)   # (..., 4)
    v = _corner_diffs(-w1 / 2, w1 / 2, d[..., 1] - w2 / 2, d[..., 1] + w2 / 2)
    w = _corner_diffs(-t1 / 2, t1 / 2, d[..., 2] - t2 / 2, d[..., 2] + t2 / 2)
    f = _hoer_love_f(u[..., :, None, None], v[..., None, :, None], w[..., None, None, :])
    s = _SIGNS[:, None, None] * _SIGNS[None, :, None] * _SIGNS[None, None, :]
    tot = np.sum(f * s, axis=(-3, -2, -1))
    return K * tot / (np.asarray(w1) * np.asarray(t1) * np.asarray(w2) * np.asarray(t2))


def _grover_g(u: np.ndarray, d: np.ndarray) -> np.ndarray:
    au = np.abs(u)
    rho = np.sqrt(u * u + d * d)
    with np.errstate(divide="ignore", invalid="ignore"):
        # u asinh(u/d) = |u| (ln(|u| + rho) - ln d); the ln d part is added by the caller when needed
        return np.where(au > 0, au * np.log(au + rho), 0.0) - rho


def mutual_parallel_filaments(c1: np.ndarray, c2: np.ndarray, l1, l2) -> np.ndarray:
    """Mutual partial inductance of parallel line segments (Grover), local coordinates as above."""
    c1, c2 = np.asarray(c1, float), np.asarray(c2, float)
    dv = c2 - c1
    d = np.sqrt(dv[..., 1] ** 2 + dv[..., 2] ** 2)
    u = _corner_diffs(-l1 / 2, l1 / 2, dv[..., 0] - l2 / 2, dv[..., 0] + l2 / 2)
    g = _grover_g(u, d[..., None])
    tot = np.sum(g * _SIGNS, axis=-1)
    # - ln(d) sum(+- |u|): zero unless the segments overlap in length
    su = np.sum(np.abs(u) * _SIGNS, axis=-1)
    with np.errstate(divide="ignore", invalid="ignore"):
        corr = np.where(np.abs(su) > 0, -su * np.log(np.maximum(d, 1e-300)), 0.0)
    return K * (tot + corr)


def mutual_parallel_gauss2(dv: np.ndarray, l1, l2, a1, a2, b1, b2) -> np.ndarray:
    """Mid-range parallel bars: Grover filament formula between 2-point Gauss sub-filaments across the
    cross-sections (local axes 1 and 2 with extents a and b; axis 2 is only split when it is not thin)."""
    g = 0.5 / math.sqrt(3.0)
    split_b = np.maximum(b1, b2) > 0.25 * np.maximum(np.maximum(a1, a2), 1e-300)
    tot = np.zeros(len(dv))
    zero = np.zeros((len(dv), 3))
    tq = ((-g, -g), (-g, g), (g, -g), (g, g)) if np.any(split_b) else ((0.0, 0.0),)
    for s1 in (-g, g):
        for s2 in (-g, g):
            for t1, t2 in tq:
                c = dv.copy()
                c[:, 1] += s2 * a2 - s1 * a1
                c[:, 2] += np.where(split_b, t2 * b2 - t1 * b1, 0.0)
                tot += mutual_parallel_filaments(zero, c, l1, l2)
    return tot / (4.0 * len(tq))


def self_inductance_bar(l, w, t) -> np.ndarray:
    """Exact partial self-inductance of a rectangular bar (uniform current)."""
    z = np.zeros(np.broadcast(np.asarray(l), np.asarray(w), np.asarray(t)).shape + (3,))
    return mutual_parallel_bars(z, z, l, l, w, w, t, t)


def mutual_skew_filaments(p0: np.ndarray, p1: np.ndarray, q0: np.ndarray, q1: np.ndarray, n_gauss: int = 24
                          ) -> np.ndarray:
    """Neumann mutual inductance of two non-parallel straight filaments (p0->p1, q0->q1), vectorised over pairs."""
    p0, p1, q0, q1 = (np.atleast_2d(np.asarray(a, float)) for a in (p0, p1, q0, q1))
    lp = np.linalg.norm(p1 - p0, axis=-1)
    lq = np.linalg.norm(q1 - q0, axis=-1)
    ep = (p1 - p0) / lp[:, None]
    eq = (q1 - q0) / lq[:, None]
    cos = np.sum(ep * eq, axis=-1)
    xg, wg = np.polynomial.legendre.leggauss(n_gauss)
    tot = np.zeros(len(p0))
    for xi, wi in zip(xg, wg):
        P = p0 + ((xi + 1) / 2 * lp)[:, None] * ep
        a = q0 - P
        sa = np.sum(a * eq, axis=-1)
        sb = sa + lq
        h = np.linalg.norm(a - sa[:, None] * eq, axis=-1)
        h = np.maximum(h, 1e-9 * lq)
        tot += wi * lp / 2 * (np.arcsinh(sb / h) - np.arcsinh(sa / h))
    return K * cos * tot


def partial_inductance_matrix(p0: np.ndarray, p1: np.ndarray, width: np.ndarray, thick: np.ndarray,
                              wdir: np.ndarray, *, far_ratio: float = FAR_RATIO, near_ratio: float = NEAR_RATIO,
                              point_ratio: float | None = POINT_RATIO, chunk: int = 2_000_000) -> np.ndarray:
    """Dense partial inductance matrix of straight rectangular filaments.

    ``p0, p1`` (N, 3) centre-line end points; ``width`` along ``wdir`` (N, 3, unit, perpendicular to the axis);
    thickness along ``axis x wdir``. Parallel pairs: exact bar formula when near, Grover filament formula when the
    centre distance exceeds ``far_ratio`` x the largest cross-section dimension; perpendicular pairs: 0; other
    pairs: Neumann quadrature of the centre lines.
    """
    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    n = len(p0)
    L = np.zeros((n, n))
    if n == 0:
        return L
    length = np.linalg.norm(p1 - p0, axis=1)
    axis = (p1 - p0) / length[:, None]
    wdir = np.asarray(wdir, float)
    tdir = np.cross(axis, wdir)
    centre = (p0 + p1) / 2
    width, thick = np.asarray(width, float), np.asarray(thick, float)
    smax = np.maximum(width, thick)
    # group by axis direction (up to sign): parallel pairs share a group
    key = np.round(np.where((axis[:, [0]] < -1e-12) | ((np.abs(axis[:, [0]]) <= 1e-12) & (axis[:, [1]] < -1e-12))
                            | ((np.abs(axis[:, [0]]) <= 1e-12) & (np.abs(axis[:, [1]]) <= 1e-12) & (axis[:, [2]] < 0)),
                            -axis, axis), 9)
    groups: dict[tuple, list[int]] = {}
    for i, k in enumerate(map(tuple, key)):
        groups.setdefault(k, []).append(i)
    gkeys = list(groups)
    gidx = [np.array(groups[k]) for k in gkeys]
    for gi, idx in enumerate(gidx):
        e0 = np.array(gkeys[gi])
        sgn = np.sign(axis[idx] @ e0)                     # +1 / -1: orientation relative to the group axis
        # local frame of the group: axis e0, e1/e2 any orthonormal completion (cross-section offsets are in it)
        tmp = np.array([1.0, 0, 0]) if abs(e0[0]) < 0.9 else np.array([0, 1.0, 0])
        e1 = np.cross(e0, tmp)
        e1 /= np.linalg.norm(e1)
        e2 = np.cross(e0, e1)
        loc = np.column_stack([centre[idx] @ e0, centre[idx] @ e1, centre[idx] @ e2])
        # widths/thicknesses along e1/e2: filaments are rectangular in their own (wdir, tdir) frame; when that
        # frame is aligned with e1/e2 (Manhattan geometry) the exact formula applies directly, otherwise the
        # cross-section is mapped to an equal-area box aligned with e1/e2 (only affects near, rotated pairs)
        wd = wdir[idx]
        c1 = np.abs(wd @ e1)
        aligned1 = c1 > 0.999
        aligned2 = np.abs(wd @ e2) > 0.999
        we1 = np.where(aligned1, width[idx], np.where(aligned2, thick[idx], np.sqrt(width[idx] * thick[idx])))
        we2 = np.where(aligned1, thick[idx], np.where(aligned2, width[idx], np.sqrt(width[idx] * thick[idx])))
        m = len(idx)
        ln = length[idx]
        sm = smax[idx]
        rows = np.arange(m)
        step = max(1, chunk // max(m, 1))
        for a in range(0, m, step):
            ra = rows[a:a + step]
            # symmetric matrix: only columns j >= first row of the chunk are computed, then mirrored
            cols = np.arange(a, m)
            dv = loc[None, cols, :] - loc[ra, None, :]           # (ra, m - a, 3)
            dist = np.linalg.norm(dv, axis=-1)
            smp = np.maximum(sm[ra, None], sm[None, cols])
            far = dist > far_ratio * smp
            mid = ~far & (dist > near_ratio * smp)
            blk = np.zeros((len(ra), len(cols)))
            pt = None
            if point_ratio:
                # point currents: mu0/(4 pi) l1 l2 / r beyond point_ratio x the longer bar (error < (l/r)^2/12)
                pt = far & (dist > point_ratio * np.maximum(ln[ra, None], ln[None, cols]))
                if pt.any():
                    blk[pt] = K * (ln[ra, None] * ln[None, cols])[pt] / dist[pt]
                    far &= ~pt
            if far.any():
                ii, jj = np.nonzero(far)
                blk[ii, jj] = mutual_parallel_filaments(np.zeros((len(ii), 3)), dv[ii, jj], ln[ra][ii], ln[cols][jj])
            if mid.any():
                ii, jj = np.nonzero(mid)
                blk[ii, jj] = mutual_parallel_gauss2(dv[ii, jj], ln[ra][ii], ln[cols][jj], we1[ra][ii], we1[cols][jj],
                                                     we2[ra][ii], we2[cols][jj])
            near = ~far & ~mid if pt is None else ~far & ~mid & ~pt
            if near.any():
                ii, jj = np.nonzero(near)
                blk[ii, jj] = mutual_parallel_bars(np.zeros((len(ii), 3)), dv[ii, jj], ln[ra][ii], ln[cols][jj],
                                                   we1[ra][ii], we1[cols][jj], we2[ra][ii], we2[cols][jj])
            blk *= sgn[ra, None] * sgn[None, cols]
            L[np.ix_(idx[ra], idx[cols])] = blk
            L[np.ix_(idx[cols], idx[ra])] = blk.T
    # non-parallel, non-perpendicular pairs between groups
    for a in range(len(gkeys)):
        for b in range(a + 1, len(gkeys)):
            c = abs(float(np.dot(gkeys[a], gkeys[b])))
            if c < 1e-9:
                continue
            ia, ib = gidx[a], gidx[b]
            II, JJ = np.meshgrid(ia, ib, indexing="ij")
            I, J = II.ravel(), JJ.ravel()
            vals = np.empty(len(I))
            for s in range(0, len(I), 200_000):
                sl = slice(s, s + 200_000)
                vals[sl] = mutual_skew_filaments(p0[I[sl]], p1[I[sl]], p0[J[sl]], p1[J[sl]])
            L[I, J] = vals
            L[J, I] = vals
    return L
