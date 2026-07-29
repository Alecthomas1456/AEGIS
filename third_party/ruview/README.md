# RuView — vendored firmware, by reference

AEGIS flashes and provisions its ESP32-S3 WiFi-sensing nodes with firmware from
**RuView** (`ruvnet/RuView`), an MIT-licensed WiFi CSI sensing project. AEGIS
uses exactly one directory of it — `firmware/esp32-csi-node/` — and none of the
Rust workspace, dashboards, or tooling that make up the other ~14,000 files.

The upstream tree is **not** committed to this repository. It is ~900 MB and
belongs to its own project. Instead:

| What ships here | What it is |
| --- | --- |
| `aegis-firmware.patch` | The AEGIS-specific modifications to RuView's ESP32 firmware and `provision.py`. A derivative of MIT-licensed code, redistributed under the same MIT terms. |
| `../../scripts/setup_ruview_firmware.sh` | Fetches the pinned upstream commit into `RuView/` and applies the patch. |

## Pinned upstream

| Field | Value |
| --- | --- |
| Repository | <https://github.com/ruvnet/RuView> |
| Commit | `f850d46e9a92d3af50f1c2415c7c61d87f51c882` |
| Tag at that commit | `v1528` |
| License | MIT — `Copyright (c) 2024 rUv` (see `LICENSE` in the upstream root) |

## Getting it

```bash
./scripts/setup_ruview_firmware.sh
```

That performs a sparse, shallow clone of just `firmware/esp32-csi-node`, checks
out the pinned commit, and applies `aegis-firmware.patch`. Afterwards the
onboarding flasher (`backend/onboarding/flasher.py`) finds everything it needs:

- `RuView/firmware/esp32-csi-node/release_bins/s3-adr110/{bootloader,partition-table,esp32-csi-node}.bin`
- `RuView/firmware/esp32-csi-node/release_bins/ota_data_initial.bin`
- `RuView/firmware/esp32-csi-node/provision.py` (patched)

Without it, AEGIS still runs — `ruview_available()` returns false and the
Signals tab's "Connect hardware" wizard says the firmware is missing rather
than failing halfway through a flash.

## What the patch changes

Six files under `firmware/esp32-csi-node/`:

| File | Change |
| --- | --- |
| `main/c6_sync_espnow.c` / `.h` | Per-peer link-RSSI EMA table, exposed via `c6_sync_espnow_get_links()`, so AEGIS can run radio-tomographic imaging (RTI) off the existing 100 ms ESP-NOW sync beacons. Additive; the time-sync behaviour is untouched. |
| `main/edge_processing.c` | Emits the link-RSSI block alongside the existing CSI features. |
| `main/main.c` | Wires the AEGIS sink host/port and heartbeat fields. |
| `main/ota_update.c` | OTA against the AEGIS backend's signed update endpoint. |
| `provision.py` | Writes the AEGIS sink IP/port and node id into NVS during provisioning. |

## Rebuilding the app image (optional)

The prebuilt `release_bins` are upstream artefacts and do **not** contain the
patch — they are fine for a first flash, and the RTI link data simply is not
reported. To get the patched behaviour on a board, build with ESP-IDF v5.4:

```bash
cd RuView/firmware/esp32-csi-node
idf.py set-target esp32s3
idf.py build
```

`flasher.py` prefers `build/esp32-csi-node.bin` over the release binary for OTA
updates precisely so a local build carries the patch to the field.
