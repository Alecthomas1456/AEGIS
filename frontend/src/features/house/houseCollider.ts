import * as THREE from "three";
import {
  acceleratedRaycast,
  computeBoundsTree,
  disposeBoundsTree,
} from "three-mesh-bvh";

/** The BVH helpers three-mesh-bvh patches onto BufferGeometry. */
interface BvhGeometry {
  computeBoundsTree?: typeof computeBoundsTree;
  disposeBoundsTree?: typeof disposeBoundsTree;
  boundsTree?: unknown;
}

// Patch THREE so meshes with a boundsTree raycast through the BVH (fast).
const geometryPrototype = THREE.BufferGeometry.prototype as THREE.BufferGeometry &
  BvhGeometry;
geometryPrototype.computeBoundsTree = computeBoundsTree;
geometryPrototype.disposeBoundsTree = disposeBoundsTree;
THREE.Mesh.prototype.raycast = acceleratedRaycast;

/** Walkable-floor grid auto-derived from the house mesh. */
interface WalkGrid {
  ok: boolean;
  minX: number;
  minZ: number;
  cell: number;
  cols: number;
  rows: number;
  /** Floor height per cell; NaN where nothing was hit. */
  floorY: Float32Array;
  /** 1 = walkable floor. */
  walk: Uint8Array;
}

const CELL = 0.22; // walkable-grid resolution (m)
const FLOOR_BAND = 0.65; // a cell counts as floor if within this of the lowest

/** Build the BVH for every mesh under `obj`, skipping geometry that cannot. */
function buildBounds(obj: THREE.Object3D): void {
  obj.traverse((child) => {
    if (!(child instanceof THREE.Mesh)) return;
    const geometry = child.geometry as THREE.BufferGeometry & BvhGeometry;
    if (!geometry || geometry.boundsTree) return;
    try {
      geometry.computeBoundsTree?.();
    } catch {
      /* non-indexed or otherwise odd geometry — raycast without a BVH */
    }
  });
}

/**
 * Shared collision/geometry singleton for the loaded house model. Lets person
 * markers stand on the real floor (and stay inside the footprint) and lets
 * dragged cameras clip their view cone against walls.
 */
class HouseCollider {
  object: THREE.Object3D | null = null;
  /**
   * Optional clean navmesh — when set, floor height and the walkable grid come
   * from IT instead of the messy scan. Cone clipping still uses the visual
   * mesh. Drop a "navmesh.glb" in data/model/ to enable.
   */
  navObject: THREE.Object3D | null = null;
  bounds = new THREE.Box3();
  walk: WalkGrid = {
    ok: false,
    minX: 0,
    minZ: 0,
    cell: CELL,
    cols: 0,
    rows: 0,
    floorY: new Float32Array(0),
    walk: new Uint8Array(0),
  };

  private _ray = new THREE.Raycaster();
  private _down = new THREE.Vector3(0, -1, 0);
  private _origin = new THREE.Vector3();

  setObject(obj: THREE.Object3D): void {
    this.object = obj;
    buildBounds(obj);
    this.bounds.setFromObject(obj);
    this._ray.far = 1000;
    this._buildWalkGrid();
  }

  /** Register an optional clean navmesh; rebuilds the walkable grid from it. */
  setNavmesh(obj: THREE.Object3D | null): void {
    this.navObject = obj;
    if (obj) buildBounds(obj);
    this._buildWalkGrid();
  }

  /** Object used for floor/walkable raycasts — the navmesh if present. */
  private get _floorObject(): THREE.Object3D | null {
    return this.navObject ?? this.object;
  }

  clear(): void {
    this.object = null;
    this.navObject = null;
    this.bounds.makeEmpty();
    this.walk.ok = false;
  }

  /**
   * Slice-at-floor-height: raycast a grid down onto the mesh and learn which
   * cells are real floor (within FLOOR_BAND of the lowest surface). This is an
   * auto-derived navmesh — no external asset needed.
   */
  private _buildWalkGrid(): void {
    const floorObj = this._floorObject;
    if (!floorObj || this.bounds.isEmpty()) return;
    const minX = this.bounds.min.x;
    const minZ = this.bounds.min.z;
    const cols = Math.min(400, Math.ceil((this.bounds.max.x - minX) / CELL));
    const rows = Math.min(400, Math.ceil((this.bounds.max.z - minZ) / CELL));
    const floorY = new Float32Array(cols * rows).fill(NaN);
    const walk = new Uint8Array(cols * rows);
    const topY = this.bounds.max.y + 2;
    const hits: number[] = [];

    for (let r = 0; r < rows; r += 1) {
      for (let c = 0; c < cols; c += 1) {
        const x = minX + (c + 0.5) * CELL;
        const z = minZ + (r + 0.5) * CELL;
        this._origin.set(x, topY, z);
        this._ray.set(this._origin, this._down);
        const hit = this._ray.intersectObject(floorObj, true);
        if (hit.length) {
          const y = hit[0].point.y;
          floorY[r * cols + c] = y;
          hits.push(y);
        }
      }
    }
    if (hits.length === 0) return;
    // Floor reference = 12th percentile of hit heights (robust to holes).
    hits.sort((a, b) => a - b);
    const floorRef = hits[Math.floor(hits.length * 0.12)];
    let walkable = 0;
    for (let i = 0; i < floorY.length; i += 1) {
      const y = floorY[i];
      if (!Number.isNaN(y) && y <= floorRef + FLOOR_BAND) {
        walk[i] = 1;
        walkable += 1;
      }
    }
    this.walk = {
      ok: walkable > 8,
      minX,
      minZ,
      cell: CELL,
      cols,
      rows,
      floorY,
      walk,
    };
  }

  private _cellOf(x: number, z: number): [number, number] {
    const g = this.walk;
    return [
      Math.floor((x - g.minX) / g.cell),
      Math.floor((z - g.minZ) / g.cell),
    ];
  }

  isWalkable(x: number, z: number): boolean {
    const g = this.walk;
    if (!g.ok) return true; // no map yet — don't constrain
    const [c, r] = this._cellOf(x, z);
    if (c < 0 || r < 0 || c >= g.cols || r >= g.rows) return false;
    return g.walk[r * g.cols + c] === 1;
  }

  /**
   * Nearest walkable cell centre to (x,z) — spiral search. Returns the input
   * unchanged when there is no map, or null if nothing walkable is near.
   */
  nearestWalkable(x: number, z: number): [number, number] | null {
    const g = this.walk;
    if (!g.ok) return [x, z];
    let [c0, r0] = this._cellOf(x, z);
    c0 = Math.min(g.cols - 1, Math.max(0, c0));
    r0 = Math.min(g.rows - 1, Math.max(0, r0));
    if (g.walk[r0 * g.cols + c0] === 1) {
      return [g.minX + (c0 + 0.5) * g.cell, g.minZ + (r0 + 0.5) * g.cell];
    }
    const maxRadius = 24; // ~5 m search
    for (let radius = 1; radius <= maxRadius; radius += 1) {
      for (let dr = -radius; dr <= radius; dr += 1) {
        for (let dc = -radius; dc <= radius; dc += 1) {
          if (Math.abs(dr) !== radius && Math.abs(dc) !== radius) continue;
          const c = c0 + dc;
          const r = r0 + dr;
          if (c < 0 || r < 0 || c >= g.cols || r >= g.rows) continue;
          if (g.walk[r * g.cols + c] === 1) {
            return [g.minX + (c + 0.5) * g.cell, g.minZ + (r + 0.5) * g.cell];
          }
        }
      }
    }
    return null;
  }

  get ready(): boolean {
    return this.object != null && !this.bounds.isEmpty();
  }

  /**
   * Floor height directly under (x, z): cast a ray down from above the model
   * and return the topmost surface Y. null when nothing is hit.
   */
  floorAt(x: number, z: number): number | null {
    const floorObj = this._floorObject;
    if (!floorObj || this.bounds.isEmpty()) return null;
    this._origin.set(x, this.bounds.max.y + 2, z);
    this._ray.set(this._origin, this._down);
    const hits = this._ray.intersectObject(floorObj, true);
    if (hits.length === 0) return null;
    return hits[0].point.y;
  }

  /** Clamp an XZ position to just inside the house footprint. */
  clampXZ(x: number, z: number, inset = 0.4): [number, number] {
    if (this.bounds.isEmpty()) return [x, z];
    const minX = this.bounds.min.x + inset;
    const maxX = this.bounds.max.x - inset;
    const minZ = this.bounds.min.z + inset;
    const maxZ = this.bounds.max.z - inset;
    return [
      Math.min(maxX, Math.max(minX, x)),
      Math.min(maxZ, Math.max(minZ, z)),
    ];
  }

  /**
   * Distance from an origin along a direction until the model is hit — how far
   * a camera can see before a wall. Returns `max` when nothing is hit.
   */
  distanceAlong(origin: THREE.Vector3, dir: THREE.Vector3, max = 12): number {
    if (!this.object) return max;
    this._ray.set(origin, dir.clone().normalize());
    this._ray.far = max;
    const hits = this._ray.intersectObject(this.object, true);
    this._ray.far = 1000;
    if (hits.length === 0) return max;
    return Math.min(max, hits[0].distance);
  }

  /** Raycast an arbitrary ray against the model, returning point + normal. */
  raycastRay(
    ray: THREE.Raycaster,
  ): { point: THREE.Vector3; normal: THREE.Vector3 } | null {
    if (!this.object) return null;
    const hits = ray.intersectObject(this.object, true);
    if (hits.length === 0) return null;
    const hit = hits[0];
    const normal = new THREE.Vector3(0, 1, 0);
    if (hit.face) {
      normal.copy(hit.face.normal);
      const nm = new THREE.Matrix3().getNormalMatrix(hit.object.matrixWorld);
      normal.applyMatrix3(nm).normalize();
    }
    return { point: hit.point.clone(), normal };
  }
}

export const houseCollider = new HouseCollider();
