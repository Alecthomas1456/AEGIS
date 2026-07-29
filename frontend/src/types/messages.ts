// Mirrors backend/schemas.py. Keep in sync.

import type { WorldConfig } from "../world/types";

export type Vec3 = [number, number, number];
export type Quat = [number, number, number, number];
export type BBox = [number, number, number, number];

export type PersonStatus = "known" | "unknown" | "repeat_unknown" | "watchlist";

export interface Keypoint { x: number; y: number; conf: number; }

export interface Clothing {
  top_color: string;
  top_type: string;
  bottom_color: string;
}

export interface CameraAnchor {
  pos: Vec3;
  rot_quat: Quat;
  fov_deg: number;
  zone: string;
}

export interface CameraInfo {
  camera_id: string;
  anchor: CameraAnchor;
  fov_deg: number;
}

export interface PersonObject {
  track_id: number;
  person_id: string | null;
  name: string;
  status: PersonStatus;
  bbox: BBox;
  mask_rle: string | null;
  keypoints: Keypoint[];
  world_pos: Vec3;
  velocity: Vec3;
  speed: number;
  distance_m: number;
  approach_rate: number;
  threat: number;
  face_capture_url: string | null;
  clothing: Clothing;
  confidence: number;
  camera_id: string;
  // Phase 2 spatial fields (optional, defaulted server-side).
  zone?: string;
  floor?: number;
  height_estimate?: number;
  keypoints_world?: Vec3[];
  // WiFi-sensing fields (optional, defaulted server-side).
  source?: "camera" | "wifi" | "fused";
  activity?: string;
  breathing_bpm?: number | null;
  heart_bpm?: number | null;
  id_confidence?: number;
  kind?: "person" | "pet" | "uncertain";
}

export interface FrameMsg {
  type: "frame";
  ts: number;
  camera_id: string;
  frame_seq: number;
  image_url: string | null;
  persons: PersonObject[];
  camera: CameraInfo;
}

export type EventLevel = "info" | "ok" | "warn" | "alert";

export interface EventMsg {
  type: "event";
  ts: number;
  level: EventLevel;
  text: string;
  person_id?: string | null;
  camera_id?: string | null;
  meta?: Record<string, unknown> | null;
}

export type Severity = "info" | "low" | "medium" | "high" | "critical";

export type IncidentKind =
  | "person_detected" | "unknown_person" | "masked_person" | "watchlist"
  | "loitering" | "perimeter" | "forced_entry" | "weapon" | "vehicle"
  | "fall" | "occupancy_anomaly" | "audio_alarm" | "manual" | "agent";

export type IncidentStatus = "open" | "acknowledged" | "resolved" | "dismissed";

export interface IncidentNote {
  ts: number;
  author: string;
  text: string;
}

/** A detection worth someone's attention. Also pushed to any connected agent. */
export interface IncidentMsg {
  type: "incident";
  id: string;
  ts: number;
  kind: IncidentKind;
  severity: Severity;
  title: string;
  detail: string;
  camera_id: string | null;
  person_ids: string[];
  clip_id: string | null;
  zone: string | null;
  floor: number | null;
  mode: SecurityMode;
  evidence: string[];
  status: IncidentStatus;
  agent_notes: IncidentNote[];
  meta: Record<string, unknown>;
}

export type SecurityMode = "disarmed" | "home" | "away" | "sleep" | "vacation";

export interface ModeChangedMsg {
  type: "mode_changed";
  ts: number;
  mode: SecurityMode;
  previous: string;
  source: "user" | "schedule" | "agent" | "api";
  note: string;
}

/** One call the connected MCP agent made, so the UI can show its work. */
export interface AgentActivityMsg {
  type: "agent_activity";
  ts: number;
  agent: string;
  tool: string;
  path: string;
  method: string;
  ok: boolean;
  status: number;
  duration_ms: number;
  detail: Record<string, unknown>;
}

/** A locally transcribed utterance. Never leaves the machine. */
export interface TranscriptMsg {
  type: "transcript";
  ts: number;
  text: string;
  confidence: number;
  duration_s: number;
  camera_id: string | null;
  speaker_person_id: string | null;
  names_detected: string[];
}

export interface HeatCell {
  grid_x: number;
  grid_z: number;
  count: number;
}

export interface HeatmapUpdateMsg {
  type: "heatmap_update";
  floor: number;
  cells: HeatCell[];
}

export interface WorldConfigMsg {
  type: "world_config";
  config: WorldConfig;
}

export type SpaceSource = "import" | "video" | "live" | "demo" | "empty";
export type SpaceStatus = "empty" | "scanning" | "ready";
export type JobStatus =
  | "queued"
  | "running"
  | "done"
  | "error"
  | "cancelled"
  | "interrupted";

export interface ReconJobState {
  job_id: string;
  space_id?: string;
  status: JobStatus;
  stage: string;
  pct: number;
  msg: string;
  error: string;
  warning?: string;
  preset?: string;
}

export interface SpaceMeta {
  id: string;
  name: string;
  created: number;
  updated: number;
  source: SpaceSource;
  status: SpaceStatus;
  has_splat: boolean;
  has_model: boolean;
  has_outside?: boolean;
  floors: number;
  zones: number;
  cameras: number;
  job?: ReconJobState | null;
  splat_center?: number[] | null;
  splat_radius?: number | null;
}

export interface SpacesMsg {
  type: "spaces";
  spaces: SpaceMeta[];
  active_id: string | null;
  needs_setup: boolean;
}

export interface ReconstructProgressMsg {
  type: "reconstruct_progress";
  space_id: string;
  job_id: string;
  stage: string; // queued | frames | sfm | train | finalize | done | error
  pct: number;
  msg: string;
  done: boolean;
  error: string;
  warning?: string;
}

export type SensorMotion = "still" | "active" | "none";

export interface SensorFrameMsg {
  type: "sensor_frame";
  ts: number;
  node_id: string;
  room: string;
  zone: string;
  floor: number;
  world_pos: Vec3;
  present: boolean;
  motion: SensorMotion;
  occupancy: number;
  presence_score: number;
  breathing_bpm?: number | null;
  heart_bpm?: number | null;
  rssi: number;
}

export interface SensorStatusMsg {
  type: "sensor_status";
  node_id: string;
  online: boolean;
  rssi: number;
  uptime_s: number;
  fw_version: string;
  last_seen: number;
}

export interface OnboardingProgressMsg {
  type: "onboarding_progress";
  stage: string;
  pct: number;
  msg: string;
  node_id: string;
  done: boolean;
  error: string;
}

export interface RoomPersonVitals {
  breathing_bpm?: number | null;
  heart_bpm?: number | null;
  activity: string;
  kind: "person" | "pet" | "uncertain";
}

export interface RoomCount {
  room: string;
  floor: number;
  count: number;
  present: boolean;
  motion: SensorMotion;
  approx: boolean;
  confidence: number;
  people: RoomPersonVitals[];
}

export interface RoomCountMsg {
  type: "room_counts";
  ts: number;
  total: number;
  approx: boolean;
  floors: Record<string, number>;
  rooms: RoomCount[];
  learning_state?: "waiting" | "learning" | "adapting" | "ready";
  learned_pct?: number;
}

export type WsMessage =
  | FrameMsg
  | EventMsg
  | IncidentMsg
  | ModeChangedMsg
  | AgentActivityMsg
  | TranscriptMsg
  | HeatmapUpdateMsg
  | WorldConfigMsg
  | SpacesMsg
  | ReconstructProgressMsg
  | SensorFrameMsg
  | SensorStatusMsg
  | OnboardingProgressMsg
  | RoomCountMsg;

export interface PersonProfile {
  id: string;
  name: string;
  status: PersonStatus;
  visit_count: number;
  first_seen: number;
  last_seen: number;
  flagged: boolean;
  screenshots: string[];
  notes: string;
}
