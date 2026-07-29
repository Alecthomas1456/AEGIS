import { Html } from "@react-three/drei";
import { useFrame, useThree, type ThreeEvent } from "@react-three/fiber";
import { useEffect, useMemo, useRef, useState } from "react";
import * as THREE from "three";
import { useAegisStore } from "../../store/useAegisStore";
import type { SensorSpec, WorldConfig } from "../../world/types";
import { persistWorld, setOrbitEnabled, type OrbitLike } from "./CameraGizmos";
import { houseCollider } from "./houseCollider";
import { sceneColors } from "./sceneTokens";

const UP = new THREE.Vector3(0, 1, 0);

export interface SensorGizmosProps {
  /** Floor index → floor Y, so coverage discs sit on the right storey. */
  floorY: Record<number, number>;
  editable?: boolean;
}

/**
 * WiFi sensor nodes in the house. A node senses a full circle, so there is no
 * aim to rotate — just a soft coverage disc and a draggable puck. Sensors are
 * hardware markers and are never coloured by presence: people are the only
 * human-shaped thing in the scene.
 */
export function SensorGizmos({ floorY, editable = true }: SensorGizmosProps) {
  const world = useAegisStore((s) => s.worldConfig);
  const selectedFloor = useAegisStore((s) => s.selectedFloor);
  const sensors = (world?.sensors ?? []).filter(
    (s) => selectedFloor === "all" || s.floor === selectedFloor,
  );

  return (
    <>
      {sensors.map((spec) => (
        <SensorGizmo
          key={spec.node_id}
          spec={spec}
          floorY={floorY[spec.floor] ?? 0}
          editable={editable}
        />
      ))}
    </>
  );
}

function SensorGizmo({
  spec,
  floorY,
  editable,
}: {
  spec: SensorSpec;
  floorY: number;
  editable: boolean;
}) {
  const setWorld = useAegisStore((s) => s.setWorldConfig);
  const status = useAegisStore((s) => s.sensors[spec.node_id]);
  const { camera, raycaster, pointer } = useThree();
  const controls = useThree((s) => s.controls) as unknown as OrbitLike | null;
  const [dragging, setDragging] = useState(false);
  const colors = sceneColors();

  const pos = spec.world_position as [number, number, number];
  const radius = spec.coverage_radius ?? 4;
  const online = status?.online ?? false;
  const color = online ? colors.accent : colors.line;

  const dragPlane = useMemo(() => new THREE.Plane(), []);
  const hitPoint = useRef(new THREE.Vector3());
  const origin = useRef(new THREE.Vector3());

  useEffect(() => {
    setOrbitEnabled(controls, !dragging);
  }, [dragging, controls]);

  useFrame(() => {
    if (!dragging || useAegisStore.getState().worldConfig == null) return;
    dragPlane.setFromNormalAndCoplanarPoint(
      UP,
      origin.current.set(pos[0], floorY + 0.05, pos[2]),
    );
    raycaster.setFromCamera(pointer, camera);
    if (!raycaster.ray.intersectPlane(dragPlane, hitPoint.current)) return;
    const [x, z] = houseCollider.clampXZ(
      hitPoint.current.x,
      hitPoint.current.z,
      0.1,
    );
    patchSensor(setWorld, spec.node_id, {
      world_position: [round1(x), pos[1], round1(z)],
    });
  });

  const start = (e: ThreeEvent<PointerEvent>) => {
    if (!editable) return;
    e.stopPropagation();
    setDragging(true);
    try {
      (e.target as Element | null)?.setPointerCapture?.(e.pointerId);
    } catch {
      /* not capturable on this target */
    }
  };

  const stop = () => {
    if (!dragging) return;
    setDragging(false);
    void persistWorld();
  };

  return (
    <group onPointerUp={stop} onPointerMissed={() => setDragging(false)}>
      <mesh
        position={[pos[0], floorY + 0.02, pos[2]]}
        rotation={[-Math.PI / 2, 0, 0]}
        raycast={() => null}
      >
        <circleGeometry args={[radius, 48]} />
        <meshBasicMaterial
          color={color}
          transparent
          opacity={online ? 0.08 : 0.04}
          side={THREE.DoubleSide}
          depthWrite={false}
        />
      </mesh>
      <mesh
        position={[pos[0], floorY + 0.03, pos[2]]}
        rotation={[-Math.PI / 2, 0, 0]}
        raycast={() => null}
      >
        <ringGeometry args={[radius - 0.05, radius, 56]} />
        <meshBasicMaterial
          color={color}
          transparent
          opacity={0.28}
          depthWrite={false}
        />
      </mesh>

      <mesh
        position={[pos[0], floorY + 0.05, pos[2]]}
        onPointerDown={start}
        onClick={(e) => e.stopPropagation()}
      >
        <cylinderGeometry args={[0.22, 0.26, 0.07, 28]} />
        <meshStandardMaterial color={color} roughness={0.5} metalness={0.2} />
      </mesh>

      <Html
        position={[pos[0], floorY + 0.5, pos[2]]}
        center
        distanceFactor={12}
        zIndexRange={[15, 0]}
        style={{ pointerEvents: "none", userSelect: "none" }}
      >
        <span className="house-tag house-tag--quiet">
          <span
            className="house-tag__dot"
            style={{ background: online ? colors.ok : colors.line }}
          />
          {spec.name || spec.node_id}
        </span>
      </Html>
    </group>
  );
}

function patchSensor(
  setWorld: (cfg: WorldConfig) => void,
  nodeId: string,
  fields: Partial<SensorSpec>,
): void {
  const cfg = useAegisStore.getState().worldConfig;
  if (!cfg) return;
  setWorld({
    ...cfg,
    sensors: (cfg.sensors ?? []).map((s) =>
      s.node_id === nodeId ? { ...s, ...fields } : s,
    ),
  });
}

const round1 = (n: number) => Math.round(n * 10) / 10;

export default SensorGizmos;
