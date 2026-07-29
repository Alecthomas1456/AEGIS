/** Typed access to the WiFi sensing endpoints. */

export type SensorRole = "presence" | "anchor" | "vitals";
export type SensorMotion = "still" | "active" | "none";

export interface SensorNode {
  node_id: string;
  source: string;
  name: string;
  kind: "csi" | "mmwave";
  role: SensorRole;
  zone: string;
  room: string;
  floor: number;
  coverage_radius: number;
  paired_camera: string;
  world_position: number[];
  unplaced: boolean;
  online: boolean;
  streaming: boolean;
  present: boolean;
  motion: SensorMotion;
  occupancy: number;
  people_count: number;
  heartbeats: (number | null)[];
  breathing_bpm: number | null;
  heart_bpm: number | null;
  rssi: number;
  signal_bars: number;
  sensing_strength: number;
  /** True for `mocksensor://` nodes. Everything they report is simulated. */
  is_mock: boolean;
  scenario: string;
  fw: string;
  uptime_s: number;
  ip: string;
  ota_ready: boolean;
  current_fw: string;
  needs_update: boolean;
}

export interface RoomPerson {
  breathing_bpm?: number | null;
  heart_bpm?: number | null;
  activity: string;
  kind: "person" | "pet" | "uncertain";
}

export interface RoomOccupancy {
  room: string;
  floor: number;
  count: number;
  present: boolean;
  motion: SensorMotion;
  approx: boolean;
  confidence: number;
  people: RoomPerson[];
}

export interface PeopleSnapshot {
  ts: number;
  total: number;
  approx: boolean;
  floors: Record<string, number>;
  rooms: RoomOccupancy[];
}

export interface CalibrationNode {
  node_id: string;
  room: string;
  baseline_samples: number;
  needed: number;
  mature: boolean;
  last_seen: number;
  age_s: number | null;
  reporting: boolean;
  placed: boolean;
  is_mock: boolean;
}

export interface Calibration {
  overall_pct: number;
  ready: boolean;
  per_node: CalibrationNode[];
  per_link: { a: number; b: number; samples: number; needed: number; mature: boolean }[];
  rti: {
    links_mature: number;
    links_total: number;
    geometry_known: boolean;
    geometry_source: string;
    nodes_placed: number;
    solver_ready: boolean;
    multi_person_capable: boolean;
    links_for_multi_person: number;
  };
  /** Plain-English statements of what is still missing. */
  blocking: string[];
  eta_hint: string;
  manual_calibration_required: boolean;
  ts: number;
  /** Set by this module when the readout came from the older endpoint. */
  legacy?: boolean;
}

/** The pre-calibration endpoint, used only when `/calibration` 404s. */
export interface LearningStatus {
  state: string;
  learned_pct: number;
  adapting?: boolean;
  message: string;
  triangulation?: {
    state: string;
    live: boolean;
    nodes?: number;
    links?: number;
    calibration_pct?: number;
  };
}

export interface DiscoveredBoard {
  ruview_node_id: number;
  ip: string;
  present: boolean;
  breathing_bpm: number | null;
  rssi: number;
}

async function detail(res: Response): Promise<string> {
  try {
    const body = (await res.json()) as { detail?: string };
    if (body?.detail) return body.detail;
  } catch {
    /* not JSON */
  }
  return `Request failed (${res.status})`;
}

export async function getJson<T>(url: string): Promise<T> {
  const res = await fetch(url, {
    credentials: "same-origin",
    headers: { Accept: "application/json" },
  });
  if (!res.ok) throw new Error(await detail(res));
  return (await res.json()) as T;
}

export async function post<T>(url: string, body?: unknown): Promise<T> {
  const res = await fetch(url, {
    method: "POST",
    credentials: "same-origin",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await detail(res));
  return (await res.json()) as T;
}

export async function postForm<T>(
  url: string,
  fields: Record<string, string>,
): Promise<T> {
  const form = new FormData();
  for (const [k, v] of Object.entries(fields)) form.append(k, v);
  const res = await fetch(url, {
    method: "POST",
    body: form,
    credentials: "same-origin",
  });
  if (!res.ok) throw new Error(await detail(res));
  return (await res.json()) as T;
}

export async function del<T>(url: string): Promise<T> {
  const res = await fetch(url, { method: "DELETE", credentials: "same-origin" });
  if (!res.ok) throw new Error(await detail(res));
  return (await res.json()) as T;
}

/**
 * Calibration progress. Prefers `/api/sensors/calibration`; older builds only
 * have `/api/sensors/learning`, which is adapted into the same shape and
 * flagged `legacy` so the UI does not claim detail it does not have.
 */
export async function fetchCalibration(): Promise<Calibration> {
  try {
    return await getJson<Calibration>("/api/sensors/calibration");
  } catch (primaryError) {
    try {
      const legacy = await getJson<LearningStatus>("/api/sensors/learning");
      return {
        overall_pct: Math.round(legacy.learned_pct ?? 0),
        ready: legacy.state === "ready",
        per_node: [],
        per_link: [],
        rti: {
          links_mature: 0,
          links_total: legacy.triangulation?.links ?? 0,
          geometry_known: Boolean(legacy.triangulation?.live),
          geometry_source: legacy.triangulation?.state ?? "unknown",
          nodes_placed: legacy.triangulation?.nodes ?? 0,
          solver_ready: Boolean(legacy.triangulation?.live),
          multi_person_capable: false,
          links_for_multi_person: 0,
        },
        blocking: legacy.state === "ready" ? [] : [legacy.message],
        eta_hint: legacy.message,
        manual_calibration_required: false,
        ts: Date.now() / 1000,
        legacy: true,
      };
    } catch {
      throw primaryError;
    }
  }
}

/** Uptime in seconds → "42 seconds" / "18 minutes" / "3.2 hours". */
export function formatUptime(seconds: number): string {
  if (!seconds) return "unknown";
  if (seconds < 90) return `${Math.round(seconds)} seconds`;
  const minutes = seconds / 60;
  if (minutes < 60) {
    const m = Math.round(minutes);
    return `${m} minute${m === 1 ? "" : "s"}`;
  }
  return `${(minutes / 60).toFixed(1)} hours`;
}
