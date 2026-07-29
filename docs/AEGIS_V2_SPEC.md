# AEGIS v2 — Build Specification

Single source of truth for the v2 rebuild. Every workstream builds against this.
If something here conflicts with existing code, **this document wins**.

---

## 0. What AEGIS v2 is

A local-first home security intelligence system:

- **Sees** — multi-camera vision, face recognition, person tracking, attribute extraction.
- **Hears** — local audio transcription; learns names from speech.
- **Senses** — WiFi CSI presence/vitals/RTI through the room (no camera needed).
- **Understands** — builds a persistent dossier per person; learns household rhythm.
- **Acts** — raises *Incidents*, and exposes the entire system as an **MCP server** so an
  external agent (Hermes, Claude Code, any MCP client) can be woken by an incident, look
  at the footage, investigate, and respond.

**AEGIS itself contains no LLM.** All reasoning is delegated over MCP. The old
`backend/brain/` package (Ollama/Gemini/Mock) is deleted outright.

---

## 1. Non-negotiables

1. **No fabricated data.** If a model/tool isn't installed, the feature reports
   `available: false` with an install hint. Never synthesise a plausible-looking answer.
   Mock/simulated data must be labelled `is_mock: true` everywhere it surfaces.
2. **Never block the event loop.** All file I/O, `cv2`, `subprocess`, and model inference
   goes through `run_in_executor` / `anyio.to_thread`. This system froze the user's Mac
   before; that must not recur.
3. **One command to run.** `./run.sh` must bring up backend + frontend and stay up.
4. **Everything must actually run.** No feature is "done" until it has been executed.
5. **Accessibility.** WCAG AA contrast on every text/control. `prefers-reduced-motion`
   respected on every animation.

---

## 2. Design system (frontend)

### 2.1 Direction

*A calm, white, Apple-grade console with liquid-glass instrumentation floating over live
imagery.* Light theme only — **sections never invert**. Data is the only thing that is
allowed to be colourful.

Banned: dark/tactical chrome, CRT scanlines, terminal boot sequences, uppercase mil-speak
(`THREAT`, `CONF`, `// awaiting feed`), neon glow, purple gradients, emoji-as-icon,
unicode glyphs as icons.

### 2.2 Tokens — `frontend/src/design/tokens.css`

```css
:root {
  /* Surfaces */
  --bg:            #FFFFFF;
  --bg-sunken:     #F4F6F8;   /* page behind cards */
  --surface:       #FFFFFF;
  --surface-2:     #F7F9FA;
  --surface-3:     #EEF2F4;

  /* Glass (HUD over video / 3D) */
  --glass:         rgba(255, 255, 255, 0.72);
  --glass-strong:  rgba(255, 255, 255, 0.86);
  --glass-dim:     rgba(246, 249, 250, 0.55);
  --glass-blur:    blur(24px) saturate(180%);
  --glass-line:    rgba(255, 255, 255, 0.65);

  /* Ink */
  --text:          #0B0F12;   /* near-black, primary */
  --text-2:        #59656F;   /* secondary */
  --text-3:        #8B98A3;   /* tertiary / captions */
  --text-on-accent:#FFFFFF;

  /* Accent — teal-blue, the ONLY accent, locked page-wide */
  --accent:        #0FA3B1;   /* fills, graphics, active states */
  --accent-strong: #06798A;   /* accent TEXT on white (AA: 5.1:1) */
  --accent-soft:   rgba(15, 163, 177, 0.10);
  --accent-line:   rgba(15, 163, 177, 0.28);

  /* Semantic status — used ONLY for data state, never decoration */
  --ok:            #12A05C;
  --warn:          #C77A19;   /* AA on white */
  --danger:        #D42E38;
  --violet:        #6E5BE0;   /* pets */

  /* Lines & shadow */
  --line:          rgba(11, 15, 18, 0.09);
  --line-soft:     rgba(11, 15, 18, 0.055);
  --line-strong:   rgba(11, 15, 18, 0.16);
  --shadow-sm:     0 1px 2px rgba(11,15,18,.05), 0 1px 1px rgba(11,15,18,.03);
  --shadow-md:     0 4px 16px rgba(11,15,18,.07), 0 1px 3px rgba(11,15,18,.05);
  --shadow-lg:     0 18px 48px rgba(11,15,18,.12), 0 2px 8px rgba(11,15,18,.06);

  /* Radius — ONE system */
  --r-xs: 6px;  --r-sm: 10px;  --r-md: 14px;  --r-lg: 20px;  --r-xl: 28px;  --r-pill: 999px;

  /* Space — 4px base scale */
  --s-1: 4px; --s-2: 8px; --s-3: 12px; --s-4: 16px; --s-5: 20px;
  --s-6: 24px; --s-8: 32px; --s-10: 40px; --s-12: 48px; --s-16: 64px;

  /* Type */
  --font: -apple-system, "SF Pro Text", BlinkMacSystemFont, "Segoe UI", Inter, system-ui, sans-serif;
  --font-num: -apple-system, "SF Pro Display", system-ui, sans-serif;

  /* Motion */
  --ease:      cubic-bezier(0.32, 0.72, 0, 1);   /* Apple-ish */
  --ease-out:  cubic-bezier(0.16, 1, 0.3, 1);
  --dur-fast:  140ms;
  --dur:       220ms;
  --dur-slow:  380ms;
}
```

### 2.3 Type scale (locked, no ad-hoc sizes)

| Token | Size / line-height / weight | Use |
|---|---|---|
| `display` | 34 / 40 / 640 | onboarding hero, big numbers |
| `title-1` | 24 / 30 / 640 | page title |
| `title-2` | 19 / 25 / 620 | card title |
| `title-3` | 16 / 22 / 600 | section |
| `body`    | 14 / 21 / 400 | default |
| `label`   | 13 / 18 / 520 | control labels |
| `caption` | 12 / 16 / 450 | secondary meta |
| `micro`   | 11 / 14 / 520 | badges, axis ticks |

Numbers in readouts: `font-variant-numeric: tabular-nums`.
Sentence case everywhere. **No `text-transform: uppercase`.**

### 2.4 Glass HUD recipe

```css
.glass {
  background: var(--glass);
  -webkit-backdrop-filter: var(--glass-blur);
  backdrop-filter: var(--glass-blur);
  border: 1px solid var(--glass-line);
  box-shadow: var(--shadow-md), inset 0 1px 0 rgba(255,255,255,.6);
  border-radius: var(--r-lg);
}
```
Use glass **only** for panels floating over video / 3D / map. Flat `--surface` cards
everywhere else. Never glass-on-glass.

### 2.5 Motion rules

- Library: `motion` (v12, `import { motion } from "motion/react"`). Framer Motion v11 is removed.
- Ordinary transitions: spring `{ type: "spring", stiffness: 420, damping: 38, mass: 0.9 }` (~200 ms, critically damped).
- Spatial / layout moves: `{ type: "spring", stiffness: 260, damping: 34 }` (~380 ms).
- Enter: fade + 6px rise. Exit: fade only. Stagger lists at 24 ms.
- Every animated component honours `useReducedMotion()`.
- Continuous values (drag, scrub, pointer) use `useMotionValue`, never `useState`.

### 2.6 Icons & imagery

- `@phosphor-icons/react` only, weight `regular` (`duotone` never). Size 16/18/20.
- No hand-rolled SVG illustrations. No emoji.
- Logo: `frontend/src/design/Logo.tsx` — an aegis/shield mark drawn as a single accent
  glyph + wordmark "AEGIS" in `title-3`. Animated draw-on at boot (once, ≤600 ms).

---

## 3. Backend architecture

### 3.1 New / changed packages

```
backend/
  security/      auth.py deps.py        NEW — token auth for REST + WS
  incidents.py                          NEW — the incident bus (replaces brain triggers)
  modes.py                              NEW — security modes + learned schedule
  intel/         dossier.py audio.py    NEW — the intelligence layer
                 attributes.py plates.py
                 face3d.py vehicles.py
  api/           auth.py incidents.py   NEW routers
                 modes.py intel.py agent.py
  brain/                                DELETED
```

### 3.2 Authentication — `backend/security/`

- On first boot, generate `data/auth.json` (0600):
  `{"passcode_hash": null, "tokens": {"<token>": {"name":"mcp","created":...}}, "created":...}`
- Passcode is set during onboarding; stored as `scrypt` hash + per-install salt.
- **Two credential types:**
  - *Session* — browser logs in with passcode → `aegis_session` HttpOnly cookie (30 d).
  - *API token* — `Authorization: Bearer <token>`; used by the MCP server. Tokens are
    named, listable, revocable. The bootstrap MCP token is minted at first boot and shown
    in onboarding for copy-paste.
- Middleware protects **everything** under `/api/*` and `/ws/*` except:
  `/health`, `/api/auth/status`, `/api/auth/login`, `/api/auth/bootstrap`.
- WS auth: `?token=` query param or the session cookie.
- Loopback-only connections may be allowed without auth **only** when
  `runtime.require_auth_local == false` (default `true` once a passcode is set).
- Fixes audit finding **B23** (zero auth on a `0.0.0.0` bind) and **B26**
  (WiFi password must never be returned by any endpoint; only `has_password: bool`).

### 3.3 Incident bus — `backend/incidents.py`

Replaces every `brain_trigger` / `submit_investigation` call site.

```python
@dataclass
class Incident:
    id: str                # inc_<epoch>_<hex6>
    ts: float
    kind: str              # unknown_person | masked_person | watchlist | forced_entry
                           # | loitering | perimeter | fall | occupancy_anomaly
                           # | weapon | vehicle | audio_alarm | manual
    severity: str          # info | low | medium | high | critical
    title: str
    detail: str
    camera_id: str | None
    person_ids: list[str]
    clip_id: str | None
    zone: str | None
    floor: int | None
    mode: str              # security mode at time of raise
    evidence: list[str]    # capture/clip relative paths
    status: str            # open | acknowledged | resolved | dismissed
    agent_notes: list[dict]  # appended by the MCP agent
    meta: dict
```

- Persisted in a new SQLite table `incidents`.
- `IncidentBus.raise_incident(...)` → persists, broadcasts `incident` on `/ws/stream`,
  fires the notification gate, and **wakes every long-poll waiter**.
- `IncidentBus.wait(since, timeout)` — async long-poll used by the MCP
  `wait_for_incident` tool. This is how Hermes gets woken "in your sleep".
- Optional outbound webhook (`runtime.incident_webhook_url`) POSTs the incident JSON —
  lets an always-on agent be pushed to rather than polling.
- Severity is decided by `modes.policy_for(mode).severity_for(kind, context)`, not hardcoded.

### 3.4 Security modes — `backend/modes.py`

Modes: `disarmed | home | away | sleep | vacation`.

Per-mode policy controls: which kinds raise incidents, minimum severity to notify,
whether unknown-person is auto-escalated, camera sensitivity, whether audio is recorded.

- `sleep` — any unknown person indoors → `critical`; known family → silent.
- `away` — any person at all indoors → `high`.
- `home` — unknown indoors → `medium`; perimeter → `low`.
- `vacation` — as `away` + perimeter escalation + longer clip retention.

**Learned schedule:** `ScheduleLearner` records mode transitions and household
activity per (weekday, hour) and, after ≥14 days of data, suggests auto-switching
(e.g. "you normally arm Sleep at 23:10"). It **suggests**, and only auto-applies when
`runtime.auto_mode_enabled` is on. Never invents a schedule from insufficient data —
`confidence` and `samples` are always reported.

### 3.5 Intelligence layer — `backend/intel/`

| Module | Responsibility | Degradation |
|---|---|---|
| `dossier.py` | Aggregate everything known about a person: appearances, cameras, zones, dwell, clothing timeline, associated vehicles, name evidence from audio, first/last seen, behaviour baseline, related people (co-appearance). Pure SQL over existing tables + new ones. | always available |
| `audio.py` | Mic capture (`sounddevice`, already installed) → VAD → `faster-whisper` (optional dep) transcription → `transcripts` table. Name extraction via patterns (`my name is X`, `I'm X`, `this is X`, `call me X`) with a confidence score; links to the person present at that timestamp. | `available:false` + `pip install faster-whisper` hint |
| `attributes.py` | Per-track visual attributes: dominant clothing colours (upper/lower, Lab-space k-means), **face-covering / mask detection** (face-landmark coverage ratio + skin-region analysis via InsightFace landmarks), estimated height, carried-object bbox. | InsightFace present → real; else partial |
| `plates.py` | Vehicle + license plate: plate region detection (contour/aspect + optional ONNX detector) → OCR. OCR backend priority: `RapidOCR`(onnxruntime) → macOS Vision framework via `pyobjc` → unavailable. | `available:false` with hint |
| `face3d.py` | Multi-view face aggregation: collects the best N crops of a person across yaw bins (frontal/left/right/up/down) using InsightFace 5-point landmarks + pose estimate, produces a **coverage report** and a canonical texture atlas. Full 3D mesh fitting only when a 3DMM model file is present; otherwise returns the atlas + coverage and states what's missing. | honest partial |
| `vehicles.py` | Vehicle detection/tracking from the detector class map, colour + type, links plates to sightings, `vehicles` + `vehicle_sightings` tables. | detector-dependent |

**All new tables** go through `backend/persons/db.py` migrations with **real error
handling** (audit found every migration wrapped in a bare `except: pass` — fix that).

### 3.6 Vision upgrades — `backend/vision/`

- Delete dead torch branch: `real_backend.py`, `sam2_runner.py`, `depth_runner.py`,
  `pose_runner.py`, `face.py`, `tracker.py`, `clothing.py`.
- `lite_backend.py` stays the live path. Add:
  - Multi-class detection (person, vehicle, bag, and — when a weapon model is present —
    weapon), via the MediaPipe detector's full class map.
  - Face-covering detection hook into `intel/attributes.py`.
- `clip_recorder.py`: keep the JPEG flipbook for fast frame access **and** produce a real
  `.mp4` via ffmpeg on session close (ffmpeg is installed). Clip API gains
  `GET /api/clips/{id}/video.mp4`.
- Motion detection must be genuinely event-driven; a clip runs from first motion until
  `motion_tail_s` after last motion (already true — keep, verify).

### 3.7 WiFi sensing upgrades — `backend/sensors/`

Keep the real ingest path. Upgrades:

1. **Multi-person RTI.** `rti_tracker.locate(max_people=N)` — remove the hardcoded 1.
   Use the RTI image's local maxima with NMS + a persistence gate (a peak must survive
   `k` consecutive solves) to kill phantoms. Report `confidence` per blob.
2. **Sensor fusion confidence.** Every emitted WiFi person carries
   `{confidence, evidence: ["breathing"|"motion"|"rti"|"link_drop"], is_estimate: true}`.
3. **Self-calibration status** exposed as a first-class `/api/sensors/calibration`
   readout: per-link maturity, % complete, what's still needed. No manual calibration.
4. **Prune dead constants** flagged in the audit (`localize._VITAL_SEP_BPM`,
   `people._DOM_MARGIN`, `fusion._POS_ALPHA/_DEADBAND_M/_STILL_DEADBAND_M`).
5. **Tests.** `tests/test_rti.py`, `tests/test_people_count.py`,
   `tests/test_ruview_ingest.py` (struct round-trip — a wrong format string currently
   fails silently).
6. Room counts, vitals, falls and RTI are all surfaced through MCP tools.

### 3.8 Bug fixes required (from audit, by id)

**Must fix:** B1 (clip delete nukes the whole recycle bin), B2 (`state.pipelines` leak),
B4 (ghost persons in `latest_scene`), B8 (relative capture paths), B9 (staging capture
URL 404-storm), B15 (unreferenced `create_task`), B16 (hub feeder swallows failure),
B21 (RTSP no read timeout — copy the `opencv_source` hardening), B22 (CORS vs LAN bind),
B23 (auth), B26 (plaintext WiFi password exposure), B19 (module-level router singletons —
create the router inside the factory, as `api/spaces.py` already does correctly),
B12/B13/B14/B25 (blocking I/O on the event loop — these move into the MCP server or an
executor). B5/B6/B7 disappear with `brain/`.

---

## 4. MCP server — `aegis_mcp/`

The headline deliverable. Run as `python -m aegis_mcp` (stdio transport).

### 4.1 Shape

- Python MCP SDK (`mcp` package, `FastMCP`). Add to `requirements.txt`.
- Talks to AEGIS over `http://127.0.0.1:8000` with a bearer token from
  `AEGIS_TOKEN` env or `data/mcp_token`. Base URL from `AEGIS_URL`.
- Stateless; every tool is an HTTP call. **No LLM inside.**
- Images are returned as MCP `ImageContent` (base64 JPEG) so the agent can actually see
  frames — this is what makes "analyse the video" work.
- Every tool returns structured JSON; errors return `{"ok": false, "error": ..., "hint": ...}`
  rather than raising, so the agent can recover.

### 4.2 Tool catalogue (target ≥45 tools)

**Situation**
`get_status` · `get_scene` · `get_security_mode` · `set_security_mode` ·
`list_cameras` · `get_camera_snapshot`→image · `get_live_view`→images(all cameras) ·
`list_events` · `get_stats`

**Incidents (the wake-up path)**
`wait_for_incident(timeout_s)` — long-poll, this is how the agent is triggered ·
`list_incidents` · `get_incident` · `acknowledge_incident` · `resolve_incident` ·
`add_incident_note` · `raise_incident` (manual/agent-initiated) · `get_incident_evidence`→images

**People & identity**
`list_people` · `get_person` · `get_person_dossier` · `get_person_images`→images ·
`rename_person` · `set_person_status` · `merge_people` · `delete_person` ·
`add_to_watchlist` · `find_person_by_description`

**Video & replay**
`list_clips` · `get_clip_info` · `get_clip_frames(clip_id, count, start, end)`→images ·
`get_clip_video_path` · `search_clips(time_range, camera, person)` · `delete_clip`

**Forensics / intel**
`extract_faces(clip_id|camera)`→images · `analyze_appearance(person_id)` (clothing,
height, accessories) · `build_face_model(person_id)` (multi-view atlas + coverage) ·
`detect_license_plates(clip_id|camera)` · `list_vehicles` · `get_vehicle` ·
`transcribe_recent_audio` · `search_transcripts(query)` · `get_person_quotes(person_id)`

**Sensing (WiFi)**
`get_occupancy` · `get_room_counts` · `list_sensors` · `get_sensor_calibration` ·
`get_rti_map` (occupancy grid + peaks) · `locate_people_wifi`

**World / spaces**
`get_world_config` · `list_spaces` · `activate_space` · `get_floorplan` · `get_zones`

**Control & setup**
`get_settings` · `update_settings` · `add_camera` · `remove_camera` · `toggle_camera` ·
`run_self_test` · `get_setup_state` · `complete_setup_step`

**Notify**
`notify_user(title, body, urgency, image?)` — macOS banner + webhook + event log ·
`send_report(markdown)` — writes a report to `data/reports/` and notifies

### 4.3 MCP prompts & resources

- **Prompts** (`@mcp.prompt`): `investigate_incident`, `nightly_report`,
  `identify_unknown_person`, `setup_walkthrough`. These are the "instructions on how to
  do all that" the agent can pull.
- **Resources**: `aegis://status`, `aegis://incidents/open`, `aegis://people`,
  `aegis://world`, `aegis://guide/investigation` (a markdown playbook shipped in-repo).

### 4.4 Client configuration output

Onboarding renders a copy-paste block:

```json
{
  "mcpServers": {
    "aegis": {
      "command": "/abs/path/.venv/bin/python",
      "args": ["-m", "aegis_mcp"],
      "env": { "AEGIS_URL": "http://127.0.0.1:8000", "AEGIS_TOKEN": "<token>" }
    }
  }
}
```
plus a one-paragraph natural-language prompt the user can paste into Hermes to have it
wire itself up and start watching.

---

## 5. Frontend structure

```
src/
  design/        tokens.css  base.css  Logo.tsx  primitives/{Button,Card,Glass,Field,
                 Switch,Segmented,Sheet,Modal,Toast,Stat,Sparkline,Empty,Skeleton}.tsx
  app/           App.tsx  Shell.tsx  Nav.tsx  routes.ts
  features/
    dashboard/   Dashboard.tsx (the image-1 layout)
    live/        LiveWall.tsx  CameraTile.tsx  Replay.tsx
    people/      PeopleGrid.tsx  PersonDossier.tsx  FaceModelViewer.tsx
    incidents/   IncidentFeed.tsx  IncidentDetail.tsx
    agent/       AgentPanel.tsx (MCP activity + connection state)
    house/       House3D.tsx  (existing tactical, re-skinned)
    map/         GeoMap.tsx (MapLibre: OSM streets + Esri satellite)
    signals/     SignalsTab.tsx (WiFi)
    spaces/      SpacesTab.tsx  ScanWizard.tsx
    settings/    Settings.tsx (Apple-style grouped list)
    onboarding/  Onboarding.tsx + steps/*
  store/  ws/  hooks/  lib/
```

### 5.1 Dashboard (reference: user's image 1)

Two-column asymmetric grid on a `--bg-sunken` page:
- **Left, large** — the hero: live primary camera (or 3D house), full-bleed inside a
  `--r-xl` card, with glass HUD chips floating bottom-left (status, person count) and a
  bottom rail of camera thumbnails. Top-left glass pill: current zone/camera name.
- **Right, stacked** — (a) a big-type status card ("All clear" / "1 unknown person"),
  (b) a quick-action card (mode switcher), (c) the incident feed.
- Header: floating white pill bar — logo, primary nav, mode chip, notifications, avatar.

### 5.2 Onboarding

Full-screen, one question per step, big type, smooth spring transitions, progress dots,
**every step skippable** with "Set up later" (a persistent checklist lives in Settings).

Steps: `Welcome` → `Your name` → `Passcode` → `Home address` (map picker: search →
OSM geocode → confirm pin, satellite/street toggle) → `Home layout` (floors, does it have
a basement/upstairs, rooms) → `Cameras` (auto-detect local, add RTSP/Blink) →
`WiFi sensors` (optional, detect boards) → `3D scan` (record walkthrough / import / later)
→ `Security modes` (sleep hours) → `Connect your agent` (MCP config + copy-paste Hermes
prompt + live "agent connected" indicator) → `Done`.

Address → lat/lon via **Nominatim** (OSM, free, requires a UA header and ≤1 req/s).
Map tiles: **OSM raster** for streets, **Esri World Imagery** for satellite. Both free,
attribution rendered. Stored on the Space as `address`, `lat`, `lon`.

### 5.3 Deletions

`ScanlineOverlay`, `BootSequence` (replaced by a 500 ms logo fade), `ChatPanel`,
`OverheadMap`, `TacticalOverlay`, `SplatScene`, `SensorPresenceBlob`, `SensorNode`,
`CameraCone`, `FloorIndicator`, `FloorPlane`, and the entire old `theme.css`.

### 5.4 Dependencies to add

`motion` ^12 · `@phosphor-icons/react` ^2 · `maplibre-gl` ^5 · `three-mesh-bvh`
(currently an undeclared transitive dep — declare it) · dev: `eslint` + `typescript-eslint`,
`prettier`, `@testing-library/react`, `jsdom`.
Remove: `framer-motion`.
Set `noUnusedLocals: true`, `noUnusedParameters: true` in tsconfig and fix the fallout.

---

## 6. WebSocket contract (v2)

Server → client on `/ws/stream`:
`frame` · `event` · `incident` · `heatmap_update` · `sensor_frame` · `sensor_status` ·
`room_counts` · `world_config` · `spaces` · `reconstruct_progress` · `mode_changed` ·
`agent_activity` · `transcript` · `onboarding_progress`

Removed: `brain_token`, `brain_tool_call`, `brain_final`, `brain_vision`.
Removed endpoints: `/ws/brain`, `/ws/chat`.
New: `agent_activity` — `{tool, args_summary, ts, ok}` so the UI shows what the agent did.

Reconnect uses exponential backoff with jitter (currently a fixed 1.5 s).

---

## 7. Definition of done

- `npm run build` clean; `npx tsc --noEmit` clean; eslint clean.
- `pytest` green, including new tests for sensors, incidents, auth, intel, and MCP tools.
- `python -m aegis_mcp` starts and `tools/list` returns the full catalogue.
- `./run.sh` boots; UI loads; onboarding completes; dashboard renders live camera.
- No `except Exception: pass` left in a path that can hide a user-visible failure.
- README rewritten to describe the system that actually exists.
