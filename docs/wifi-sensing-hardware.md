# WiFi sensing hardware (ESP32-S3 CSI nodes)

AEGIS can see through walls, badly. It does this with cheap ESP32-S3 boards that
report WiFi Channel State Information — the per-subcarrier amplitude and phase of
the packets they hear. A body moving between two radios perturbs those numbers,
and AEGIS turns that into presence, motion, breathing and fall signals for rooms
no camera covers.

This is entirely optional. Without any hardware, AEGIS runs its cameras and, if
`sensor_test_mode` is on, three simulated nodes so the Signals tab has something
to show. It never invents readings from hardware that is not there.

---

## Two firmware paths

The onboarding wizard (**Signals → Connect hardware**) can flash a board two
ways. Both are driven by `backend/onboarding/flasher.py`.

### 1. RuView firmware (default)

Prebuilt ESP32-S3 binaries from the [RuView](https://github.com/ruvnet/RuView)
project, flashed with `esptool` and then provisioned by RuView's `provision.py`,
which writes your WiFi credentials and the AEGIS sink address into the board's
NVS. No compiler needed. This is the path that produces on-device vitals
(presence, breathing, heart rate, fall) at edge tier 2.

**Requires a one-time fetch** — see [Getting the firmware](#getting-the-firmware).

### 2. AEGIS's own Arduino sketch

`backend/onboarding/firmware/aegis_csi_node/aegis_csi_node.ino`, compiled
per-board by `arduino-cli` with your WiFi credentials, backend host, node id and
auth token baked into a generated `secrets.h` at flash time. That temp build
directory (and the password inside it) is wiped afterwards.

Set up the toolchain once:

```bash
./setup_firmware.sh    # installs arduino-cli, esp32 core 2.0.17, ArduinoWebsockets
```

The esp32 core is pinned to 2.0.17 deliberately: it uses ESP-IDF 4.4, whose
`wifi_csi_config_t` field names match the sketch. Core 3.x changed that struct.

---

## Getting the firmware

RuView is a large third-party repository — roughly 900 MB across 14,500 files,
of which AEGIS uses exactly one directory, `firmware/esp32-csi-node/`. It is
**not** committed to this repository. `/RuView/` is git-ignored and fetched on
demand:

```bash
./scripts/setup_ruview_firmware.sh
```

That script:

1. Does a shallow, blobless, sparse clone of `ruvnet/RuView` limited to
   `firmware/esp32-csi-node` — about **12 MB** instead of 900 MB.
2. Checks out the pinned commit `f850d46e9a92d3af50f1c2415c7c61d87f51c882`
   (tag `v1528`), which is the firmware AEGIS was tested against.
3. Applies `third_party/ruview/aegis-firmware.patch`, the AEGIS modifications.
4. Verifies the five files the flasher actually needs are present.

It is idempotent — re-running it detects an existing clone and an
already-applied patch and does nothing.

### What ends up where

| Path | Used by |
| --- | --- |
| `RuView/firmware/esp32-csi-node/release_bins/s3-adr110/bootloader.bin` | flashed at `0x0` |
| `RuView/firmware/esp32-csi-node/release_bins/s3-adr110/partition-table.bin` | flashed at `0x8000` |
| `RuView/firmware/esp32-csi-node/release_bins/ota_data_initial.bin` | flashed at `0xf000` |
| `RuView/firmware/esp32-csi-node/release_bins/s3-adr110/esp32-csi-node.bin` | flashed at `0x20000` |
| `RuView/firmware/esp32-csi-node/provision.py` | run after flashing, to write WiFi + sink address into NVS |
| `RuView/firmware/esp32-csi-node/build/esp32-csi-node.bin` | preferred for OTA if you build locally (see below) |

If any of these are missing, `ruview_available()` returns false, the wizard says
so, and nothing is flashed. It does not half-flash a board.

### License

RuView is **MIT**, `Copyright (c) 2024 rUv`. The AEGIS patch is a derivative of
MIT code and carries the same terms. Full detail in
[`THIRD_PARTY_LICENSES.md`](../THIRD_PARTY_LICENSES.md) and
[`third_party/ruview/README.md`](../third_party/ruview/README.md).

---

## The AEGIS firmware patch

`third_party/ruview/aegis-firmware.patch` (12 KB, six files) adds one capability
and some plumbing:

| File | Change |
| --- | --- |
| `main/c6_sync_espnow.c` / `.h` | A per-peer link-RSSI EMA table exposed via `c6_sync_espnow_get_links()`. Every 100 ms ESP-NOW time-sync beacon is a free probe on the link from that peer, so AEGIS gets radio-tomographic imaging (RTI) input for nothing. Purely additive — time sync is untouched. |
| `main/edge_processing.c` | Emits the link-RSSI block alongside the existing CSI features. |
| `main/main.c` | Wires the AEGIS sink host/port and heartbeat fields. |
| `main/ota_update.c` | OTA against the AEGIS backend's update endpoint. |
| `provision.py` | Writes the AEGIS sink IP/port and node id into NVS. |

**The prebuilt `release_bins` are upstream artefacts and do not contain the
patch.** They flash and stream fine — you just do not get the link-RSSI data
that RTI localisation uses. To get the patched behaviour onto a board you need
to build with ESP-IDF v5.4:

```bash
cd RuView/firmware/esp32-csi-node
idf.py set-target esp32s3
idf.py build
```

`flasher.py` prefers `build/esp32-csi-node.bin` over the release binary for OTA
updates precisely so a local build carries the patch to boards already on the
wall.

---

## Hardware

| Item | Notes |
| --- | --- |
| ESP32-**S3** dev board | The supported target (`esp32:esp32:esp32s3`). Dual-core Xtensa with enough headroom for the on-device CSI DSP. |
| Flash size | 8 MB for the default `s3-adr110` binaries. |
| Not supported | Original ESP32 and ESP32-C3 — single-core, cannot run the CSI pipeline. |
| Power | Any USB charger once flashed. Nodes are meant to live on a wall, not on your desk. |
| Placement | CSI sensing works on *links*. Two nodes on opposite sides of a room see people crossing between them; a single node sees far less. Three or more gives RTI something to solve. |

Boards are discovered over USB by VID: Espressif native USB (`0x303A`),
Silicon Labs CP210x (`0x10C4`), WCH CH34x (`0x1A86`), FTDI (`0x0403`).

---

## Security notes

- **Your WiFi password is never stored by AEGIS.** On the Arduino path it exists
  only inside a temporary build directory that is deleted in a `finally` block.
  On the RuView path it is passed as an argument to `provision.py` and written to
  the board's NVS. It is not written to `data/`, the database, or the logs.
  (`data/wifi_provision.json`, if present on your machine, is a local
  convenience file — it is git-ignored and must never be committed.)
- **Each node gets its own auth token**, baked in at flash time, and the CSI
  ingest endpoint is token-gated.
- **OTA updates are keyed** by a per-node pre-shared key (`--ota-psk`), stored
  locally in the git-ignored `data/ota_psks.json`.
- The backend binds `0.0.0.0` so LAN nodes can reach it. See
  [`SECURITY.md`](../SECURITY.md) for what that does and does not assume.

---

## Troubleshooting

| Symptom | Cause |
| --- | --- |
| Wizard says "RuView firmware not found" | Run `./scripts/setup_ruview_firmware.sh`. |
| Wizard says the toolchain is not ready | Run `./setup_firmware.sh` (Arduino path only). |
| esptool: "No serial data received" | The board is not in download mode. Hold BOOT, tap RESET, release BOOT, retry. The wizard has a download-mode retry for this. |
| Board flashes but never appears in Signals | Wrong sink IP. The wizard uses the host's LAN address; if the machine's IP changed, re-provision. mDNS advertising (via `zeroconf`) is the fallback. |
| The patch will not apply | Your `RuView/` checkout is not at the pinned commit. `rm -rf RuView && ./scripts/setup_ruview_firmware.sh`. |
