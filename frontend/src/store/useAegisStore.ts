import { create } from "zustand";
import type {
  AgentActivityMsg,
  CameraInfo,
  EventMsg,
  FrameMsg,
  HeatmapUpdateMsg,
  IncidentMsg,
  ModeChangedMsg,
  PersonObject,
  ReconstructProgressMsg,
  RoomCountMsg,
  SensorFrameMsg,
  SecurityMode,
  SpaceMeta,
  SpacesMsg,
  TranscriptMsg,
  WorldConfigMsg,
  WsMessage,
} from "../types/messages";
import type {
  FloorSel,
  HeatmapGrid,
  ViewMode,
  WorldConfig,
  ZoneVisit,
} from "../world/types";

/** The exact shapes zustand hands a `create` initialiser, so the private
 *  ingest helpers below are as type-safe as the actions themselves. */
type SetState = (
  partial:
    | Partial<AegisState>
    | ((state: AegisState) => Partial<AegisState>),
) => void;
type GetState = () => AegisState;

const MAX_EVENTS = 500;
const TRAIL_MAX = 90; // seconds-ish at 10 Hz

/** What the connected MCP agent is doing, for the Agent panel. */
export interface AgentStatus {
  connected: boolean;
  waiting_for_incidents: number;
  agents: { name: string; last_seen: number; connected: boolean; idle_s: number }[];
  call_count: number;
}

export interface ModeState {
  mode: SecurityMode;
  label: string;
  description: string;
  since: number;
  policy: {
    notify_floor: string;
    empty_house: boolean;
    records_audio: boolean;
    unknown_escalation: number;
  };
  available: { mode: SecurityMode; label: string; description: string }[];
  schedule: {
    days_observed: number;
    suggestions: { mode: SecurityMode; hour: number; minute: number; text: string }[];
    blocking: string[];
  };
}

export interface CameraState {
  info: CameraInfo;
  lastSeq: number;
  lastTs: number;
  hasAlert: boolean;
}

export interface PersonView extends PersonObject {
  lastTs: number;
}

export interface SensorNodeState {
  online: boolean;
  rssi: number;
  uptime_s: number;
  fw_version: string;
  lastTs: number;
}

interface AegisState {
  persons: Record<number, PersonView>;
  trails: Record<number, [number, number, number][]>;
  cameras: Record<string, CameraState>;
  latestFramePersons: Record<string, PersonObject[]>;
  latestFrameMeta: Record<string, { seq: number; ts: number; url: string | null }>;
  // WiFi sensing: latest per-node reading + liveness.
  sensorFrames: Record<string, SensorFrameMsg>;
  sensors: Record<string, SensorNodeState>;
  // Authoritative people count + per-room vitals (WiFi distinct-heartbeat fusion).
  roomCounts: RoomCountMsg | null;
  events: EventMsg[];
  incidents: IncidentMsg[];
  agentStatus: AgentStatus;
  agentActivity: AgentActivityMsg[];
  transcripts: TranscriptMsg[];
  mode: ModeState | null;
  authRequired: boolean;
  selectedTrackId: number | null;
  wsConnected: boolean;
  // --- Spaces (user-built homes) ---
  spaces: SpaceMeta[];
  activeSpaceId: string | null;
  needsSetup: boolean;
  spacesLoaded: boolean;
  wizardOpen: boolean;
  reconstruct: ReconstructProgressMsg | null;
  // Bumped whenever the active Space changes so SplatScene reloads /api/splat.
  splatVersion: number;
  // --- Phase 2 spatial slices ---
  worldConfig: WorldConfig | null;
  heatmap: Record<number, HeatmapGrid>;
  selectedFloor: FloorSel;
  viewMode: ViewMode;
  nightMode: boolean;
  dwell: Record<string, Record<string, number>>;
  zoneTimeline: Record<string, ZoneVisit[]>;
  logScrollTs: number | null;
  modelStatus: "idle" | "loading" | "loaded" | "failed";
  modelError: string | null;
  modelBounds: string | null;
  tacticalAuto: boolean;
  lastAlertAck: number;
  // Machine-local performance preference: when true the heavy WebGL house
  // mesh is not rendered (House/Tactical show a light placeholder). Persisted
  // to localStorage because "can my machine handle it" is per-device.
  perfMode: boolean;
  ingest: (msg: WsMessage) => void;
  selectTrack: (id: number | null) => void;
  setWsConnected: (b: boolean) => void;
  pruneStale: (nowSeconds: number) => void;
  setSpacesState: (
    spaces: SpaceMeta[],
    activeId: string | null,
    needsSetup: boolean,
  ) => void;
  setWizardOpen: (b: boolean) => void;
  setWorldConfig: (c: WorldConfig) => void;
  setSelectedFloor: (f: FloorSel) => void;
  setViewMode: (m: ViewMode) => void;
  setNightMode: (b: boolean) => void;
  setZoneTimeline: (pid: string, v: ZoneVisit[]) => void;
  setLogScrollTs: (ts: number | null) => void;
  setModelStatus: (
    status: "idle" | "loading" | "loaded" | "failed",
    bounds?: string | null,
    error?: string | null,
  ) => void;
  setPerfMode: (b: boolean) => void;
  ackAlerts: () => void;
  setIncidents: (list: IncidentMsg[]) => void;
  updateIncident: (inc: IncidentMsg) => void;
  setAgentStatus: (s: Partial<AgentStatus>) => void;
  setMode: (m: ModeState) => void;
  setAuthRequired: (b: boolean) => void;
}

const PERF_KEY = "aegis.perfMode";
function loadPerfMode(): boolean {
  try {
    return localStorage.getItem(PERF_KEY) === "1";
  } catch {
    return false;
  }
}

const emptyAgent: AgentStatus = {
  connected: false,
  waiting_for_incidents: 0,
  agents: [],
  call_count: 0,
};

const MAX_INCIDENTS = 200;
const MAX_ACTIVITY = 120;
const MAX_TRANSCRIPTS = 200;

export const useAegisStore = create<AegisState>((set, get) => ({
  persons: {},
  trails: {},
  cameras: {},
  latestFramePersons: {},
  latestFrameMeta: {},
  sensorFrames: {},
  sensors: {},
  roomCounts: null,
  events: [],
  incidents: [],
  agentStatus: { ...emptyAgent },
  agentActivity: [],
  transcripts: [],
  mode: null,
  authRequired: false,
  selectedTrackId: null,
  wsConnected: false,
  spaces: [],
  activeSpaceId: null,
  needsSetup: false,
  spacesLoaded: false,
  wizardOpen: false,
  reconstruct: null,
  splatVersion: 0,
  worldConfig: null,
  heatmap: {},
  selectedFloor: "all",
  viewMode: "normal",
  nightMode: false,
  dwell: {},
  zoneTimeline: {},
  logScrollTs: null,
  modelStatus: "idle",
  modelError: null,
  modelBounds: null,
  tacticalAuto: true,
  lastAlertAck: 0,
  perfMode: loadPerfMode(),

  ingest: (msg) => {
    if (msg.type === "frame") {
      _ingestFrame(set, get, msg);
    } else if (msg.type === "sensor_frame") {
      set({ sensorFrames: { ...get().sensorFrames, [msg.node_id]: msg } });
    } else if (msg.type === "sensor_status") {
      const cur = get().sensors;
      set({
        sensors: {
          ...cur,
          [msg.node_id]: {
            online: msg.online,
            rssi: msg.rssi,
            uptime_s: msg.uptime_s,
            fw_version: msg.fw_version,
            lastTs: msg.last_seen,
          },
        },
      });
    } else if (msg.type === "room_counts") {
      set({ roomCounts: msg });
    } else if (msg.type === "heatmap_update") {
      _ingestHeatmap(set, get, msg);
    } else if (msg.type === "world_config") {
      _ingestWorldConfig(set, msg);
    } else if (msg.type === "spaces") {
      _ingestSpaces(set, get, msg);
    } else if (msg.type === "reconstruct_progress") {
      _ingestReconstruct(set, get, msg);
    } else if (msg.type === "event") {
      const prev = get().events;
      const events = [msg, ...prev].slice(0, MAX_EVENTS);
      const cams = { ...get().cameras };
      if (msg.camera_id && cams[msg.camera_id] && msg.level === "alert") {
        cams[msg.camera_id] = { ...cams[msg.camera_id], hasAlert: true };
        setTimeout(() => {
          const c = useAegisStore.getState().cameras[msg.camera_id!];
          if (c) {
            useAegisStore.setState({
              cameras: {
                ...useAegisStore.getState().cameras,
                [msg.camera_id!]: { ...c, hasAlert: false },
              },
            });
          }
        }, 5000);
      }
      set({ events, cameras: cams });
    } else if (msg.type === "incident") {
      get().updateIncident(msg);
    } else if (msg.type === "mode_changed") {
      _ingestModeChange(set, get, msg);
    } else if (msg.type === "agent_activity") {
      set({
        agentActivity: [msg, ...get().agentActivity].slice(0, MAX_ACTIVITY),
        agentStatus: { ...get().agentStatus, connected: true },
      });
    } else if (msg.type === "transcript") {
      set({ transcripts: [msg, ...get().transcripts].slice(0, MAX_TRANSCRIPTS) });
    }
  },

  selectTrack: (id) => set({ selectedTrackId: id }),
  setWsConnected: (b) => set({ wsConnected: b }),
  setSpacesState: (spaces, activeId, needsSetup) => {
    const changed = activeId !== get().activeSpaceId;
    set({
      spaces,
      activeSpaceId: activeId,
      needsSetup,
      spacesLoaded: true,
      splatVersion: changed ? get().splatVersion + 1 : get().splatVersion,
      // Auto-open the first-run wizard when there's no home set up yet (unless
      // the user already has it open or dismissed it this session).
      wizardOpen: needsSetup ? true : get().wizardOpen,
    });
  },
  setWizardOpen: (b) => set({ wizardOpen: b }),
  setWorldConfig: (c) => set({ worldConfig: c }),
  setSelectedFloor: (f) => set({ selectedFloor: f }),
  setViewMode: (m) => set({ viewMode: m }),
  setNightMode: (b) => set({ nightMode: b }),
  setZoneTimeline: (pid, v) =>
    set({ zoneTimeline: { ...get().zoneTimeline, [pid]: v } }),
  setLogScrollTs: (ts) => set({ logScrollTs: ts }),
  setModelStatus: (status, bounds = null, error = null) =>
    set({ modelStatus: status, modelBounds: bounds, modelError: error }),
  setPerfMode: (b) => {
    try {
      localStorage.setItem(PERF_KEY, b ? "1" : "0");
    } catch {
      /* private mode — keep in memory only */
    }
    set({ perfMode: b });
  },
  ackAlerts: () => set({ lastAlertAck: Date.now() / 1000 }),

  setIncidents: (list) =>
    set({ incidents: [...list].sort((a, b) => b.ts - a.ts).slice(0, MAX_INCIDENTS) }),

  /** Insert or replace one incident. The socket sends the whole record on
   *  every status change, so replacing by id keeps the feed consistent
   *  without a refetch. */
  updateIncident: (inc) => {
    const rest = get().incidents.filter((i) => i.id !== inc.id);
    set({
      incidents: [inc, ...rest].sort((a, b) => b.ts - a.ts).slice(0, MAX_INCIDENTS),
    });
  },

  setAgentStatus: (partial: Partial<AgentStatus>) => set({ agentStatus: { ...get().agentStatus, ...partial } }),

  setMode: (m) => set({ mode: m }),

  setAuthRequired: (b) => set({ authRequired: b }),

  pruneStale: (nowSeconds) => {
    const persons = { ...get().persons };
    const trails = { ...get().trails };
    let changed = false;
    for (const k of Object.keys(persons)) {
      const id = Number(k);
      if (nowSeconds - persons[id].lastTs > 2.5) {
        delete persons[id];
        delete trails[id];
        changed = true;
      }
    }
    if (changed) set({ persons, trails });
  },
}));

function _ingestFrame(set: SetState, get: GetState, msg: FrameMsg) {
  const state: AegisState = get();
  const persons = { ...state.persons };
  const trails = { ...state.trails };
  for (const p of msg.persons) {
    persons[p.track_id] = { ...p, lastTs: msg.ts };
    const trail = trails[p.track_id] ? [...trails[p.track_id]] : [];
    trail.push(p.world_pos);
    if (trail.length > TRAIL_MAX) trail.shift();
    trails[p.track_id] = trail;
  }
  const cameras = { ...state.cameras };
  const prevCam = cameras[msg.camera_id];
  cameras[msg.camera_id] = {
    info: msg.camera,
    lastSeq: msg.frame_seq,
    lastTs: msg.ts,
    hasAlert: prevCam?.hasAlert ?? false,
  };
  const latestFramePersons = {
    ...state.latestFramePersons,
    [msg.camera_id]: msg.persons,
  };
  const latestFrameMeta = {
    ...state.latestFrameMeta,
    [msg.camera_id]: { seq: msg.frame_seq, ts: msg.ts, url: msg.image_url },
  };
  set({ persons, trails, cameras, latestFramePersons, latestFrameMeta });
}

function _ingestHeatmap(set: SetState, get: GetState, msg: HeatmapUpdateMsg) {
  const heatmap = { ...get().heatmap };
  heatmap[msg.floor] = msg.cells.map((c) => ({
    gx: c.grid_x,
    gz: c.grid_z,
    count: c.count,
  }));
  set({ heatmap });
}

function _ingestWorldConfig(set: SetState, msg: WorldConfigMsg) {
  set({ worldConfig: msg.config });
}

function _ingestSpaces(set: SetState, get: GetState, msg: SpacesMsg) {
  const changed = msg.active_id !== get().activeSpaceId;
  set({
    spaces: msg.spaces,
    activeSpaceId: msg.active_id,
    needsSetup: msg.needs_setup,
    spacesLoaded: true,
    splatVersion: changed ? get().splatVersion + 1 : get().splatVersion,
    wizardOpen: msg.needs_setup ? true : get().wizardOpen,
  });
}

function _ingestReconstruct(set: SetState, get: GetState, msg: ReconstructProgressMsg) {
  // Keep the latest progress for the wizard AND patch the matching home's job
  // so its Spaces-tab card reflects live progress without a refetch.
  const job: import("../types/messages").ReconJobState = {
    job_id: msg.job_id,
    space_id: msg.space_id,
    status: msg.error ? "error" : msg.done ? "done" : "running",
    stage: msg.stage,
    pct: msg.pct,
    msg: msg.msg,
    error: msg.error,
    warning: msg.warning,
  };
  const spaces = get().spaces.map((s: SpaceMeta) =>
    s.id === msg.space_id ? { ...s, job } : s,
  );
  set({ reconstruct: msg, spaces });
}


/** A mode change arrives as a delta; patch the cached snapshot rather than
 *  refetching, so the mode chip updates instantly. */
function _ingestModeChange(set: SetState, get: GetState, msg: ModeChangedMsg) {
  const cur: ModeState | null = get().mode;
  if (!cur) {
    // No snapshot yet (socket beat the bootstrap fetch) — record enough for
    // the UI to render, and let the fetch fill in the rest.
    set({
      mode: {
        mode: msg.mode,
        label: msg.mode,
        description: "",
        since: msg.ts,
        policy: {
          notify_floor: "medium",
          empty_house: false,
          records_audio: false,
          unknown_escalation: 0,
        },
        available: [],
        schedule: { days_observed: 0, suggestions: [], blocking: [] },
      },
    });
    return;
  }
  const match = cur.available.find((a) => a.mode === msg.mode);
  set({
    mode: {
      ...cur,
      mode: msg.mode,
      since: msg.ts,
      label: match?.label ?? cur.label,
      description: match?.description ?? cur.description,
    },
  });
}
