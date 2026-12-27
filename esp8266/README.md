# Space Sentinel — ESP8266 Hardware Setup (4 LEDs + 2 SG90 Servos on VU 5V)

This folder contains the Arduino sketch (`space_sentinel_board/space_sentinel_board.ino`) for an **ESP8266** (NodeMCU or Wemos D1 Mini) with **4 compass LEDs** (`N, E, S, W`) and **2 SG90 servo motors** powered directly from the ESP8266 **`VU`** (USB 5 V) pin — **no motor driver, no external power supply, and no 5 V converter/adapter required**.

## Parts Needed
* 1× ESP8266 board (NodeMCU v3 with **`VU`** pin, or Wemos D1 Mini with **`5V`** pin) + USB data cable
* 4× LEDs + 4× 220 Ω–330 Ω resistors
* 2× SG90 servo motors (Motor 1 = Pitch UP (sweeps continuously when climbing/pitching up), Motor 2 = Pitch DOWN (sweeps continuously when descending/pitching down))
* Breadboard & jumper wires

## Frame Protocol
Ten times per second, the Python app sends:
```text
F,<4-bit LEDs>,<servo1>,<servo2>\n
```
* **4 LEDs (clockwise from front):** `N`, `E`, `S`, `W`
* **Servo angles (`0–180`):** `90` = centre (on normal orbit)

## Breadboard & Pin Wiring (Using ESP8266 `VU` 5 V Pin)

| ESP8266 Pin | Connects To | Notes |
| :--- | :--- | :--- |
| **`VU`** *(NodeMCU)* or **`5V`** *(D1 Mini)* | Breadboard **`+` (red) rail** → Both SG90 **Red (`+`)** wires | Direct 5 V from USB (**never** use `3V3`) |
| **`G` / `GND`** | Breadboard **`-` (blue/black) rail** → All 4 LED `-` legs + both SG90 **Brown (`-`)** wires | Common ground |
| **`D0`** | **N** (North / front) LED `+` | Through 220 Ω–330 Ω resistor |
| **`D1`** | **E** (East / right) LED `+` | Through 220 Ω–330 Ω resistor |
| **`D2`** | **S** (South / back) LED `+` | Through 220 Ω–330 Ω resistor |
| **`D5`** | **W** (West / left) LED `+` | Through 220 Ω–330 Ω resistor |
| **`D6`** | **SG90 Motor 1** signal (orange/yellow) | Pitch UP (continuous sweep when going up) |
| **`D7`** | **SG90 Motor 2** signal (orange/yellow) | Pitch DOWN (continuous sweep when going down) |

## Avoiding USB Brownouts (No External Power Supply)
Because both SG90 servos share the laptop USB port's 5 V (`VU`) line with the ESP8266:
* **Built-in software current limiting:** The firmware ramps each servo smoothly (`8°` every `18 ms`) and alternates steps between Motor 1 and Motor 2 so both motors never draw peak startup current at the exact same millisecond.
* **Use a high-current USB port:** Plug the ESP8266 directly into a **USB 3.0 (blue) port** on your laptop (up to 900 mA) rather than an unpowered USB hub, and avoid loading the SG90 horns with heavy weights.
* **Do not stall the servos:** Make sure the servo arms can swing freely from `0°` to `180°` without hitting anything.

## Flashing & Connecting
1. Copy `secrets.example.h` to `secrets.h` in `esp8266/space_sentinel_board/` (required to compile). Enter your 2.4 GHz Wi-Fi credentials if you set `ALWAYS_USE_OWN_WIFI = false`, or leave `ALWAYS_USE_OWN_WIFI = true` to use the board's built-in `SpaceSentinel` hotspot (default password `sentinel123` — change `OWN_WIFI_PASSWORD` in the sketch before sharing a network).
   > **Note:** `secrets.h` is listed in `.gitignore` so your personal Wi-Fi credentials are never committed to GitHub.
2. Upload `space_sentinel_board.ino` in the Arduino IDE (`115200` baud).
3. In the Space Sentinel app, open **ESP8266 board**, choose **Wi-Fi** (`192.168.4.1`) or **USB cable**, click **Connect**, and press **Test LEDs and motors**.
