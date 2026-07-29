/** The camera list, shared by the dashboard hero and the live wall. */
import { useMemo } from "react";
import { useResource, type Resource } from "../../hooks/useApi";
import type { SceneResponse } from "./scene";

/** One row of `GET /api/cameras`. */
export interface CameraRecord {
  cam_id: string;
  source: string;
  name: string;
  placement: string;
  zone: string;
  floor: number;
  fov_h?: number;
  kind?: string;
  /** The pipeline has this camera open. */
  online?: boolean;
  /** Frames are arriving right now. */
  streaming?: boolean;
  enabled?: boolean;
}

/** Cameras change only when someone adds one, so this polls slowly. */
export function useCameras(pollMs = 30_000): Resource<CameraRecord[]> {
  return useResource<CameraRecord[]>("/api/cameras", pollMs);
}

/** A camera's display name, never an empty string. */
export function cameraName(cam: CameraRecord): string {
  const name = cam.name?.trim();
  if (name && name !== cam.cam_id) return name;
  // Fall back to a tidied id: "cam_front_door" → "Cam front door".
  const words = cam.cam_id.replace(/[_-]+/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : cam.cam_id;
}

/**
 * Whether it is worth asking this camera for a picture. A camera the backend
 * reports as not streaming answers 404 every time, so polling it would be a
 * self-inflicted error storm.
 */
export function isStreaming(cam: CameraRecord): boolean {
  return cam.streaming !== false;
}

/** Where the camera is, or null when nobody has said. */
export function cameraRoom(cam: CameraRecord): string | null {
  const zone = cam.zone?.trim();
  if (zone && zone.toLowerCase() !== "unknown") return zone;
  if (cam.placement === "outside") return "Outside";
  return null;
}

/**
 * The configured cameras plus any camera the pipeline is actually producing
 * frames for. A source that is live but missing from settings still has to be
 * visible — hiding it would be the one failure a security console cannot have.
 */
export function useVisibleCameras(
  configured: CameraRecord[] | null,
  scene: SceneResponse | null,
): CameraRecord[] {
  return useMemo(() => {
    const out = [...(configured ?? [])];
    const known = new Set(out.map((c) => c.cam_id));
    for (const [camId, cam] of Object.entries(scene?.by_camera ?? {})) {
      if (known.has(camId)) continue;
      out.push({
        cam_id: camId,
        source: "",
        name: camId,
        placement: "",
        zone: cam.zone && cam.zone !== "Unknown" ? cam.zone : "",
        floor: 0,
        online: true,
        streaming: true,
      });
    }
    return out;
  }, [configured, scene]);
}

/** Index by id for the many places that hold a camera id and want the record. */
export function useCameraIndex(
  cameras: CameraRecord[] | null,
): Map<string, CameraRecord> {
  return useMemo(() => {
    const map = new Map<string, CameraRecord>();
    for (const cam of cameras ?? []) map.set(cam.cam_id, cam);
    return map;
  }, [cameras]);
}
