# Space Sentinel

Real-time orbital debris tracking, conjunction screening, and automated collision-avoidance simulation with live hardware telemetry on an ESP8266 board.

Space Sentinel pulls the active Space-Track.org GP element-set catalogue, propagates every object on a 3D Three.js globe using SGP4, screens close approaches in the satellite's RTN frame, plans two-impulse Clohessy-Wiltshire avoidance and return burns, and streams live status frames to a physical ESP8266 desk model.

> For a full technical walkthrough, diagrams, and test results, see [`docs/Space-Sentinel-Report.pdf`](docs/Space-Sentinel-Report.pdf).

## Preview

### Automated Collision Avoidance
![Space Sentinel automated dodge manoeuvre](docs/assets/demo-dodge.gif)

### Simulated Rocket Launch
![Space Sentinel rocket launch from Sriharikota](docs/assets/demo-launch.gif)

## Features

- **Live 3D Globe & Full Catalogue**: Displays satellites, rocket bodies, and debris propagated via SGP4 alongside interactive filtering, search (by name or NORAD ID), and custom simulated launches from 7 launch sites.
- **Conjunction Screening & Autopilot**: Continuously looks ahead for close approaches, simulates collision-course test debris, detects collisions within 100 m, and executes automated dodge and return burns using Clohessy-Wiltshire relative motion.
- **Side, Top & 3D Close-Up Views**: Follows your satellite (or climbing rocket) in real time with simulation speeds from `1x` to `120x`, pause, and jump-to-live controls.
- **ESP8266 Hardware Telemetry**: Streams 10 Hz frames (`F,<N><E><S><W>,<M1>,<M2>`) over Wi-Fi (UDP port `4210`) or USB serial (`115200` baud) to drive 4 compass LEDs and 2 SG90 pitch servos directly from the ESP8266 `VU` (`5V`) pin.
- **No Credentials in Repo**: Space-Track passwords are never saved to project files; optional "Remember me" uses the OS keyring (e.g., Windows Credential Manager).

## Project Structure

```text
space-sentinel/
├── launcher.py                 # Entry point: starts local Flask server + desktop window (or browser)
├── requirements.txt            # Python dependencies
├── backend/
│   ├── server.py               # Local HTTP/JSON API (127.0.0.1 only)
│   ├── mission.py              # Simulation clock, launches, autopilot, collisions, board frames
│   ├── orbits.py               # SGP4, two-body Kepler, and Clohessy-Wiltshire maths
│   ├── screening.py            # Coarse + refined close-approach screening (RTN frame)
│   ├── catalog.py              # Catalogue loading, filtering, altitude-band caching
│   ├── spacetrack_client.py    # Space-Track login, rate limiting, hourly on-disk cache
│   └── board.py                # ESP8266 Wi-Fi (UDP) and USB serial transport
├── frontend/
│   ├── index.html              # Single-screen UI
│   ├── style.css               # Dark-theme styling
│   ├── app.js                  # API polling, controls, and panel rendering
│   ├── globe.js                # 3D Earth & catalogue point cloud (Three.js)
│   ├── closeup.js              # Side & top RTN close-up canvases
│   ├── view3d.js               # 3D close-up view of your satellite/rocket
│   └── vendor/                 # Bundled Three.js, OrbitControls, Earth texture & license
├── esp8266/
│   ├── README.md               # Hardware parts, breadboard wiring, and flashing guide
│   └── space_sentinel_board/
│       ├── space_sentinel_board.ino
│       └── secrets.example.h   # Copy to secrets.h locally (gitignored)
├── packaging/
│   ├── build_exe.bat           # One-click Windows PyInstaller builder
│   └── space_sentinel.spec     # PyInstaller build spec
├── tools/
│   ├── make_test_catalog.py    # Generates a 9,002-object offline fake catalogue
│   └── fake_board.py           # Virtual ESP8266 board for testing without hardware
├── tests/
│   └── test_core.py            # Automated unittest suite
└── docs/
    ├── Space-Sentinel-Report.pdf
    └── assets/                 # README preview GIFs
```

## Quick Start

### 1. Install Dependencies

Requires Python 3.10+.

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

On macOS/Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Run Space Sentinel

```bash
python launcher.py            # Desktop window (falls back to your browser if WebView2/pywebview is unavailable)
python launcher.py --browser  # Always open in your web browser
```

On first launch, sign in with a free [Space-Track.org](https://www.space-track.org) account inside the app to download the latest orbital catalogue. Space-Track requests at most one full GP catalogue download per hour, so the app caches it locally in `~/.space_sentinel/catalog.json`.

> The local server binds only to `127.0.0.1` and requires JSON for all `POST` endpoints.

### 3. Run Offline (Without a Space-Track Account)

Generate a fake 9,002-object catalogue in a separate folder and point `SPACE_SENTINEL_DATA` at it:

```powershell
python tools/make_test_catalog.py .\test_data
$env:SPACE_SENTINEL_DATA = ".\test_data"
python launcher.py --browser
```

Two invented objects (`FAKE SAT A` and `FAKE DEBRIS B`) are placed on intersecting orbits so screening and dodging can be tested immediately.

## ESP8266 Hardware & Virtual Board

Each telemetry frame sent 10 times per second has the format:

```text
F,<N><E><S><W>,<servo1>,<servo2>\n
```

- **4 compass LEDs (clockwise from front):** `N`, `E`, `S`, `W` (`1` = on, `0` = off)
- **2 SG90 servos (`0`–`180`):** `90` = centre; Motor 1 sweeps when pitching up, Motor 2 sweeps when pitching down

See [`esp8266/README.md`](esp8266/README.md) for the parts list, `VU` (`5V`) wiring diagram, brownout protection notes, and flashing instructions.

**Before flashing:** copy `esp8266/space_sentinel_board/secrets.example.h` to `esp8266/space_sentinel_board/secrets.h` (which is gitignored) and fill in your 2.4 GHz Wi-Fi credentials if you switch `ALWAYS_USE_OWN_WIFI` to `false`.

To test without physical hardware:

```bash
python tools/fake_board.py
```

Then open **ESP8266 board** in the app, select **Wi-Fi**, enter `127.0.0.1`, and click **Connect**. (Use `--serial` to simulate a USB serial connection on `socket://127.0.0.1:7777`.)

## Running Tests

No internet connection, Space-Track account, or ESP8266 board is required:

```bash
python -m unittest discover -s tests -v
```

## Building a Standalone Windows Executable

1. Ensure Python 3.10+ is installed on Windows.
2. Double-click `packaging\build_exe.bat`, or run from the repository root:
   ```powershell
   pip install -r requirements.txt pyinstaller
   pyinstaller --clean --noconfirm packaging\space_sentinel.spec
   ```
3. The standalone executable is written to `dist\SpaceSentinel.exe`.

## Local Data & Accounts

- Runtime cache, board settings, and logs are stored in `~/.space_sentinel` (override with the `SPACE_SENTINEL_DATA` environment variable).
- Optional saved Space-Track credentials are stored in your OS keyring under the service name `SpaceSentinel-SpaceTrack`, never in plain-text files.
- To remove a saved Space-Track login from your computer, click **Sign out** in the **Space-Track data** panel and confirm forgetting the saved password.

## Credits & Third-Party Assets

- Orbital data provided by [Space-Track.org](https://www.space-track.org) (requires your own free account).
- Bundled [Three.js](https://threejs.org/) (`frontend/vendor/three.min.js` and `OrbitControls.js`) — see [`frontend/vendor/THREE_LICENSE.txt`](frontend/vendor/THREE_LICENSE.txt).
- Earth texture (`frontend/vendor/earth-blue-marble.jpg`).

---

*Note: This project was developed with AI assistance.*
