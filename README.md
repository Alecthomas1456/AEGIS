<div align="center">

<img src="docs/images/logo.svg" width="76" alt="AEGIS">

# AEGIS

**A local home-security system that sees, hears and senses —
and hands the thinking to an AI agent over MCP.**

[![License: MIT](https://img.shields.io/badge/License-MIT-0FA3B1.svg)](LICENSE)
[![Python 3.11](https://img.shields.io/badge/Python-3.11-0FA3B1.svg)](https://www.python.org/)
[![MCP](https://img.shields.io/badge/MCP-69%20tools-0FA3B1.svg)](#connect-an-agent)
[![Tests](https://img.shields.io/badge/tests-508%20passing-12A05C.svg)](#development)

<img src="docs/images/dashboard.png" width="880" alt="The AEGIS dashboard: live camera, security mode and open incidents">

</div>

---

Everything runs on your own machine. No cloud, no subscription, no footage
leaving the house.

AEGIS itself contains **no language model**. When something happens it raises an
**incident**, and any agent connected over the Model Context Protocol is woken
by it, looks at the footage, and decides what to tell you.

```bash
git clone https://github.com/Alecthomas1456/AEGIS.git
cd AEGIS
./aegis
```

That's it. The first run installs everything and opens the console.

---

## What it does

**Sees.** Multi-camera person detection and face recognition, persistent
identity across visits, motion-triggered clip recording, clothing and height
extraction, face-covering detection, license-plate reading.

**Hears.** Local speech transcription. Learns names people say out loud and
suggests them — never silently applies them.

**Senses.** WiFi CSI sensing through ESP32 nodes: presence, breathing, motion
and coarse position, through walls and in complete darkness, with no camera.

**Understands.** A dossier per person — when they come, which door, what they
wear, who they arrive with, what they said, which vehicle. Learns the
household's normal rhythm and flags what departs from it.

**Acts.** Incidents carry their own evidence and wake a connected agent, which
investigates and reports back. That is the whole point: a considered one-line
verdict at 3am, not a motion alert.

---

## Connect an agent

This is the headline feature. AEGIS exposes itself as an MCP server with
**69 tools**, **6 workflow prompts** and **6 resources**.

Setup shows you a ready-made config block:

```json
{
  "mcpServers": {
    "aegis": {
      "command": "/path/to/AEGIS/.venv/bin/python",
      "args": ["-m", "aegis_mcp"],
      "env": { "AEGIS_URL": "http://127.0.0.1:8000", "AEGIS_TOKEN": "aegis_…" }
    }
  }
}
```

Or from a terminal:

```bash
claude mcp add aegis -e AEGIS_TOKEN=aegis_… -- /path/to/.venv/bin/python -m aegis_mcp
```

Then put the agent on watch — the `stand_watch` prompt does this, or in your
own words:

> Call `wait_for_incident` in a loop. When one arrives, look at the evidence
> before concluding anything, then notify me with a one-line verdict.

### How the wake-up works

`wait_for_incident` is a long poll. The agent parks on it and gets nothing back
until AEGIS raises an incident — then it returns immediately, with the camera,
the clip, the person and the evidence already attached. No polling, no cron.

```
motion → detection → severity from the active security mode → Incident
                                                                 │
              ┌──────────────────────────────────────────────────┤
              ▼                    ▼                             ▼
        UI incident feed    macOS banner / Telegram      wait_for_incident
                                                          (every waiting agent)
```

### The tools

| Group | Tools |
|---|---|
| **Situation** | `get_status` `get_scene` `list_cameras` `get_camera_snapshot` `get_live_view` `list_events` `get_stats` `run_self_test` `get_capabilities` |
| **Incidents** | `wait_for_incident` `list_incidents` `get_incident` `get_incident_evidence` `acknowledge_incident` `resolve_incident` `dismiss_incident` `add_incident_note` `raise_incident` |
| **People** | `list_people` `get_person` `get_person_dossier` `get_person_images` `rename_person` `set_person_status` `add_to_watchlist` `set_family` `merge_people` `delete_person` `find_person_by_description` `get_person_timeline` |
| **Video** | `list_clips` `get_clip_info` `get_clip_frames` `get_clip_video` `search_clips` `delete_clip` |
| **Forensics** | `extract_faces` `analyze_appearance` `build_face_model` `get_face_coverage` `detect_license_plates` `list_vehicles` `get_vehicle` |
| **Audio** | `transcribe_recent_audio` `search_transcripts` `get_name_suggestions` |
| **Sensing** | `get_room_counts` `locate_people_wifi` `get_occupancy` `list_sensors` `get_sensor_calibration` `get_heatmap` |
| **World** | `get_world_config` `get_floorplan` `list_spaces` `activate_space` |
| **Control** | `get_settings` `update_settings` `add_camera` `remove_camera` `toggle_camera` `get_setup_state` `set_security_mode` `get_security_mode` `get_agent_activity` |
| **Notify** | `notify_user` `send_report` `list_reports` |

Image-returning tools hand back real frames, downscaled for the context window,
so the agent looks at the footage itself rather than trusting a label.

---

## The console

<table>
<tr>
<td width="50%"><img src="docs/images/live.png" alt="Live camera wall"><br><b>Live</b> — every camera, with detections overlaid, and frame-by-frame replay of any recording.</td>
<td width="50%"><img src="docs/images/incidents.png" alt="Incident feed"><br><b>Incidents</b> — what needed attention, the evidence behind it, and the agent's notes.</td>
</tr>
<tr>
<td width="50%"><img src="docs/images/people.png" alt="People"><br><b>People</b> — everyone AEGIS has seen, and a dossier on each.</td>
<td width="50%"><img src="docs/images/settings.png" alt="Settings"><br><b>Settings</b> — everything configurable, saved as you change it.</td>
</tr>
</table>

*Screenshots are from the demo mode (`./aegis demo`), which uses synthetic
cameras — no real people or homes.*

---

## Security modes

Severity is not a property of a detection — it is a property of a detection **in
context**. The same stranger at the same door is routine at 6pm and an emergency
at 3am, so the mode decides.

| Mode | What it means |
|---|---|
| **Disarmed** | Recording and recognising; only life-safety events alert. |
| **Home** | You're in. Strangers indoors and perimeter activity matter. |
| **Away** | Nobody should be inside. Any person indoors is an intrusion. |
| **Sleep** | Strangers indoors wake you. Family does not. |
| **Vacation** | Away, for days. Everything escalated, clips kept longer. |

A covered face escalates in every mode. AEGIS also watches when you actually
change modes and, after two weeks of consistent history, will *suggest* a
routine — it never invents one from thin data, and never switches by itself
unless you turn that on.

---

## Architecture

```
                     ┌──────────────────────────────┐
  cameras ─────────► │  vision: detect → recognise  │
                     │  → track → attributes        │
                     └──────────────┬───────────────┘
  ESP32 CSI nodes ─► WiFi sensing ──┤
  microphone ──────► transcription ─┤
                                    ▼
                            ┌───────────────┐
                            │ incident bus  │◄── the security mode sets severity
                            └───────┬───────┘
                                    │
              ┌─────────────────────┼─────────────────────┐
              ▼                     ▼                     ▼
        React console        notification gate       MCP server
      (WebSocket stream)   (banner / Telegram)   (69 tools, long-poll)
                                                          │
                                                          ▼
                                                     your AI agent
```

```
backend/
  main.py            FastAPI app + lifecycle
  incidents.py       the incident bus and the agent wake-up path
  modes.py           security modes, severity policy, schedule learning
  security/          passcode, API tokens, sessions, request enforcement
  vision/            camera pipeline, detection, recognition, clip recording
  sensors/           WiFi CSI: ingest, DSP, RTI, per-room people counting
  intel/             dossiers, appearance, plates, faces, audio, vehicles
  persons/           SQLite identity store
  api/               REST routers
  websocket/         the live stream to the UI
aegis_mcp/           the MCP server (separate process, HTTP client, no LLM)
frontend/            React console
```

---

## Setting up your home

**Cameras.** Your Mac's built-in camera (`cv://0`) or any RTSP stream.

**A 3D model.** Upload a `.glb`/`.gltf` mesh from Polycam, Scaniverse or Luma,
or a Gaussian splat (`.ply`), or record a walkthrough video and let AEGIS
reconstruct it locally with COLMAP + Brush. People are then placed inside your
actual home in real time.

**WiFi sensing (optional).** ESP32-S3 nodes see presence, breathing and coarse
position through walls and in the dark. One node covers a room for presence;
position needs several with good spread. Calibration is automatic — the console
reports progress and names anything blocking it. See
[docs/wifi-sensing-hardware.md](docs/wifi-sensing-hardware.md).

**Audio (optional).** Local transcription via `faster-whisper`. Never leaves the
machine.

---

## What is real, and what needs installing

AEGIS reports its own capabilities rather than pretending. `GET /api/capabilities`,
the `get_capabilities` tool, and Settings → System all show the same truth.

| Capability | Requires | Without it |
|---|---|---|
| Person detection | MediaPipe | synthetic detections only (clearly labelled) |
| Face recognition | InsightFace + ONNX Runtime | everyone stays unidentified |
| Clip export to MP4 | ffmpeg | frame-by-frame review still works |
| Speech transcription | `faster-whisper` | audio features report unavailable |
| License plates | macOS Vision, or `rapidocr-onnxruntime` | plate reading reports unavailable |
| 3D reconstruction from video | COLMAP + Brush | upload a `.glb` or `.ply` instead |
| WiFi sensing | ESP32-S3 nodes | camera-only coverage |

Simulated data is always labelled `is_mock` — in the API, in the MCP response,
and in the UI. Nothing is presented as a measurement when it is a guess.

The 3D face model is honest in the same way: it is a generic head template
warped onto measured facial landmarks, with a per-region breakdown of what was
**measured**, what was **inferred** (mirrored from the other side), and what is
**template**. It is proportion-accurate, not a photoreal likeness, and it says so.

---

## Privacy and security

- Everything is local. Footage, faces, audio and transcripts never leave the machine.
- The API requires a passcode (browser session) or a bearer token (agents).
  Tokens are named and individually revocable.
- AEGIS binds to `0.0.0.0` so ESP32 sensor nodes on the LAN can reach it.
  **That is why the passcode matters** — the console warns until one is set.
- Passcodes are stored as scrypt hashes. Tokens are shown once, then only ever
  as a fingerprint.
- WiFi credentials are never returned by any endpoint.
- `data/` is git-ignored in its entirety. Nothing AEGIS records about a real
  home is ever committed.

Found a vulnerability? See [SECURITY.md](SECURITY.md).

---

## Development

```bash
./aegis test        # backend suite + frontend typecheck, lint and build
./aegis demo        # synthetic cameras, no hardware
./aegis mcp         # the MCP server on stdio
./aegis stop
```

The build spec — design tokens, API contract, architecture decisions — is
[docs/AEGIS_V2_SPEC.md](docs/AEGIS_V2_SPEC.md). The WiFi layer has its own
reference at [backend/sensors/README.md](backend/sensors/README.md), including
every packet format and the reasoning behind each tuned constant.

Contributions welcome — see [CONTRIBUTING.md](CONTRIBUTING.md).

### Known constraints

- Python 3.11 specifically. Later versions have no wheels for the pinned numpy.
- `mcp` is pinned to 1.x. Version 2 requires Starlette 1.x, which this FastAPI
  version cannot use.
- Enabling audio loads PyAV, whose bundled ffmpeg libraries clash with the ones
  inside OpenCV on macOS. It is opt-in and lazily imported for that reason.
- WiFi position needs several well-spread nodes to be trustworthy. With one
  node you get reliable presence and breathing, not location.
- Developed and tested on macOS (Apple Silicon). The core is portable; the
  macOS-specific parts are the notification banner and the Vision OCR backend.

---

## Built with

MediaPipe · InsightFace · ONNX Runtime · OpenCV · FastAPI · React · three.js ·
MapLibre · OpenStreetMap · Brush · COLMAP · faster-whisper · Model Context Protocol

Full attribution and licences: [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).

## License

[MIT](LICENSE) — use it, change it, sell it. No warranty.
