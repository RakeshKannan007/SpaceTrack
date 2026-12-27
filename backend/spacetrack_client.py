"""Space-Track access: sign-in, polite rate limiting and an on-disk catalogue cache.

The app needs only one Space-Track query: the latest element set (GP) of every object
still in orbit. Space-Track asks that this full-catalogue query run no more than once
an hour, so the result is cached in catalog.json and reused until it is an hour old.
"""
import json
import os
import threading
import time
from pathlib import Path

import requests

BASE = "https://www.space-track.org"
LOGIN_URL = BASE + "/ajaxauth/login"

# SPACE_SENTINEL_DATA lets you point the app at another folder (handy for testing).
DATA_DIR = Path(os.environ.get("SPACE_SENTINEL_DATA") or Path.home() / ".space_sentinel")
CATALOG_FILE = DATA_DIR / "catalog.json"

CATALOG_TTL = 3600       # Space-Track: full-catalogue GP query at most once per hour
MIN_REQUEST_GAP = 2.5    # seconds between requests, keeps us under 30 per minute
KEYRING_SERVICE = "SpaceSentinel-SpaceTrack"

# Every object in orbit with an element set from the last 30 days, only the fields we use.
CATALOG_QUERY = ("/class/gp/decay_date/null-val/epoch/>now-30"
                 "/predicates/NORAD_CAT_ID,OBJECT_NAME,OBJECT_TYPE,TLE_LINE1,TLE_LINE2"
                 "/orderby/NORAD_CAT_ID/format/json")


class SpaceTrackError(Exception):
    pass


def load_cached_catalog():
    try:
        return json.loads(CATALOG_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"fetched": 0, "rows": []}


def save_catalog(data):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CATALOG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(CATALOG_FILE)  # atomic swap: a crash never leaves half a file


class SpaceTrackClient:
    def __init__(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.session = None
        self.username = None
        self._lock = threading.Lock()
        self._last_request = 0.0

    # ---------- sign-in ----------
    @property
    def logged_in(self):
        return self.session is not None

    def login(self, username, password):
        s = requests.Session()
        try:
            r = s.post(LOGIN_URL, data={"identity": username, "password": password}, timeout=30)
        except requests.RequestException as exc:
            raise SpaceTrackError(f"Could not reach Space-Track ({exc.__class__.__name__}). "
                                  "Check the internet connection.")
        # A rejected login can come back as HTTP 200 with "Failed" in the body.
        if r.status_code != 200 or "failed" in r.text.lower():
            raise SpaceTrackError("Space-Track rejected the username or password.")
        self.session, self.username = s, username

    def logout(self):
        self.session, self.username = None, None

    @staticmethod
    def saved_credentials():
        try:
            import keyring
            user = keyring.get_password(KEYRING_SERVICE, "username")
            pw = keyring.get_password(KEYRING_SERVICE, user) if user else None
            return (user, pw) if user and pw else None
        except Exception:
            return None

    @staticmethod
    def save_credentials(username, password):
        import keyring  # Windows Credential Manager, never a plain file
        keyring.set_password(KEYRING_SERVICE, "username", username)
        keyring.set_password(KEYRING_SERVICE, username, password)

    @staticmethod
    def forget_credentials():
        try:
            import keyring
            user = keyring.get_password(KEYRING_SERVICE, "username")
            if user:
                keyring.delete_password(KEYRING_SERVICE, user)
            keyring.delete_password(KEYRING_SERVICE, "username")
        except Exception:
            pass

    # ---------- queries ----------
    def _query(self, path):
        if not self.session:
            raise SpaceTrackError("Sign in to Space-Track first.")
        with self._lock:
            wait = MIN_REQUEST_GAP - (time.time() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            try:
                r = self.session.get(f"{BASE}/basicspacedata/query{path}", timeout=300)
            except requests.RequestException as exc:
                raise SpaceTrackError(f"Request to Space-Track failed ({exc.__class__.__name__}).")
            finally:
                self._last_request = time.time()
        if r.status_code == 401:
            self.session = None
            raise SpaceTrackError("The Space-Track session expired. Sign in again.")
        if r.status_code == 429:
            raise SpaceTrackError("Space-Track rate limit reached. Wait a few minutes and try again.")
        if r.status_code != 200:
            raise SpaceTrackError(f"Space-Track returned HTTP {r.status_code}.")
        try:
            return r.json()
        except ValueError:
            raise SpaceTrackError("Space-Track returned data that was not valid JSON.")

    def download_catalog(self, force=False):
        """Return the catalogue, downloading it only if the cache is older than an hour."""
        cached = load_cached_catalog()
        age = time.time() - cached["fetched"]
        if cached["rows"] and age < CATALOG_TTL and not force:
            return cached, False
        if cached["rows"] and age < CATALOG_TTL:
            mins = int((CATALOG_TTL - age) / 60) + 1
            raise SpaceTrackError(f"The catalogue is less than an hour old. Space-Track asks for at most "
                                  f"one full download per hour; try again in {mins} min.")
        rows = self._query(CATALOG_QUERY)
        data = {"fetched": time.time(), "rows": rows}
        save_catalog(data)
        return data, True
