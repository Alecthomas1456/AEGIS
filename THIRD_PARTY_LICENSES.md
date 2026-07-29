# Third-party licenses and attribution

AEGIS itself is MIT-licensed (see [`LICENSE`](LICENSE)). It depends on, and at
runtime downloads, work by other people. This file records what those are and
under what terms.

Everything below was derived from the actual artefacts in this checkout —
installed package metadata, `node_modules/*/package.json`, and the `LICENSE`
files of the vendored projects — on **2026-07-28**. Versions are the ones AEGIS
is pinned to or was verified against. Where a license could not be established
from a primary source it says **undetermined — verify before release** rather
than guessing.

> **Two things restrict commercial use and are not covered by AEGIS's MIT
> license.** Read [Models](#models-downloaded-at-runtime) and
> [Map data](#map-data-and-geocoding-services) before shipping AEGIS in a
> product. The short version: the **InsightFace `buffalo_l` face-recognition
> weights are licensed for non-commercial research only**, and the **OpenStreetMap
> / Nominatim / Esri map services carry attribution and usage-policy
> obligations**.

---

## Vendored third-party projects

### RuView — ESP32-S3 WiFi CSI firmware

| | |
| --- | --- |
| Used for | Firmware for the ESP32-S3 WiFi-sensing nodes: AEGIS flashes RuView's prebuilt ESP32-S3 binaries and runs its `provision.py` to point a board at the AEGIS backend. Referenced by `backend/onboarding/flasher.py`. |
| License | **MIT** — `Copyright (c) 2024 rUv`. Read directly from `RuView/LICENSE` in a clone of the upstream repo. |
| URL | <https://github.com/ruvnet/RuView> |
| Pinned commit | `f850d46e9a92d3af50f1c2415c7c61d87f51c882` (tag `v1528`) |

**Compatibility:** MIT is permissive and imposes only the notice condition, so
it is compatible with releasing AEGIS under MIT. The obligation AEGIS carries is
to reproduce RuView's copyright notice and license text — which is what this
section does, and what `scripts/setup_ruview_firmware.sh` reproduces into any
local checkout via the upstream `LICENSE` file.

**Why it is not in this repository:** the upstream tree is ~900 MB across
~14,500 files (a Rust workspace, dashboards, datasets, a 1.5 MB vector DB).
AEGIS uses one directory, `firmware/esp32-csi-node/`. Committing the rest would
be 900 MB of someone else's project in AEGIS's history for no benefit. So
`/RuView/` is git-ignored and fetched on demand:

```bash
./scripts/setup_ruview_firmware.sh   # sparse, blobless clone — ~12 MB
```

**AEGIS's modifications** to that firmware live here as a patch, not as a fork:
[`third_party/ruview/aegis-firmware.patch`](third_party/ruview/aegis-firmware.patch).
It is a derivative work of MIT-licensed code and is redistributed under the same
MIT terms; see [`third_party/ruview/README.md`](third_party/ruview/README.md)
for what it changes. Full setup and hardware notes:
[`docs/wifi-sensing-hardware.md`](docs/wifi-sensing-hardware.md).

### Brush — Gaussian-splat trainer (optional, not vendored in git)

| | |
| --- | --- |
| Used for | Optional local 3D reconstruction: turning a walkthrough video of a property into a Gaussian splat for the 3D view. Installed by `./setup.sh --recon` into `.tools/`. |
| License | **Apache-2.0** — read from `.tools/brush/LICENSE`. |
| URL | <https://github.com/ArthurBrussee/brush> |

`/.tools/` is git-ignored, so no Brush code ships in this repository. Apache-2.0
is compatible with MIT distribution; it adds a patent grant and a
notice/changes-statement obligation, both of which are satisfied by this entry
and by the fact that AEGIS does not redistribute or modify Brush.

### arduino-cli (optional, not vendored in git)

| | |
| --- | --- |
| Used for | Compiling and uploading the AEGIS `.ino` sensor firmware. Installed into `.tools/` by `./setup_firmware.sh`. |
| License | **GPL-3.0-only with an exception**, per the upstream project. Not vendored, not linked — AEGIS shells out to the binary. |
| URL | <https://github.com/arduino/arduino-cli> |

Invoking a GPL program as a separate process does not make AEGIS a derivative
work of it, and no arduino-cli code is redistributed here.

---

## Python — runtime dependencies

Pinned in [`requirements.txt`](requirements.txt). Licenses read from the
installed distribution metadata (`License` / `License-Expression` /
`Classifier: License`).

| Package | Used in AEGIS for | License | URL |
| --- | --- | --- | --- |
| fastapi 0.115.5 | The HTTP API and app wiring | MIT | <https://github.com/fastapi/fastapi> |
| starlette 0.41.3 | ASGI framework under FastAPI; WebSocket routing | BSD-3-Clause | <https://github.com/encode/starlette> |
| uvicorn 0.32.1 | ASGI server that runs the backend | BSD-3-Clause | <https://www.uvicorn.org/> |
| websockets 13.1 | WebSocket transport for the live frame/event stream | BSD-3-Clause | <https://github.com/python-websockets/websockets> |
| python-multipart 0.0.17 | Multipart form parsing (photo uploads) | Apache-2.0 | <https://github.com/Kludex/python-multipart> |
| pydantic 2.10.3 | Request/response schemas, boundary validation | MIT | <https://github.com/pydantic/pydantic> |
| pydantic-settings 2.6.1 | Environment-driven configuration | MIT | <https://github.com/pydantic/pydantic-settings> |
| python-dotenv 1.0.1 | Loading `.env` | BSD-3-Clause | <https://github.com/theskumar/python-dotenv> |
| aiosqlite 0.20.0 | Async access to the SQLite event/person store | MIT | <https://github.com/omnilib/aiosqlite> |
| anyio 4.6.2 | Async primitives and thread offloading | MIT | <https://github.com/agronholm/anyio> |
| numpy 1.26.4 | Frame and signal maths throughout the vision + CSI paths | BSD-3-Clause (bundles components under 0BSD, MIT, Zlib, CC0-1.0) | <https://numpy.org> |
| opencv-python-headless 4.10.0.84 | Frame decode, resize, motion, drawing | Apache-2.0 | <https://github.com/opencv/opencv-python> |
| pillow 11.0.0 | Image encode/decode for captures and clips | MIT-CMU | <https://python-pillow.org> |
| httpx 0.28.0 | Outbound HTTP (webhooks, MCP client, alerts) | BSD-3-Clause | <https://github.com/encode/httpx> |
| pyserial 3.5 | Enumerating USB serial ports in the flash wizard | BSD-3-Clause | <https://github.com/pyserial/pyserial> |
| zeroconf 0.132.2 | mDNS/Bonjour advertising so ESP32 nodes find the backend | **LGPL-2.1** | <https://github.com/python-zeroconf/python-zeroconf> |
| google-generativeai 0.8.3 | Optional Gemini client (legacy alerting path) | Apache-2.0 | <https://github.com/google-gemini/generative-ai-python> |
| python-telegram-bot 21.7 | Optional Telegram push notifications | **LGPL-3.0-only** | <https://github.com/python-telegram-bot/python-telegram-bot> |
| mcp 1.9.4 | The Model Context Protocol server (`aegis_mcp`) | MIT | <https://modelcontextprotocol.io> |
| sse-starlette 2.1.3 | Server-sent events for the MCP HTTP transport | BSD-3-Clause | <https://github.com/sysid/sse-starlette> |
| uvloop 0.22.1 | Faster event loop (uvicorn `[standard]` extra) | MIT / Apache-2.0 dual | <https://github.com/MagicStack/uvloop> |
| httptools 0.8.0 | HTTP parser (uvicorn `[standard]` extra) | MIT | <https://github.com/MagicStack/httptools> |
| watchfiles 1.2.0 | Reload watcher (uvicorn `[standard]` extra) | MIT | <https://github.com/samuelcolvin/watchfiles> |
| requests 2.34.2 | Transitive HTTP client (Google client stack) | Apache-2.0 | <https://github.com/psf/requests> |
| cryptography 49.0.0 | Transitive TLS/JWT primitives | Apache-2.0 OR BSD-3-Clause | <https://github.com/pyca/cryptography> |
| protobuf 5.29.6 | Transitive wire format (Google client stack, MediaPipe) | BSD-3-Clause | <https://github.com/protocolbuffers/protobuf> |
| grpcio 1.83.0 | Transitive transport (Google client stack) | Apache-2.0 | <https://github.com/grpc/grpc> |

### A note on the two LGPL dependencies

`zeroconf` (LGPL-2.1) and `python-telegram-bot` (LGPL-3.0-only) are the only
copyleft libraries AEGIS imports. AEGIS uses both **unmodified**, as ordinary
Python imports installed by pip from PyPI, and redistributes neither. Under the
LGPL that is "use of the library" rather than a combined work requiring
relicensing, so AEGIS remains MIT. Two obligations follow for anyone
redistributing AEGIS as a bundle (a container image, a frozen app):

1. Keep them replaceable — do not statically fuse or strip them such that a user
   cannot swap in their own build.
2. Ship their license texts with the bundle.

If either becomes a problem for your use case, both are optional to AEGIS's core
loop: `zeroconf` only advertises the backend over mDNS, and
`python-telegram-bot` only powers optional Telegram alerts.

## Python — development and test dependencies

| Package | Used for | License | URL |
| --- | --- | --- | --- |
| pytest 8.3.4 | Test runner | MIT | <https://docs.pytest.org> |
| pytest-asyncio 0.24.0 | Async test support | Apache-2.0 | <https://github.com/pytest-dev/pytest-asyncio> |
| ruff 0.8.2 | Linting | MIT | <https://github.com/astral-sh/ruff> |
| scikit-learn 1.8.0 | Colour clustering in clothing/vehicle attribute tests and the intel module | BSD-3-Clause | <https://scikit-learn.org> |

## Python — optional "live mode" and intel extras

Not in `requirements.txt`; installed by `./setup.sh` or on demand. Each
subsystem reports `{available: false, reason, hint}` when its dependency is
absent rather than fabricating a result.

| Package | Used for | License | URL |
| --- | --- | --- | --- |
| mediapipe 0.10.14 | Person detection (EfficientDet-Lite0) and multi-person pose | Apache-2.0 | <https://github.com/google-ai-edge/mediapipe> |
| insightface 0.7.3 | Face detection + embedding (`buffalo_l`). **Code is MIT; the model weights are not — see [Models](#models-downloaded-at-runtime).** | MIT (code only) | <https://github.com/deepinsight/insightface> |
| onnxruntime 1.26.0 | ONNX inference backend for InsightFace | MIT | <https://onnxruntime.ai> |
| scipy 1.17.1 | Signal processing in the CSI / RTI path | BSD-3-Clause | <https://scipy.org> |
| scikit-image 0.26.0 | Image analysis helpers | BSD-3-Clause | <https://scikit-image.org> |
| faster-whisper 1.2.1 | Optional on-device speech transcription | MIT | <https://github.com/SYSTRAN/faster-whisper> |
| sounddevice 0.5.5 | Microphone capture for the audio module | MIT | <https://github.com/spatialaudio/python-sounddevice> |
| av (PyAV) 18.0.0 | Optional video encode/decode | BSD-3-Clause | <https://github.com/PyAV-Org/PyAV> |
| esptool 5.3.0 | Flashing prebuilt ESP32 binaries. **Invoked as a subprocess**, never imported into AEGIS's process image. | **GPL-2.0-or-later** | <https://github.com/espressif/esptool> |
| rapidocr-onnxruntime 1.4.4 | Optional licence-plate OCR | Apache-2.0 | <https://github.com/RapidAI/RapidOCR> |
| pyobjc-framework-Vision 11.1 | Optional licence-plate OCR via Apple's on-device Vision framework | MIT | <https://github.com/ronaldoussoren/pyobjc> |

`esptool` is GPL-2.0-or-later. AEGIS runs it as an external program with
command-line arguments, which does not create a derivative work, and does not
redistribute it. Anyone bundling esptool binaries into a distributed product
takes on the GPL's source-offer obligation for esptool itself.

---

## JavaScript / TypeScript — frontend

Direct dependencies from [`frontend/package.json`](frontend/package.json).
Licenses read from each package's own `package.json` in `node_modules`. The
full dependency closure is 392 packages; the lockfile
(`frontend/package-lock.json`) is the authoritative record of the rest, which
are overwhelmingly MIT.

### Runtime

| Package | Used for | License | URL |
| --- | --- | --- | --- |
| react 18.3.1 | UI framework | MIT | <https://react.dev> |
| react-dom 18.3.1 | DOM renderer | MIT | <https://react.dev> |
| zustand 5.x | Client state store | MIT | <https://github.com/pmndrs/zustand> |
| three 0.160.1 | 3D rendering of the property model | MIT | <https://threejs.org> |
| @react-three/fiber 8.x | React renderer for three.js | MIT | <https://github.com/pmndrs/react-three-fiber> |
| @react-three/drei 9.x | three.js helpers (controls, loaders) | MIT | <https://github.com/pmndrs/drei> |
| three-mesh-bvh 0.7.8 | Raycast/collision acceleration in the 3D view | MIT | <https://github.com/gkjohnson/three-mesh-bvh> |
| @mkkellogg/gaussian-splats-3d 0.4.x | Rendering Gaussian-splat scans of a property | MIT | <https://github.com/mkkellogg/GaussianSplats3D> |
| maplibre-gl 5.x | The map view (renders the OSM and Esri raster layers) | BSD-3-Clause | <https://github.com/maplibre/maplibre-gl-js> |
| motion 12.x | UI animation | MIT | <https://motion.dev> |
| @phosphor-icons/react 2.x | Icon set | MIT | <https://phosphoricons.com> |

### Development

| Package | Used for | License |
| --- | --- | --- |
| vite 5.x | Dev server and bundler | MIT |
| typescript 5.6 | Type checking | Apache-2.0 |
| eslint 10.x, @eslint/js, typescript-eslint, eslint-plugin-react-hooks, globals | Linting | MIT |
| vitest 2.x, jsdom 30.x, @testing-library/react, @testing-library/jest-dom | Tests | MIT |
| prettier 3.x | Formatting | MIT |
| @vitejs/plugin-react 4.x | React fast-refresh | MIT |
| @types/node, @types/react, @types/react-dom, @types/three | Type definitions (DefinitelyTyped) | MIT |

---

## Models (downloaded at runtime)

**No model weights are vendored in this repository.** Each is fetched on first
use into `data/models/` or `~/.insightface/`, both of which are git-ignored.
That keeps the repository small and, more importantly, means AEGIS never
redistributes weights whose terms it cannot grant.

### InsightFace `buffalo_l` — face detection and recognition

| | |
| --- | --- |
| Used for | Face detection and 512-d embeddings; the identity pipeline. |
| Downloaded by | `insightface` on first use, into `~/.insightface/models/buffalo_l/`. |
| Code license | MIT (the `insightface` Python package). |
| **Weights license** | **Non-commercial research only.** |
| URL | <https://github.com/deepinsight/insightface> |

The InsightFace project states, verbatim: *"ALL models are available for
non-commercial research purposes only"*, and in its README: *"The training data
containing the annotation (and the models trained with these data) are available
for non-commercial research purposes only."* For the open-sourced recognition
models specifically (which is what `buffalo_l` is), the project directs
commercial licensing enquiries to `recognition-oss-pack@insightface.ai`.

**What this means for you.** AEGIS's own source code is MIT and you may
commercialise it. You may **not** rely on AEGIS's MIT grant to use `buffalo_l`
weights commercially — that license is InsightFace's to give, not AEGIS's. If
you are deploying AEGIS commercially, either obtain a license from InsightFace
or substitute a face model whose terms permit it. AEGIS degrades honestly
without a face model: recognition reports itself unavailable rather than
guessing.

### MediaPipe EfficientDet-Lite0 — person detection

| | |
| --- | --- |
| Used for | Person detection in the lite vision backend (`backend/vision/person_detector.py`). |
| Downloaded from | `https://storage.googleapis.com/mediapipe-models/object_detector/efficientdet_lite0/int8/1/efficientdet_lite0.tflite` into `data/models/`. |
| License | Apache-2.0, as the model bundle published by the Apache-2.0-licensed MediaPipe project. Google's model page does not print an explicit SPDX line next to the download — check the model card if you need a contractual answer. |
| URL | <https://developers.google.com/edge/mediapipe/solutions/vision/object_detector> |

### MediaPipe PoseLandmarker (lite) — multi-person pose

| | |
| --- | --- |
| Used for | 33-keypoint multi-person pose (`backend/vision/multi_pose.py`). |
| Downloaded from | `https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task` into `data/models/`. |
| License | Apache-2.0, on the same basis as above; same caveat about the download page not carrying an explicit SPDX line. |
| URL | <https://developers.google.com/edge/mediapipe/solutions/vision/pose_landmarker> |

### Optional model files that AEGIS does not ship or fetch

- `data/models/plate_det.onnx` — a plate detector, if you supply one. AEGIS
  falls back to a pure-OpenCV contour detector when absent.
- `data/models/3dmm/*.npz` — a 3D morphable model basis for face mesh fitting.
  **Separately licensed and deliberately not shipped**; common 3DMM bases (BFM,
  and similar) carry academic-use-only terms. Without it, `backend/intel/face3d.py`
  returns the texture atlas and 3D landmarks and reports `mesh_available: false`.

---

## Map data and geocoding services

These are **services**, not bundled code, and each has conditions that apply
whenever AEGIS's map view is used. AEGIS already renders the required credits —
see `frontend/src/features/map/mapStyles.ts`, whose header says so in as many
words. Do not remove them.

### OpenStreetMap raster tiles

| | |
| --- | --- |
| Used for | The "streets" base layer (`https://tile.openstreetmap.org/{z}/{x}/{y}.png`). |
| Data license | **ODbL 1.0** (Open Database License) for the data; the cartography is CC-BY-SA 2.0. |
| **Attribution required** | Yes — "© OpenStreetMap contributors", linked to <https://www.openstreetmap.org/copyright>. AEGIS renders exactly this. |
| Tile usage policy | <https://operations.osmfoundation.org/policies/tiles/> — the community tile servers are for light use. A product with real traffic must run its own tile server or use a commercial provider. |
| URL | <https://www.openstreetmap.org/copyright> |

ODbL is a share-alike license for the *database*. Displaying tiles does not make
AEGIS a derivative database. If you extract OSM data and build a derived
database from it, ODbL's share-alike terms attach to that database — not to
AEGIS's source code.

### Nominatim geocoding

| | |
| --- | --- |
| Used for | Address search and reverse geocoding when placing a property (`frontend/src/features/map/geocode.ts`). |
| Data license | ODbL 1.0 (it queries OpenStreetMap data). |
| **Attribution required** | Yes — same OSM credit as above. |
| Usage policy | <https://operations.osmfoundation.org/policies/nominatim/> — maximum **1 request per second**, no heavy/bulk use, identify your application. AEGIS enforces the 1 rps cap with a process-wide scheduler (`MIN_INTERVAL_MS = 1100`). Browsers forbid scripts from setting `User-Agent`, so identification falls back to the origin the browser sends. |
| URL | <https://nominatim.org/> |

A commercial deployment should run its own Nominatim instance or use a paid
geocoder; the public endpoint is not licensed for production traffic.

### Esri World Imagery

| | |
| --- | --- |
| Used for | The "satellite" base layer (`https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/...`). |
| License | Esri Master Agreement terms — **not** an open license. Free access to this service is offered for use within Esri-compatible clients under Esri's terms of use. |
| **Attribution required** | Yes — "Imagery © Esri, Maxar, Earthstar Geographics and the GIS user community". AEGIS renders exactly this. |
| Commercial use | **Verify before release.** Esri's terms govern this endpoint, not AEGIS's MIT license. Review <https://www.esri.com/en-us/legal/terms/full-master-agreement> for your deployment, or point the satellite layer at an imagery provider you have licensed. |
| URL | <https://www.arcgis.com/home/item.html?id=10df2279f9684e4a9f6a7f08febac2a9> |

---

## Summary of obligations

| Obligation | Source | Where it is met |
| --- | --- | --- |
| Reproduce copyright + license notice | MIT/BSD/Apache dependencies, RuView | This file |
| Keep LGPL libraries replaceable, ship their license texts | zeroconf, python-telegram-bot | This file; both installed unmodified from PyPI |
| Display "© OpenStreetMap contributors" | OSM / Nominatim (ODbL) | `frontend/src/features/map/mapStyles.ts` |
| Display "Imagery © Esri, Maxar, Earthstar Geographics…" | Esri World Imagery | `frontend/src/features/map/mapStyles.ts` |
| Rate-limit Nominatim to 1 rps | Nominatim usage policy | `frontend/src/features/map/geocode.ts` |
| Do not use `buffalo_l` weights commercially without a license | InsightFace | Documented above; weights are downloaded, never redistributed |
| Verify Esri terms for a commercial deployment | Esri Master Agreement | Documented above — **open item** |

## Corrections

If an entry here is wrong or out of date, that is a bug — please open an issue.
