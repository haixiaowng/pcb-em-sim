"""Mesh-convergence bookkeeping: Richardson extrapolation over refinement levels.

Every tier-1 benchmark and every analysis result solved on more than one mesh records the block returned by
:func:`richardson` in ``provenance.convergence``.
"""
from __future__ import annotations

import math
from typing import Sequence


def richardson(values: Sequence[float], scales: Sequence[float], dofs: Sequence[int] | None = None) -> dict:
    """Richardson extrapolation of a quantity computed on meshes with size factors ``scales`` (coarse -> fine).

    With three or more levels the observed order p comes from the last three; the extrapolated value is
    ``v_fine + (v_fine - v_mid) / (r^p - 1)``. If the sequence is not monotonically converging (oscillating or
    diverging differences) the finest value is kept as the estimate and the difference of the last two levels is
    the error indicator. Returns the ``provenance.convergence`` block::

        {"method", "levels": [{"scale", "value", "dofs"}], "extrapolated", "observed_order",
         "error_estimate_pct" (finest vs extrapolated, %; non-monotone: largest of the last two changes),
         "extrapolation_band_pct" (spread of the extrapolations with order p and 2p), "last_change_pct",
         "monotone"}
    """
    v = [float(x) for x in values]
    s = [float(x) for x in scales]
    levels = [{"scale": s[i], "value": v[i], **({"dofs": int(dofs[i])} if dofs else {})} for i in range(len(v))]
    out = {"method": "Richardson extrapolation over mesh-refinement levels (h ratio from the scale factors)",
           "levels": levels, "extrapolated": v[-1], "observed_order": None, "error_estimate_pct": None,
           "last_change_pct": None, "monotone": None, "extrapolation_band_pct": None}
    if len(v) >= 2 and v[-1] != 0:
        out["last_change_pct"] = 100.0 * (v[-1] - v[-2]) / abs(v[-1])
        out["error_estimate_pct"] = abs(out["last_change_pct"])
    if len(v) >= 3:
        d1, d2 = v[-2] - v[-3], v[-1] - v[-2]
        r = s[-2] / s[-1]
        q = d2 / d1 if d1 != 0 else float("nan")
        ref = abs(v[-1]) or 1.0
        swing = 100.0 * max(abs(d1), abs(d2)) / ref            # largest of the last two mesh-to-mesh changes
        if d1 != 0 and 0 < q < 1 and r > 1:
            p = math.log(1 / q) / math.log(r)
            ext = v[-1] + d2 / (r**p - 1)
            ext2 = v[-1] + d2 / (r**(2 * p) - 1)                # same data, order assumed twice as high
            out.update(extrapolated=ext, observed_order=p, monotone=True,
                       error_estimate_pct=100.0 * abs(v[-1] - ext) / abs(ext) if ext else None,
                       extrapolation_band_pct=100.0 * abs(ext - ext2) / abs(ext) if ext else None)
        else:
            # oscillating, diverging or stalled (d2 == 0) sequence: no extrapolation; the uncertainty is the
            # largest recent mesh-to-mesh change, never zero by construction
            out.update(monotone=False, error_estimate_pct=swing, extrapolation_band_pct=swing)
    return out
    return out


def relative_error_pct(value: float, reference: float) -> float:
    """Signed 100 (value - reference) / |reference|."""
    return 100.0 * (value - reference) / abs(reference) if reference else float("nan")
