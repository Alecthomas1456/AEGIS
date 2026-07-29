// TS mirror of backend/world.py. Keep in sync.

export interface Floor {
  idx: number;
  name: string;
  y_min: number;
  y_max: number;
}

export interface Zone {
  id: string;
  floor: number;
  name: string;
  polygon: number[][]; // [[x,z], ...]
  is_exterior: boolean;
  watch_after_hour: number | null;
}

export interface CameraSpec {
  cam_id: string;
  source: string;
  // Friendly label + tab placement live on every spec so drag/rotate
  // round-trips them through POST /api/world/config without resetting.
  name?: string;
  placement?: "inside" | "outside";
  world_position: number[];
  world_rotation_euler_deg: number[];
  fov_h: number;
  resolution: number[];
  floor: number;
  zone: string;
}

export interface SensorSpec {
  node_id: string;
  source: string;
  name?: string;
  kind?: "csi" | "mmwave";
  world_position: number[];
  floor: number;
  zone: string;
  room?: string;
  role?: "presence" | "anchor" | "vitals";
  coverage_radius?: number;
  rssi?: number;
  paired_camera?: string;
  online?: boolean;
}

export interface WorldConfig {
  floors: Floor[];
  zones: Zone[];
  cameras: CameraSpec[];
  sensors?: SensorSpec[];
}

export interface HeatCell {
  gx: number;
  gz: number;
  count: number;
}

export type HeatmapGrid = HeatCell[];

export interface ZoneVisit {
  zone: string;
  floor: number;
  entered_at: number;
  exited_at: number | null;
  dwell_seconds: number | null;
  camera_id: string;
}

export type FloorSel = number | "all";
export type ViewMode = "normal" | "heatmap";

export const emptyWorld: WorldConfig = { floors: [], zones: [], cameras: [], sensors: [] };
