import { useFrame, useThree, type ThreeEvent } from "@react-three/fiber";
import { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { useAegisStore } from "../../store/useAegisStore";
import type { CameraSpec, WorldConfig } from "../../world/types";
import { houseCollider } from "./houseCollider";
import { sceneColors } from "./sceneTokens";

const MAX_RANGE = 9; // metres a camera can see before clipping to a wall
const UP = new THREE.Vector3(0, 1, 0);
const FORWARD = new THREE.Vector3(0, 0, 1);

/** The bits of OrbitControls this module touches. */
export interface OrbitLike {
  enabled: boolean;
}

/**
 * Toggle orbiting. Kept as a free function so the imperative write happens
 * outside the component body — `controls` is an external object owned by
 * three.js, not React state.
 */
export function setOrbitEnabled(
  controls: OrbitLike | null,
  enabled: boolean,
): void {
  if (controls) controls.enabled = enabled;
}

export interface CameraGizmosProps {
  /** When false the markers render but cannot be dragged or aimed. */
  editable?: boolean;
}

/**
 * Cameras placed in the house. Each is a small camera-shaped marker with a
 * view cone clipped to the nearest wall. Drag the body to move it, drag the
 * ring to aim it; edits persist to the world config on release.
 */
export function CameraGizmos({ editable = true }: CameraGizmosProps) {
  const world = useAegisStore((s) => s.worldConfig);
  // Only inside cameras belong in the 3D house. Legacy configs have no
  // `placement` field, so they default to inside and keep working.
  const cameras = (world?.cameras ?? []).filter(
    (c) => (c.placement ?? "inside") !== "outside",
  );

  return (
    <>
      {cameras.map((cam) => (
        <CameraGizmo key={cam.cam_id} cam={cam} editable={editable} />
      ))}
    </>
  );
}

function CameraGizmo({ cam, editable }: { cam: CameraSpec; editable: boolean }) {
  const setWorld = useAegisStore((s) => s.setWorldConfig);
  const { camera, raycaster, pointer } = useThree();
  const controls = useThree((s) => s.controls) as unknown as OrbitLike | null;
  const [mode, setMode] = useState<null | "move" | "aim">(null);
  const colors = sceneColors();

  const pos = cam.world_position as [number, number, number];
  const yaw = ((cam.world_rotation_euler_deg?.[1] ?? 0) * Math.PI) / 180;
  const fov = ((cam.fov_h || 78) * Math.PI) / 180;

  const dir = useMemo(
    () => new THREE.Vector3(Math.sin(yaw), 0, Math.cos(yaw)),
    [yaw],
  );

  const coneRef = useRef<THREE.Mesh>(null);
  const dragPlane = useMemo(() => new THREE.Plane(), []);
  const hitPoint = useRef(new THREE.Vector3());
  const origin = useRef(new THREE.Vector3());

  // Orbiting while dragging a handle fights the drag, so pause it.
  useEffect(() => {
    setOrbitEnabled(controls, !mode);
  }, [mode, controls]);

  useFrame(() => {
    if (coneRef.current) {
      origin.current.set(pos[0], pos[1], pos[2]);
      const len = houseCollider.distanceAlong(origin.current, dir, MAX_RANGE);
      const radius = Math.tan(fov / 2) * len;
      // A unit cone has its apex at +Y/2; point +Y down the negated aim and
      // shift it half a length so the apex sits at the camera body.
      coneRef.current.scale.set(radius, len, radius);
      coneRef.current.quaternion.setFromUnitVectors(UP, dir.clone().negate());
      coneRef.current.position.set(
        pos[0] + dir.x * (len / 2),
        pos[1],
        pos[2] + dir.z * (len / 2),
      );
    }

    if (!mode || useAegisStore.getState().worldConfig == null) return;
    dragPlane.setFromNormalAndCoplanarPoint(
      UP,
      origin.current.set(pos[0], pos[1], pos[2]),
    );
    raycaster.setFromCamera(pointer, camera);
    if (!raycaster.ray.intersectPlane(dragPlane, hitPoint.current)) return;

    if (mode === "move") {
      const [x, z] = houseCollider.clampXZ(
        hitPoint.current.x,
        hitPoint.current.z,
        0.1,
      );
      patchCamera(setWorld, cam.cam_id, {
        world_position: [round1(x), pos[1], round1(z)],
      });
    } else {
      const angle = Math.atan2(
        hitPoint.current.x - pos[0],
        hitPoint.current.z - pos[2],
      );
      patchCamera(setWorld, cam.cam_id, {
        world_rotation_euler_deg: [0, Math.round((angle * 180) / Math.PI), 0],
      });
    }
  });

  const start = (next: "move" | "aim") => (e: ThreeEvent<PointerEvent>) => {
    if (!editable) return;
    e.stopPropagation();
    setMode(next);
    try {
      (e.target as Element | null)?.setPointerCapture?.(e.pointerId);
    } catch {
      /* not capturable on this target — the frame loop still tracks the pointer */
    }
  };

  const stop = () => {
    if (!mode) return;
    setMode(null);
    void persistWorld();
  };

  const handlePos = new THREE.Vector3(pos[0], pos[1], pos[2]).addScaledVector(
    dir,
    1.1,
  );
  const active = mode !== null;

  return (
    <group onPointerUp={stop} onPointerMissed={() => setMode(null)}>
      <mesh ref={coneRef} position={pos} raycast={() => null}>
        <coneGeometry args={[1, 1, 24, 1, true]} />
        <meshBasicMaterial
          color={colors.accent}
          transparent
          opacity={active ? 0.2 : 0.12}
          side={THREE.DoubleSide}
          depthWrite={false}
        />
      </mesh>

      <group
        position={pos}
        quaternion={new THREE.Quaternion().setFromUnitVectors(FORWARD, dir)}
      >
        <mesh
          onPointerDown={start("move")}
          onClick={(e) => e.stopPropagation()}
        >
          <boxGeometry args={[0.34, 0.24, 0.26]} />
          <meshStandardMaterial
            color={active ? colors.accent : colors.surface}
            roughness={0.4}
            metalness={0.1}
          />
        </mesh>
        <mesh position={[0, 0, 0.2]} rotation={[Math.PI / 2, 0, 0]}>
          <cylinderGeometry args={[0.08, 0.1, 0.16, 16]} />
          <meshStandardMaterial color={colors.ink} roughness={0.3} metalness={0.4} />
        </mesh>
      </group>

      {editable ? (
        <mesh position={handlePos} onPointerDown={start("aim")}>
          <sphereGeometry args={[0.1, 14, 14]} />
          <meshStandardMaterial color={colors.accent} roughness={0.4} />
        </mesh>
      ) : null}
    </group>
  );
}

function patchCamera(
  setWorld: (cfg: WorldConfig) => void,
  camId: string,
  fields: Partial<CameraSpec>,
): void {
  const cfg = useAegisStore.getState().worldConfig;
  if (!cfg) return;
  setWorld({
    ...cfg,
    cameras: cfg.cameras.map((c) =>
      c.cam_id === camId ? { ...c, ...fields } : c,
    ),
  });
}

/** Write the current world config back. Local edits survive a failed save. */
export async function persistWorld(): Promise<void> {
  const cfg = useAegisStore.getState().worldConfig;
  if (!cfg) return;
  try {
    await fetch("/api/world/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(cfg),
    });
  } catch {
    /* offline — the edit stays in the store and can be saved again */
  }
}

const round1 = (n: number) => Math.round(n * 10) / 10;

export default CameraGizmos;
