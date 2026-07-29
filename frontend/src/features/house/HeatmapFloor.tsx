import { useLayoutEffect, useMemo, useRef } from "react";
import * as THREE from "three";
import { useAegisStore } from "../../store/useAegisStore";

/** Matches the backend grid: grid_x/grid_z = round(world / 0.5). */
const CELL = 0.5;

/**
 * A busy floor can produce a few thousand cells. Drawing more than this adds
 * nothing readable and only costs memory, so the quietest cells are dropped.
 */
const MAX_TILES = 6000;

/**
 * Sequential ramp for a white room: pale cyan where a floor is barely used,
 * through the accent teal, into amber and red where it is busiest. Read as
 * five stops and interpolated in sRGB.
 */
const RAMP = ["#DCEFF2", "#8FD3DB", "#0FA3B1", "#C77A19", "#D42E38"];

const _color = new THREE.Color();
const _hot = new THREE.Color();
const _matrix = new THREE.Matrix4();
const _rotation = new THREE.Quaternion().setFromEuler(
  new THREE.Euler(-Math.PI / 2, 0, 0),
);
const _position = new THREE.Vector3();
const _scale = new THREE.Vector3(CELL * 0.95, CELL * 0.95, 1);

function rampColor(t: number, out: THREE.Color): THREE.Color {
  const clamped = Math.min(1, Math.max(0, t));
  const scaled = clamped * (RAMP.length - 1);
  const i = Math.min(RAMP.length - 2, Math.floor(scaled));
  return out.set(RAMP[i]).lerp(_hot.set(RAMP[i + 1]), scaled - i);
}

export interface HeatmapFloorProps {
  floor: number;
  yLevel: number;
}

/**
 * Where people have spent time on one floor, as flat tiles on the ground.
 *
 * Drawn as a single instanced mesh: one geometry, one material, one draw call.
 * A mesh per cell meant ~1,100 materials on a real floor, which was enough to
 * wedge the renderer.
 */
export function HeatmapFloor({ floor, yLevel }: HeatmapFloorProps) {
  const cells = useAegisStore((s) => s.heatmap[floor]);
  const meshRef = useRef<THREE.InstancedMesh>(null);

  const tiles = useMemo(() => {
    if (!cells || cells.length === 0) return [];
    const ordered =
      cells.length > MAX_TILES
        ? [...cells].sort((a, b) => b.count - a.count).slice(0, MAX_TILES)
        : cells;
    const max = Math.max(1, ...ordered.map((c) => c.count));
    return ordered.map((c) => ({
      x: c.gx * CELL,
      z: c.gz * CELL,
      intensity: Math.min(1, c.count / max),
    }));
  }, [cells]);

  useLayoutEffect(() => {
    const mesh = meshRef.current;
    if (!mesh || tiles.length === 0) return;
    tiles.forEach((tile, i) => {
      _position.set(tile.x, 0, tile.z);
      _matrix.compose(_position, _rotation, _scale);
      mesh.setMatrixAt(i, _matrix);
      mesh.setColorAt(i, rampColor(tile.intensity, _color));
    });
    mesh.instanceMatrix.needsUpdate = true;
    if (mesh.instanceColor) mesh.instanceColor.needsUpdate = true;
    mesh.computeBoundingSphere();
  }, [tiles]);

  if (tiles.length === 0) return null;

  return (
    <instancedMesh
      // Instance count is fixed at construction, so a changed cell count has
      // to build a new mesh.
      key={tiles.length}
      ref={meshRef}
      args={[undefined, undefined, tiles.length]}
      position={[0, yLevel + 0.03, 0]}
      raycast={() => null}
      frustumCulled={false}
    >
      <planeGeometry args={[1, 1]} />
      <meshBasicMaterial
        transparent
        opacity={0.72}
        side={THREE.DoubleSide}
        depthWrite={false}
        toneMapped={false}
      />
    </instancedMesh>
  );
}

/** The same ramp, as CSS stops, for the HUD legend. */
export const HEATMAP_LEGEND_GRADIENT = `linear-gradient(90deg, ${RAMP.join(", ")})`;

export default HeatmapFloor;
