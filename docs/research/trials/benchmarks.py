"""Shared benchmark definitions, exact/analytic references and closed-form baselines.

Every trial imports this file so all candidates simulate *the same* geometry.
Units: SI unless the name says otherwise (mm values are converted explicitly).
References and their stated accuracy:
  - Cohn 1954 exact conformal-map stripline (t=0): exact.
  - Hammerstad & Jensen 1980 microstrip (t=0): Z0(air) < 0.03 %, eps_eff < 0.2 % (authors' claim).
  - Two parallel cylinders: exact image-line-charge solution.
  - Circular loop on-axis H, rectangular-loop Biot-Savart: exact for a filament.
  - Rectangular / circular loop L of round wire: thin-wire partial-inductance (Grover/Rosa/Ruehli) formulas;
    error O(r/side) at corners, < ~1 % for the geometries here.
  - Round-wire Rac/Rdc: exact Bessel-function solution (isolated straight wire).
  - DC: R = rho L / A, annular sheet R = rho ln(b/a) / (2 pi t): exact.
"""
import math
import numpy as np
from scipy.special import ellipk, jv

MU0 = 4e-7 * math.pi
EPS0 = 8.8541878128e-12
C0 = 299792458.0
ETA0 = MU0 * C0
RHO_CU = 1.72e-8

# ---------------- benchmark geometries (same for every candidate) ----------------
MSTRIP = dict(w=3.0e-3, h=1.6e-3, t=35e-6, er=4.4)          # B1
MSTRIP_T0 = dict(w=3.0e-3, h=1.6e-3, t=0.0, er=4.4)         # B1b (HJ is a high-accuracy reference)
SLINE = dict(w=0.5e-3, b=1.0e-3, t=0.0, er=4.4)             # B2
CPL = dict(w=3.0e-3, s=0.2e-3, h=1.6e-3, t=0.0, er=4.4)     # B10 coupled microstrip
RLOOP = dict(a=20e-3, b=10e-3, r=0.25e-3)                   # B4 rectangular loop of round wire
CLOOP = dict(R=10e-3, r=0.25e-3)                            # B4b circular loop of round wire
TWOWIRE = dict(a=0.5e-3, D=3.0e-3, V=1000.0)                # B5
HAXIS = dict(R=10e-3, z=5e-3, I=1.0)                        # B6
HRECT = dict(a=20e-3, b=10e-3, z=5e-3, I=1.0)               # B7
TRACE = dict(w=0.25e-3, t=35e-6, L=0.1, rho=RHO_CU)         # B8
WIRE_AC = dict(d=1.0e-3, f=1e6, rho=RHO_CU)                 # B9
ANNULUS = dict(a=0.15e-3, b=10e-3, t=35e-6, rho=RHO_CU)     # B11 via in plane


# ---------------- closed-form microstrip models ----------------
def hj_z01(u):
    f = 6 + (2 * math.pi - 6) * math.exp(-(30.666 / u) ** 0.7528)
    return ETA0 / (2 * math.pi) * math.log(f / u + math.sqrt(1 + (2 / u) ** 2))


def hj_eeff(u, er):
    a = 1 + math.log((u**4 + (u / 52) ** 2) / (u**4 + 0.432)) / 49 + math.log(1 + (u / 18.1) ** 3) / 18.7
    b = 0.564 * ((er - 0.9) / (er + 3)) ** 0.053
    return (er + 1) / 2 + (er - 1) / 2 * (1 + 10 / u) ** (-a * b)


def hammerstad_jensen(w, h, t, er):
    """Hammerstad & Jensen 1980, incl. their strip-thickness correction. Returns (Z0, eps_eff)."""
    u = w / h
    if t > 0:
        tn = t / h
        du1 = tn / math.pi * math.log(1 + 4 * math.e / (tn / math.tanh(math.sqrt(6.517 * u)) ** 2))
        dur = 0.5 * (1 + 1 / math.cosh(math.sqrt(er - 1))) * du1
        u1, ur = u + du1, u + dur
        ee = hj_eeff(ur, er) * (hj_z01(u1) / hj_z01(ur)) ** 2
        z0 = hj_z01(ur) / math.sqrt(hj_eeff(ur, er))
        return z0, ee
    ee = hj_eeff(u, er)
    return hj_z01(u) / math.sqrt(ee), ee


def ipc2141_microstrip(w, h, t, er):
    """IPC-2141 (A) surface microstrip; stated valid 0.1 < w/h < 2, 1 < er < 15."""
    return 87 / math.sqrt(er + 1.41) * math.log(5.98 * h / (0.8 * w + t))


def wheeler_1977_microstrip(w, h, t, er):
    """Wheeler 1977 (as given by Wadell, Transmission Line Design Handbook, eq. 3.2.2.x), incl. thickness."""
    weff = w + t * (1 + 1 / er) / (2 * math.pi) * math.log(4 * math.e / math.sqrt((t / h) ** 2 + (1 / math.pi / (w / t + 1.1)) ** 2)) if t > 0 else w
    k = (14 + 8 / er) / 11 * 4 * h / weff
    return 42.4 / math.sqrt(er + 1) * math.log(1 + 4 * h / weff * (k + math.sqrt(k**2 + (1 + 1 / er) / 2 * math.pi**2)))


# ---------------- stripline ----------------
def cohn_stripline(w, b, er):
    """Exact (t=0) symmetric stripline, Cohn 1954: Z0 = 30 pi / sqrt(er) * K(k)/K(k'), k = sech(pi w / 2b)."""
    k = 1 / math.cosh(math.pi * w / (2 * b))
    kp = math.tanh(math.pi * w / (2 * b))
    return 30 * math.pi / math.sqrt(er) * ellipk(k**2) / ellipk(kp**2)   # scipy ellipk takes m = k^2


def ipc2141_stripline(w, b, t, er):
    return 60 / math.sqrt(er) * math.log(1.9 * b / (0.8 * w + t))


# ---------------- inductance (thin-wire partial inductance, Ruehli/Grover) ----------------
def lp_wire(l, r):
    """Partial self-inductance of a straight round wire, surface current (HF), exact for a tube."""
    return MU0 / (2 * math.pi) * (l * math.log((l + math.hypot(l, r)) / r) - math.hypot(l, r) + r)


def m_par(l, d):
    """Mutual partial inductance of two parallel filaments of equal length l facing each other at distance d."""
    return MU0 / (2 * math.pi) * (l * math.asinh(l / d) - math.hypot(l, d) + d)


def rect_loop_L(a, b, r, dc=False):
    L = 2 * lp_wire(a, r) + 2 * lp_wire(b, r) - 2 * m_par(a, b) - 2 * m_par(b, a)
    if dc:
        L += MU0 / (8 * math.pi) * 2 * (a + b)   # internal inductance mu0/(8 pi) per metre
    return L


def circ_loop_L(R, r, dc=False):
    """Circular ring of round wire, R >> r: mu0 R (ln(8R/r) - 2) HF, - 1.75 DC."""
    return MU0 * R * (math.log(8 * R / r) - (1.75 if dc else 2.0))


# ---------------- fields ----------------
def two_wire_emax(a, D, V):
    s = D / 2
    d = math.sqrt(s**2 - a**2)
    x = s - a
    return V / (2 * math.acosh(s / a)) * 2 * d / (d**2 - x**2)


def loop_axis_H(R, z, I):
    return I * R**2 / (2 * (R**2 + z**2) ** 1.5)


def rect_center_H(a, b, z, I):
    A, B = a / 2, b / 2
    Hz = 0.0
    for half_len, dist in ((A, B), (B, A)):
        rho2 = dist**2 + z**2
        Hz += 2 * I / (4 * math.pi) * (2 * half_len / (rho2 * math.sqrt(half_len**2 + rho2))) * dist
    return Hz


def biot_savart_polyline(pts, I, obs, nsub=1):
    """Exact Biot-Savart for straight segments (closed polyline pts, Nx3), H vector at obs (3,)."""
    H = np.zeros(3)
    P = np.asarray(pts, float)
    for i in range(len(P)):
        p1, p2 = P[i], P[(i + 1) % len(P)]
        r1, r2 = obs - p1, obs - p2
        n1, n2 = np.linalg.norm(r1), np.linalg.norm(r2)
        cr = np.cross(r1, r2)
        den = n1 * n2 * (n1 * n2 + np.dot(r1, r2))
        if den > 0:
            H += I / (4 * math.pi) * cr * (n1 + n2) / den
    return H


# ---------------- resistance ----------------
def trace_rdc(w, t, L, rho):
    return rho * L / (w * t)


def wire_rac_ratio(d, f, rho):
    a = d / 2
    delta = math.sqrt(rho / (math.pi * f * MU0))
    k = (1 - 1j) / delta
    z = (k * a / 2) * jv(0, k * a) / jv(1, k * a)
    return z.real, delta


def annulus_r(a, b, t, rho):
    return rho * math.log(b / a) / (2 * math.pi * t)


def references():
    """Return dict name -> (value, unit, source string)."""
    zr = {}
    z0t0, ee0 = hammerstad_jensen(**MSTRIP_T0)
    zr["microstrip_t0_Z0"] = (z0t0, "ohm", "Hammerstad & Jensen 1980 closed form, t=0, stated accuracy Z0(air)<0.03 %, eps_eff<0.2 % [S HJ]")
    zr["microstrip_t0_eeff"] = (ee0, "-", "Hammerstad & Jensen 1980, t=0, stated accuracy <0.2 %")
    zr["stripline_Z0"] = (cohn_stripline(SLINE["w"], SLINE["b"], SLINE["er"]), "ohm", "Cohn 1954 exact conformal mapping (t=0)")
    zr["rect_loop_L_hf"] = (rect_loop_L(**RLOOP), "H", "thin-wire partial inductance (Ruehli 1972 / Grover), surface current; error O(r/side) < ~1 %")
    zr["rect_loop_L_dc"] = (rect_loop_L(**RLOOP, dc=True), "H", "as above + internal inductance mu0/8pi per m (uniform DC current)")
    zr["circ_loop_L_hf"] = (circ_loop_L(**CLOOP), "H", "Rosa/Maxwell ring formula mu0 R (ln 8R/r - 2), error O((r/R)^2)")
    zr["circ_loop_L_dc"] = (circ_loop_L(**CLOOP, dc=True), "H", "ring formula mu0 R (ln 8R/r - 7/4), DC")
    zr["two_wire_Emax"] = (two_wire_emax(**TWOWIRE), "V/m", "exact image line-charge solution, two parallel cylinders")
    zr["loop_axis_H"] = (loop_axis_H(**HAXIS), "A/m", "exact Biot-Savart, circular filament on axis")
    zr["rect_center_H"] = (rect_center_H(**HRECT), "A/m", "exact Biot-Savart, rectangular filament")
    zr["trace_Rdc"] = (trace_rdc(**TRACE), "ohm", "R = rho L / (w t), exact")
    zr["wire_RacRdc"] = (wire_rac_ratio(**WIRE_AC)[0], "-", "exact Bessel solution J0/J1, isolated round wire")
    zr["annulus_R"] = (annulus_r(**ANNULUS), "ohm", "exact R = rho ln(b/a)/(2 pi t)")
    return zr


if __name__ == "__main__":
    for k, (v, u, s) in references().items():
        print(f"{k:22s} {v:.6g} {u:5s} {s}")
