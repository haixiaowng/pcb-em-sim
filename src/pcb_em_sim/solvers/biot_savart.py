"""Biot-Savart near-field H from straight current filaments (tier 1; the field part of the PEEC engine).

The field of a straight segment from ``p0`` to ``p1`` carrying current ``I`` (A) at point ``r`` is exact:
``H = I / (4 pi) (r1 x r2) (|r1| + |r2|) / (|r1| |r2| (|r1| |r2| + r1 . r2))`` with ``r1 = r - p0``,
``r2 = r - p1``. Wide sheet filaments are split into sub-lines across their width when a point lies closer
than ~2 widths (the strip field is then reproduced to < 0.5 %).

Field-map CSV (interfaces.md section 5): header ``x,y,z,Hx,Hy,Hz`` (SI, A/m), one row per grid point; AC maps
add ``Hx_im,Hy_im,Hz_im`` (the phasor's imaginary part, port current 1 A at phase 0).
"""
from __future__ import annotations

import csv
from pathlib import Path
from typing import Sequence

import numpy as np


def segment_kernel(points: np.ndarray, p0: np.ndarray, p1: np.ndarray) -> np.ndarray:
    """(P, S, 3) field per unit current of S segments at P points."""
    ax, ay, az = (points[:, None, k] - p0[None, :, k] for k in range(3))
    bx, by, bz = (points[:, None, k] - p1[None, :, k] for k in range(3))
    n1 = np.sqrt(ax * ax + ay * ay + az * az)
    n2 = np.sqrt(bx * bx + by * by + bz * bz)
    nn = n1 * n2
    den = nn * (nn + ax * bx + ay * by + az * bz)
    with np.errstate(divide="ignore", invalid="ignore"):
        fac = np.where(den > 1e-30 * np.maximum(nn, 1e-300) ** 2, (n1 + n2) / den, 0.0) / (4 * np.pi)
    return np.stack([(ay * bz - az * by) * fac, (az * bx - ax * bz) * fac, (ax * by - ay * bx) * fac], axis=-1)


def field_of_segments(points: np.ndarray, p0: np.ndarray, p1: np.ndarray, current: np.ndarray,
                      chunk: int = 4_000_000) -> np.ndarray:
    """H (P, 3), complex if ``current`` is complex, of segments ``p0 -> p1`` carrying ``current``."""
    points = np.atleast_2d(np.asarray(points, float))
    p0, p1 = np.asarray(p0, float), np.asarray(p1, float)
    current = np.asarray(current)
    out = np.zeros((len(points), 3), dtype=np.result_type(current.dtype, float))
    step = max(1, chunk // max(len(p0), 1))
    for a in range(0, len(points), step):
        k = segment_kernel(points[a:a + step], p0, p1)
        out[a:a + step] = np.einsum("psk,s->pk", k, current)
    return out


def split_across_width(p0, p1, width, wdir, current, nsub: int):
    """Replace each filament by ``nsub`` parallel sub-lines spread over its width (Gauss-like midpoints)."""
    if nsub <= 1:
        return p0, p1, current
    offs = ((np.arange(nsub) + 0.5) / nsub - 0.5)
    q0 = (p0[:, None, :] + offs[None, :, None] * (width[:, None, None] * wdir[:, None, :])).reshape(-1, 3)
    q1 = (p1[:, None, :] + offs[None, :, None] * (width[:, None, None] * wdir[:, None, :])).reshape(-1, 3)
    return q0, q1, np.repeat(current / nsub, nsub)


def point_segment_distance(points: np.ndarray, p0: np.ndarray, p1: np.ndarray, chunk: int = 4_000_000) -> np.ndarray:
    """Minimum distance from each point to a set of segments."""
    points = np.atleast_2d(points)
    d = p1 - p0
    dd = np.maximum(np.sum(d * d, axis=1), 1e-300)
    out = np.empty(len(points))
    step = max(1, chunk // max(len(p0), 1))
    for a in range(0, len(points), step):
        P = points[a:a + step]
        t = np.clip(np.einsum("psk,sk->ps", P[:, None, :] - p0[None], d) / dd, 0, 1)
        q = p0[None] + t[..., None] * d[None]
        out[a:a + step] = np.min(np.linalg.norm(P[:, None, :] - q, axis=-1), axis=1)
    return out


def grid(x: Sequence[float], y: Sequence[float], z: float, n: Sequence[int] = (41, 41)) -> np.ndarray:
    """Row-major grid points (y outer, x inner) on the plane z."""
    xs = np.linspace(x[0], x[1], n[0])
    ys = np.linspace(y[0], y[1], n[1])
    X, Y = np.meshgrid(xs, ys)
    return np.column_stack([X.ravel(), Y.ravel(), np.full(X.size, float(z))])


def write_map_csv(path: str | Path, points: np.ndarray, H: np.ndarray) -> Path:
    """Write the field-map CSV (``x,y,z,Hx,Hy,Hz`` [+ imaginary parts for AC phasors])."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    cplx = np.iscomplexobj(H) and np.any(np.abs(np.imag(H)) > 0)
    with p.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["x", "y", "z", "Hx", "Hy", "Hz"] + (["Hx_im", "Hy_im", "Hz_im"] if cplx else []))
        for pt, h in zip(points, H):
            row = [f"{v:.9g}" for v in pt] + [f"{v:.9g}" for v in np.real(h)]
            if cplx:
                row += [f"{v:.9g}" for v in np.imag(h)]
            w.writerow(row)
    return p


def polygon_field(corners: Sequence[Sequence[float]], current: float, points: np.ndarray) -> np.ndarray:
    """Field of a closed polygonal filament (exact Biot-Savart), e.g. as an independent check."""
    c = np.asarray(corners, float)
    return field_of_segments(points, c, np.roll(c, -1, axis=0), np.full(len(c), float(current)))
