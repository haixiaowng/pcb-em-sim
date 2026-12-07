"""Physical constants and default material values (SI)."""
from __future__ import annotations

import math

MU0 = 4e-7 * math.pi            # H/m (the classical value; the 2019 SI value differs by 5e-10 relative)
EPS0 = 8.8541878128e-12          # F/m
C0 = 299792458.0                 # m/s
ETA0 = MU0 * C0                  # ohm, free-space wave impedance
RHO_CU = 1.72e-8                 # ohm m, annealed copper at 20 °C (IACS 1.7241e-8; 1.72e-8 is the trial value)
