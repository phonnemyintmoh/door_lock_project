# Start here — Door project with Arduino UNO R4 WiFi

This folder combines the Python website/backend with the Uno firmware for the green/red LEDs, SG90 servo, and AS608-compatible fingerprint reader. The Uno reports fingerprint results to the backend; the backend checks the fingerprint slot against the active user/database mapping before deciding whether to unlock.

## Hardware map

| Part | Uno / supply connection |
|---|---|
| Green LED (through its own resistor) | D7 |
| Red LED (through its own resistor) | D8 |
| SG90 yellow signal | D9 |
| SG90 red power | Regulated external +5 V |
| SG90 brown/black ground | External supply − / GND |
| External servo supply ground | Also connect to Uno GND |
| Fingerprint V+ | Uno 5 V (reader listing: 3.6–6.0 V) |
| Fingerprint GND | Uno GND |
| Fingerprint TX | Uno D0 / RX |
| Fingerprint RX | Uno D1 / TX through the 1 kΩ/2 kΩ divider already wired |

Use the sensor wire labels, not wire colors, to distinguish TX and RX. Keep the servo on its separate supply. The supply ground and Uno ground must be connected together. The display is not included in this build and should stay disconnected.

## 1. Upload the Uno firmware

1. Connect the Uno to the Mac by USB.
2. Open `arduino/door_lock_project.ino` in Arduino IDE.
3. Select **Arduino UNO R4 WiFi** and the serial port that belongs to the connected Uno.
4. Click **Upload** and wait for the upload to finish.
5. Close Arduino IDE's Serial Monitor. The Python backend needs exclusive use of the Uno's USB serial port.

The sketch uses USB serial at 115200 baud for the backend and `Serial1` at 57600 baud for the fingerprint reader on D0/D1. The browser cannot talk directly to the Uno; the Python backend owns that USB connection.

## 2. Prepare the Python environment

Use the project folder as the working directory. If this backend already runs in a virtual environment, keep using that environment and its existing `door.db` and `passcode.db`. Do not replace a newer live database with the snapshots included in this archive.

For a fresh setup on macOS:

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

The face module may download the InsightFace model the first time it starts. macOS may ask for camera permission when you perform a face scan.

## 3. Start the website with the Uno connected

First find the Uno port:

```sh
python -m serial.tools.list_ports
```

Use the `/dev/cu.usbmodem...` entry for the Uno below. The port can change after reconnecting. Keep Arduino IDE's Serial Monitor closed.

```sh
source .venv/bin/activate
export FINGERPRINT_PORT=/dev/cu.usbmodem3CDC75427E502
export FINGERPRINT_SENSOR_ID=front-door
export DOOR_CONTROL_ENABLED=1
python -m uvicorn api:app --host 127.0.0.1 --port 8000
```

Replace `/dev/cu.usbmodemXXXX` with the exact Uno port shown on your Mac. Open <http://127.0.0.1:8000>. Leave this terminal running. To stop the server, press **Control+C** in that terminal.

`DOOR_CONTROL_ENABLED=1` enables the additive hardware middleware. Without it, the website can still run, but accepted face/password/fingerprint results will not command the servo. The middleware shares the fingerprint bridge's single USB connection; do not open the same port in another Serial Monitor or serial-terminal application while the site is running.

## 4. Test in this order

1. On the fingerprint registration page, use **Check reader**. It should report a ready sensor and its capacity.
2. Enroll a finger by following the on-screen lift/place prompts twice with the same finger.
3. Check that the site reports enrollment complete. Then use **Check fingerprint** and confirm the result is granted for the enrolled user.
4. Try a non-enrolled finger; it should be denied and the servo should stay locked.
5. Test face and passcode. A granted result should open the servo briefly; denied results should light the red LED. The green LED indicates an open command.

Fingerprint search itself never unlocks the door. The backend only grants when the returned real sensor slot maps to an active user in `door.db`. A missing/unavailable reader is an error, not a grant.

## Package contents

- `api.py`, `fingerprint_api.py`, `fingerprint.py`, and `hardware_integration.py`: website routes, database checks, and one persistent USB bridge.
- `index.html` and `fingerprint-ui.js`: website UI.
- `arduino/door_lock_project.ino`: Uno firmware.
- `door.db` and `passcode.db`: the latest database snapshots provided with the uploaded project. Keep your own newer databases if you already have them.
- `tests/`: backend software checks. These use fakes for sensor/HTTP behavior and do not prove physical sensor, servo, or camera operation.
- `docs/`: one copy of the supplied implementation plan.

Duplicate copies of the same source files, old RP2040-only setup material, and unrelated screenshots were left out of this cleaned archive. The old RP2040 firmware tests were not included because this package targets the Uno R4 WiFi.
