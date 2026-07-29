# AEGIS CSI node firmware

Firmware for the ESP32-S3-DevKitC-1 (N16R8) boards that turns each board into a
through-wall WiFi presence sensor for AEGIS.

You normally never touch this directly — the **Signals tab → Connect hardware**
wizard does everything (generates per-board credentials, compiles, uploads).
This folder is the source it compiles.

## What it does

1. Connects to your home WiFi (creds baked in at flash time).
2. Enables the ESP32 CSI receive callback and pings the gateway at ~50 Hz so
   packets keep arriving (CSI is captured on received frames).
3. Streams a per-subcarrier amplitude vector + RSSI over a WebSocket to the
   AEGIS backend (`/ws/sensor-ingest`), ~20 Hz, plus a 5 s heartbeat.

The backend's existing DSP turns that into presence / motion / occupancy /
breathing — identical to the mock path.

## One-time toolchain setup

From the repo root:

```bash
./setup_firmware.sh
```

This installs `arduino-cli`, the **esp32 core pinned to 2.0.x** (its CSI config
struct matches this sketch), and the **ArduinoWebsockets** library.

## Manual flash (fallback)

The wizard is the easy path. To do it by hand:

```bash
# 1. Create secrets.h from the template and fill in your values.
cp aegis_csi_node/secrets.h.template aegis_csi_node/secrets.h
$EDITOR aegis_csi_node/secrets.h

# 2. Compile + upload (replace the port).
arduino-cli compile --fqbn esp32:esp32:esp32s3 aegis_csi_node
arduino-cli upload  --fqbn esp32:esp32:esp32s3 -p /dev/cu.usbmodemXXXX aegis_csi_node
```

## Hardware notes (honest)

- A single board is 1×1 SISO → presence, motion, coarse 1–3 count and breathing
  are reliable; **heart rate is not** (needs an mmWave add-on). True skeletal
  pose stays camera-driven.
- 2.4 GHz passes through drywall/wood well; concrete/brick attenuates a lot.
- After flashing, walk out of the room and hit **Calibrate** on the node so it
  learns your empty-room baseline.
