"""Local web server: the API the globe page talks to, and the page itself.

It only listens on 127.0.0.1 (this computer). Every POST must be JSON, so other
web pages open in a browser cannot send commands to it.
"""
import logging
import sys
import threading
import time
from pathlib import Path

import numpy as np
from flask import Flask, Response, jsonify, request, send_from_directory

from . import board as board_mod
from .catalog import TYPE_NAMES, Catalog
from .mission import LAUNCH_SITES, Mission
from .spacetrack_client import SpaceTrackClient, SpaceTrackError, load_cached_catalog

log = logging.getLogger("space_sentinel")
BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
FRONTEND = BASE_DIR / "frontend"


class CatalogState:
    """Loads the cached catalogue at start-up and downloads a new one when asked."""

    def __init__(self, st, mission):
        self.st, self.mission = st, mission
        self.version = 0
        self.busy = None     # text of what is happening, or None
        self.error = None
        self._qlock = threading.Lock()
        self._running = False
        self._queued = None

    def _install(self, data):
        cat = Catalog(data)
        self.mission.set_catalog(cat)
        self.version += 1
        log.info("catalogue ready: %d objects", len(cat))

    def _run(self, label, job, queue=False):
        """Run job in the background. One job at a time; with queue=True a job asked for
        while another runs is started right after it."""
        def work(label, job):
            while True:
                try:
                    self.busy, self.error = label, None
                    job()
                except SpaceTrackError as exc:
                    self.error = str(exc)
                except Exception as exc:
                    log.exception("catalogue job failed")
                    self.error = f"{label} failed: {exc}"
                with self._qlock:
                    if not self._queued:
                        self.busy = None
                        self._running = False
                        return
                    label, job = self._queued
                    self._queued = None
        with self._qlock:
            if self._running:
                if not queue:
                    raise ValueError("Already working on the catalogue, please wait.")
                self._queued = (label, job)
                return
            self._running = True
        threading.Thread(target=work, args=(label, job), daemon=True).start()

    def start(self):
        def job():
            data = load_cached_catalog()
            if data["rows"]:
                self._install(data)
            saved = self.st.saved_credentials()
            if saved:
                self.busy = "Signing in to Space-Track"
                self.st.login(*saved)
                self._download(False)
        self._run("Loading the saved catalogue", job)

    def _download(self, force):
        self.busy = "Downloading the catalogue from Space-Track (about 30 s)"
        data, fresh = self.st.download_catalog(force=force)
        if fresh or not len(self.mission.catalog):
            self.busy = "Preparing objects"
            self._install(data)

    def refresh(self, force, queue=False):
        self._run("Download", lambda: self._download(force), queue)


def create_app():
    app = Flask(__name__, static_folder=None)
    st = SpaceTrackClient()
    mission = Mission()
    board = board_mod.Board(lambda: mission.board_frame(time.monotonic()))
    cat_state = CatalogState(st, mission)
    cat_state.start()
    app.config.update(MISSION=mission, BOARD=board, CATALOG_STATE=cat_state)

    def body():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON body.")
        return data

    def ok(**extra):
        return jsonify({"ok": True, **extra})

    @app.errorhandler(ValueError)
    def on_value_error(exc):
        return jsonify({"ok": False, "error": str(exc)}), 400

    @app.errorhandler(SpaceTrackError)
    def on_st_error(exc):
        return jsonify({"ok": False, "error": str(exc)}), 502

    @app.errorhandler(Exception)
    def on_error(exc):
        if hasattr(exc, "code") and hasattr(exc, "description"):  # normal HTTP errors such as 404
            return jsonify({"ok": False, "error": exc.description}), exc.code
        log.exception("unhandled error")
        return jsonify({"ok": False, "error": f"Internal error: {exc.__class__.__name__}"}), 500

    @app.after_request
    def no_cache(resp):
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
        return resp

    # ---------- page ----------
    @app.get("/")
    def index():
        return send_from_directory(FRONTEND, "index.html")

    @app.get("/<path:name>")
    def static_files(name):
        return send_from_directory(FRONTEND, name)

    # ---------- Space-Track and the catalogue ----------
    @app.get("/api/status")
    def status():
        cat = mission.catalog
        return ok(logged_in=st.logged_in, username=st.username,
                  saved_login=st.saved_credentials() is not None,
                  catalog={"count": len(cat), "counts": cat.counts(), "fetched": cat.fetched,
                           "age_s": time.time() - cat.fetched if cat.fetched else None,
                           "version": cat_state.version, "busy": cat_state.busy, "error": cat_state.error},
                  sites=[{"key": k, "name": v[0], "lat": v[1], "lon": v[2]} for k, v in LAUNCH_SITES.items()])

    @app.post("/api/login")
    def login():
        b = body()
        user, pw = (b.get("username") or "").strip(), b.get("password") or ""
        if not user or not pw:
            raise ValueError("Type your Space-Track username and password.")
        st.login(user, pw)
        if b.get("remember"):
            st.save_credentials(user, pw)
        cat_state.refresh(False, queue=True)
        return ok()

    @app.post("/api/logout")
    def logout():
        st.logout()
        if body().get("forget"):
            st.forget_credentials()
        return ok()

    @app.post("/api/catalog/refresh")
    def refresh():
        if not st.logged_in:
            raise ValueError("Sign in to Space-Track first.")
        cat_state.refresh(True)
        return ok()

    @app.get("/api/catalog")
    def catalog_meta():
        return ok(version=cat_state.version, **mission.catalog.meta())

    @app.get("/api/positions")
    def positions():
        cat, t = mission.catalog, mission.clock.t
        data = cat.positions(t)
        return Response(np.ascontiguousarray(data, dtype="<f4").tobytes(), mimetype="application/octet-stream",
                        headers={"X-Time": repr(t), "X-Count": str(len(data)),
                                 "X-Catalog-Version": str(cat_state.version)})

    @app.get("/api/search")
    def search():
        kinds = [k for k in (request.args.get("kinds") or ",".join(TYPE_NAMES)).split(",") if k in TYPE_NAMES]
        return ok(results=mission.catalog.search(request.args.get("q", ""), kinds))

    # ---------- the mission ----------
    @app.post("/api/primary")
    def primary():
        b = body()
        if "launch" in b:
            L = b["launch"]
            mission.launch(L.get("name", ""), L.get("site", ""), float(L.get("alt_km", 550)),
                           float(L.get("incl_deg", 45)))
        else:
            mission.select(int(b.get("id")))
        return ok()

    @app.post("/api/debris")
    def debris():
        if body().get("action") == "clear":
            mission.clear_debris()
        else:
            mission.spawn_debris()
        return ok()

    @app.post("/api/clock")
    def clock():
        b = body()
        mission.set_clock(speed=b.get("speed"), paused=b.get("paused"), live=bool(b.get("live")))
        return ok()

    @app.post("/api/settings")
    def settings():
        mission.update_settings(body())
        return ok(settings=mission.settings)

    @app.post("/api/dodge")
    def dodge():
        mission.manual_dodge(str(body().get("key")))
        return ok()

    @app.get("/api/snapshot")
    def snapshot():
        return ok(**mission.snapshot(), board_link=board.status())

    # ---------- the ESP8266 board ----------
    @app.get("/api/board")
    def board_status():
        return ok(**board.status())

    @app.get("/api/board/ports")
    def board_ports():
        return ok(ports=board_mod.list_ports())

    @app.post("/api/board")
    def board_config():
        b = body()
        board.configure(b.get("mode", "off"), b.get("port", ""), b.get("host", ""))
        return ok(**board.status())

    @app.post("/api/board/test")
    def board_test():
        board.start_test()
        return ok()

    return app
