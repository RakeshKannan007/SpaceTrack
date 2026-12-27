"""Orbit maths used by the whole app.

Conventions (keep these in mind when reading the rest of the backend):
  * Time is Unix seconds (UTC) everywhere.
  * Positions are km and velocities km/s in the TEME frame, the frame SGP4 works in.
    The Earth's rotation relative to TEME is the Greenwich sidereal angle (GMST),
    so the globe rotates the Earth texture by GMST.
  * "RTN" is the satellite's own frame: R = radial (up, away from Earth),
    T = along-track (roughly the direction of flight), N = orbit normal (to its left).

Three propagators live here:
  * SGP4 for every real object (Space-Track element sets) and for launched satellites;
  * two-body Kepler for simulated test debris;
  * Clohessy-Wiltshire (Hill) relative motion for small manoeuvres around an orbit.
"""
import math

import numpy as np
from sgp4.api import WGS72, Satrec, SatrecArray
from sgp4.propagation import gstime

MU = 398600.4418            # Earth's gravitational parameter, km^3/s^2
MU_WGS72 = 398600.8         # the value SGP4 uses
R_EARTH = 6378.135          # equatorial radius used by SGP4 (WGS72), km
OMEGA_EARTH = 7.2921159e-5  # Earth rotation rate, rad/s
UNIX_JD = 2440587.5         # Julian date of 1970-01-01 00:00 UTC
JD_1949 = 2433281.5         # SGP4 epochs count days from 1949-12-31 00:00 UTC


# ---------------------------------------------------------------- time helpers
def jd_parts(t):
    """Unix seconds -> (whole Julian day, fraction), the split SGP4 wants for precision."""
    days = np.asarray(t, dtype=float) / 86400.0
    whole = np.floor(days)
    return UNIX_JD + whole, days - whole


def gmst(t):
    """Greenwich mean sidereal angle in radians (Earth rotation angle for TEME)."""
    return gstime(UNIX_JD + float(t) / 86400.0)


def latlon_alt(r, t):
    """TEME position -> (geocentric latitude deg, longitude deg, altitude km). Display accuracy."""
    x, y, z = (float(c) for c in r)
    rn = math.sqrt(x * x + y * y + z * z)
    lat = math.asin(z / rn)
    lon = math.atan2(y, x) - gmst(t)
    lon = (lon + math.pi) % (2 * math.pi) - math.pi
    f = 1 / 298.26  # WGS72 flattening, to subtract the local Earth radius
    alt = rn - R_EARTH * (1 - f * math.sin(lat) ** 2)
    return math.degrees(lat), math.degrees(lon), alt


# ---------------------------------------------------------------- SGP4
def satrec_from_tle(line1, line2):
    return Satrec.twoline2rv(line1, line2, WGS72)


def sgp4_states(sat, t):
    """One satellite at many times -> (pos (K,3), vel (K,3), ok (K,))."""
    jd, fr = jd_parts(np.atleast_1d(t))
    e, r, v = sat.sgp4_array(jd, fr)
    ok = (e == 0) & np.all(np.isfinite(r), axis=1)
    return r, v, ok


def sgp4_many(sat_array, t):
    """Many satellites (SatrecArray) at many times -> pos (N,K,3), vel (N,K,3), ok (N,K)."""
    jd, fr = jd_parts(np.atleast_1d(t))
    e, r, v = sat_array.sgp4(jd, fr)
    ok = (e == 0) & np.all(np.isfinite(r), axis=2)
    return r, v, ok


def mean_motion_rad_s(sat):
    return sat.no_kozai / 60.0  # no_kozai is radians per minute


def period_min(sat):
    return 2 * math.pi / sat.no_kozai if sat.no_kozai > 0 else None


def perigee_apogee_km(sat):
    """Rough perigee and apogee altitudes, used to skip objects that can never come close."""
    return sat.altp * R_EARTH, sat.alta * R_EARTH


def circular_satrec(satnum, epoch_t, alt_km, incl_rad, raan_rad, u_rad):
    """Build an SGP4 satellite for a new (launched) circular orbit.

    u_rad is the argument of latitude at the epoch: the angle from the ascending node.
    """
    a = R_EARTH + alt_km
    n_rad_min = math.sqrt(MU_WGS72 / a ** 3) * 60.0
    sat = Satrec()
    sat.sgp4init(WGS72, "i", satnum, epoch_t / 86400.0 + UNIX_JD - JD_1949,
                 0.0, 0.0, 0.0,           # no drag terms: a clean demo orbit
                 0.0001, 0.0,             # eccentricity (just above zero), argument of perigee
                 incl_rad, u_rad % (2 * math.pi), n_rad_min, raan_rad % (2 * math.pi))
    return sat


def make_array(sats):
    return SatrecArray(sats)


# ---------------------------------------------------------------- satellite frame
def rtn_matrices(r, v):
    """(K,3) positions/velocities -> (K,3,3) matrices whose columns are R, T, N.

    matrix @ [radial, along, cross] converts an RTN vector to TEME.
    """
    r = np.atleast_2d(r)
    v = np.atleast_2d(v)
    R = r / np.linalg.norm(r, axis=1, keepdims=True)
    N = np.cross(r, v)
    N /= np.linalg.norm(N, axis=1, keepdims=True)
    T = np.cross(N, R)
    return np.stack([R, T, N], axis=2)


# ---------------------------------------------------------------- two-body (test debris)
def kepler_states(r0, v0, dt):
    """Two-body propagation of one state by the time offsets dt (s) -> pos (K,3), vel (K,3)."""
    r0 = np.asarray(r0, dtype=float)
    v0 = np.asarray(v0, dtype=float)
    dt = np.atleast_1d(np.asarray(dt, dtype=float))
    rn = np.linalg.norm(r0)
    h = np.cross(r0, v0)
    a = 1.0 / (2.0 / rn - v0 @ v0 / MU)
    evec = np.cross(v0, h) / MU - r0 / rn
    e = float(np.linalg.norm(evec))
    p_hat = evec / e if e > 1e-9 else r0 / rn
    w_hat = h / np.linalg.norm(h)
    q_hat = np.cross(w_hat, p_hat)
    nu0 = math.atan2(r0 @ q_hat, r0 @ p_hat)
    E0 = 2 * math.atan2(math.sqrt(1 - e) * math.sin(nu0 / 2), math.sqrt(1 + e) * math.cos(nu0 / 2))
    n = math.sqrt(MU / a ** 3)
    M = E0 - e * math.sin(E0) + n * dt
    E = M.copy()
    for _ in range(12):  # Newton's method on Kepler's equation
        E -= (E - e * np.sin(E) - M) / (1 - e * np.cos(E))
    cE, sE = np.cos(E), np.sin(E)
    b = math.sqrt(1 - e * e)
    pos = (a * (cE - e))[:, None] * p_hat + (a * b * sE)[:, None] * q_hat
    rr = a * (1 - e * cE)
    k = math.sqrt(MU * a) / rr
    vel = (-k * sE)[:, None] * p_hat + (k * b * cE)[:, None] * q_hat
    return pos, vel


# ---------------------------------------------------------------- Hill / Clohessy-Wiltshire
def cw_blocks(n, tau):
    """State-transition blocks for relative motion around a circular orbit.

    State = [radial, along, cross] position (km) and velocity (km/s).
    Returns rr, rv, vr, vv, each (K,3,3), so that
        pos(tau) = rr @ pos0 + rv @ vel0,   vel(tau) = vr @ pos0 + vv @ vel0.
    """
    tau = np.atleast_1d(np.asarray(tau, dtype=float))
    K = tau.size
    s, c, nt = np.sin(n * tau), np.cos(n * tau), n * tau
    z = np.zeros(K)
    o = np.ones(K)
    rr = np.stack([np.stack([4 - 3 * c, z, z], -1),
                   np.stack([6 * (s - nt), o, z], -1),
                   np.stack([z, z, c], -1)], 1)
    rv = np.stack([np.stack([s / n, 2 * (1 - c) / n, z], -1),
                   np.stack([2 * (c - 1) / n, (4 * s - 3 * nt) / n, z], -1),
                   np.stack([z, z, s / n], -1)], 1)
    vr = np.stack([np.stack([3 * n * s, z, z], -1),
                   np.stack([6 * n * (c - 1), z, z], -1),
                   np.stack([z, z, -n * s], -1)], 1)
    vv = np.stack([np.stack([c, 2 * s, z], -1),
                   np.stack([-2 * s, 4 * c - 3, z], -1),
                   np.stack([z, z, c], -1)], 1)
    return rr, rv, vr, vv
