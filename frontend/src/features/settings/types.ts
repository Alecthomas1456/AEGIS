/**
 * The runtime knobs `/api/settings` exposes, mirroring
 * `backend/runtime.py::RuntimeConfig`. Only the fields this console edits or
 * displays are declared; the backend sends more and TypeScript ignores them.
 *
 * Keep in sync with the dataclass — a key the backend does not have is
 * silently dropped by `RuntimeConfig.update`, so a typo here reads as "the
 * setting will not save".
 */
export interface RuntimeConfig {
  // Recognition
  face_match_threshold: number;
  unknown_debounce: number;
  capture_retention_days: number;
  bin_retention_days: number;
  skip_known_captures: boolean;
  motion_record: boolean;
  motion_record_seconds: number;
  auto_delete_known_clips: boolean;
  anomaly_alerts: boolean;
  // Notifications
  quiet_hours_start: number;
  quiet_hours_end: number;
  notify_perimeter: boolean;
  notify_loitering: boolean;
  notify_watchlist: boolean;
  notify_insight: boolean;
  notify_incident: boolean;
  notify_agent_notify: boolean;
  notify_macos_banner: boolean;
  notify_occupancy_anomaly: boolean;
  notify_fall: boolean;
  alerts_enabled: boolean;
  incident_webhook_url: string;
  agent_notify_floor: string;
  // Agent / access
  auto_mode_enabled: boolean;
  require_auth_local: boolean;
  // Audio intelligence
  audio_enabled: boolean;
  audio_model: string;
  audio_retention_days: number;
  audio_name_learning: boolean;
  // WiFi sensing
  sensors_enabled: boolean;
  sensor_test_mode: boolean;
  wifi_rti_enabled: boolean;
  wifi_rti_max_people: number;
}

export interface SettingsResponse {
  runtime: RuntimeConfig;
  system: { mode: string; vision_backend: string };
}

/** `{available, reason, hint}` — the shape every intel subsystem reports. */
export interface Capability {
  available: boolean;
  reason?: string | null;
  hint?: string | null;
  detail?: string | null;
}

export interface CapabilitiesResponse {
  intel?: Record<string, Capability>;
  vision?: {
    backend: string;
    is_mock: boolean;
    face_recognition: { available: boolean; detail: string };
  };
  video_export?: { available: boolean; hint?: string | null };
  reconstruction?: { available: boolean; detail?: string; hint?: string };
  sensing?: {
    enabled: boolean;
    test_mode: boolean;
    is_mock: boolean;
    node_count: number;
  };
  audio?: { enabled: boolean; model: string };
  platform?: { system: string; release: string };
}

export interface SelfTestCheck {
  name: string;
  ok: boolean;
  detail: string;
  hint?: string;
}

export interface SelfTestResponse {
  ok: boolean;
  failed: string[];
  checks: SelfTestCheck[];
  mode: string;
}

export interface ApiTokenInfo {
  id: string;
  name: string;
  created: number | null;
  last_used: number | null;
  preview: string;
}

export interface McpConfigResponse {
  config: unknown;
  cwd: string;
  token: string;
  cli_command: string;
  agent_prompt: string;
}

export interface AgentSummary {
  connected: boolean;
  agents: { name: string; connected: boolean; last_seen: number; idle_s: number }[];
  call_count: number;
  waiting_for_incidents: number;
}
