"""The live simulation behind the globe and the board.

It keeps track of:
  * a simulation clock that can run faster than real time (up to 120x) and keeps
    the speed you chose, even near burns and close approaches;
  * "your satellite": a real catalogue object or a rocket you launched;
  * simulated test debris you can throw at it (always labelled as simulated);
  * close approaches, and an autopilot that dodges, lets the object pass, then
    returns to the original orbit;
  * collisions: if something passes closer than HIT_KM, both objects are destroyed
    and taken out of the simulation (never out of the real catalogue);
  * an event log, and what the ESP8266 board should show right now.

Manoeuvres are small changes around the satellite's normal path, worked out with
Clohessy-Wiltshire (Hill) relative motion. Real orbital data is never changed.
"""
import itertools
import logging
import math
import threading
import time
from collections import deque

import numpy as np

from . import orbits as ob
from . import screening
from .catalog import Catalog

log = logging.getLogger("space_sentinel")

LAUNCH_SITES = {  # name, latitude, longitude (degrees)
    "sriharikota": ("Sriharikota, India", 13.72, 80.23),
    "canaveral": ("Cape Canaveral, USA", 28.49, -80.58),
    "vandenberg": ("Vandenberg, USA", 34.74, -120.57),
    "kourou": ("Kourou, French Guiana", 5.24, -52.77),
    "baikonur": ("Baikonur, Kazakhstan", 45.92, 63.34),
    "jiuquan": ("Jiuquan, China", 40.96, 100.29),
    "tanegashima": ("Tanegashima, Japan", 30.40, 130.97),
}
ASCENT_S = 540.0                  # pad to orbit in 9 minutes
DOWNRANGE_RAD = math.radians(20)  # the rocket travels ~2,200 km along the ground on the way up

DODGE_LEAD_S = 480.0     # burn this long before the closest approach when there is time
MIN_REACT_S = 5.0        # closer than this to the approach it is too late to dodge
RETURN_DELAY_S = 120.0   # wait this long after the object has passed before heading back
RETURN_FRACTION = 0.35   # the trip back takes this fraction of an orbit
DV_MAX = 0.010           # normal largest single dodge burn, km/s (10 m/s)
DV_EMERGENCY_MAX = 0.050 # emergency cap (50 m/s) when time-warp leaves a very short dodge window
MAX_DODGES = 3           # burns allowed per threatening object
LIST_RADIUS_KM = 50.0    # approaches closer than this are listed
HIT_KM = 0.1             # closer than this (100 m) counts as a collision
SPEEDS = (1, 10, 30, 60, 120)


# ------------------------------------------------------------------ clock
class SimClock:
    def __init__(self):
        self.t = time.time()
        self.speed = 1
        self.paused = False
        self._last = time.monotonic()

    @property
    def effective(self):
        return self.speed  # the speed you chose: the clock never slows itself down

    def advance(self):
        now = time.monotonic()
        dt = min(now - self._last, 0.5)
        self._last = now
        if not self.paused:
            self.t += dt * self.effective


# ------------------------------------------------------------------ your satellite
def ascent_states(L, t, sat):
    """Positions and velocities of the rocket on its way to orbit: a smooth climb that
    starts on the pad (turning with the Earth) and blends into the orbit it reaches."""
    def pos(tt):
        s = np.clip((tt - L["t0"]) / ASCENT_S, 0.0, 1.0)
        rad = L["r0"] + (ob.R_EARTH + L["alt"] - L["r0"]) * np.sin(0.5 * np.pi * s) ** 2  # gentle lift-off
        u = L["u0"] + L["ua"] * s ** 2 + L["ub"] * s ** 3     # then speeds up to orbital speed
        p = rad[:, None] * (np.cos(u)[:, None] * L["node"] + np.sin(u)[:, None] * L["perp"])
        d = ob.OMEGA_EARTH * (tt - L["t0"]) * (1 - s) ** 2   # on the pad it turns with the Earth
        c, sn = np.cos(d), np.sin(d)
        p = np.stack([c * p[:, 0] - sn * p[:, 1], sn * p[:, 0] + c * p[:, 1], p[:, 2]], axis=1)
        w = np.clip((s - 0.7) / 0.3, 0.0, 1.0)
        w = w * w * (3 - 2 * w)                               # last 30 %: ease onto the SGP4 orbit
        if np.any(w > 0):
            p = p + w[:, None] * (ob.sgp4_states(sat, tt)[0] - p)
        return p
    return pos(t), pos(t + 0.5) - pos(t - 0.5)


class Primary:
    def __init__(self, ident, name, otype, sat, simulated=False, launch=None):
        self.id, self.name, self.type, self.sat = ident, name, otype, sat
        self.simulated, self.launch = simulated, launch
        self.n = ob.mean_motion_rad_s(sat)
        self.period_s = 2 * math.pi / self.n
        self.t_orbit = launch["t_ins"] if launch else -math.inf
        self.alt_band = ob.perigee_apogee_km(sat)
        self.wreck = None  # set when it is destroyed in a collision: when, and by what

    def base(self, t):
        """Normal (un-manoeuvred) path: SGP4, or the ascent while the rocket is climbing."""
        t = np.atleast_1d(np.asarray(t, dtype=float))
        r, v, ok = ob.sgp4_states(self.sat, t)
        if self.launch is not None:
            m = t < self.t_orbit
            if m.any():
                r[m], v[m] = ascent_states(self.launch, t[m], self.sat)
                ok[m] = True
        return r, v, ok


class Plan:
    """Burns (impulses) in the satellite's RTN frame, and the path change they cause."""

    def __init__(self, n):
        self.n = n
        self.burns = []

    def copy(self):
        p = Plan(self.n)
        p.burns = [dict(b) for b in self.burns]
        return p

    def add(self, t, dv, kind, key):
        self.burns.append({"t": float(t), "dv": np.asarray(dv, dtype=float), "kind": kind,
                           "key": key, "executed": False})
        self.burns.sort(key=lambda b: b["t"])

    def states(self, t):
        """Offset from the normal path at times t -> (pos km, vel km/s), both (K,3) in RTN."""
        t = np.atleast_1d(np.asarray(t, dtype=float))
        pos, vel = np.zeros((t.size, 3)), np.zeros((t.size, 3))
        if not self.burns:
            return pos, vel
        times = np.array([b["t"] for b in self.burns])
        after, x, v, last = [], np.zeros(3), np.zeros(3), times[0]
        for b in self.burns:  # state right after each burn
            if b["t"] > last:
                rr, rv, vr, vv = ob.cw_blocks(self.n, b["t"] - last)
                x, v = rr[0] @ x + rv[0] @ v, vr[0] @ x + vv[0] @ v
            v = v + b["dv"]
            last = b["t"]
            after.append((x.copy(), v.copy()))
        idx = np.searchsorted(times, t, side="right") - 1
        for k in np.unique(idx):
            if k < 0:
                continue
            m = idx == k
            rr, rv, vr, vv = ob.cw_blocks(self.n, t[m] - times[k])
            x0, v0 = after[k]
            pos[m] = rr @ x0 + rv @ v0
            vel[m] = vr @ x0 + vv @ v0
        return pos, vel


def path_fn(primary, plan):
    """Planned path (normal path + manoeuvres) as a function of time -> (pos, vel) in TEME."""
    def fn(t):
        r, v, _ = primary.base(t)
        if plan is not None and plan.burns:
            rel_p, rel_v = plan.states(t)
            M = ob.rtn_matrices(r, v)
            n = plan.n
            spin = np.stack([-n * rel_p[:, 1], n * rel_p[:, 0], np.zeros(len(rel_p))], axis=1)
            r = r + np.einsum("kij,kj->ki", M, rel_p)
            v = v + np.einsum("kij,kj->ki", M, rel_v + spin)
        return r, v
    return fn


def dv_words(dv):
    """RTN burn vector -> plain words, e.g. 'up and forward'."""
    names = (("up", "down"), ("forward", "backward"), ("left", "right"))
    parts = [names[i][0 if dv[i] > 0 else 1] for i in np.argsort(-np.abs(dv))
             if abs(dv[i]) >= 0.25 * np.max(np.abs(dv))]
    return " and ".join(parts[:2])


class TestDebris:
    def __init__(self, ident, name, r_e, v_e, t_e):
        self.id, self.name, self.r_e, self.v_e, self.t_e = ident, name, r_e, v_e, t_e

    def states(self, t):
        return ob.kepler_states(self.r_e, self.v_e, np.atleast_1d(t) - self.t_e)

    def as_obj(self):
        return {"id": self.id, "name": self.name, "type": "debris", "simulated": True, "states": self.states}


def fmt_dur(s):
    s = int(round(abs(s)))
    return f"{s // 60} min {s % 60:02d} s" if s >= 60 else f"{s} s"


def utc(t):
    return time.strftime("%H:%M:%S", time.gmtime(t))


# ------------------------------------------------------------------ the mission
class Mission:
    def __init__(self, autostart=True):
        self.lock = threading.RLock()
        self.clock = SimClock()
        self.catalog = Catalog()
        self.primary = None
        self.plan = None
        self.debris = []
        self.threats = []
        self.watch = {}          # approaches we will report when they have passed
        self.dodges = {}         # threat key -> burns planned for it
        self.too_late = set()
        self.events = deque(maxlen=80)
        self.version = 0         # bumps whenever the plan or selection changes
        self.settings = {"auto_dodge": True, "safe_km": 2.0, "warn_km": 25.0, "lookahead_min": 45}
        self.flash = {"burn_until": 0.0, "ok_until": 0.0, "hit_until": 0.0}
        self.removed = set()     # NORAD IDs destroyed in a simulated collision (hidden until Live)
        self._ids = itertools.count(1)
        self._cat = {"threats": [], "version": -1, "due": 0.0, "simt": 0.0}
        self._screen_wake = threading.Event()
        if autostart:  # tests drive _tick() and _screen_once() by hand instead
            for target in (self._tick_loop, self._fast_screen_loop, self._screen_loop):
                threading.Thread(target=target, daemon=True).start()

    # ---------- small helpers ----------
    def log(self, text, kind="info"):
        self.events.append({"t": self.clock.t, "time": utc(self.clock.t), "text": text, "kind": kind})

    def _reset_tracking(self):
        self.plan = Plan(self.primary.n) if self.primary else None
        self.threats, self.watch, self.dodges, self.too_late = [], {}, {}, set()
        self._cat = {"threats": [], "version": -1, "due": 0.0, "simt": 0.0}
        self.version += 1

    def in_orbit(self):
        p = self.primary
        return p is not None and p.wreck is None and self.clock.t >= p.t_orbit

    def _obj_fn(self, key):
        """Position function of a listed object (real or simulated), or None."""
        for d in self.debris:
            if str(d.id) == key:
                return d.states
        try:
            entry = self.catalog.find(int(key))
        except ValueError:
            entry = None
        if entry:
            sat = entry["sat"]
            return lambda ts: ob.sgp4_states(sat, ts)[:2]
        return None

    # ---------- catalogue and selection ----------
    def set_catalog(self, catalog):
        with self.lock:
            self.catalog = catalog
            self._cat = {"threats": [], "version": -1, "due": 0.0, "simt": 0.0}

    def select(self, nid):
        with self.lock:
            e = self.catalog.find(nid)
            if not e:
                raise ValueError("That NORAD ID is not in the downloaded catalogue.")
            if e["id"] in self.removed:
                raise ValueError("That object was destroyed in a collision in this simulation. "
                                 "Press Live to bring everything back.")
            p = Primary(e["id"], e["name"], e["type"], e["sat"])
            if not ob.sgp4_states(p.sat, [self.clock.t])[2][0]:
                raise ValueError("SGP4 cannot propagate this object (its elements are too old or it has re-entered).")
            self.primary = p
            self._reset_tracking()
            self.log(f"Now flying {p.name} (NORAD {p.id}).")

    def launch(self, name, site_key, alt_km, incl_deg):
        with self.lock:
            if site_key not in LAUNCH_SITES:
                raise ValueError("Unknown launch site.")
            site, lat, lon = LAUNCH_SITES[site_key]
            if not 200 <= alt_km <= 2000:
                raise ValueError("Choose an altitude between 200 and 2,000 km.")
            if not abs(lat) <= incl_deg <= 180 - abs(lat):
                raise ValueError(f"From {site} the inclination must be between {abs(lat):.1f} and "
                                 f"{180 - abs(lat):.1f} degrees (it cannot be lower than the site's latitude).")
            t0 = self.clock.t + 3
            phi, inc = math.radians(lat), math.radians(incl_deg)
            u0 = math.asin(max(-1.0, min(1.0, math.sin(phi) / math.sin(inc))))
            raan = ob.gmst(t0) + math.radians(lon) - math.atan2(math.cos(inc) * math.sin(u0), math.cos(u0))
            node = np.array([math.cos(raan), math.sin(raan), 0.0])
            perp = np.array([-math.sin(raan) * math.cos(inc), math.cos(raan) * math.cos(inc), math.sin(inc)])
            # Along-track angle u(s) = u0 + ua*s^2 + ub*s^3: starts at rest, ends DOWNRANGE_RAD
            # further on, moving at orbital speed (n * ASCENT_S radians per unit of s).
            nT = math.sqrt(ob.MU_WGS72 / (ob.R_EARTH + alt_km) ** 3) * ASCENT_S
            L = {"t0": t0, "t_ins": t0 + ASCENT_S, "alt": float(alt_km), "u0": u0, "node": node,
                 "perp": perp, "site": site, "lat": lat, "lon": lon,
                 "ua": 3 * DOWNRANGE_RAD - nT, "ub": nT - 2 * DOWNRANGE_RAD,
                 "r0": ob.R_EARTH * (1 - math.sin(phi) ** 2 / 298.26)}  # ground level at the pad
            n = next(self._ids)
            sat = ob.circular_satrec(99000 + n, L["t_ins"], alt_km, inc, raan, u0 + DOWNRANGE_RAD)
            label = (name or "").strip()[:40] or f"NEW-SAT {n}"
            self.primary = Primary(f"launch-{n}", label, "payload", sat, simulated=True, launch=L)
            self._reset_tracking()
            self.log(f"Launching {label} from {site} to {alt_km:.0f} km at {incl_deg:.1f} degrees. "
                     f"Orbit in {ASCENT_S / 60:.0f} min (simulated launch).")

    # ---------- test debris ----------
    def spawn_debris(self, lead_s=300.0):
        with self.lock:
            if not self.primary:
                raise ValueError("Choose or launch a satellite first.")
            if self.primary.wreck:
                raise ValueError("Your satellite was destroyed. Choose or launch another one.")
            now = self.clock.t
            t_e = max(now + lead_s, self.primary.t_orbit + 90)
            r, v = path_fn(self.primary, self.plan)([t_e])
            r, v = r[0], v[0]
            k = r / np.linalg.norm(r)
            angle = math.radians([70, 110, 140, 160][len(self.debris) % 4])  # crossing angle
            v_d = v * math.cos(angle) + np.cross(k, v) * math.sin(angle) + k * (k @ v) * (1 - math.cos(angle))
            n = next(self._ids)
            d = TestDebris(f"debris-{n}", f"TEST DEBRIS {n}", r + 0.05 * k, v_d, t_e)
            self.debris.append(d)
            self.version += 1
            self._screen_wake.set()
            self.log(f"{d.name} added on a collision course: it reaches your satellite in "
                     f"{fmt_dur(t_e - now)} (simulated object).", "warn")

    def clear_debris(self):
        with self.lock:
            self.debris = []
            self.version += 1
            self.log("Simulated debris removed.")

    # ---------- clock and settings ----------
    def set_clock(self, speed=None, paused=None, live=False):
        with self.lock:
            if speed is not None:
                if int(speed) not in SPEEDS:
                    raise ValueError("Unknown speed.")
                self.clock.speed = int(speed)
            if paused is not None:
                self.clock.paused = bool(paused)
            if live:
                self.clock.t, self.clock.speed, self.clock.paused = time.time(), 1, False
                self.debris = []
                self.removed = set()
                if self.primary:
                    self.primary.wreck = None
                    self._reset_tracking()
                self.log("Clock set back to the real time. Manoeuvres, test debris and collisions were cleared.")

    def update_settings(self, b):
        with self.lock:
            s = dict(self.settings)
            if "auto_dodge" in b:
                s["auto_dodge"] = bool(b["auto_dodge"])
            for k, lo, hi in (("safe_km", 0.2, 20), ("warn_km", 1, 50), ("lookahead_min", 10, 180)):
                if k in b:
                    val = float(b[k])
                    if not lo <= val <= hi:
                        raise ValueError(f"{k} must be between {lo} and {hi}.")
                    s[k] = val
            if s["warn_km"] < s["safe_km"]:
                raise ValueError("The warning distance must be at least the safe distance.")
            self.settings = s
            self.version += 1

    # ---------- manoeuvre planning ----------
    def _plan_dodge(self, th, target_km):
        p, plan, now = self.primary, self.plan, self.clock.t
        dt_to_tca = th["tca"] - now
        if dt_to_tca < 3.0:
            return False
        # At high time-warp (e.g. 120x), keep burn lead margin tight (one tick ~0.05s real)
        # or fire immediately if the approach is close so we never miss the dodge window.
        margin = max(1.0, 0.06 * self.clock.effective)
        if dt_to_tca <= margin + 15.0:
            t_b = now
        else:
            t_b = max(now + margin, th["tca"] - DODGE_LEAD_S)
        if th["tca"] - t_b < 2.0:
            return False
        r_old, _ = path_fn(p, plan)([th["tca"]])
        plan.burns = [b for b in plan.burns if b["executed"] or b["kind"] == "dodge"]  # re-plan the way back
        r_new, _ = path_fn(p, plan)([th["tca"]])
        rel_pos = np.array(th["rel_pos"]) + (r_old[0] - r_new[0])
        rel_vel = np.array(th["rel_vel"])
        u = rel_vel / np.linalg.norm(rel_vel)
        P = np.eye(3) - np.outer(u, u)            # only the sideways part of the gap matters
        rb, vb, _ = p.base([th["tca"]])
        _, rv, _, _ = ob.cw_blocks(plan.n, th["tca"] - t_b)
        B = P @ ob.rtn_matrices(rb, vb)[0] @ rv[0]  # how a burn at t_b moves us at the approach
        m0 = P @ rel_pos
        U_svd, _, _ = np.linalg.svd(B)
        svd_dir = U_svd[:, 0]
        if np.linalg.norm(m0) > 0.02:
            d_pref = m0 / np.linalg.norm(m0)
            # Pick whichever dodge axis achieves the larger miss distance under the burn cap
            candidates = [d_pref, svd_dir, -svd_dir]
        else:
            candidates = [svd_dir, -svd_dir]

        best_dv, best_miss, best_limited = None, -1.0, False
        dv_cap = DV_MAX if (th["tca"] - t_b) >= 120.0 else DV_EMERGENCY_MAX
        for d in candidates:
            dv_try = np.linalg.pinv(B) @ (m0 - target_km * d)
            mag = float(np.linalg.norm(dv_try))
            limited = mag > dv_cap
            if limited:
                dv_try = dv_try * (dv_cap / mag)
            miss_est = float(np.linalg.norm(m0 - B @ dv_try))
            if miss_est > best_miss:
                best_dv, best_miss, best_limited = dv_try, miss_est, limited
        # If normal DV_MAX was still not enough to clear safe_km, allow emergency thrust
        if best_miss < self.settings["safe_km"] and dv_cap < DV_EMERGENCY_MAX:
            for d in candidates:
                dv_try = np.linalg.pinv(B) @ (m0 - target_km * d)
                mag = float(np.linalg.norm(dv_try))
                limited = mag > DV_EMERGENCY_MAX
                if limited:
                    dv_try = dv_try * (DV_EMERGENCY_MAX / mag)
                miss_est = float(np.linalg.norm(m0 - B @ dv_try))
                if miss_est > best_miss:
                    best_dv, best_miss, best_limited = dv_try, miss_est, limited

        dv, limited = best_dv, best_limited
        plan.add(t_b, dv, "dodge", th["key"])
        self._plan_return(th["tca"] + RETURN_DELAY_S)
        self.dodges[th["key"]] = self.dodges.get(th["key"], 0) + 1
        self.version += 1
        self.log(f"{th['name']} would pass {th['miss_km']:.2f} km away in {fmt_dur(th['tca'] - now)}. "
                 f"Dodge planned: {np.linalg.norm(dv) * 1000:.1f} m/s {dv_words(dv)} at {utc(t_b)} UTC"
                 + (" (largest allowed burn)." if limited else "."), "warn")
        return True

    def _plan_return(self, t_r):
        """Two burns that bring us back to the exact spot we would have been in (rejoin)."""
        plan = self.plan
        last = max([b["t"] for b in plan.burns], default=self.clock.t)
        t_r = max(t_r, last + 1, self.clock.t + 2)
        x, v = plan.states([t_r])
        x, v = x[0], v[0]
        if np.linalg.norm(x) < 1e-4 and np.linalg.norm(v) < 1e-7:
            return
        tau = RETURN_FRACTION * self.primary.period_s
        rr, rv, vr, vv = ob.cw_blocks(plan.n, tau)
        v_need = np.linalg.solve(rv[0], -rr[0] @ x)
        plan.add(t_r, v_need - v, "return", None)
        plan.add(t_r + tau, -(vr[0] @ x + vv[0] @ v_need), "rejoin", None)

    def manual_dodge(self, key):
        with self.lock:
            th = next((t for t in self.threats if t["key"] == str(key)), None)
            if not th or not self.in_orbit():
                raise ValueError("That approach is no longer in the list.")
            if th["tca"] - self.clock.t <= MIN_REACT_S:
                raise ValueError("Too late: the closest approach is only seconds away.")
            if not self._plan_dodge(th, th["miss_km"] + 2 * self.settings["safe_km"]):
                raise ValueError("Could not plan a burn in time.")

    # ---------- background loops ----------
    def _tick_loop(self):
        while True:
            time.sleep(0.05)
            try:
                with self.lock:
                    self._tick()
            except Exception:
                log.exception("tick failed")

    def _tick(self):
        self.clock.advance()
        now, p = self.clock.t, self.primary
        if p and self.plan and not p.wreck:
            for b in self.plan.burns:
                if not b["executed"] and b["t"] <= now:
                    b["executed"] = True
                    mag = np.linalg.norm(b["dv"]) * 1000
                    if b["kind"] == "rejoin":
                        self.flash["ok_until"] = time.monotonic() + 2.5
                        self.log(f"Burn {mag:.2f} m/s: back on the original orbit.", "ok")
                    else:
                        self.flash["burn_until"] = time.monotonic() + 1.5
                        what = "dodge" if b["kind"] == "dodge" else "heading back"
                        self.log(f"Burn {mag:.1f} m/s {dv_words(b['dv'])} ({what}).", "burn")
        for key, th in list(self.watch.items()):
            if p and p.wreck:
                break
            if now >= th["tca"]:  # right at the closest approach, so a collision shows on time
                self.watch.pop(key, None)
                self._report_pass(th)
        if p and p.launch and not p.launch.get("done") and now >= p.t_orbit:
            p.launch["done"] = True
            self.flash["ok_until"] = time.monotonic() + 2.5
            self.log(f"{p.name} reached orbit and is now a satellite.", "ok")
        self.debris = [d for d in self.debris if now < d.t_e + 240]

    def _report_pass(self, th):
        obj_fn = self._obj_fn(th["key"])
        if not obj_fn or not self.primary:
            return
        res = screening._refine(obj_fn, path_fn(self.primary, self.plan), th["tca"], 10.0)
        if not res:
            return
        miss = res[1]
        if miss < HIT_KM:
            self._collide(th, res[0], miss)
            return
        ok = miss >= self.settings["safe_km"]
        if ok and (th["simulated"] or th["miss_km"] < 2 * self.settings["safe_km"]):
            self.flash["ok_until"] = time.monotonic() + 2.5  # board: a sweep of light = passed safely
        self.log(f"{th['name']} passed {miss:.2f} km away" + (": safe." if ok else ": too close!"),
                 "ok" if ok else "warn")

    def _collide(self, th, t_hit, miss):
        """Both objects are destroyed: your satellite becomes a wreck and the other object is
        taken out of the simulation (test debris is deleted, a real object is hidden)."""
        p = self.primary
        p.wreck = {"t": t_hit, "key": th["key"], "name": th["name"], "time": utc(t_hit)}
        if th["simulated"]:
            self.debris = [d for d in self.debris if str(d.id) != th["key"]]
        else:
            self.removed.add(int(th["id"]))
        if isinstance(p.id, int):
            self.removed.add(p.id)
        self.plan.burns = [b for b in self.plan.burns if b["executed"]]  # nothing left to fly
        self.threats, self.watch = [], {}
        self.flash["hit_until"] = time.monotonic() + 3.0
        self.version += 1
        self.log(f"COLLISION: {th['name']} hit {p.name} ({miss * 1000:.0f} m apart). "
                 f"Both were destroyed and removed (simulation only).", "hit")

    def _fast_screen_loop(self):
        """Dedicated fast loop for simulated test debris so slow catalogue scans never delay a 120x dodge."""
        while True:
            self._screen_wake.wait(0.08)
            self._screen_wake.clear()
            try:
                self._screen_synthetic_only()
            except Exception:
                log.exception("fast screening failed")

    def _screen_synthetic_only(self):
        with self.lock:
            p = self.primary
            if not p or p.wreck or self.clock.t < p.t_orbit or not self.debris:
                return
            now, version = self.clock.t, self.version
            plan = self.plan.copy()
            debris = [d.as_obj() for d in self.debris]
            s = dict(self.settings)
        fn = path_fn(p, plan)
        found = screening.screen(fn, now, s["lookahead_min"] * 60, LIST_RADIUS_KM, synthetic=debris)
        self._use_results(p, version, s, found, None)

    def _screen_loop(self):
        while True:
            time.sleep(0.4)
            try:
                self._screen_once()
            except Exception:
                log.exception("screening failed")

    def _screen_once(self):
        with self.lock:
            p = self.primary
            if not p or p.wreck or self.clock.t < p.t_orbit:
                self.threats = []
                return
            now, version = self.clock.t, self.version
            plan = self.plan.copy()
            debris = [d.as_obj() for d in self.debris]
            s, cat = dict(self.settings), self.catalog
            run_cat = len(cat) > 0 and (self._cat["version"] != version or time.monotonic() > self._cat["due"]
                                        or abs(now - self._cat["simt"]) > 120)
        fn = path_fn(p, plan)
        window = s["lookahead_min"] * 60
        # Test debris first: it takes milliseconds, and at 120x it must be seen (and dodged) at once,
        # long before the slower catalogue check below has finished.
        found = screening.screen(fn, now, window, LIST_RADIUS_KM, synthetic=debris)
        if not self._use_results(p, version, s, found, None) or not run_cat:
            return
        lo, hi = p.alt_band
        band = cat.band(lo - LIST_RADIUS_KM - 30, hi + LIST_RADIUS_KM + 30,
                        exclude=p.id if isinstance(p.id, int) else None)
        cat_found = screening.screen(fn, now, window, LIST_RADIUS_KM, catalog=cat, band=band)
        self._use_results(p, version, s, found, cat_found)

    def _use_results(self, p, version, s, found, cat_found):
        """List the close approaches, remember the passes to report and let the autopilot act.
        Returns False when the selection or the plan changed meanwhile (the results are out of date)."""
        with self.lock:
            if self.primary is not p or self.version != version:
                return False  # the plan or selection changed while we were working
            now = self.clock.t
            if cat_found is not None:
                cat_found = [t for t in cat_found if t["id"] not in self.removed]
                self._cat = {"threats": cat_found, "version": version, "due": time.monotonic() + 8, "simt": now}
            old_cat = self._cat["version"] != version  # catalogue list worked out for an earlier plan
            threats = found + [t for t in self._cat["threats"] if t["tca"] > now - 5]
            threats.sort(key=lambda t: t["miss_km"])
            self.threats = threats
            acted = {b["key"] for b in self.plan.burns if b["kind"] == "dodge"}
            for th in threats:  # remember the passes worth reporting in the event log
                if th["tca"] <= now + 1:
                    continue  # already passing; never add it twice
                if th["simulated"] or th["key"] in acted or th["miss_km"] <= min(s["warn_km"], 5 * s["safe_km"]):
                    old = self.watch.get(th["key"])
                    if old is None or abs(old["tca"] - th["tca"]) < 60:
                        self.watch[th["key"]] = th
            if not s["auto_dodge"]:
                return True
            for th in sorted(found if old_cat else threats, key=lambda t: t["tca"]):  # never act on old numbers
                if th["miss_km"] >= s["safe_km"]:
                    continue
                if th["tca"] - now > MIN_REACT_S:
                    if self.dodges.get(th["key"], 0) < MAX_DODGES and self._plan_dodge(th, s["safe_km"] * 1.6):
                        return False  # the plan changed, so these results are now out of date
                elif th["key"] not in self.too_late and th["tca"] > now:
                    self.too_late.add(th["key"])
                    self.log(f"Too late to dodge {th['name']}: it arrives in {fmt_dur(th['tca'] - now)}.", "warn")
            return True

    # ---------- what the UI and the board see ----------
    def _status(self, now):
        p = self.primary
        if p.wreck and now >= p.wreck["t"]:
            return "Destroyed"
        if now < p.t_orbit:
            return "Launching"
        pending = [b for b in self.plan.burns if not b["executed"]]
        if not pending:
            return "On normal orbit"
        if any(b["kind"] == "dodge" for b in pending):
            return "Dodge planned"
        if any(b["kind"] == "return" for b in pending):
            return "Dodging"
        return "Returning to orbit"

    def _top_threat(self, now):
        s = self.settings
        cands = [t for t in self.threats if t["tca"] > now - 3 and t["tca"] - now < s["lookahead_min"] * 60
                 and (t["miss_km"] <= s["warn_km"] or t["simulated"])]
        return min(cands, key=lambda t: t["tca"]) if cands else None

    def snapshot(self):
        with self.lock:
            now, s, p = self.clock.t, self.settings, self.primary
            out = {
                "sim": {"t": now, "iso": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(now)),
                        "speed": self.clock.speed, "effective": self.clock.effective,
                        "paused": self.clock.paused, "behind_real_s": time.time() - now},
                "gmst_deg": math.degrees(ob.gmst(now)) % 360,
                "settings": s, "speeds": SPEEDS,
                "events": list(self.events)[-16:][::-1],
                "primary": None, "threats": [], "debris": [], "radar": None,
                "removed": sorted(self.removed), "hit_km": HIT_KM,
            }
            for d in self.debris:
                dp, dv = d.states([now])
                out["debris"].append({"id": d.id, "name": d.name, "pos": dp[0].round(2).tolist(),
                                      "vel": dv[0].round(4).tolist()})
            out["board"] = self.board_frame(time.monotonic())
            if not p:
                return out
            fn = path_fn(p, self.plan)
            r, v = fn([now])
            lat, lon, alt = ob.latlon_alt(r[0], now)
            t_start = now if now >= p.t_orbit else p.launch["t0"]
            ts = np.linspace(t_start - (0.08 * p.period_s if now >= p.t_orbit else 0),
                             max(now, p.t_orbit) + p.period_s, 180)
            offset = self.plan.states([now])[0][0]
            burns = [{"time": utc(b["t"]), "in_s": b["t"] - now, "kind": b["kind"],
                      "dv_ms": round(float(np.linalg.norm(b["dv"]) * 1000), 2), "words": dv_words(b["dv"]),
                      "pos": fn([b["t"]])[0][0].round(1).tolist()}
                     for b in self.plan.burns if not b["executed"]]
            out["primary"] = {
                "id": p.id, "name": p.name, "type": p.type, "simulated": p.simulated,
                "status": self._status(now), "pos": r[0].round(2).tolist(), "vel": v[0].round(4).tolist(),
                "lat": round(lat, 2), "lon": round(lon, 2), "alt_km": round(alt, 1),
                "speed_km_s": round(float(np.linalg.norm(v[0])), 3), "period_min": round(p.period_s / 60, 1),
                "offset_rtn_km": offset.round(3).tolist(), "path": fn(ts)[0].round(1).tolist(),
                "burns": burns, "wreck": p.wreck,
                "launch": None if not p.launch else {
                    "site": p.launch["site"], "lat": p.launch["lat"], "lon": p.launch["lon"],
                    "progress": float(np.clip((now - p.launch["t0"]) / ASCENT_S, 0, 1)),
                    "orbit_in_s": max(0.0, p.t_orbit - now)},
            }
            dodged = {b["key"] for b in self.plan.burns if b["kind"] == "dodge"}
            for th in self.threats:
                if th["tca"] < now - 5:
                    continue
                obj_fn = self._obj_fn(th["key"])
                pos, vel = obj_fn([now]) if obj_fn else (None, None)
                pos = None if pos is None or not np.all(np.isfinite(pos[0])) else pos[0]
                out["threats"].append({
                    **{k: th[k] for k in ("key", "id", "name", "type", "simulated", "miss_km",
                                          "rel_speed_km_s", "clock", "vertical", "tca")},
                    "cardinal": th.get("cardinal", int(round(th.get("clock", 0) * 4 / 12)) % 4),
                    "in_s": th["tca"] - now, "time": utc(th["tca"]),
                    "severity": "danger" if th["miss_km"] < s["safe_km"] else
                                "close" if th["miss_km"] <= s["warn_km"] else "far",
                    "dodged": th["key"] in dodged, "hit": th["miss_km"] < HIT_KM,
                    "pos": None if pos is None else pos.round(2).tolist(),
                    "vel": None if pos is None else vel[0].round(4).tolist()})
                if len(out["threats"]) >= 6:
                    break
            if now >= p.t_orbit:
                out["radar"] = self._radar(now)
            return out

    def _radar(self, now):
        """Close-up data around our normal spot, in km, in our own frame [up, forward, left].

        plan: where we are relative to the normal spot over time (the dodge and the way back).
        objects: each nearby object's path relative to the normal spot, 30 s either side of its
        closest approach. Times are absolute sim seconds so the page can animate smoothly.
        """
        p, plan, s = self.primary, self.plan, self.settings
        pending = [b["t"] for b in plan.burns if not b["executed"]]
        t_end = min(max(now + 600, (max(pending) + 120) if pending else 0), now + p.period_s)
        ts = np.linspace(now - 60, t_end, 240)
        rel = plan.states(ts)[0]
        reach = float(np.max(np.abs(rel))) if len(rel) else 0.0
        objs = []
        acted = {b["key"] for b in plan.burns if b["kind"] == "dodge"}
        for th in sorted(self.threats, key=lambda t: t["tca"]):
            if len(objs) >= 3:
                break
            important = th["simulated"] or th["key"] in acted or th["miss_km"] < s["safe_km"]
            if not -30 < th["tca"] - now < 900 or not (important or th["miss_km"] <= min(s["warn_km"], 10)):
                continue  # only what passes close in the next 15 minutes
            obj_fn = self._obj_fn(th["key"])
            if not obj_fn:
                continue
            to = th["tca"] + np.arange(-30.0, 30.01, 0.25)
            ro = obj_fn(to)[0]
            rb, vb, _ = p.base(to)
            d = np.einsum("kji,kj->ki", ob.rtn_matrices(rb, vb), ro - rb)  # TEME -> our frame
            objs.append({"key": th["key"], "name": th["name"], "miss_km": th["miss_km"], "tca": th["tca"],
                         "simulated": th["simulated"], "hit": th["miss_km"] < HIT_KM,
                         "severity": "danger" if th["miss_km"] < s["safe_km"] else
                                     "close" if th["miss_km"] <= s["warn_km"] else "far",
                         "t0": float(to[0]), "dt": 0.25, "pts": d.round(3).tolist()})
            reach = max(reach, th["miss_km"])
        need = max(s["safe_km"] * 2.5, reach * 1.25)
        size = next((r for r in (2, 5, 10, 20, 50) if r >= need), 50)
        return {"range_km": size, "safe_km": s["safe_km"],
                "plan": {"t0": float(ts[0]), "dt": float(ts[1] - ts[0]), "pts": rel.round(3).tolist()},
                "objects": objs}

    # ---------- the ESP8266 board ----------
    def board_frame(self, mono):
        """What the 4 compass LEDs (N, E, S, W) and 2 SG90 pitch motors show right now.

        LEDs (4 bits, clockwise from front): 0=N, 1=E, 2=S, 3=W.
        Motor 1 (Pitch UP SG90): continuously sweeps (25° <-> 155°) when satellite moves/pitches UP.
        Motor 2 (Pitch DOWN SG90): continuously sweeps (25° <-> 155°) when satellite moves/pitches DOWN.
        Only one motor sweeps at a time, giving lively continuous motion while keeping USB VU 5V current low.
        """
        cardinal_names = ("N", "E", "S", "W")
        leds = [0] * 4
        ang = [90, 90]
        p, now, s = self.primary, self.clock.t, self.settings
        note = "Idle"
        heartbeat = (mono % 2.0) < 0.12

        def sweep_angle(hz=0.85, amp=65):
            # Smooth continuous back-and-forth sweep between (90 - amp) and (90 + amp)
            return round(90 + amp * math.sin(2.0 * math.pi * hz * mono))

        if not p:
            leds[0] = int(heartbeat)
            note = "No satellite chosen"
        elif p.wreck and now >= p.wreck["t"]:
            if mono < self.flash["hit_until"]:  # 3 s of alternating LEDs: collision
                swap = int(mono * 10) % 2
                leds = [(i + swap) % 2 for i in range(4)]
                ang = [90, 90]
                note = "Collision!"
            else:
                leds[0] = int(heartbeat)
                note = "Destroyed in a collision"
        elif now < p.t_orbit:
            k = int(mono * 10) % 4
            leds[k] = 1
            # Climbing to orbit -> Pitch UP motor sweeps continuously
            ang = [sweep_angle(hz=1.2, amp=65), 90]
            note = "Launching (Pitch UP)"
        else:
            rel_p, rel_v = self.plan.states([now])
            off_r, vel_r = float(rel_p[0][0]), float(rel_v[0][0])
            r, v, _ = p.base([now])
            # Determine pitch direction:
            # 1) During an active dodge/return manoeuvre, follow radial velocity (or radial offset)
            # 2) On normal orbit, follow orbital climb/descent (northbound/radial climb = UP, descent = DOWN)
            in_burn = mono < self.flash["burn_until"]
            if abs(vel_r) > 1e-5:
                pitch_dir = 1 if vel_r > 0 else -1
                sweep_hz = 1.35 if in_burn else 1.05
            elif abs(off_r) > 0.02:
                pitch_dir = 1 if off_r > 0 else -1
                sweep_hz = 1.0
            else:
                # Normal orbit: radial climb rate + latitude climb keeps motors actively showing pitch
                radial_rate = float(np.dot(r[0], v[0]) / (np.linalg.norm(r[0]) + 1e-9))
                pitch_signal = radial_rate if abs(radial_rate) > 0.002 else float(v[0][2])
                pitch_dir = 1 if pitch_signal >= 0 else -1
                sweep_hz = 0.75

            if pitch_dir > 0:
                ang = [sweep_angle(hz=sweep_hz, amp=65), 90]   # Moving UP -> M1 rotates continuously
            else:
                ang = [90, sweep_angle(hz=sweep_hz, amp=65)]   # Moving DOWN -> M2 rotates continuously

            top = self._top_threat(now)
            if in_burn:
                leds = [int(int(mono * 10) % 2 == 0)] * 4
                note = f"Thrusters firing ({'Pitch UP' if pitch_dir > 0 else 'Pitch DOWN'})"
            elif mono < self.flash["ok_until"]:
                leds[int(mono * 12) % 4] = 1
                note = "All clear"
            elif top:
                dt = top["tca"] - now
                c = top.get("cardinal", int(round(top.get("clock", 0) * 4 / 12)) % 4)
                if abs(dt) < 6:
                    leds = [int(int(mono * 8) % 2 == 0)] * 4
                    note = f"{top['name']} passing"
                else:
                    period = 1.0 if dt > 300 else 0.5 if dt > 60 else 0.2
                    on = int((mono % period) < period * 0.5)
                    leds[c] = on
                    note = f"{top['name']} from {cardinal_names[c]} ({'Pitch UP' if pitch_dir > 0 else 'Pitch DOWN'})"
            else:
                leds[0] = int(heartbeat)
                note = f"All clear ({'Pitch UP' if pitch_dir > 0 else 'Pitch DOWN'})"
        return {"leds": "".join(str(x) for x in leds), "angles": [int(a) for a in ang], "note": note}
