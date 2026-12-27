"""Link to the ESP8266 board.

Ten times a second the app sends the board one short line of text:

    F,<4 LEDs as 0/1>,<servo 1>,<servo 2>\n
    e.g.  F,1000,90,90

LEDs follow a 4-point compass starting at the front of the satellite (clockwise):
    0=N, 1=E, 2=S, 3=W

Motor values are SG90 servo angles 0-180 (90 = centre).
The board answers "OK" about once a second so the app can tell it is alive.

Two ways to connect:
- usb  - the USB cable (a serial port such as COM5).
- wifi - UDP packets to the board's IP address, port 4210.
"""
import json
import socket
import threading
import time

from .spacetrack_client import DATA_DIR

SETTINGS_FILE = DATA_DIR / "board.json"
BAUD = 115200
UDP_PORT = 4210
SEND_EVERY = 0.1       # seconds between frames
ALIVE_S = 3.0          # board counts as connected if it answered within this time
TEST_STEP = 0.30       # seconds per step of the self-test sequence
CARDINALS = ("N", "E", "S", "W")


def list_ports():
    try:
        from serial.tools import list_ports as lp
    except ImportError:
        return []
    return [{"device": p.device, "description": p.description or p.device} for p in lp.comports()]


def encode(frame):
    return "F,{},{}\n".format(frame["leds"], ",".join(str(int(a)) for a in frame["angles"][:2])).encode()


def test_frames():
    """Each of the 4 compass LEDs (N, E, S, W) in turn, then both SG90 servos sweep 0 -> 180 -> 90."""
    frames = []
    for i, label in enumerate(CARDINALS):
        frames.append({
            "leds": "".join("1" if j == i else "0" for j in range(4)),
            "angles": [90, 90],
            "note": f"Test: LED {label}",
        })
    for k in range(2):
        for a in (0, 180, 90):
            ang = [90, 90]
            ang[k] = a
            for _ in range(3):  # hold each position ~0.9 s so the SG90 reaches it
                frames.append({
                    "leds": "1111" if a == 180 else "0000",
                    "angles": ang,
                    "note": f"Test: SG90 motor {k + 1} to {a} degrees",
                })
    return frames


class Board:
    def __init__(self, make_frame):
        self.make_frame = make_frame
        try:
            saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        self.settings = {"mode": "off", "port": "", "host": ""}
        self.settings.update({k: saved[k] for k in self.settings if isinstance(saved.get(k), str)})
        self.serial = None
        self.sock = None
        self.last_ok = 0.0
        self.hello = False
        self.error = None
        self.frame = None
        self._test = None  # (frames, start time)
        self._lock = threading.Lock()
        self._retry_at = 0.0
        self._rx = b""
        threading.Thread(target=self._loop, daemon=True).start()

    # ---------- settings ----------
    def configure(self, mode, port="", host=""):
        if mode not in ("off", "usb", "wifi"):
            raise ValueError("Mode must be off, usb or wifi.")
        host = (host or "").strip().removeprefix("http://").strip("/")
        if mode == "usb" and not port:
            raise ValueError("Choose the board's USB port (plug the board in, then refresh the list).")
        if mode == "wifi" and not host:
            raise ValueError("Type the IP address the board printed when it joined Wi-Fi (e.g. 192.168.4.1).")
        with self._lock:
            self._close()
            self.settings = {"mode": mode, "port": port or "", "host": host}
            self.error, self.last_ok, self.hello, self._retry_at = None, 0.0, False, 0.0
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps(self.settings), encoding="utf-8")

    def start_test(self):
        self._test = (test_frames(), time.monotonic())

    def status(self):
        return {**self.settings, "connected": time.time() - self.last_ok < ALIVE_S, "hello": self.hello,
                "error": self.error, "frame": self.frame, "testing": self._test is not None}

    # ---------- link ----------
    def _close(self):
        self._rx = b""
        for attr in ("serial", "sock"):
            h = getattr(self, attr)
            if h is not None:
                try:
                    h.close()
                except Exception:
                    pass
                setattr(self, attr, None)

    def _open(self):
        mode = self.settings["mode"]
        if mode == "usb" and self.serial is None:
            import serial  # pyserial
            s = serial.serial_for_url(self.settings["port"], do_not_open=True)
            s.baudrate, s.timeout, s.write_timeout = BAUD, 0, 0.5
            s.dtr = s.rts = False
            s.open()
            self.serial = s
        elif mode == "wifi" and self.sock is None:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setblocking(False)
            self.sock = s

    def _read_replies(self):
        lines = []
        if self.serial is not None:
            self._rx += self.serial.read(4096)
            *done, self._rx = self._rx.split(b"\n")
            self._rx = self._rx[-256:]
            lines = [d.decode(errors="ignore") for d in done]
        elif self.sock is not None:
            try:
                while True:
                    data, _ = self.sock.recvfrom(256)
                    lines += data.decode(errors="ignore").splitlines()
            except OSError:
                pass
        for line in lines:
            line = line.strip()
            if line.startswith("OK"):
                self.last_ok = time.time()
            elif "HELLO SPACE SENTINEL" in line:
                self.hello, self.last_ok = True, time.time()

    def _current_frame(self):
        if self._test:
            frames, start = self._test
            k = int((time.monotonic() - start) / TEST_STEP)
            if k < len(frames):
                return frames[k]
            self._test = None
        return self.make_frame()

    def _loop(self):
        while True:
            time.sleep(SEND_EVERY)
            try:
                self.frame = self._current_frame()
            except Exception as exc:
                self.error = f"Could not build the board frame: {exc}"
                continue
            with self._lock:
                if self.settings["mode"] == "off" or time.monotonic() < self._retry_at:
                    continue
                try:
                    self._open()
                    msg = encode(self.frame)
                    if self.serial is not None:
                        self.serial.write(msg)
                    elif self.sock is not None:
                        self.sock.sendto(msg, (self.settings["host"], UDP_PORT))
                    self._read_replies()
                    self.error = None
                except Exception as exc:
                    self._close()
                    self._retry_at = time.monotonic() + 2.0
                    if self.settings["mode"] == "usb":
                        self.error = (f"Cannot use {self.settings['port']}: is the board plugged in and the "
                                      f"Arduino Serial Monitor closed? ({exc.__class__.__name__})")
                    else:
                        self.error = f"Cannot send to {self.settings['host']} ({exc.__class__.__name__})."
