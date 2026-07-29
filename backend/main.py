"""AEGIS FastAPI app + lifecycle.

Boots the camera pipelines, vision backend, persons DB, alerter, incident bus
and WebSocket hub. Designed to run with `uvicorn backend.main:app --reload`.

AEGIS contains no language model. Detections become *incidents* on the incident
bus; an external agent connected over MCP is woken by them and does the
reasoning. See docs/AEGIS_V2_SPEC.md.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

# Quiet protobuf/insightface/mediapipe/TF-Lite noise BEFORE those native libs
# are imported (the app imports below pull them in transitively).
from .logging_setup import quiet_third_party_noise, setup_logging

quiet_third_party_noise()

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .alerts import build_alerter
from .api.events import make_events_router
from .api.heatmap import make_heatmap_router
from .api.cameras import make_cameras_router
from .api.clips import make_clips_router
from .api.recycle import make_recycle_router
from .api.model import make_model_router
from .api.persons import make_persons_router
from .api.onboarding import make_onboarding_router
from .api.sensors import make_sensors_router
from .api.snapshots import make_snapshots_router
from .api.spaces import make_spaces_router
from .api.stats import make_stats_router
from .api.world import make_world_router
from .agent_activity import AgentActivityLog
from .api.agent import make_agent_router
from .api.auth import make_auth_router
from .api.incidents import make_incidents_router
from .api.modes import make_modes_router
from .api.system import make_system_router
from .incidents import IncidentBus
from .modes import ModeManager, ScheduleLearner
from .security.auth import AuthStore
from .security.deps import AuthMiddleware
from .cameras import build_source
from .sensors import build_sensor_source
from .sensors.fusion import FusionEngine
from .sensors.pipeline import PerSensorPipeline
from .config import get_settings
from .api.settings import make_settings_router
from .persons.repository import PersonRepository
from .runtime import get_runtime, init_runtime
from .schemas import HeatmapUpdateMsg
from .vision import build_vision_backend
from .vision.clip_recorder import ClipRecorder
from .vision.pipeline import CameraSnapshotStore, PerCameraPipeline
from .websocket.hub import WebSocketHub
from .websocket.routes import make_routes
from .world import WorldStore

log = logging.getLogger("aegis.main")


class AppState:
    repo: PersonRepository
    hub: WebSocketHub
    snapshots: CameraSnapshotStore
    pipelines: list[PerCameraPipeline]
    pipeline_tasks: list[asyncio.Task]
    incidents: IncidentBus       # the wake-the-agent bus (replaces the LLM brain)
    modes: ModeManager           # disarmed | home | away | sleep | vacation
    auth: AuthStore
    agent_activity: AgentActivityLog
    background_tasks: set        # strong refs for fire-and-forget tasks
    latest_scene: dict
    world_store: WorldStore
    spaces: object              # SpacesManager — user homes (multi-layout)
    recon: object               # ReconManager | None — video -> splat jobs
    heatmap_task: asyncio.Task
    insight_task: asyncio.Task
    maintenance_task: asyncio.Task
    memwatch_task: asyncio.Task
    backend: object
    alerter: object
    settings: object
    clips: object
    cam_tasks: dict  # source -> asyncio.Task
    # --- WiFi sensing layer ---
    sensor_tasks: dict          # source -> asyncio.Task
    sensor_pipelines: dict      # node_id -> PerSensorPipeline
    sensor_sources: dict        # node_id -> SensorSource (for live ingest push)
    sensor_tokens: object       # TokenStore for /ws/sensor-ingest auth
    wifi_memory: object         # WifiMemory — remembered SSID/password
    sensor_ingest_live: dict    # node_id -> ts of live ingest WebSocket
    sensor_health: dict         # node_id -> {fw, uptime, heap, rssi, ts} from heartbeats
    latest_sensor_scene: dict   # node_id -> latest DSP snapshot (for brain/fusion)
    mdns: object                # MDNSAdvertiser (LAN auto-discovery)
    fusion: object
    fusion_task: asyncio.Task
    occupancy_baseline: object  # OccupancyBaseline — learns normal per-zone activity
    gait_store: object          # GaitStore — camera-assisted WiFi person signatures
    rti_tracker: object         # RTITracker — board-to-board link RTI localization


state = AppState()


async def _load_known_faces(repo: PersonRepository) -> None:
    """Walk /known_persons and /watchlist directories and ensure DB entries.

    Uses the best available local face matcher (InsightFace -> DeepFace ->
    none). Silently no-ops if no library is installed so the rest of the
    system keeps running. Embedding dim depends on the active matcher
    (InsightFace = 512-D ArcFace) — recompute by dropping data/aegis.db if
    you change matchers.
    """
    from .vision.face_lite import build_face_matcher

    s = get_settings()
    from .vision.face_lite import get_face_matcher

    fm = get_face_matcher()
    if fm is None:
        log.info("No face matcher installed — skipping known-face load")
        return
    import cv2

    for status, folder in [("known", s.known_persons_dir), ("watchlist", s.watchlist_dir)]:
        root = s.abs_path(folder)
        if not root.exists():
            continue
        for img_path in sorted(root.glob("*.jpg")) + sorted(root.glob("*.png")):
            name = img_path.stem
            try:
                img = cv2.imread(str(img_path))
                if img is None:
                    continue
                emb, _ = fm.embed(img)
                if emb is None:
                    log.warning("no face found in %s", img_path)
                    continue
                pid = await repo.upsert_known(name, emb, status=status)
                log.info(
                    "loaded %s person: %s -> %s (dim=%d, matcher=%s)",
                    status, name, pid, emb.shape[0], getattr(fm, "name", "?"),
                )
            except Exception as e:  # noqa: BLE001
                log.warning("failed to load %s: %s", img_path, e)


async def _migrate_face_model_if_needed(s) -> None:
    """If the active face model differs from the one that produced the stored
    embeddings, re-derive all identities from saved photos so matching stays
    valid across the model change."""
    from .vision.face_lite import get_face_matcher

    fm = get_face_matcher()
    if fm is None:
        return
    model = getattr(fm, "model_name", getattr(fm, "name", "unknown"))
    marker = s.abs_path("data/face_model.txt")
    prev = marker.read_text().strip() if marker.exists() else ""
    if prev == model:
        return
    try:
        # Rebuild whenever the model differs and there are existing identities
        # (their embeddings came from the old model and won't match the new
        # one). A fresh/empty DB rebuilds 0 — harmless.
        people = await state.repo.all_persons()
        if people:
            log.info(
                "face model %s -> %s; rebuilding %d identities from photos",
                prev or "(none)", model, len(people),
            )
            res = await state.repo.rebuild_from_photos(fm, s.abs_path(s.captures_dir))
            log.info("face-model migration: %s", res)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(model)
    except Exception as e:  # noqa: BLE001
        log.warning("face-model migration failed: %s", e)


def _scene_provider() -> dict:
    return state.latest_scene


def start_camera_pipeline(src: str) -> bool:
    """Build + start a camera pipeline for ``src`` and register its task.
    Returns False if it's already running or fails to start."""
    if src in state.cam_tasks and not state.cam_tasks[src].done():
        return False
    s = state.settings
    try:
        source = build_source(src)
        cfg = state.world_store.get()
        cam_spec = cfg.camera_for_source(src)
        anchor = cam_spec.to_anchor() if cam_spec else s.anchor_for(src)
        pipe = PerCameraPipeline(
            source=source,
            anchor=anchor,
            backend=state.backend,
            hub=state.hub,
            repo=state.repo,
            alerter=state.alerter,
            snapshots=state.snapshots,
            settings=s,
            incidents=getattr(state, "incidents", None),
            world_store=state.world_store,
            clips=state.clips,
        )
        _attach_scene_writer(pipe, state)
        t = asyncio.create_task(pipe.run(), name=f"cam-{source.camera_id}")
        state.cam_tasks[src] = t
        state.pipelines.append(pipe)
        log.info("camera started: %s", src)
        return True
    except Exception as e:  # noqa: BLE001
        log.exception("failed to start camera %s: %s", src, e)
        return False


def stop_camera_pipeline(src: str) -> bool:
    t = state.cam_tasks.pop(src, None)
    if t is None:
        return False
    t.cancel()

    # v1 cancelled the task but left the pipeline object in state.pipelines
    # forever: /health reported phantom cameras, and a settings change would
    # rebind the alerter onto dead pipelines. Drop it, and drop the camera's
    # entry from the shared scene so the agent's get_scene stops reporting
    # people from a camera that has been off for hours.
    stopped = [p for p in state.pipelines if getattr(p.source, "source", None) == src]
    for p in stopped:
        state.pipelines.remove(p)
        cam_id = getattr(p.source, "camera_id", None)
        if cam_id:
            state.latest_scene.get("by_camera", {}).pop(cam_id, None)
            state.snapshots.drop(cam_id)
    _rebuild_flat_scene(state.latest_scene)

    log.info("camera stopped: %s", src)
    return True


def start_sensor_pipeline(src: str) -> bool:
    """Build + start a WiFi sensor pipeline for ``src``. Returns False if it's
    already running or fails to start.

    RuView-firmware nodes (``ruview://<id>``) have NO local pipeline — their
    board does the DSP on-device and streams results over UDP, which the
    RuView ingest feeds straight into the scene. So we just acknowledge them."""
    if src.startswith("ruview://"):
        return True
    if src in state.sensor_tasks and not state.sensor_tasks[src].done():
        return False
    try:
        source = build_sensor_source(src)
        fw = "mock-1.0" if src.startswith("mocksensor://") else "esp32s3-pending"
        pipe = PerSensorPipeline(
            source=source,
            hub=state.hub,
            world_store=state.world_store,
            scene=state.latest_sensor_scene,
            fw_version=fw,
            ppv=state.per_person_vitals,
        )
        t = asyncio.create_task(pipe.run(), name=f"sensor-{source.node_id}")
        state.sensor_tasks[src] = t
        state.sensor_pipelines[source.node_id] = pipe
        # Registry so the /ws/sensor-ingest route can push live CSI into a
        # NetworkSensorSource by node_id.
        state.sensor_sources[source.node_id] = source
        log.info("sensor started: %s", src)
        return True
    except Exception as e:  # noqa: BLE001
        log.exception("failed to start sensor %s: %s", src, e)
        return False


def stop_sensor_pipeline(src: str) -> bool:
    t = state.sensor_tasks.pop(src, None)
    if t is None:
        return False
    t.cancel()
    # Drop the pipeline + its scene entry so fusion/UI go quiet for it.
    cfg = state.world_store.get()
    spec = cfg.sensor_for_source(src)
    if spec is not None:
        state.sensor_pipelines.pop(spec.node_id, None)
        state.sensor_sources.pop(spec.node_id, None)
        state.latest_sensor_scene.pop(spec.node_id, None)
    log.info("sensor stopped: %s", src)
    return True


def apply_sensor_test_mode(enabled: bool) -> None:
    """Add+run (or stop+remove) the simulated demo nodes.

    This is the single control for mock WiFi sensors: the Settings "Testing
    mode" toggle calls it, and startup calls it with the saved value. Real
    (csiws://) nodes are never touched — only ``mocksensor://`` ones. So a user
    can flash real boards, turn testing mode off, and the demo nodes stay gone
    across restarts; flip it back on to get the simulated demo again."""
    from .world import default_mock_world

    cfg = state.world_store.get()
    changed = False
    if enabled:
        demo = default_mock_world()
        have_sources = {s.source for s in cfg.sensors}
        # Backfill the camera-blind Bedroom zone the demo nodes render in.
        have_zones = {z.id for z in cfg.zones}
        for z in demo.zones:
            if z.id not in have_zones:
                cfg.zones.append(z)
                changed = True
        for sp in demo.sensors:
            if sp.source not in have_sources:
                cfg.sensors.append(sp)
                changed = True
        if changed:
            state.world_store.set(cfg)
        for sp in cfg.sensors:
            if sp.source.startswith("mocksensor://"):
                start_sensor_pipeline(sp.source)
        if changed:
            log.info("test mode ON: %d demo sensors active", len(demo.sensors))
    else:
        mocks = [s for s in cfg.sensors if s.source.startswith("mocksensor://")]
        for sp in mocks:
            stop_sensor_pipeline(sp.source)
        if mocks:
            cfg.sensors = [s for s in cfg.sensors if not s.source.startswith("mocksensor://")]
            state.world_store.set(cfg)
            changed = True
            log.info("test mode OFF: removed %d demo sensors", len(mocks))
    return changed


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    s = get_settings()
    log.info("AEGIS starting (mode=%s)", s.aegis_mode)

    # Ensure data dirs exist
    for p in [s.captures_dir, s.evidence_dir, s.known_persons_dir, s.watchlist_dir]:
        Path(p).mkdir(parents=True, exist_ok=True)
    clips_dir = s.abs_path("data/clips")
    clips_dir.mkdir(parents=True, exist_ok=True)
    state.clips = ClipRecorder(clips_dir)

    state.hub = WebSocketHub()
    state.snapshots = CameraSnapshotStore()
    state.repo = await PersonRepository.create(s.abs_path(s.db_path))
    state.latest_scene = {"persons": [], "by_camera": {}, "ts": 0.0}

    # Access control. The store and activity log were constructed at module
    # scope so the middleware could be installed before startup; adopt those
    # same instances rather than making a second, divergent pair.
    state.auth = _auth_store
    state.agent_activity = _activity_log
    state.agent_activity.hub = state.hub
    # Tasks we spawn and must keep a reference to. An asyncio task with no
    # strong reference can be garbage collected mid-flight — a real bug this
    # codebase already hit.
    state.background_tasks = set()

    # Spaces: the user's homes. Bootstrap quarantines the old hardcoded house
    # preset, loads the active Space (or an empty world that triggers the
    # first-run wizard in the UI), and owns the shared WorldStore the camera +
    # sensor pipelines read every frame.
    from .spaces import SpacesManager

    state.spaces = SpacesManager(s)
    state.world_store = state.spaces.bootstrap()
    # Stable model dir the StaticFiles mount + model router point at; the Spaces
    # manager re-points its symlink target when the active Space changes.
    model_dir = state.spaces.model_link

    # Runtime-tunable knobs (Settings tab).
    init_runtime(s.abs_path("data/runtime_config.json"))

    # Per-node ingest tokens (for real ESP32 nodes). Created early so the
    # /ws/sensor-ingest route can validate before any device connects.
    from .sensors.tokens import TokenStore

    state.sensor_tokens = TokenStore(s.abs_path("data/sensor_tokens.json"))
    # Remembered WiFi (so the user provisions the network once for all boards).
    from .sensors.wifi_memory import WifiMemory

    state.wifi_memory = WifiMemory(s.abs_path("data/wifi_provision.json"))
    # Per-node OTA pre-shared keys (so AEGIS can push firmware over WiFi).
    state.ota_psks = TokenStore(s.abs_path("data/ota_psks.json"))
    # node_id -> connect ts; a node here has a LIVE ingest WebSocket (board
    # connected). Drives the UI "online" dot independent of CSI data flow.
    state.sensor_ingest_live = {}
    # node_id -> board health from heartbeats (fw/uptime/heap/rssi).
    state.sensor_health = {}
    # ruview_node_id -> info for boards broadcasting but NOT added to AEGIS
    # (deleted node still has firmware, or a fresh board). Drives the smart
    # "Reconnect?" prompt — adopt them with one click, no re-plug/re-flash.
    state.unknown_ruview_nodes = {}

    # Load known/watchlist faces (best-effort, any mode — needs a face
    # matcher installed; silently no-ops if none).
    await _load_known_faces(state.repo)

    # Auto-migrate recognition if the face model changed (e.g. upgraded to
    # buffalo_l). Embeddings from different models are incompatible, so we
    # re-derive every identity from its saved photos with the new model.
    await _migrate_face_model_if_needed(s)

    # Auto-cleanup: any UNKNOWN profile whose face matches a known person
    # collapses into that known person. Keeps stale UNKNOWN_xxxx from
    # earlier sessions out of the way without the user clicking anything.
    try:
        merged = await state.repo.merge_unknowns_into_knowns()
        if merged.get("merged", 0):
            log.info("startup auto-merge: %s", merged)
    except Exception as e:  # noqa: BLE001
        log.warning("startup auto-merge skipped: %s", e)

    # Remove "people" that never had a face. An older rule turned any body
    # crop into a profile, so the detector's false positives (carpet, walls,
    # appliances) became residents of the People page. Nothing can ever match
    # a faceless record, so it is pure noise — clear it on every boot.
    try:
        purged = await state.repo.purge_faceless_unknowns()
        if purged.get("removed", 0):
            log.info("removed %d profile(s) that never had a face",
                     purged["removed"])
            _remove_capture_files(s, purged["profiles"])
    except Exception as e:  # noqa: BLE001
        log.warning("faceless-profile cleanup skipped: %s", e)


    # Vision + alerter
    backend = build_vision_backend()
    try:
        await backend.warmup()
    except Exception as e:  # noqa: BLE001
        log.warning("warmup failed (%s)", e)
    alerter = build_alerter()

    # Security modes decide how serious any given detection is, so they must
    # exist before the incident bus that consults them.
    state.modes = ModeManager(
        path=s.abs_path("data/mode.json"),
        learner=ScheduleLearner(s.abs_path("data/mode_history.json")),
    )
    state.incidents = IncidentBus(
        state.repo, hub=state.hub, gate=alerter, mode_manager=state.modes,
    )
    rt = get_runtime()
    state.incidents.set_webhook(getattr(rt, "incident_webhook_url", ""))

    def _on_mode_change(prev: str, new: str, source: str, note: str) -> None:
        import time as _t

        task = asyncio.get_running_loop().create_task(
            state.hub.broadcast("stream", {
                "type": "mode_changed", "mode": new, "previous": prev,
                "source": source, "note": note, "ts": _t.time(),
            })
        )
        state.background_tasks.add(task)
        task.add_done_callback(state.background_tasks.discard)

    state.modes.subscribe(_on_mode_change)

    # Keep the MCP token on disk so `python -m aegis_mcp` connects with no
    # environment setup at all. 0600, and only once auth is configured — before
    # that there is nothing to protect and nothing to hand out.
    if state.auth.configured:
        _write_mcp_token(s, state.auth.ensure_bootstrap_token())

    # Local speech transcription. Opt-in: it loads a Whisper model and holds
    # the microphone, and its `av` dependency conflicts with OpenCV's bundled
    # ffmpeg on macOS, so it must not load unless the user asked for it.
    state.audio = None
    if getattr(rt, "audio_enabled", False):
        try:
            from .intel import AudioListener
            from .intel.store import IntelStore

            async def _on_transcript(payload: dict) -> None:
                from .schemas import TranscriptMsg

                await state.hub.broadcast("stream", TranscriptMsg(
                    ts=payload.get("ts", 0.0),
                    text=payload.get("text", ""),
                    confidence=payload.get("confidence", 0.0),
                    duration_s=payload.get("duration_s", 0.0),
                    camera_id=payload.get("camera_id"),
                    speaker_person_id=payload.get("speaker_person_id"),
                    names_detected=[n.get("name", "") for n in payload.get("names", [])],
                ))

            state.audio = AudioListener(
                IntelStore.from_repository(state.repo),
                repo=state.repo,
                loop=asyncio.get_running_loop(),
                on_transcript=_on_transcript,
            )
            status = state.audio.start()
            if status.get("available"):
                log.info("audio transcription listening (%s)", status.get("model"))
            else:
                log.warning("audio transcription unavailable: %s", status.get("reason"))
        except ImportError as e:
            log.warning("audio transcription could not start: %s", e)

    app.include_router(make_routes(state.hub, state))
    app.include_router(make_auth_router(state.auth))
    app.include_router(make_incidents_router(state.incidents))
    app.include_router(make_modes_router(state.modes))
    app.include_router(make_agent_router(state.agent_activity, state.incidents))
    app.include_router(make_system_router(state))
    try:
        from .api.intel import make_intel_router

        app.include_router(make_intel_router(state))
    except ImportError as e:
        # The intel layer leans on optional packages. Losing it must not stop
        # the security system from running — but say so loudly.
        log.error("intelligence layer unavailable, /api/intel disabled: %s", e)
    app.include_router(make_persons_router(state.repo, state.snapshots))
    app.include_router(make_events_router(state.repo))
    app.include_router(make_snapshots_router(state.snapshots, s.captures_dir, state.spaces))
    app.include_router(make_world_router(state.world_store, state.hub))
    # Local reconstruction (video/photos -> splat). None => import-only.
    from .recon import build_recon_backend
    from .recon.manager import ReconManager

    recon_backend = build_recon_backend()
    state.recon = (
        ReconManager(state.spaces, state.hub, recon_backend)
        if recon_backend is not None else None
    )
    if state.recon is not None:
        ok, msg = state.recon.available()
        log.info("reconstruction: %s", msg)
        # Re-attach to / resume any reconstruction that was mid-flight when the
        # backend last stopped (crash, restart, machine sleep).
        try:
            await state.recon.recover()
        except Exception as e:  # noqa: BLE001
            log.warning("recon recovery skipped: %s", e)
    app.include_router(make_spaces_router(state.spaces, state.hub, state.recon))
    app.include_router(make_heatmap_router(state.repo))
    app.include_router(make_stats_router(state.repo))
    app.include_router(make_model_router(model_dir))
    app.include_router(make_settings_router(state.repo, state.world_store))
    app.include_router(make_clips_router(state.repo))
    app.include_router(make_recycle_router(state.repo))
    app.mount("/model", StaticFiles(directory=str(model_dir)), name="model")
    app.mount("/clips", StaticFiles(directory=str(clips_dir)), name="clips")

    # Cameras — started via the shared manager so the Cameras tab can add/
    # remove them at runtime through the same code path.
    state.backend = backend
    state.alerter = alerter
    state.settings = s
    state.pipelines = []
    state.cam_tasks = {}
    for src in s.camera_source_list:
        start_camera_pipeline(src)
    state.pipeline_tasks = list(state.cam_tasks.values())

    app.include_router(
        make_cameras_router(
            state, state.world_store, state.hub,
            start_camera_pipeline, stop_camera_pipeline,
        )
    )

    # --- WiFi sensing layer (ESP32-S3 CSI presence) ---
    state.sensor_tasks = {}
    state.sensor_pipelines = {}
    state.sensor_sources = {}
    state.latest_sensor_scene = {}
    state.per_person_vitals = {}   # node_id -> {ts,count,people} (multi-person)
    # Start real (csiws://) nodes that are already provisioned, then sync the
    # simulated demo nodes to the Testing-mode setting.
    sensor_node_ids = [sp.node_id for sp in state.world_store.get().sensors]
    for sp in state.world_store.get().sensors:
        if not sp.source.startswith("mocksensor://"):
            start_sensor_pipeline(sp.source)
    # Tidy up: drop ingest tokens for nodes that no longer exist (leftovers
    # from re-flashes/failed attempts) so credentials never pile up.
    try:
        dropped = state.sensor_tokens.prune(sensor_node_ids)
        if dropped:
            log.info("pruned %d orphan sensor tokens", dropped)
    except Exception as e:  # noqa: BLE001
        log.debug("token prune skipped: %s", e)
    from .runtime import get_runtime as _grt
    apply_sensor_test_mode(_grt().sensor_test_mode)
    app.include_router(
        make_sensors_router(
            state, state.world_store, state.hub,
            start_sensor_pipeline, stop_sensor_pipeline,
        )
    )
    app.include_router(
        make_onboarding_router(
            state, state.world_store, state.hub, start_sensor_pipeline,
        )
    )
    # mDNS: advertise AEGIS so ESP32 nodes auto-discover us (survives IP
    # changes on mesh/DHCP networks). Best-effort.
    try:
        from .api.onboarding import _lan_ip
        from .sensors.discovery import MDNSAdvertiser
        import os as _os

        state.mdns = MDNSAdvertiser(_lan_ip(), int(_os.environ.get("AEGIS_PORT", "8000")))
        state.mdns.start()
    except Exception as e:  # noqa: BLE001
        log.debug("mDNS setup skipped: %s", e)
        state.mdns = None

    # Fusion: emit WiFi-only presence for camera-blind rooms into the 3D house.
    state.fusion = FusionEngine(state, state.world_store, state.hub)
    # People counting: per-room / per-floor / whole-house count + vitals from the
    # WiFi layer (distinct-heartbeat clustering). Drives the room readout AND how
    # many person figures the fusion engine emits.
    from .sensors.people import RoomPeopleFusion
    state.people_fusion = RoomPeopleFusion()
    state.room_people = {}
    state.house_learning = {}
    state.node_signal = {}
    state.fusion_task = asyncio.create_task(
        _fusion_broadcaster(state), name="fusion-broadcast"
    )

    # RuView firmware UDP ingest: boards flashed with RuView's proven firmware
    # stream on-device vitals (presence/breathing/heart/fall/motion) to us.
    state.on_fall = lambda spec: asyncio.create_task(_handle_fall(state, spec))
    try:
        from .sensors.ruview_ingest import start_ruview_ingest

        state.ruview_transport = await start_ruview_ingest(state)
    except Exception as e:  # noqa: BLE001
        log.warning("RuView UDP ingest not started: %s", e)
        state.ruview_transport = None

    # Periodic heatmap broadcaster on /ws/stream (every 5s).
    state.heatmap_task = asyncio.create_task(
        _heatmap_broadcaster(state), name="heatmap-broadcast"
    )
    # Phase A: behavioral baseline learner + occupancy-anomaly detector.
    from .sensors.occupancy import OccupancyBaseline
    state.occupancy_baseline = OccupancyBaseline(
        Path(__file__).resolve().parents[1] / "data" / "occupancy_baseline.json"
    )
    # Phase B: WiFi gait signature store (camera-assisted enrollment).
    from .sensors.gait import GaitStore
    state.gait_store = GaitStore(
        Path(__file__).resolve().parents[1] / "data" / "gait_signatures.json"
    )
    # RTI tracker: consumes board-to-board link RSSI (edited RuView firmware) to
    # triangulate people from disturbed links. Fed by ruview_ingest; read by the
    # fusion broadcaster when wifi_rti_enabled + the boards are placed/hearing.
    from .sensors.rti_tracker import RTITracker
    state.rti_tracker = RTITracker()
    state.occupancy_task = asyncio.create_task(
        _occupancy_task(state), name="occupancy"
    )
    # Smart-layer insight generator.
    state.insight_task = asyncio.create_task(
        _insight_task(state), name="insight"
    )
    # Housekeeping (capture retention).
    state.maintenance_task = asyncio.create_task(
        _maintenance_task(state), name="maintenance"
    )
    # Memory backstop: if RSS runs away (ML libs can leak over a long run),
    # restart cleanly instead of swapping the whole Mac to a freeze.
    state.memwatch_task = asyncio.create_task(
        _memory_watchdog(), name="memwatch"
    )

    log.info("AEGIS ready: %d cameras, %d sensors, mode=%s, alerter=%s, auth=%s",
             len(state.cam_tasks), len(state.sensor_tasks), state.modes.mode,
             alerter.name, "configured" if state.auth.configured else "SETUP REQUIRED")
    yield

    log.info("AEGIS shutting down")
    if getattr(state, "mdns", None):
        state.mdns.stop()
    if getattr(state, "ruview_transport", None):
        try:
            state.ruview_transport.close()
        except OSError as e:
            log.warning("could not close the WiFi ingest transport: %s", e)
    if getattr(state, "audio", None) is not None:
        try:
            state.audio.stop()
        except Exception as e:  # noqa: BLE001 - shutdown must not raise
            log.warning("audio listener did not stop cleanly: %s", e)
    cam_tasks = list(state.cam_tasks.values())
    sensor_tasks = list(state.sensor_tasks.values())
    for t in cam_tasks + sensor_tasks:
        t.cancel()
    for t in list(getattr(state, "background_tasks", ()) or ()):
        t.cancel()
    state.heatmap_task.cancel()
    state.insight_task.cancel()
    state.maintenance_task.cancel()
    state.memwatch_task.cancel()
    state.fusion_task.cancel()
    occ_task = getattr(state, "occupancy_task", None)
    if occ_task:
        occ_task.cancel()
    await asyncio.gather(
        *cam_tasks, *sensor_tasks, state.heatmap_task,
        state.insight_task, state.maintenance_task, state.memwatch_task,
        state.fusion_task, *( [occ_task] if occ_task else [] ),
        return_exceptions=True,
    )
    await state.repo.close()


def _rss_mb(pid: int) -> float | None:
    """Resident memory of a process in MB, via `ps` (no extra dependency)."""
    import subprocess

    try:
        out = subprocess.run(
            ["ps", "-o", "rss=", "-p", str(pid)],
            capture_output=True, text=True, timeout=5,
        )
        kb = int(out.stdout.strip() or 0)
        return kb / 1024.0
    except Exception:  # noqa: BLE001
        return None


async def _memory_watchdog(ceiling_mb: int = 6000, period_s: float = 20.0) -> None:
    """Backstop against runaway memory. The vision stack (MediaPipe / ONNX)
    can leak slowly over a long-running feed; left unchecked it climbed into
    tens of GB and thrashed swap, overheating and freezing the Mac. If RSS
    crosses the ceiling we trigger a clean shutdown (SIGINT to ourselves) —
    run.sh's supervisor relaunches the backend, so the feed recovers within
    seconds instead of taking the whole machine down."""
    import os
    import signal

    pid = os.getpid()
    ceiling = int(os.environ.get("AEGIS_MEM_CEILING_MB", ceiling_mb))
    while True:
        try:
            await asyncio.sleep(period_s)
            rss = _rss_mb(pid)
            if rss is None:
                continue
            if rss > ceiling:
                log.error(
                    "memory watchdog: RSS %.0f MB exceeds %d MB ceiling — "
                    "restarting backend to free memory (auto-relaunch)",
                    rss, ceiling,
                )
                os.kill(pid, signal.SIGINT)
                return
        except asyncio.CancelledError:
            break
        except Exception as e:  # noqa: BLE001
            log.debug("memory watchdog tick failed: %s", e)


async def _heatmap_broadcaster(app_state: AppState) -> None:
    """Emit a HeatmapUpdateMsg per floor every 5s so the UI can animate."""
    while True:
        try:
            await asyncio.sleep(5.0)
            cfg = app_state.world_store.get()
            floors = [f.idx for f in cfg.floors] or [0]
            for floor in floors:
                cells = await app_state.repo.heatmap_for_floor(floor)
                if not cells:
                    continue
                await app_state.hub.broadcast(
                    "stream",
                    HeatmapUpdateMsg(
                        floor=floor,
                        cells=[
                            {"gx": c["gx"], "gz": c["gz"], "count": c["count"]}
                            for c in cells
                        ],
                    ),
                )
        except asyncio.CancelledError:
            break
        except Exception as e:  # noqa: BLE001
            log.warning("heatmap broadcast error: %s", e)


async def _handle_fall(app_state: AppState, spec) -> None:
    """A WiFi node reported a FALL — a life-safety event.

    Logged, broadcast, and raised as an incident so a connected agent is woken
    immediately. Fall is the one kind that stays high-severity in every mode.
    """
    from .schemas import EventMsg
    from .utils.timing import now as _now

    room = spec.room or spec.name or spec.node_id
    text = f"Possible fall detected in {room}"
    try:
        await app_state.repo.log_event(
            "alert", "fall", text, meta={"kind": "fall", "zone": spec.zone}
        )
        await app_state.hub.broadcast(
            "stream",
            EventMsg(ts=_now(), level="alert", text=text,
                     meta={"kind": "fall", "zone": spec.zone}),
        )
        bus = getattr(app_state, "incidents", None)
        if bus is not None:
            await bus.raise_incident(
                "fall",
                title=text,
                detail=(f"WiFi sensing node {spec.node_id} in {room} saw the motion "
                        f"signature of a fall: a sharp movement followed by stillness. "
                        f"This is a radio-only inference — confirm on camera."),
                zone=spec.zone,
                floor=getattr(spec, "floor", None),
                meta={"node_id": spec.node_id, "room": room, "source": "wifi"},
            )
    except Exception as e:  # noqa: BLE001
        log.warning("fall handler error: %s", e, exc_info=True)


async def _broadcast_ruview_liveness(app_state: AppState) -> None:
    """RuView nodes are UDP-fed (no per-sensor pipeline), so nothing was pushing
    their online/presence state onto the WS stream — which made the House view
    (driven by WS sensor_status/sensor_frame) show them OFFLINE even while the
    Signals tab (driven by REST) correctly showed them online. Emit both here,
    from the same server state the REST endpoint uses, so every view agrees."""
    import time as _t

    from .schemas import SensorFrameMsg, SensorStatusMsg

    cfg = app_state.world_store.get()
    scene = getattr(app_state, "latest_sensor_scene", {}) or {}
    live = getattr(app_state, "sensor_ingest_live", {}) or {}
    health = getattr(app_state, "sensor_health", {}) or {}
    now = _t.time()
    for s in cfg.sensors:
        if not str(s.source).startswith("ruview://"):
            continue  # aegis/mock nodes get status from their own pipeline
        snap = scene.get(s.node_id, {})
        ent = live.get(s.node_id)
        ws_live = bool(ent) and (now - float(ent.get("ts", 0))) < 15.0
        streaming = bool(snap) and (now - float(snap.get("ts", 0))) < 8.0
        online = ws_live or streaming
        hb = health.get(s.node_id, {})
        await app_state.hub.broadcast(
            "stream",
            SensorStatusMsg(
                node_id=s.node_id, online=online,
                rssi=int(snap.get("rssi", hb.get("rssi", 0)) or 0),
                uptime_s=float(hb.get("uptime", 0) or 0),
                fw_version="ruview", last_seen=now,
            ),
        )
        if streaming:
            await app_state.hub.broadcast(
                "stream",
                SensorFrameMsg(
                    ts=now, node_id=s.node_id,
                    room=snap.get("room", "") or "", zone=snap.get("zone", "") or "",
                    floor=int(snap.get("floor", 0) or 0),
                    world_pos=tuple(snap.get("world_pos", (0.0, 0.0, 0.0))),
                    present=bool(snap.get("present", False)),
                    motion=snap.get("motion", "none"),  # type: ignore[arg-type]
                    occupancy=int(snap.get("occupancy", 0) or 0),
                    presence_score=float(snap.get("presence_score", 0.0) or 0.0),
                    breathing_bpm=snap.get("breathing_bpm"),
                    heart_bpm=snap.get("heart_bpm"),
                    rssi=int(snap.get("rssi", 0) or 0),
                ),
            )


async def _fusion_broadcaster(app_state: AppState) -> None:
    """Emit WiFi-only presence into the person stream a few times a second so
    camera-blind rooms still show an occupant in the 3D house."""
    from .schemas import RoomCountMsg

    while True:
        try:
            await asyncio.sleep(0.3)   # ~3 Hz — snappier room/presence updates
            # Count people FIRST so fusion.tick emits one figure per counted
            # person (reads app_state.room_people), then push the room readout.
            cfg = app_state.world_store.get()
            result = app_state.people_fusion.compute(app_state, cfg)
            app_state.room_people = result
            app_state.house_learning = app_state.people_fusion.learning_status(cfg)
            # Per-node sensing strength → drives the signal bars on each card.
            app_state.node_signal = dict(app_state.people_fusion._sig)
            await app_state.fusion.tick()
            await _broadcast_ruview_liveness(app_state)
            await app_state.hub.broadcast(
                "stream",
                RoomCountMsg(
                    ts=result["ts"], total=result["total"], approx=result["approx"],
                    floors=result["floors"], rooms=result["rooms"],
                    learning_state=app_state.house_learning.get("state", "ready"),
                    learned_pct=app_state.house_learning.get("learned_pct", 100),
                ),
            )
        except asyncio.CancelledError:
            break
        except Exception as e:  # noqa: BLE001
            log.warning("fusion tick error: %s", e)


async def _occupancy_task(app_state: AppState) -> None:
    """Phase A — learn the home's normal occupancy and flag anomalies.

    Every tick we look at which ZONES (rooms with a WiFi node) are occupied,
    feed that to the behavioral baseline (which learns per zone × weekday/weekend
    × hour), and — once a zone is well-learned — raise an occupancy-anomaly
    insight + gated alert when someone's present in a room that's normally empty
    at this time. Occupancy-based, so it absorbs pets and multiple people."""
    import time as _t

    from .schemas import EventMsg
    from .utils.timing import now as _now
    from .runtime import get_runtime

    baseline = app_state.occupancy_baseline
    last_alert: dict[str, float] = {}
    SAMPLE_S = 20.0
    COOLDOWN_S = 900.0
    await asyncio.sleep(20)
    while True:
        try:
            await asyncio.sleep(SAMPLE_S)
            rt = get_runtime()
            if not getattr(rt, "sensors_enabled", True):
                continue
            scene = getattr(app_state, "latest_sensor_scene", {}) or {}
            cfg = app_state.world_store.get()
            now_ts = _t.time()

            # Map each sensor to a room label; a room is "occupied" if ANY of its
            # nodes senses presence right now (fresh).
            rooms: dict[str, bool] = {}
            for s in cfg.sensors:
                room = (s.room or s.zone or s.name or s.node_id)
                snap = scene.get(s.node_id, {})
                fresh = bool(snap) and (now_ts - float(snap.get("ts", 0))) < 8.0
                occ = fresh and bool(snap.get("present"))
                rooms[room] = rooms.get(room, False) or occ

            # Learn + score.
            for room, occupied in rooms.items():
                baseline.observe(room, occupied, now_ts)
                if not occupied:
                    continue
                if not getattr(rt, "occupancy_anomaly_alerts", True):
                    continue
                is_anom, score, prob = baseline.anomaly(room, now_ts)
                if not is_anom:
                    continue
                if now_ts - last_alert.get(room, 0.0) < COOLDOWN_S:
                    continue
                last_alert[room] = now_ts
                pct = int(round(prob * 100))
                text = (
                    f"Unusual presence in {room} — this room is normally empty "
                    f"at this time (seen occupied ~{pct}% of the time)."
                )
                level = "alert" if score >= 0.6 else "warn"
                meta = {"kind": "occupancy_anomaly", "zone": room,
                        "score": score, "probability": prob}
                await app_state.repo.log_event(level, "occupancy_anomaly", text, meta=meta)
                await app_state.hub.broadcast(
                    "stream", EventMsg(ts=_now(), level=level, text=text, meta=meta)
                )
                bus = getattr(app_state, "incidents", None)
                if bus is not None and getattr(rt, "notify_occupancy_anomaly", True):
                    # The bus consults the active security mode for severity and
                    # handles notification itself, so we no longer fire the gate
                    # directly here — that would double-notify.
                    await bus.raise_incident(
                        "occupancy_anomaly",
                        title=text,
                        detail=(f"{room} is normally empty at this hour "
                                f"(historical probability {prob:.0%}). "
                                f"Anomaly score {score:.2f}."),
                        zone=room,
                        meta={"score": score, "probability": prob, "source": "wifi"},
                    )

            # Persist occasionally.
            if getattr(baseline, "_dirty", 0) >= 60:
                baseline.save()
                gs = getattr(app_state, "gait_store", None)
                if gs:
                    gs.save()
        except asyncio.CancelledError:
            try:
                baseline.save()
                gs = getattr(app_state, "gait_store", None)
                if gs:
                    gs.save()
            except Exception:  # noqa: BLE001
                pass
            break
        except Exception as e:  # noqa: BLE001
            log.warning("occupancy task error: %s", e)


async def _insight_task(app_state: AppState) -> None:
    """Smart layer: scan recent events for patterns and emit synthesized
    'insight' events — the system reasoning about itself, not just logging."""
    import time as _t

    from .schemas import EventMsg
    from .utils.timing import now as _now

    last_fire: dict[str, float] = {}

    def cooled(key: str, gap: float) -> bool:
        t = _t.time()
        if t - last_fire.get(key, 0.0) > gap:
            last_fire[key] = t
            return True
        return False

    await asyncio.sleep(30)
    while True:
        try:
            await asyncio.sleep(45)
            events = await app_state.repo.recent_events(limit=200)
            now_ts = _t.time()
            recent15 = [e for e in events if now_ts - e["ts"] < 900]
            recent5 = [e for e in events if now_ts - e["ts"] < 300]

            new_unknowns = [
                e for e in recent15 if e.get("kind") == "detection"
            ]
            if len(new_unknowns) >= 3 and cooled("unknowns", 600):
                msg = (
                    f"Insight: {len(new_unknowns)} unfamiliar people detected "
                    f"in the last 15 min — heightened watch advised."
                )
                await app_state.repo.log_event(
                    "warn", "insight", msg, meta={"kind": "insight"}
                )
                await app_state.hub.broadcast(
                    "stream",
                    EventMsg(ts=_now(), level="warn", text=msg,
                             meta={"kind": "insight"}),
                )

            if len(recent5) >= 16 and cooled("activity", 600):
                msg = (
                    f"Insight: elevated activity — {len(recent5)} events in "
                    f"the last 5 minutes."
                )
                await app_state.repo.log_event(
                    "info", "insight", msg, meta={"kind": "insight"}
                )
                await app_state.hub.broadcast(
                    "stream",
                    EventMsg(ts=_now(), level="info", text=msg,
                             meta={"kind": "insight"}),
                )

            # --- Phase 2: behavior-anomaly check ---
            from .runtime import get_runtime as _rt
            from datetime import datetime as _dt

            if _rt().anomaly_alerts:
                scene = app_state.latest_scene or {}
                persons = scene.get("persons") or []
                seen_pids = {p.get("person_id") for p in persons if p.get("person_id")}
                if seen_pids:
                    now_dt = _dt.fromtimestamp(now_ts)
                    hour, dow = now_dt.hour, now_dt.weekday()
                    for pid in seen_pids:
                        # Only flag KNOWN people behaving unusually; unknowns
                        # already have their own alert path.
                        try:
                            rec = await app_state.repo.get(pid)
                        except Exception:  # noqa: BLE001
                            continue
                        if not rec or rec.status != "known":
                            continue
                        base = await app_state.repo.baseline_for(pid)
                        if base["total"] < 20:
                            continue  # not enough data yet
                        cell = await app_state.repo.baseline_count(pid, hour, dow)
                        if cell > 0:
                            continue
                        key = f"anomaly:{pid}:{hour}:{dow}"
                        if not cooled(key, 3600):
                            continue
                        msg = (
                            f"Insight: {rec.name} is here at "
                            f"{now_dt.strftime('%-I %p').lower()} on "
                            f"{now_dt.strftime('%A')} — unusual for them."
                        )
                        await app_state.repo.log_event(
                            "warn", "insight", msg,
                            person_id=pid, meta={"kind": "insight"},
                        )
                        await app_state.hub.broadcast(
                            "stream",
                            EventMsg(ts=_now(), level="warn", text=msg,
                                     person_id=pid, meta={"kind": "insight"}),
                        )
        except asyncio.CancelledError:
            break
        except Exception as e:  # noqa: BLE001
            log.warning("insight task error: %s", e)


async def _maintenance_task(app_state: AppState) -> None:
    """Housekeeping: auto-delete face captures older than the retention
    window set in Settings (0 = keep forever)."""
    from pathlib import Path as _P

    from .runtime import get_runtime

    await asyncio.sleep(120)
    while True:
        try:
            await asyncio.sleep(3600)  # hourly
            rt = get_runtime()
            # 1) Active-capture retention.
            days = rt.capture_retention_days
            if days and days > 0:
                paths = await app_state.repo.prune_old_screenshots(days)
                for p in paths:
                    try:
                        _P(p).unlink(missing_ok=True)
                    except Exception:  # noqa: BLE001
                        pass
                if paths:
                    log.info("retention: pruned %d old captures", len(paths))
            # 2) Recycle bin retention — purge soft-deleted captures.
            bin_days = float(rt.bin_retention_days or 0)
            paths = await app_state.repo.purge_recycled(bin_days)
            for p in paths:
                try:
                    _P(p).unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
            if paths:
                log.info("bin: purged %d captures older than %sd", len(paths), bin_days)
            # 3) Same retention for soft-deleted clips (smart auto-bin).
            try:
                from .config import get_settings as _gs
                clips_root = _gs().abs_path("data/clips")
                clip_ids = await app_state.repo.purge_recycled_clips(bin_days)
                import shutil
                for cid in clip_ids:
                    cdir = clips_root / cid
                    try:
                        if cdir.exists():
                            shutil.rmtree(cdir, ignore_errors=True)
                    except Exception:  # noqa: BLE001
                        pass
                if clip_ids:
                    log.info("bin: purged %d clips older than %sd", len(clip_ids), bin_days)
            except Exception as e:  # noqa: BLE001
                log.debug("clip purge skipped: %s", e)
        except asyncio.CancelledError:
            break
        except Exception as e:  # noqa: BLE001
            log.warning("maintenance task error: %s", e)


def _remove_capture_files(settings, profiles: list[dict]) -> None:
    """Delete the image files behind purged profiles, and their folders."""
    import shutil

    captures = settings.abs_path(settings.captures_dir)
    for entry in profiles:
        for rel in entry.get("paths", []):
            try:
                Path(rel).unlink(missing_ok=True)
            except OSError as e:
                log.debug("could not remove %s: %s", rel, e)
        folder = captures / entry["id"]
        if folder.is_dir():
            shutil.rmtree(folder, ignore_errors=True)


def _write_mcp_token(settings, token: str) -> None:
    """Persist the agent token so the MCP server needs no configuration.

    Written 0600 next to the rest of the private state. `AEGIS_TOKEN` in the
    environment still takes precedence for anyone running several installs.
    """
    import os

    path = settings.abs_path("data/mcp_token")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(token)
        os.chmod(path, 0o600)
    except OSError as e:
        log.warning("could not write the MCP token file (%s); set AEGIS_TOKEN "
                    "in the agent's environment instead", e)


def _rebuild_flat_scene(scene: dict) -> None:
    """Recompute the flat `persons` list from the per-camera sections."""
    all_persons: list[dict] = []
    for cs in scene.get("by_camera", {}).values():
        all_persons.extend(cs.get("persons", []))
    scene["persons"] = all_persons


# A camera that has not written to the scene in this long is treated as stale:
# its people are dropped rather than reported to the agent as still present.
_SCENE_STALE_S = 8.0


def _prune_stale_scene(scene: dict, now: float) -> None:
    cams = scene.get("by_camera", {})
    stale = [cid for cid, cs in cams.items()
             if now - cs.get("ts", 0.0) > _SCENE_STALE_S]
    for cid in stale:
        cams[cid]["persons"] = []
    if stale:
        _rebuild_flat_scene(scene)


def _attach_scene_writer(pipe: PerCameraPipeline, app_state: AppState) -> None:
    """Keep a current scene dict for the MCP `get_scene` tool.

    Wraps the pipeline's identify step. Each camera stamps its section with a
    timestamp so a camera that stops producing frames stops contributing
    people, instead of leaving ghosts in the scene indefinitely.
    """
    original = pipe._identify_and_build

    async def wrapped(*args, **kwargs):
        persons = await original(*args, **kwargs)
        # Build a compact serializable scene
        cam_id = args[2] if len(args) >= 3 else "?"
        cam_zone = pipe.anchor.get("zone", "Unknown")
        compact = [
            {
                "track_id": p.track_id,
                "person_id": p.person_id,
                "name": p.name,
                "status": p.status,
                "threat": p.threat,
                "world_pos": list(p.world_pos),
                "distance_m": p.distance_m,
                "camera_id": cam_id,
                "zone": p.zone or cam_zone,
                "floor": p.floor,
                "height_estimate": p.height_estimate,
            }
            for p in persons
        ]
        # Merge: per-camera section
        import time as _time

        now = _time.time()
        scene = app_state.latest_scene
        cams = scene.setdefault("by_camera", {})
        cams[cam_id] = {"zone": cam_zone, "persons": compact, "ts": now}
        _prune_stale_scene(scene, now)
        _rebuild_flat_scene(scene)
        scene["ts"] = now
        return persons

    pipe._identify_and_build = wrapped  # type: ignore[method-assign]


app = FastAPI(title="AEGIS", lifespan=lifespan)

# Middleware has to be installed at app-construction time, before the lifespan
# runs, so the auth store is built here and the lifespan reuses this instance.
_auth_store = AuthStore(get_settings().abs_path("data/auth.json"))
_activity_log = AgentActivityLog()

# CORS. v1 hardcoded localhost:5173 while run.sh bound 0.0.0.0, so opening the
# UI from a phone on the LAN broke every fetch. Private-range origins are
# allowed by regex; credentials still require an exact origin match, which the
# regex form satisfies per-request.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=(
        r"^http://("
        r"localhost|127\.0\.0\.1|\[::1\]|"
        r"10\.\d{1,3}\.\d{1,3}\.\d{1,3}|"
        r"192\.168\.\d{1,3}\.\d{1,3}|"
        r"172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}|"
        r"[a-zA-Z0-9-]+\.local"
        r")(:\d+)?$"
    ),
    allow_methods=["*"],
    allow_headers=["*"],
    allow_credentials=True,
)

# Added last => runs first. Nothing reaches a route handler unauthenticated.
app.add_middleware(AuthMiddleware, store=_auth_store, activity=_activity_log)


@app.get("/health")
async def health():
    s = get_settings()
    return {
        "ok": True,
        "mode": s.aegis_mode,
        "cameras": len(getattr(state, "pipelines", []) or []),
    }
