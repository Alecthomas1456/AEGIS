# Setting up AEGIS

What a good install looks like, and the order to get there.

## 1. Secure it first
A passcode must be set before anything else. AEGIS binds to the LAN, and an
unsecured install exposes camera feeds and person records to anyone on the
network. `get_setup_state` reports this as the first outstanding item.

Mint a separate API token per agent (Settings → Agent access) so one can be
revoked without disturbing the others.

## 2. Cameras
`add_camera` with a source URI:
- `cv://0` — first camera attached to this machine
- `rtsp://user:pass@192.168.1.50/stream1` — an IP camera

Place each one: give it a name, a room and a floor. An unplaced camera still
records, but its events cannot be located in the house, which makes every
downstream answer vaguer.

## 3. Rooms
Zones are what turn "motion on camera 2" into "someone in the back hallway".
Without them, no location reasoning works. Draw them in the UI, or import them
from a 3D scan.

## 4. The 3D scan (optional, high value)
A walkthrough video reconstructs the house, which gives real floor geometry,
automatic zones, and a spatial view. Needs COLMAP and Brush installed.

## 5. WiFi sensing (optional)
ESP32-S3 nodes see presence, breathing and coarse position through walls and in
the dark. One node covers a room for presence. Position needs several with good
spread. Calibration is automatic — `get_sensor_calibration` reports progress
and names anything blocking it.

## 6. Modes
Set the sleep hours. `sleep` and `away` are what make the system useful: they
are the difference between logging a stranger and waking someone about one.

## 7. Audio (optional)
Local transcription, never leaves the machine. Lets AEGIS learn names people
say out loud. Needs `faster-whisper`.

## Verifying
`run_self_test` checks every subsystem and names what is broken with a fix.
Re-run it after each change rather than assuming.
