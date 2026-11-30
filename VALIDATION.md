# Validation notes

## Checked while assembling this archive

- Selected the newest complete backend copy (`api(7).py`): it contains the original routes plus the fingerprint API installer and optional hardware actuator installer.
- Confirmed `fingerprint.py`, `fingerprint_api.py`, `hardware_integration.py`, `fingerprint-ui.js`, and `index.html` are present together under the import/static names expected by the backend.
- Confirmed the selected requirements file includes `pyserial>=3.5,<4`.
- Confirmed the selected database snapshots have the expected face/passcode schemas; copied the latest supplied `door(3).db` and `passcode(2).db` without modification.
- Included the UNO R4 WiFi sketch for USB JSON bridge at 115200 and fingerprint UART at 57600, matching the backend operations `fingerprint.status`, `.enroll`, `.search`, `.delete`, and the door operations.
- Included existing backend regression tests. These use mock bridges and do not represent physical hardware tests.

## Not verified on this machine

- The Arduino sketch has not been compiled or uploaded here; this environment has no Arduino CLI/UNO attached.
- The sensor's password check was previously confirmed on the user's Uno, but full image capture, enrollment, search, and deletion have not yet been demonstrated with this combined sketch.
- Servo/LED actuation through the website has not been run end-to-end in this environment.
- InsightFace model inference and camera access have not been run as part of assembling this archive.

Treat the physical checks in `START_HERE.md` as required before relying on the lock. Keep a manual way to open the door during testing.
