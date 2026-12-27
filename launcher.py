"""Start Space Sentinel: the local server plus a desktop window (or your web browser).

    python launcher.py            desktop window (falls back to the browser)
    python launcher.py --browser  always use the web browser
"""
import logging
import socket
import sys
import threading
import time
import webbrowser

from backend.spacetrack_client import DATA_DIR

DATA_DIR.mkdir(parents=True, exist_ok=True)  # must exist before the log file is opened
logging.basicConfig(filename=DATA_DIR / "app.log", level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for(port, timeout=15):
    end = time.time() + timeout
    while time.time() < end:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.1)
    return False


def main():
    from backend.server import create_app
    app = create_app()
    port = int(next((a.split("=")[1] for a in sys.argv if a.startswith("--port=")), 0)) or free_port()
    threading.Thread(target=lambda: app.run(host="127.0.0.1", port=port, threaded=True, use_reloader=False),
                     daemon=True).start()
    if not wait_for(port):
        logging.error("Backend did not start")
    url = f"http://127.0.0.1:{port}/"
    if "--browser" not in sys.argv:
        try:
            import webview
            webview.create_window("Space Sentinel", url, width=1440, height=900, min_size=(1000, 650),
                                  background_color="#05070B")
            webview.start()
            return
        except Exception as exc:  # pywebview missing or no WebView2 runtime
            logging.warning("desktop window unavailable (%s), using the browser", exc)
    print(f"Space Sentinel is running at {url}  (press Ctrl+C to stop)")
    webbrowser.open(url)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
