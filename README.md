# Space Sentinel

Real-time orbital debris tracking, conjunction screening, and automated collision-avoidance simulation with live hardware output on an **ESP8266** board.

## Features
* **Live 3D Globe & Orbit Propagation:** Tracks Space-Track.org TLE catalogues via SGP4 alongside custom simulated launches and test debris.
* **Conjunction Screening & Autopilot:** Computes closest approaches in the satellite's RTN frame and plans two-impulse Clohessy-Wiltshire avoidance and return burns.
* **ESP8266 Hardware Telemetry:** Streams 10 Hz frames (`F,<4 LEDs>,<M1>,<M2>`) over Wi-Fi (UDP 4210) or USB Serial to drive **4 compass LEDs** (`N, E, S, W`) and **2 SG90 servo motors** directly from the ESP8266 `VU` (5 V USB) pin — no motor driver or external power supply required.

## Quick Start
1. Install Python dependencies:
   ```bash
   pip install -r requirements.txt
   ```
2. Launch the app:
   ```bash
   python launcher.py
   ```
3. *(Optional)* Generate an offline test catalogue without a Space-Track account:
   ```bash
   python tools/make_test_catalog.py ./test_data
   ```
4. For ESP8266 breadboard wiring using the `VU` 5 V pin, see [`esp8266/README.md`](esp8266/README.md).

## Building a Standalone Windows `.exe`
1. Extract this folder on a Windows PC with Python 3.10+ installed.
2. Double-click **`build_exe.bat`** (or run `pyinstaller --clean --noconfirm space_sentinel.spec` after installing `requirements.txt` and `pyinstaller`).
3. Share **`dist\SpaceSentinel.exe`** — anyone on Windows can double-click it to run Space Sentinel without installing Python.
