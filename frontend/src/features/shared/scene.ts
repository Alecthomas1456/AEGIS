/** The live scene snapshot: who the pipeline can see right now. */
import { useResource, type Resource } from "../../hooks/useApi";
import type { PersonStatus, SecurityMode } from "../../types/messages";

export interface ScenePerson {
  track_id: number;
  person_id: string | null;
  name: string;
  status: PersonStatus;
  threat: number;
  distance_m: number;
  camera_id: string;
  zone?: string;
  floor?: number | null;
}

export interface SceneCamera {
  zone: string;
  persons: ScenePerson[];
  ts: number;
}

export interface SceneResponse {
  ts: number;
  mode: SecurityMode;
  persons: ScenePerson[];
  by_camera: Record<string, SceneCamera>;
  /** How old the newest frame is, in seconds. */
  scene_age_s: number;
  cameras_running: number;
}

/** Two seconds is enough to feel live without hammering the pipeline. */
export function useScene(pollMs = 2000): Resource<SceneResponse> {
  return useResource<SceneResponse>("/api/scene", pollMs);
}

/** How many people each camera can see, for choosing what to show large. */
export function personsByCamera(
  scene: SceneResponse | null,
): Map<string, number> {
  const counts = new Map<string, number>();
  for (const [camId, cam] of Object.entries(scene?.by_camera ?? {})) {
    counts.set(camId, cam.persons.length);
  }
  return counts;
}
