import { Html } from "@react-three/drei";
import { useFrame } from "@react-three/fiber";
import { useEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import { useAegisStore, type PersonView } from "../../store/useAegisStore";
import { houseCollider } from "./houseCollider";
import { personLabel } from "./labels";
import { personColor, sceneColors } from "./sceneTokens";

/** MediaPipe Pose edges — the same set the 2D overlay draws. */
const POSE_EDGES: [number, number][] = [
  [11, 12], [11, 13], [13, 15], [12, 14], [14, 16],
  [11, 23], [12, 24], [23, 24], [23, 25], [25, 27],
  [27, 29], [27, 31], [24, 26], [26, 28], [28, 30], [28, 32],
];

const JOINTS = [0, 11, 12, 13, 14, 15, 16, 23, 24, 25, 26, 27, 28];

// Module-level scratch: reused every frame so nothing allocates in useFrame
// (per-frame Vector3 churn was the original cause of orbit stutter).
const UP = new THREE.Vector3(0, 1, 0);
const _mid = new THREE.Vector3();
const _dir = new THREE.Vector3();

/**
 * The last floor position each track stood on, so somebody passing over a hole
 * in the scan holds their ground instead of dropping into the void. Keyed by
 * track id and cleared when the marker unmounts.
 */
const lastStandpoint = new Map<number, { x: number; y: number; z: number }>();

export interface PersonMarkerProps {
  person: PersonView;
  /** Suppress the floating name label (used on very small viewports). */
  hideLabel?: boolean;
}

/**
 * One person in the house, drawn as a light-theme body marker.
 *
 * Camera-tracked people carry real world-space keypoints; WiFi-only presences
 * have none, so a standing figure is synthesised at the detected spot. Either
 * way the feet are planted on the real floor via the collider, so nobody
 * hovers or sinks through the model.
 */
export function PersonMarker({ person, hideLabel = false }: PersonMarkerProps) {
  const selectedId = useAegisStore((s) => s.selectedTrackId);
  const select = useAegisStore((s) => s.selectTrack);
  const colors = sceneColors();
  const isPet = person.kind === "pet";
  const color = personColor(person.status, isPet, colors);
  const selected = selectedId === person.track_id;

  const center = useMemo(() => {
    const [x, y, z] = person.world_pos || [0, 0, 0];
    return new THREE.Vector3(
      Number.isFinite(x) ? x : 0,
      Number.isFinite(y) ? y : 0,
      Number.isFinite(z) ? z : 0,
    );
  }, [person.world_pos]);

  const hasRealPose =
    Array.isArray(person.keypoints_world) && person.keypoints_world.length >= 33;

  const trackId = person.track_id;
  useEffect(() => () => void lastStandpoint.delete(trackId), [trackId]);

  const targets = useMemo(() => {
    if (!hasRealPose) return synthSkeleton(center);
    const fin = (n: number) => (Number.isFinite(n) ? n : 0);
    const k = person.keypoints_world ?? [];
    const raw: THREE.Vector3[] = [];
    for (let i = 0; i < 33; i += 1) {
      const p = k[i];
      if (
        p &&
        Number.isFinite(p[0]) && Number.isFinite(p[1]) && Number.isFinite(p[2]) &&
        Math.abs(p[0]) < 1e4 && Math.abs(p[1]) < 1e4 && Math.abs(p[2]) < 1e4
      ) {
        raw.push(new THREE.Vector3(fin(p[0]), fin(p[1]), fin(p[2])));
      } else {
        raw.push(center.clone());
      }
    }

    // MediaPipe extrapolates off-screen leg joints, so the raw world spread can
    // be many metres tall. Rescale about the centroid to a realistic height,
    // plant the feet on the real floor, and keep the body inside the footprint.
    const cx = raw.reduce((s, v) => s + v.x, 0) / raw.length;
    const cz = raw.reduce((s, v) => s + v.z, 0) / raw.length;
    let minY = Infinity;
    let maxY = -Infinity;
    for (const v of raw) {
      if (v.y < minY) minY = v.y;
      if (v.y > maxY) maxY = v.y;
    }
    const rawHeight = Math.max(0.05, maxY - minY);
    const targetHeight = Math.min(
      1.95,
      Math.max(1.5, person.height_estimate || 1.7),
    );
    const scale = Math.min(2.5, targetHeight / rawHeight);

    let [px, pz] = houseCollider.clampXZ(center.x, center.z);
    const walkable = houseCollider.nearestWalkable(px, pz);
    if (walkable) {
      px = walkable[0];
      pz = walkable[1];
    }
    let floorY = houseCollider.floorAt(px, pz);

    const last = lastStandpoint.get(trackId);
    if (floorY == null && last) {
      px = last.x;
      pz = last.z;
      floorY = last.y;
    }
    if (floorY != null) lastStandpoint.set(trackId, { x: px, y: floorY, z: pz });
    const feet = floorY != null ? floorY : center.y - targetHeight / 2;

    return raw.map(
      (v) =>
        new THREE.Vector3(
          px + (v.x - cx) * scale,
          feet + (v.y - minY) * scale,
          pz + (v.z - cz) * scale,
        ),
    );
  }, [person.keypoints_world, hasRealPose, center, person.height_estimate, trackId]);

  const lerped = useRef<THREE.Vector3[]>(
    Array.from({ length: 33 }, () => center.clone()),
  );
  const jointRefs = useRef<(THREE.Mesh | null)[]>([]);
  const boneRefs = useRef<(THREE.Mesh | null)[]>([]);

  const feetY = useMemo(() => Math.min(...targets.map((v) => v.y)), [targets]);

  useFrame(() => {
    const L = lerped.current;
    for (let i = 0; i < L.length; i += 1) L[i].lerp(targets[i] ?? center, 0.25);
    for (let k = 0; k < JOINTS.length; k += 1) {
      const m = jointRefs.current[k];
      if (m) m.position.copy(L[JOINTS[k]]);
    }
    for (let e = 0; e < POSE_EDGES.length; e += 1) {
      const m = boneRefs.current[e];
      if (!m) continue;
      const va = L[POSE_EDGES[e][0]];
      const vb = L[POSE_EDGES[e][1]];
      _mid.copy(va).add(vb).multiplyScalar(0.5);
      _dir.copy(vb).sub(va);
      const len = Math.max(0.001, _dir.length());
      m.position.copy(_mid);
      m.scale.set(1, len, 1);
      _dir.multiplyScalar(1 / len);
      m.quaternion.setFromUnitVectors(UP, _dir);
    }
  });

  const label = personLabel(person);

  return (
    <group
      onClick={(e) => {
        e.stopPropagation();
        select(person.track_id);
      }}
    >
      {JOINTS.map((j, idx) => (
        <mesh
          key={j}
          ref={(m) => {
            jointRefs.current[idx] = m;
          }}
        >
          <sphereGeometry args={[j === 0 ? 0.09 : 0.04, 12, 12]} />
          <meshStandardMaterial color={color} roughness={0.35} metalness={0.05} />
        </mesh>
      ))}
      {POSE_EDGES.map((edge, idx) => (
        <mesh
          key={`${edge[0]}-${edge[1]}`}
          ref={(m) => {
            boneRefs.current[idx] = m;
          }}
        >
          <cylinderGeometry args={[0.024, 0.024, 1, 6]} />
          <meshStandardMaterial color={color} roughness={0.45} metalness={0.05} />
        </mesh>
      ))}

      {/* Contact shadow ring: reads as a person standing on the floor. */}
      <mesh
        position={[center.x, feetY + 0.012, center.z]}
        rotation={[-Math.PI / 2, 0, 0]}
      >
        <ringGeometry args={[0.24, selected ? 0.38 : 0.31, 40]} />
        <meshBasicMaterial
          color={selected ? colors.accent : color}
          transparent
          opacity={selected ? 0.75 : 0.4}
          side={THREE.DoubleSide}
          depthWrite={false}
        />
      </mesh>

      {hideLabel ? null : (
        <Html
          // Stagger the height a little by track id: two people standing in
          // the same spot would otherwise print their labels on top of each
          // other and neither would be readable.
          position={[center.x, feetY + 2.02 + (trackId % 3) * 0.22, center.z]}
          center
          distanceFactor={14}
          zIndexRange={[30, 0]}
          style={{ pointerEvents: "none", userSelect: "none" }}
        >
          <span className="house-tag">
            <span className="house-tag__dot" style={{ background: color }} />
            {label}
          </span>
        </Html>
      )}
    </group>
  );
}

/**
 * A WiFi-only presence has no keypoints, so synthesise a standing figure at
 * the detected spot using the same 33-point layout as the camera path.
 */
function synthSkeleton(center: THREE.Vector3): THREE.Vector3[] {
  let px = center.x;
  let pz = center.z;
  const clamped = houseCollider.clampXZ(px, pz);
  px = clamped[0];
  pz = clamped[1];
  const walkable = houseCollider.nearestWalkable(px, pz);
  if (walkable) {
    px = walkable[0];
    pz = walkable[1];
  }
  const floor = houseCollider.floorAt(px, pz);
  const feetY = floor != null ? floor : center.y - 0.9;

  const shoulder = 0.19;
  const hip = 0.12;
  const v = (dx: number, dy: number) =>
    new THREE.Vector3(px + dx, feetY + dy, pz);

  const arr = Array.from({ length: 33 }, () => v(0, 1.55));
  arr[0] = v(0, 1.68);
  arr[11] = v(-shoulder, 1.42);
  arr[12] = v(shoulder, 1.42);
  arr[13] = v(-shoulder - 0.02, 1.15);
  arr[14] = v(shoulder + 0.02, 1.15);
  arr[15] = v(-shoulder - 0.03, 0.9);
  arr[16] = v(shoulder + 0.03, 0.9);
  arr[23] = v(-hip, 0.92);
  arr[24] = v(hip, 0.92);
  arr[25] = v(-hip, 0.5);
  arr[26] = v(hip, 0.5);
  arr[27] = v(-hip, 0.04);
  arr[28] = v(hip, 0.04);
  arr[29] = v(-hip, 0.02);
  arr[30] = v(hip, 0.02);
  arr[31] = v(-hip, 0);
  arr[32] = v(hip, 0);
  return arr;
}

export default PersonMarker;
