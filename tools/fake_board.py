"""A pretend ESP8266 board for testing the app without hardware.

It understands exactly the same messages as the real sketch and prints what the
LEDs and motors would do.

    python tools/fake_board.py              Wi-Fi style: in the app choose Wi-Fi, address 127.0.0.1
    python tools/fake_board.py --serial     USB style: listens on socket://127.0.0.1:7777
                                            (set the board port to that text through the API)
"""
import socket
import sys
import time

MOTORS = ["M1 Pitch UP", "M2 Pitch DOWN"]
CARDINALS = ["N", "E", "S", "W"]


def parse(line):
    """Same rules as handleMessage() in the sketch. Returns (leds, angles) or None."""
    if not line.startswith("F,") or len(line) < 10:
        return None
    leds = line[2:6]
    if any(c not in "01" for c in leds) or line[6] != ",":
        return None
    try:
        angles = [max(0, min(180, int(x))) for x in line[7:].split(",")]
    except ValueError:
        return None
    return (leds, angles) if len(angles) == 2 else None


def show(leds, angles):
    active = " ".join(CARDINALS[i] for i, c in enumerate(leds) if c == "1") or "none"
    motors = "  ".join(f"{n} {a:3d}" for n, a in zip(MOTORS, angles))
    print(f"\rLEDs [{leds}] ({active:<10})  {motors}   ", end="", flush=True)


def run_udp(port=4210):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", port))
    print(f"Fake board listening for Wi-Fi (UDP) messages on 127.0.0.1:{port}")
    last_ok = 0.0
    while True:
        data, addr = s.recvfrom(256)
        frame = parse(data.decode(errors="ignore").strip())
        if frame:
            show(*frame)
            if time.time() - last_ok > 1:
                s.sendto(b"OK\n", addr)
                last_ok = time.time()


def run_serial(port=7777):
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(1)
    print(f"Fake board waiting for the app on socket://127.0.0.1:{port}")
    while True:
        conn, _ = srv.accept()
        conn.sendall(b"HELLO SPACE SENTINEL\n")
        buf, last_ok = b"", 0.0
        with conn:
            while True:
                try:
                    data = conn.recv(256)
                except OSError:  # the app closed the port abruptly
                    data = b""
                if not data:
                    print("\napp disconnected")
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    frame = parse(line.decode(errors="ignore").strip())
                    if frame:
                        show(*frame)
                        if time.time() - last_ok > 1:
                            conn.sendall(b"OK\n")
                            last_ok = time.time()


if __name__ == "__main__":
    try:
        run_serial() if "--serial" in sys.argv else run_udp()
    except KeyboardInterrupt:
        print()
