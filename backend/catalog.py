"""The object catalogue: every Space-Track object, ready for fast SGP4 propagation."""
import numpy as np

from . import orbits as ob

TYPE_CODES = {"PAYLOAD": 0, "ROCKET BODY": 1, "DEBRIS": 2}  # anything else -> 3 (other)
TYPE_NAMES = ["payload", "rocket", "debris", "other"]


class Catalog:
    def __init__(self, data=None):
        data = data or {"fetched": 0, "rows": []}
        self.fetched = data.get("fetched", 0)
        self.ids, self.names, self.types, self.sats = [], [], [], []
        for row in data.get("rows", []):
            try:
                sat = ob.satrec_from_tle(row["TLE_LINE1"], row["TLE_LINE2"])
            except Exception:
                continue  # a malformed element set: skip the object
            if sat.error:
                continue
            self.ids.append(int(row["NORAD_CAT_ID"]))
            self.names.append((row.get("OBJECT_NAME") or "").strip() or "(unnamed)")
            self.types.append(TYPE_CODES.get((row.get("OBJECT_TYPE") or "").upper(), 3))
            self.sats.append(sat)
        self.index = {nid: i for i, nid in enumerate(self.ids)}
        self.types_arr = np.array(self.types, dtype=np.int8)
        pa = np.array([ob.perigee_apogee_km(s) for s in self.sats]).reshape(-1, 2)
        self.perigee, self.apogee = pa[:, 0], pa[:, 1]
        self.array = ob.make_array(self.sats) if self.sats else None
        self._subset_key, self._subset = None, None

    def __len__(self):
        return len(self.ids)

    def counts(self):
        c = np.bincount(self.types_arr, minlength=4) if len(self) else np.zeros(4, int)
        return {TYPE_NAMES[i]: int(c[i]) for i in range(4)}

    def meta(self):
        """Names and types for the globe (sent once; positions come separately)."""
        return {"ids": self.ids, "names": self.names, "types": self.types, "fetched": self.fetched}

    def positions(self, t):
        """All objects at one time -> float32 array (N, 6): x, y, z km and vx, vy, vz km/s.

        Objects SGP4 cannot propagate (decayed, bad elements) come back as NaN.
        """
        if self.array is None:
            return np.zeros((0, 6), np.float32)
        r, v, ok = ob.sgp4_many(self.array, [t])
        out = np.concatenate([r[:, 0], v[:, 0]], axis=1).astype(np.float32)
        out[~ok[:, 0]] = np.nan
        return out

    def find(self, nid):
        i = self.index.get(int(nid))
        if i is None:
            return None
        return {"id": self.ids[i], "name": self.names[i], "type": TYPE_NAMES[self.types[i]], "sat": self.sats[i]}

    def search(self, q, kinds, limit=40):
        q = (q or "").strip().upper()
        out = []
        for i, nid in enumerate(self.ids):
            if TYPE_NAMES[self.types[i]] not in kinds:
                continue
            if q:
                if q.isdigit():
                    if not str(nid).startswith(q):
                        continue
                elif q not in self.names[i].upper():
                    continue
            out.append({"id": nid, "name": self.names[i], "type": TYPE_NAMES[self.types[i]]})
            if len(out) >= limit:
                break
        return out

    def band(self, lo_km, hi_km, exclude=None, chunk=2500):
        """Objects whose orbit overlaps an altitude band, as a list of (indices, SatrecArray)
        chunks. Cached, because the same band is screened again every few seconds."""
        key = (round(lo_km), round(hi_km), exclude)
        if key != self._subset_key:
            idx = np.where((self.perigee <= hi_km) & (self.apogee >= lo_km))[0]
            if exclude is not None and exclude in self.index:
                idx = idx[idx != self.index[exclude]]
            chunks = [(idx[s:s + chunk], ob.make_array([self.sats[i] for i in idx[s:s + chunk]]))
                      for s in range(0, len(idx), chunk)]
            self._subset_key, self._subset = key, chunks
        return self._subset
