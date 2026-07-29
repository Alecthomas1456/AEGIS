import { useFrame, useThree } from "@react-three/fiber";
import { useEffect, useRef } from "react";
import * as THREE from "three";
import { useAegisStore } from "../../store/useAegisStore";

const FLY_MS = 1600;

/** Cubic ease-in-out — no overshoot, so the model never appears to wobble. */
const easeInOut = (t: number) =>
  t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;

interface OrbitLike {
  target: THREE.Vector3;
  update?: () => void;
}

export interface CameraRigProps {
  /** Skip the fly-to entirely (reduced motion: jump straight there). */
  instant?: boolean;
}

/**
 * Flies the view to whoever is selected, once per selection change.
 *
 * Critically it subscribes only to `selectedTrackId` — never to `persons`,
 * which changes every frame and would re-trigger the fly continuously and
 * fight the user's orbit.
 */
export function CameraRig({ instant = false }: CameraRigProps) {
  const { camera } = useThree();
  const controls = useThree((s) => s.controls) as unknown as OrbitLike | null;
  const selectedId = useAegisStore((s) => s.selectedTrackId);

  const fromPos = useRef(new THREE.Vector3());
  const fromTarget = useRef(new THREE.Vector3());
  const toPos = useRef(new THREE.Vector3());
  const toTarget = useRef(new THREE.Vector3());
  const startedAt = useRef(0);
  const flying = useRef(false);

  useEffect(() => {
    if (selectedId == null) return;
    const person = useAegisStore.getState().persons[selectedId];
    if (!person) return;
    const [x, y, z] = person.world_pos;
    fromPos.current.copy(camera.position);
    if (controls?.target) fromTarget.current.copy(controls.target);
    toTarget.current.set(x, y, z);
    const offset = new THREE.Vector3(x, 0, z);
    if (offset.lengthSq() < 0.01) offset.set(1, 0, 1);
    offset.normalize().multiplyScalar(6);
    toPos.current.set(x + offset.x, y + 3, z + offset.z);

    if (instant) {
      camera.position.copy(toPos.current);
      controls?.target.copy(toTarget.current);
      controls?.update?.();
      return;
    }
    startedAt.current = performance.now();
    flying.current = true;
  }, [selectedId, camera, controls, instant]);

  useFrame(() => {
    if (!flying.current) return;
    const k = (performance.now() - startedAt.current) / FLY_MS;
    if (k >= 1) {
      flying.current = false;
      return;
    }
    const e = easeInOut(k);
    camera.position.lerpVectors(fromPos.current, toPos.current, e);
    if (controls?.target) {
      controls.target.lerpVectors(fromTarget.current, toTarget.current, e);
      controls.update?.();
    }
  });

  return null;
}

export default CameraRig;
