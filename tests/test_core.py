"""Core checks, no internet and no Space-Track account needed.

    python -m unittest discover -s tests -v
"""
import math
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SPACE_SENTINEL_DATA", tempfile.mkdtemp(prefix="sentinel-test-"))  # never the real folder

import numpy as np  # noqa: E402

from backend import orbits as ob  # noqa: E402
from backend import screening  # noqa: E402
from backend.board import encode, test_frames  # noqa: E402
from backend.catalog import Catalog  # noqa: E402
from backend.mission import ASCENT_S, HIT_KM, Mission, Plan, path_fn  # noqa: E402
from tools.fake_board import parse  # noqa: E402
from tools.make_test_catalog import make  # noqa: E402


def row(nid, name, kind, *elements):
    l1, l2 = make(nid, time.time(), *elements)
    return {"NORAD_CAT_ID": str(nid), "OBJECT_NAME": name, "OBJECT_TYPE": kind, "TLE_LINE1": l1, "TLE_LINE2": l2}


def small_catalog():
    rows = [row(90001, "FAKE SAT A", "PAYLOAD", 550.0, 53.0, 40.0, -45.0),
            row(90002, "FAKE DEBRIS B", "DEBRIS", 550.6, 61.0, 40.0, -45.0),
            row(90003, "FAKE FAR", "ROCKET BODY", 1200.0, 80.0, 200.0, 10.0)]
    return Catalog({"fetched": time.time(), "rows": rows})


def mission(cat=None):
    m = Mission(autostart=False)
    m.clock.paused = True  # tests move the clock by hand
    if cat is not None:
        m.set_catalog(cat)
    return m


class OrbitMaths(unittest.TestCase):
    def test_cw_identity_at_zero(self):
        rr, rv, vr, vv = ob.cw_blocks(0.0011, 0.0)
        np.testing.assert_allclose(rr[0], np.eye(3), atol=1e-12)
        np.testing.assert_allclose(vv[0], np.eye(3), atol=1e-12)
        np.testing.assert_allclose(rv[0], 0, atol=1e-12)

    def test_kepler_keeps_circular_radius(self):
        r0 = np.array([7000.0, 0, 0])
        v0 = np.array([0, math.sqrt(ob.MU / 7000.0), 0])
        pos, _ = ob.kepler_states(r0, v0, np.linspace(0, 6000, 50))
        np.testing.assert_allclose(np.linalg.norm(pos, axis=1), 7000.0, rtol=1e-6)

    def test_rtn_axes(self):
        M = ob.rtn_matrices(np.array([7000.0, 0, 0]), np.array([0, 7.5, 0]))[0]
        np.testing.assert_allclose(M[:, 0], [1, 0, 0])   # radial
        np.testing.assert_allclose(M[:, 1], [0, 1, 0])   # along-track
        np.testing.assert_allclose(M[:, 2], [0, 0, 1])   # orbit normal


class Screening(unittest.TestCase):
    def test_finds_the_crossing_pair(self):
        m = mission(small_catalog())
        m.select(90001)
        m._screen_once()
        names = [t["name"] for t in m.threats]
        self.assertIn("FAKE DEBRIS B", names)
        self.assertNotIn("FAKE FAR", names)
        th = next(t for t in m.threats if t["name"] == "FAKE DEBRIS B")
        self.assertLess(th["miss_km"], 10)
        self.assertIn(th["clock"], range(12))


class Launch(unittest.TestCase):
    def test_pad_and_smooth_insertion(self):
        m = mission()
        m.launch("T", "canaveral", 550, 51.6)
        L, p = m.primary.launch, m.primary
        r, _, _ = p.base([L["t0"]])
        lat, lon, alt = ob.latlon_alt(r[0], L["t0"])
        self.assertAlmostEqual(lat, 28.49, delta=0.2)
        self.assertAlmostEqual(lon, -80.58, delta=0.2)
        self.assertLess(abs(alt), 1.0)
        before, v_before, _ = p.base([L["t_ins"] - 0.01])
        after, v_after, _ = ob.sgp4_states(p.sat, [L["t_ins"] + 0.01])
        self.assertLess(np.linalg.norm(before[0] - after[0]), 0.5)        # no jump at orbit insertion
        self.assertLess(np.linalg.norm(v_before[0] - v_after[0]), 0.05)

    def test_inclination_below_latitude_is_refused(self):
        with self.assertRaises(ValueError):
            mission().launch("T", "baikonur", 550, 30)


class DodgeAndReturn(unittest.TestCase):
    def test_test_debris_is_dodged_and_satellite_returns(self):
        m = mission()
        m.launch("T", "sriharikota", 550, 45)
        m.clock.t = m.primary.t_orbit + 5
        m._tick()
        m.spawn_debris(300)
        m._screen_once()
        th = [t for t in m.threats if t["simulated"]][0]
        self.assertLess(th["miss_km"], 0.5)                   # really on a collision course
        self.assertTrue(any(b["kind"] == "dodge" for b in m.plan.burns))
        tca = th["tca"]
        end = max(b["t"] for b in m.plan.burns) + 30
        while m.clock.t < end:
            m.clock.t += 2
            m._tick()
            if int(m.clock.t) % 10 < 2:
                m._screen_once()
        texts = [e["text"] for e in m.events]
        passes = [t for t in texts if t.startswith(th["name"] + " passed")]
        self.assertEqual(len(passes), 1, texts)            # reported once, not twice
        self.assertIn("safe", passes[0])
        self.assertTrue(any("back on the original orbit" in t for t in texts), texts)
        self.assertLess(np.linalg.norm(m.plan.states([m.clock.t])[0][0]), 0.01)
        obj = m.debris[0].states if m.debris else None
        if obj:  # the planned path really clears the debris
            res = screening._refine(obj, path_fn(m.primary, m.plan), tca, 10)
            self.assertGreaterEqual(res[1], m.settings["safe_km"])

    def test_plan_two_impulse_return_ends_at_zero(self):
        n = 2 * math.pi / 5700
        p = Plan(n)
        p.add(0, np.array([0.0, -0.003, 0.0]), "dodge", "x")
        m = mission()
        m.primary = type("P", (), {"period_s": 5700.0})()
        m.plan = p
        m.clock.t = 0
        m._plan_return(1000)
        off = p.states([max(b["t"] for b in p.burns) + 100])[0][0]
        self.assertLess(np.linalg.norm(off), 1e-6)


class Collision(unittest.TestCase):
    def test_undodged_debris_destroys_both(self):
        m = mission()
        m.update_settings({"auto_dodge": False})
        m.launch("T", "sriharikota", 550, 45)
        m.clock.t = m.primary.t_orbit + 5
        m._tick()
        m.spawn_debris(300)
        m._screen_once()
        th = [t for t in m.threats if t["simulated"]][0]
        self.assertLess(th["miss_km"], HIT_KM)              # on course to hit
        while m.clock.t < th["tca"] + 5:
            m.clock.t += 0.5
            m._tick()
            if int(m.clock.t) % 10 == 0:
                m._screen_once()
        p = m.primary
        self.assertIsNotNone(p.wreck)
        self.assertAlmostEqual(p.wreck["t"], th["tca"], delta=1)
        self.assertEqual(m.debris, [])                        # the debris is gone too
        texts = [e["text"] for e in m.events]
        self.assertEqual(sum(t.startswith("COLLISION") for t in texts), 1, texts)
        self.assertFalse(any(" passed " in t for t in texts), texts)
        snap = m.snapshot()
        self.assertEqual(snap["primary"]["status"], "Destroyed")
        self.assertEqual(snap["threats"], [])
        self.assertEqual(m.board_frame(time.monotonic())["note"], "Collision!")
        with self.assertRaises(ValueError):
            m.spawn_debris()
        m.set_clock(live=True)                                # Live brings everything back
        self.assertIsNone(m.primary.wreck)

    def test_full_speed_dodge_and_collision(self):
        for auto in (True, False):
            m = mission()
            m.set_clock(speed=120)
            m.update_settings({"auto_dodge": auto})
            m.launch("T", "sriharikota", 550, 45)
            m.clock.t = m.primary.t_orbit + 5
            m._tick()
            m.spawn_debris(300)
            t_e = m.debris[0].t_e
            next_check = m.clock.t + 48                        # first check ends ~0.4 s later = 48 s at 120x
            while m.clock.t < t_e + 300:
                m.clock.t += 6                                 # 120x, one tick every 0.05 s
                m._tick()
                self.assertEqual(m.clock.effective, 120)       # never slowed down
                if m.clock.t >= next_check:
                    m._screen_once()
                    next_check += 60
            texts = [e["text"] for e in m.events]
            if auto:
                self.assertIsNone(m.primary.wreck, texts)
                self.assertTrue(any(" passed " in t and "safe" in t for t in texts), texts)
            else:
                self.assertIsNotNone(m.primary.wreck, texts)
                self.assertEqual(sum(t.startswith("COLLISION") for t in texts), 1, texts)

    def test_test_debris_is_listed_before_the_catalogue_check(self):
        m = mission(small_catalog())
        m.select(90001)
        m.update_settings({"auto_dodge": False})
        m.spawn_debris(300)
        listed = []
        real = screening.screen

        def spy(*args, **kwargs):
            if "catalog" in kwargs:
                listed.append([t["name"] for t in m.threats])
            return real(*args, **kwargs)

        with mock.patch.object(screening, "screen", spy):
            m._screen_once()
        self.assertEqual(len(listed), 1)
        self.assertTrue(any(n.startswith("TEST DEBRIS") for n in listed[0]), listed)

    def test_near_miss_distance_is_precise(self):
        m = mission()
        m.update_settings({"auto_dodge": False})
        m.launch("T", "canaveral", 550, 51.6)
        m.clock.t = m.primary.t_orbit + 5
        m._tick()
        for k in range(4):                                     # all four crossing angles
            m.spawn_debris(120 + 40 * k)
        m._screen_once()
        fn = path_fn(m.primary, m.plan)
        sims = [t for t in m.threats if t["simulated"]]
        self.assertEqual(len(sims), 4)
        for th in sims:
            d = next(x for x in m.debris if str(x.id) == th["key"])
            ts = th["tca"] + np.arange(-0.05, 0.05, 0.0005)    # brute force, 5 m apart
            brute = np.min(np.linalg.norm(d.states(ts)[0] - fn(ts)[0], axis=1))
            self.assertAlmostEqual(th["miss_km"], brute, delta=0.002)
            self.assertLess(th["miss_km"], HIT_KM)

    def test_removed_objects_are_skipped(self):
        m = mission(small_catalog())
        m.removed.add(90002)
        m.select(90001)
        m._screen_once()
        self.assertNotIn("FAKE DEBRIS B", [t["name"] for t in m.threats])
        with self.assertRaises(ValueError):
            m.select(90002)


class Board(unittest.TestCase):
    def test_frame_format_round_trips(self):
        f = {"leds": "1001", "angles": [90, 45]}
        self.assertEqual(encode(f), b"F,1001,90,45\n")
        self.assertEqual(parse(encode(f).decode().strip()), ("1001", [90, 45]))

    def test_bad_lines_are_ignored(self):
        for bad in ["", "F,", "F,100,90,90", "F,10002,90,90", "X,1000,1,2",
                    "F,1000,90"]:
            self.assertIsNone(parse(bad), bad)

    def test_board_frame_shapes(self):
        m = mission()
        for frame in [m.board_frame(time.monotonic())] + test_frames():
            self.assertEqual(len(frame["leds"]), 4)
            self.assertEqual(len(frame["angles"]), 2)
            self.assertTrue(all(0 <= a <= 180 for a in frame["angles"]))


if __name__ == "__main__":
    unittest.main()
