"""Close-approach screening: where and when does anything pass near our satellite?

Method: sample our planned path and every candidate object every STEP_S seconds,
keep objects whose sampled distance gets small, then refine each one to a fraction
of a second. This is a geometric miss distance from public element sets; it is not
a collision probability (that needs uncertainty data Space-Track does not publish).
"""
import math

import numpy as np

from . import orbits as ob

STEP_S = 20.0          # coarse sampling step
FINE_S = 0.25          # refinement step
MAX_REL_SPEED = 16.0   # km/s, worst-case closing speed between two orbiting objects
CHUNK = 2500           # objects propagated at once (keeps memory small)


def _refine(obj_fn, pri_fn, t_center, half):
    """Closest approach near t_center -> (tca, miss_km, rel_pos, rel_vel, pri_pos, pri_vel)."""
    ts = t_center + np.arange(-half, half + FINE_S / 2, FINE_S)
    ro, vo = obj_fn(ts)
    rp, vp = pri_fn(ts)
    d = np.linalg.norm(ro - rp, axis=1)
    if not np.any(np.isfinite(d)):
        return None
    k = int(np.nanargmin(d))
    tca = ts[k]
    if 0 < k < len(d) - 1:  # parabola through the three samples around the minimum
        y0, y1, y2 = d[k - 1], d[k], d[k + 1]
        den = y0 - 2 * y1 + y2
        if den > 0:
            tca = ts[k] + 0.5 * (y0 - y2) / den * FINE_S
    ro, vo = obj_fn(np.array([tca]))
    rp, vp = pri_fn(np.array([tca]))
    # The parabola is rough for very near misses (the distance has a sharp V-shaped minimum),
    # so finish with two straight-line steps to the exact closest moment: good to a metre.
    for _ in range(2):
        rel, rv = ro[0] - rp[0], vo[0] - vp[0]
        speed2 = float(rv @ rv)
        if not np.isfinite(speed2) or speed2 < 1e-12:
            break
        tca += float(np.clip(-(rel @ rv) / speed2, -FINE_S, FINE_S))
        ro, vo = obj_fn(np.array([tca]))
        rp, vp = pri_fn(np.array([tca]))
    rel = ro[0] - rp[0]
    return float(tca), float(np.linalg.norm(rel)), rel, vo[0] - vp[0], rp[0], vp[0]


def approach_record(obj, tca, miss, rel_pos, rel_vel, rp, vp, now):
    """Describe one close approach in words and numbers the UI and the board can use."""
    M = ob.rtn_matrices(rp, vp)[0]               # columns R, T, N of our satellite at TCA
    rtn = M.T @ rel_pos                           # where the object is, relative to us
    come_from = M.T @ (-rel_vel)                  # direction the object comes from
    along, left = come_from[1], come_from[2]
    if math.hypot(along, left) < 1e-6:
        along, left = rtn[1], rtn[2]
    # Bearing: 0 = straight ahead (N), clockwise around the satellite (NE=45, E=90, ..., NW=315).
    bearing = math.degrees(math.atan2(-left, along)) % 360
    return {
        "key": str(obj["id"]), "id": obj["id"], "name": obj["name"], "type": obj["type"],
        "simulated": obj.get("simulated", False),
        "tca": tca, "in_s": tca - now, "miss_km": round(miss, 3),
        "rel_speed_km_s": round(float(np.linalg.norm(rel_vel)), 2),
        "rtn_km": [round(float(x), 3) for x in rtn],
        "bearing_deg": round(bearing, 1),
        "clock": int(round(bearing / 30)) % 12,
        "cardinal": int(round(bearing / 90)) % 4, # 0=N, 1=E, 2=S, 3=W
        "vertical": "above" if rtn[0] > 0.05 else "below" if rtn[0] < -0.05 else "level",
        "rel_pos": rel_pos.tolist(), "rel_vel": rel_vel.tolist(),
    }


def screen(pri_fn, now, window_s, radius_km, catalog=None, band=None, synthetic=()):
    """Closest approach (within window_s) of every object that comes within radius_km.

    pri_fn(times) -> (pos, vel) of our planned path. catalog/band give real objects,
    synthetic is a list of dicts with id, name, type, simulated and states(times).
    """
    times = now + np.arange(0.0, window_s + STEP_S, STEP_S)
    P, _ = pri_fn(times)
    slack = MAX_REL_SPEED * STEP_S / 2  # an object can move this far between two samples
    found = []

    def consider(obj, dist, obj_fn):
        k = int(np.argmin(dist))
        if not np.isfinite(dist[k]) or dist[k] > radius_km + slack:
            return
        res = _refine(obj_fn, pri_fn, times[k], STEP_S)
        if res and res[1] <= radius_km and res[0] >= now:
            found.append(approach_record(obj, *res, now))

    if catalog is not None and band:
        jd, fr = ob.jd_parts(times)
        for sub, sats in band:  # chunks of (catalogue indices, SatrecArray)
            e, r, _ = sats.sgp4(jd, fr)
            d = np.linalg.norm(r - P[None], axis=2)
            d[e != 0] = np.inf
            d[~np.isfinite(d)] = np.inf
            near = np.where(d.min(axis=1) <= radius_km + slack)[0]
            for j in near:
                ci = int(sub[j])
                sat = catalog.sats[ci]
                obj = {"id": catalog.ids[ci], "name": catalog.names[ci],
                       "type": ["payload", "rocket", "debris", "other"][catalog.types[ci]]}

                def obj_fn(ts, sat=sat):
                    pos, vel, _ = ob.sgp4_states(sat, ts)
                    return pos, vel
                consider(obj, d[j], obj_fn)

    for obj in synthetic:
        pos, _ = obj["states"](times)
        consider(obj, np.linalg.norm(pos - P, axis=1), obj["states"])

    found.sort(key=lambda a: a["miss_km"])
    return found
