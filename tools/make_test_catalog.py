"""Make a FAKE catalogue for testing without a Space-Track account.

    python tools/make_test_catalog.py C:\\temp\\sentinel-test
    set SPACE_SENTINEL_DATA=C:\\temp\\sentinel-test      (PowerShell: $env:SPACE_SENTINEL_DATA="C:\\temp\\sentinel-test")
    python launcher.py

Every object is invented (names start with "FAKE"). Two of them, FAKE SAT A and
FAKE DEBRIS B, are set up to pass close to each other every half orbit, so the
catalogue screening has something to find. Never point this at your real data folder.
"""
import json
import math
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sgp4.api import WGS72, Satrec  # noqa: E402
from sgp4.exporter import export_tle  # noqa: E402

from backend.orbits import JD_1949, MU_WGS72, R_EARTH, UNIX_JD  # noqa: E402

TYPES = ["PAYLOAD", "ROCKET BODY", "DEBRIS", "TBA"]


def make(satnum, epoch_t, alt_km, incl_deg, raan_deg, u_deg, ecc=0.0005):
    a = R_EARTH + alt_km
    n = math.sqrt(MU_WGS72 / a ** 3) * 60.0
    s = Satrec()
    s.sgp4init(WGS72, "i", satnum, epoch_t / 86400.0 + UNIX_JD - JD_1949, 1e-5, 0.0, 0.0,
               ecc, 0.0, math.radians(incl_deg), math.radians(u_deg) % (2 * math.pi), n,
               math.radians(raan_deg) % (2 * math.pi))
    return export_tle(s)


def main():
    if len(sys.argv) < 2:
        sys.exit("usage: python tools/make_test_catalog.py <empty test folder>")
    out = Path(sys.argv[1])
    if (out / "catalog.json").exists() and "--overwrite" not in sys.argv:
        sys.exit(f"{out / 'catalog.json'} exists; add --overwrite to replace it.")
    out.mkdir(parents=True, exist_ok=True)
    rnd = random.Random(7)
    now = time.time()
    rows = []

    def add(nid, name, kind, *elements, **kw):
        l1, l2 = make(nid, now, *elements, **kw)
        rows.append({"NORAD_CAT_ID": str(nid), "OBJECT_NAME": name, "OBJECT_TYPE": kind,
                     "TLE_LINE1": l1, "TLE_LINE2": l2})

    # The pair that meets: same altitude and node, different inclination, at the node together
    # in ~12 minutes (and every half orbit after that).
    add(90001, "FAKE SAT A", "PAYLOAD", 550.0, 53.0, 40.0, -45.0)
    add(90002, "FAKE DEBRIS B", "DEBRIS", 550.6, 61.0, 40.0, -45.0)

    nid = 90010
    shells = [(400, 600, 0.45), (600, 900, 0.3), (900, 1500, 0.15), (19000, 20500, 0.03), (35780, 35790, 0.07)]
    for _ in range(9000):
        r, acc = rnd.random(), 0.0
        for lo, hi, w in shells:
            acc += w
            if r <= acc:
                break
        alt = rnd.uniform(lo, hi)
        incl = rnd.uniform(0, 5) if alt > 35000 else rnd.choice([rnd.uniform(0, 100), 97.5 + rnd.uniform(-1, 1)])
        kind = rnd.choices(TYPES, weights=[0.35, 0.08, 0.55, 0.02])[0]
        add(nid, f"FAKE {kind.split()[0]} {nid}", kind, alt, incl, rnd.uniform(0, 360), rnd.uniform(0, 360),
            ecc=rnd.uniform(0.0001, 0.01))
        nid += 1
    (out / "catalog.json").write_text(json.dumps({"fetched": now, "rows": rows}), encoding="utf-8")
    print(f"Wrote {len(rows)} fake objects to {out / 'catalog.json'}")


if __name__ == "__main__":
    main()
