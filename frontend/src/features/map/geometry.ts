/**
 * Turning AEGIS's local world (metres, origin at the house) into map
 * coordinates.
 *
 * The world config places cameras in metres on an X/Z plane with no geographic
 * reference of its own. The only honest reading is: the home pin is the
 * origin, +X is east and +Z is north. The map page says so on screen rather
 * than presenting these as surveyed positions.
 */
import type { CameraSpec } from "../../world/types";

/** Metres per degree of latitude. Good to ~0.1% at any latitude. */
const M_PER_DEG_LAT = 111_320;

export interface LatLon {
  lat: number;
  lon: number;
}

/** Offset a point by metres east and metres north. */
export function offsetMetres(
  origin: LatLon,
  east: number,
  north: number,
): LatLon {
  const latRad = (origin.lat * Math.PI) / 180;
  const mPerDegLon = M_PER_DEG_LAT * Math.max(Math.cos(latRad), 1e-6);
  return {
    lat: origin.lat + north / M_PER_DEG_LAT,
    lon: origin.lon + east / mPerDegLon,
  };
}

export function cameraLatLon(origin: LatLon, camera: CameraSpec): LatLon {
  const [x = 0, , z = 0] = camera.world_position;
  return offsetMetres(origin, x, z);
}

/** A camera sitting exactly on the origin has never been placed. */
export function isUnplaced(camera: CameraSpec): boolean {
  const [x = 0, , z = 0] = camera.world_position;
  return Math.abs(x) < 0.01 && Math.abs(z) < 0.01;
}

/**
 * A wedge from the camera, `fovDeg` wide, pointing along its yaw.
 * `rangeM` is an indicative viewing distance, not a measurement — the UI
 * labels it as such.
 */
export function fovCone(
  origin: LatLon,
  camera: CameraSpec,
  rangeM = 15,
  steps = 18,
): [number, number][] {
  const apex = cameraLatLon(origin, camera);
  const yaw = camera.world_rotation_euler_deg[1] ?? 0;
  const half = Math.max(camera.fov_h || 78, 10) / 2;
  const ring: [number, number][] = [[apex.lon, apex.lat]];

  for (let i = 0; i <= steps; i += 1) {
    const bearing = yaw - half + (2 * half * i) / steps;
    const rad = (bearing * Math.PI) / 180;
    const east = Math.sin(rad) * rangeM;
    const north = Math.cos(rad) * rangeM;
    const point = offsetMetres(apex, east, north);
    ring.push([point.lon, point.lat]);
  }

  ring.push([apex.lon, apex.lat]);
  return ring;
}

/** True when the camera looks at the world from outside the house. */
export function isExterior(camera: CameraSpec): boolean {
  return camera.placement === "outside" || camera.floor === -1;
}
