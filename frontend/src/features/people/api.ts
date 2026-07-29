/**
 * Typed access to the person endpoints.
 *
 * Two tiers, on purpose:
 *   - `/api/persons/*` is always available and is the fallback for everything.
 *   - `/api/intel/*` is the rich layer. It can fail (or be missing) on a given
 *     install, so every caller has to handle that rather than assume it.
 */

export type PersonStatus = "known" | "unknown" | "repeat_unknown" | "watchlist";

/** The status filter the grid offers. `household` is derived, not a DB status. */
export type PeopleFilter =
  | "all"
  | "known"
  | "household"
  | "unrecognised"
  | "watchlist";

export interface PersonListItem {
  id: string;
  name: string;
  status: PersonStatus;
  visit_count: number;
  first_seen: number;
  last_seen: number;
  flagged: boolean;
  thumbnail: string | null;
}

export interface PersonProfile {
  id: string;
  name: string;
  status: PersonStatus;
  is_family?: boolean;
  visit_count: number;
  first_seen: number;
  last_seen: number;
  flagged: boolean;
  screenshots: string[];
  notes: string;
}

export interface Capture {
  id: number;
  url: string;
  full_url: string | null;
  ts: number;
  confidence?: number | null;
  camera_id?: string | null;
  kind?: string | null;
  sharpness?: number | null;
}

export interface ClipMeta {
  id: string;
  ts: number;
  camera_id: string;
  label: string;
  frames: number;
  fps: number;
  frame_urls: string[];
}

export interface ZoneVisit {
  zone: string;
  floor: number;
  entered_at: number;
  exited_at: number | null;
  dwell_seconds: number | null;
  camera_id: string;
}

// ── Dossier (mirrors backend/intel/dossier.py) ───────────────────────────

export interface DossierIdentity {
  id: string;
  name: string;
  status: PersonStatus;
  is_family: boolean;
  flagged: boolean;
  notes: string;
  name_confidence: number;
  name_source: string;
  name_is_placeholder: boolean;
  name_evidence: {
    name: string;
    source: string;
    confidence: number | null;
    ts: number;
    note: string | null;
  }[];
  name_evidence_count: number;
}

export interface DossierTimeline {
  first_seen: number;
  last_seen: number;
  visit_count: number;
  sighting_count: number;
  days_known: number;
  per_day: { date: string; count: number }[];
  per_day_window_days: number;
  active_days_in_window: number;
  insufficient_data: boolean;
}

export interface DossierPresence {
  cameras: { camera_id: string; count: number }[];
  camera_count: number;
  zones: {
    zone: string;
    visits: number;
    dwell_seconds_total: number;
    dwell_samples: number;
    dwell_seconds_mean: number | null;
  }[];
  favourite_zone: string | null;
  favourite_zone_visits: number;
  typical_hours: number[];
  typical_weekdays: { day: string; count: number }[];
  rhythm_samples: number;
  rhythm_min_samples: number;
  insufficient_data: boolean;
  insufficient_data_note: string | null;
}

export interface DossierHeight {
  value: number | null;
  confidence: number;
  stdev_m: number | null;
  samples: number;
  insufficient_data: boolean;
  note?: string;
}

export interface DossierAppearance {
  clothing_history: {
    ts: number;
    date: string;
    upper_color: string | null;
    lower_color: string | null;
    camera_id: string | null;
  }[];
  clothing_samples: number;
  outfits: {
    upper_color: string | null;
    lower_color: string | null;
    count: number;
  }[];
  most_frequent_outfit: {
    upper_color: string | null;
    lower_color: string | null;
    count: number;
  } | null;
  most_frequent_outfit_note: string | null;
  height: DossierHeight;
  face_covering: {
    count: number;
    incidents: {
      ts: number;
      date: string;
      kind: string | null;
      camera_id: string | null;
    }[];
    kinds: string[];
  };
  accessories: { kind: string; count: number }[];
  insufficient_data: boolean;
}

export interface DossierSpeech {
  quotes: {
    transcript_id: number;
    ts: number;
    date: string;
    text: string;
    confidence: number | null;
    duration_s: number | null;
  }[];
  quote_count: number;
  name_evidence: {
    id: number;
    ts: number;
    name: string;
    source: string;
    confidence: number | null;
    transcript_id: number | null;
    note: string | null;
  }[];
  name_evidence_count: number;
  insufficient_data: boolean;
  note: string;
}

export interface DossierVehicles {
  vehicles: {
    vehicle_id: string;
    plate: string | null;
    color: string | null;
    make: string | null;
    model: string | null;
    body_type: string | null;
    count: number;
    first_ts: number;
    last_ts: number;
    cameras: string[];
  }[];
  method: string;
  window_s: number;
  candidates_scanned?: number;
  insufficient_data: boolean;
  note: string;
}

export interface DossierAssociates {
  people: {
    person_id: string;
    name: string | null;
    status: PersonStatus | null;
    count: number;
    cameras: string[];
    first_ts: number;
    last_ts: number;
    confident: boolean;
  }[];
  confident_count?: number;
  window_s: number;
  min_cooccurrences: number;
  insufficient_data: boolean;
  note: string;
}

export interface DossierMedia {
  captures: {
    id: number;
    path: string;
    ts: number;
    confidence: number | null;
    camera_id: string | null;
    sharpness: number | null;
    kind: string | null;
  }[];
  capture_count: number;
  captures_with_sharpness: number;
  captures_ranked_by: string;
  clips: {
    id: string;
    ts: number;
    camera_id: string;
    label: string;
    frames: number;
    fps: number;
  }[];
  clip_ids: string[];
  face_views: {
    bin: string;
    path: string;
    quality: number | null;
    yaw: number | null;
    pitch: number | null;
    ts: number;
  }[];
  insufficient_data: boolean;
}

export interface DossierRisk {
  status: PersonStatus;
  on_watchlist: boolean;
  flagged: boolean;
  incidents: {
    id: string;
    ts: number;
    kind: string;
    severity: string;
    title: string | null;
    status: string | null;
  }[];
  incident_count: number;
  open_incidents: number;
  incidents_by_severity: Record<string, number>;
  anomaly_count: number;
  anomalies_by_kind: Record<string, number>;
  anomaly_kinds_counted: string[];
}

export interface Dossier {
  found: boolean;
  schema?: string;
  person_id: string;
  generated_at?: number;
  identity: DossierIdentity;
  timeline: DossierTimeline;
  presence: DossierPresence;
  appearance: DossierAppearance;
  speech: DossierSpeech;
  vehicles: DossierVehicles;
  associates: DossierAssociates;
  media: DossierMedia;
  risk: DossierRisk;
}

// ── Face model ───────────────────────────────────────────────────────────

export interface FaceCoverage {
  person_id: string;
  bins: string[];
  filled: string[];
  missing: string[];
  core_bins: string[];
  core_missing: string[];
  completeness: number;
  reconstruction_ready: boolean;
  needed: string;
  views: {
    bin: string;
    quality: number | null;
    yaw: number | null;
    pitch: number | null;
    ts: number;
    path: string;
  }[];
  view_count: number;
}

export interface FaceModelResult {
  person_id: string;
  available: boolean;
  reason?: string | null;
  hint?: string | null;
  generated_at?: number;
  output_dir?: string;
  atlas_path?: string | null;
  atlas_tiles?: string[];
  aligned_to?: string;
  point_set?: {
    available: boolean;
    reason?: string | null;
    points?: Record<string, [number, number, number]>;
    residual_px?: number | null;
    views_used?: number;
  };
  views_used?: { bin: string; yaw: number; quality: number; path: string }[];
  problems?: { path: string; reason: string }[];
  coverage?: FaceCoverage;
  /** True only when a 3DMM basis is installed and the fit ran. */
  mesh_available: boolean;
  mesh_reason?: string | null;
  mesh_hint?: string | null;
}

// ── Fetch helpers ────────────────────────────────────────────────────────

interface ErrorBody {
  detail?: string;
}

/** GET JSON, turning a non-2xx into an Error carrying the server's detail. */
export async function getJson<T>(url: string, signal?: AbortSignal): Promise<T> {
  const res = await fetch(url, {
    signal,
    credentials: "same-origin",
    headers: { Accept: "application/json" },
  });
  if (!res.ok) throw new Error(await errorMessage(res));
  return (await res.json()) as T;
}

/** POST a multipart form (the shape every mutating person route expects). */
export async function postForm<T>(
  url: string,
  fields: Record<string, string>,
): Promise<T> {
  const body = new FormData();
  for (const [k, v] of Object.entries(fields)) body.append(k, v);
  const res = await fetch(url, {
    method: "POST",
    body,
    credentials: "same-origin",
  });
  if (!res.ok) throw new Error(await errorMessage(res));
  return (await res.json()) as T;
}

export async function postEmpty<T>(url: string): Promise<T> {
  const res = await fetch(url, { method: "POST", credentials: "same-origin" });
  if (!res.ok) throw new Error(await errorMessage(res));
  return (await res.json()) as T;
}

export async function del<T>(url: string): Promise<T> {
  const res = await fetch(url, { method: "DELETE", credentials: "same-origin" });
  if (!res.ok) throw new Error(await errorMessage(res));
  return (await res.json()) as T;
}

async function errorMessage(res: Response): Promise<string> {
  try {
    const body = (await res.json()) as ErrorBody;
    if (body?.detail) return body.detail;
  } catch {
    /* body was not JSON — the status is all we have */
  }
  return `Request failed (${res.status})`;
}

/** `undefined` while loading, `null` when the endpoint is unavailable. */
export type Maybe<T> = T | null | undefined;
