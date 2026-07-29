/**
 * A procedurally generated, skinned humanoid.
 *
 * Nothing here is downloaded or vendored — the mesh is swept in code from a
 * handful of anatomical profile curves, bound to a 17-bone skeleton whose
 * hierarchy mirrors the MediaPipe Pose joints the backend gives us. That keeps
 * the repo licence-clean and lets the figure take each person's own measured
 * proportions instead of being one fixed character.
 *
 * The heavy part — the ~2k-vertex BufferGeometry and its bind matrices — is
 * built once for the whole app and shared by every avatar. Per person we only
 * clone 17 bones and one material, so five people on screen cost barely more
 * than one.
 *
 * Space: metres, Y up, the rest figure standing at the origin facing +Z with
 * its own left hand toward +X (left = up x forward, right-handed).
 */
import * as THREE from "three";

/** Height the geometry is authored at. Avatars scale about this. */
export const CANONICAL_HEIGHT = 1.7;

/** Ankle height in canonical space — used to plant feet on the floor. */
export const CANONICAL_ANKLE_Y = 0.0663;

export const BONE = {
  hips: 0,
  spine: 1,
  chest: 2,
  neck: 3,
  head: 4,
  upperArmL: 5,
  foreArmL: 6,
  handL: 7,
  upperArmR: 8,
  foreArmR: 9,
  handR: 10,
  upLegL: 11,
  lowLegL: 12,
  footL: 13,
  upLegR: 14,
  lowLegR: 15,
  footR: 16,
} as const;

export const BONE_COUNT = 17;

interface BoneDef {
  name: string;
  parent: number;
  /** Rest translation from the parent, canonical metres. */
  offset: [number, number, number];
}

/**
 * Rest skeleton. Every bone's rotation is identity at rest, so a bone's
 * direction is simply the offset of the child it drives — which is what
 * `poseRig` aims at the measured joint-to-joint vector.
 *
 * Joint heights follow standard anthropometry as a fraction of stature
 * (Drillis & Contini): hip 0.53H, knee 0.285H, ankle 0.039H, shoulder 0.82H,
 * elbow 0.63H, wrist 0.485H. They are the fallback for anything we cannot
 * measure off a given person.
 */
const BONE_DEFS: BoneDef[] = [
  { name: "hips", parent: -1, offset: [0, 0.901, 0] },
  { name: "spine", parent: BONE.hips, offset: [0, 0.1275, 0] },
  { name: "chest", parent: BONE.spine, offset: [0, 0.1955, 0] },
  { name: "neck", parent: BONE.chest, offset: [0, 0.2465, 0] },
  { name: "head", parent: BONE.neck, offset: [0, 0.0935, 0] },
  { name: "upperArmL", parent: BONE.chest, offset: [0.175, 0.17, 0] },
  { name: "foreArmL", parent: BONE.upperArmL, offset: [0, -0.3162, 0] },
  { name: "handL", parent: BONE.foreArmL, offset: [0, -0.2482, 0] },
  { name: "upperArmR", parent: BONE.chest, offset: [-0.175, 0.17, 0] },
  { name: "foreArmR", parent: BONE.upperArmR, offset: [0, -0.3162, 0] },
  { name: "handR", parent: BONE.foreArmR, offset: [0, -0.2482, 0] },
  { name: "upLegL", parent: BONE.hips, offset: [0.085, -0.0085, 0] },
  { name: "lowLegL", parent: BONE.upLegL, offset: [0, -0.4165, 0] },
  { name: "footL", parent: BONE.lowLegL, offset: [0, -0.4097, 0] },
  { name: "upLegR", parent: BONE.hips, offset: [-0.085, -0.0085, 0] },
  { name: "lowLegR", parent: BONE.upLegR, offset: [0, -0.4165, 0] },
  { name: "footR", parent: BONE.lowLegR, offset: [0, -0.4097, 0] },
];

/** Rest direction of each bone (unit, canonical space). Zero = not aimed. */
export const BONE_REST_DIR: THREE.Vector3[] = (() => {
  const out = Array.from({ length: BONE_COUNT }, () => new THREE.Vector3());
  for (let i = 0; i < BONE_COUNT; i += 1) {
    // A bone points at its first child; leaves inherit the parent's axis.
    const child = BONE_DEFS.findIndex((b) => b.parent === i);
    if (child >= 0) {
      out[i].fromArray(BONE_DEFS[child].offset).normalize();
    }
  }
  out[BONE.head].set(0, 1, 0);
  out[BONE.handL].set(0, -1, 0);
  out[BONE.handR].set(0, -1, 0);
  // The foot runs forward-and-down from the ankle to the toe.
  out[BONE.footL].set(0, -0.0543, 0.1955).normalize();
  out[BONE.footR].copy(out[BONE.footL]);
  // hips/spine/chest/neck all point up the torso chain.
  out[BONE.hips].set(0, 1, 0);
  return out;
})();

// --- Surface authoring ------------------------------------------------------

interface ProfilePoint {
  /** Arclength along the chain. */
  s: number;
  /** Cross-section half-width along u and v. */
  ru: number;
  rv: number;
}

interface ChainJoint {
  bone: number;
  s: number;
}

interface ChainDef {
  origin: [number, number, number];
  axis: [number, number, number];
  /** Cross-section axes; need not be unit-length-checked, they are here. */
  u: [number, number, number];
  v: [number, number, number];
  profile: ProfilePoint[];
  joints: ChainJoint[];
  /** Bone the chain blends into before its first joint (-1 = none). */
  parentBone: number;
  /** Half-width of the skin-weight blend either side of each joint. */
  band: number;
  radial: number;
}

const P = (s: number, ru: number, rv: number): ProfilePoint => ({ s, ru, rv });

/**
 * Torso + neck + head as one continuous swept surface, so there is no seam at
 * the waist or the neck — the only place a hard edge would be obvious.
 */
const TORSO: ChainDef = {
  origin: [0, 0.84, 0],
  axis: [0, 1, 0],
  u: [1, 0, 0],
  v: [0, 0, 1],
  profile: [
    P(0.0, 0.035, 0.03),
    P(0.022, 0.1, 0.085),
    P(0.045, 0.128, 0.1),
    P(0.061, 0.135, 0.104),
    P(0.12, 0.126, 0.1),
    P(0.19, 0.114, 0.093),
    P(0.26, 0.128, 0.101),
    P(0.33, 0.145, 0.109),
    P(0.384, 0.152, 0.112),
    P(0.45, 0.152, 0.108),
    P(0.5, 0.148, 0.1),
    P(0.54, 0.126, 0.09),
    P(0.58, 0.09, 0.074),
    P(0.63, 0.062, 0.058),
    P(0.67, 0.058, 0.056),
    P(0.705, 0.064, 0.07),
    P(0.735, 0.08, 0.092),
    P(0.775, 0.088, 0.1),
    P(0.815, 0.078, 0.086),
    P(0.838, 0.06, 0.066),
    P(0.852, 0.04, 0.044),
    P(0.859, 0.016, 0.018),
    P(0.862, 0.004, 0.004),
  ],
  joints: [
    { bone: BONE.hips, s: 0.061 },
    { bone: BONE.spine, s: 0.1885 },
    { bone: BONE.chest, s: 0.384 },
    { bone: BONE.neck, s: 0.6305 },
    { bone: BONE.head, s: 0.724 },
  ],
  parentBone: BONE.hips,
  band: 0.04,
  radial: 16,
};

const ARM_PROFILE: ProfilePoint[] = [
  P(0.0, 0.012, 0.012),
  P(0.02, 0.042, 0.04),
  P(0.05, 0.06, 0.057),
  P(0.09, 0.058, 0.055),
  P(0.2, 0.05, 0.048),
  P(0.33, 0.044, 0.043),
  P(0.366, 0.043, 0.042),
  P(0.42, 0.048, 0.046),
  P(0.5, 0.042, 0.04),
  P(0.58, 0.032, 0.03),
  P(0.614, 0.03, 0.026),
  P(0.65, 0.04, 0.02),
  P(0.71, 0.038, 0.018),
  P(0.76, 0.024, 0.013),
  P(0.784, 0.006, 0.005),
];

const LEG_PROFILE: ProfilePoint[] = [
  P(0.0, 0.03, 0.032),
  P(0.03, 0.075, 0.078),
  P(0.06, 0.092, 0.096),
  P(0.14, 0.086, 0.09),
  P(0.3, 0.072, 0.076),
  P(0.43, 0.062, 0.066),
  P(0.477, 0.06, 0.063),
  P(0.54, 0.066, 0.072),
  P(0.62, 0.058, 0.062),
  P(0.76, 0.044, 0.046),
  P(0.86, 0.038, 0.04),
  P(0.886, 0.038, 0.04),
  P(0.916, 0.03, 0.032),
];

const FOOT_PROFILE: ProfilePoint[] = [
  P(0.0, 0.018, 0.02),
  P(0.025, 0.038, 0.044),
  P(0.045, 0.042, 0.048),
  P(0.09, 0.048, 0.04),
  P(0.145, 0.05, 0.032),
  P(0.195, 0.048, 0.026),
  P(0.235, 0.04, 0.019),
  P(0.257, 0.016, 0.008),
];

/** Foot chain axis: ankle -> toe, normalised. */
const FOOT_AXIS = new THREE.Vector3(0, -0.0543, 0.1955).normalize();
const FOOT_V = new THREE.Vector3()
  .copy(FOOT_AXIS)
  .cross(new THREE.Vector3(1, 0, 0))
  .normalize();

function armChain(side: 1 | -1): ChainDef {
  return {
    origin: [0.175 * side, 1.444, 0],
    axis: [0, -1, 0],
    u: [1, 0, 0],
    v: [0, 0, 1],
    profile: ARM_PROFILE,
    joints: [
      { bone: side > 0 ? BONE.upperArmL : BONE.upperArmR, s: 0.05 },
      { bone: side > 0 ? BONE.foreArmL : BONE.foreArmR, s: 0.3662 },
      { bone: side > 0 ? BONE.handL : BONE.handR, s: 0.6144 },
    ],
    parentBone: BONE.chest,
    band: 0.055,
    radial: 10,
  };
}

function legChain(side: 1 | -1): ChainDef {
  return {
    origin: [0.085 * side, 0.9525, 0],
    axis: [0, -1, 0],
    u: [1, 0, 0],
    v: [0, 0, 1],
    profile: LEG_PROFILE,
    joints: [
      { bone: side > 0 ? BONE.upLegL : BONE.upLegR, s: 0.06 },
      { bone: side > 0 ? BONE.lowLegL : BONE.lowLegR, s: 0.4765 },
      { bone: side > 0 ? BONE.footL : BONE.footR, s: 0.8862 },
    ],
    parentBone: BONE.hips,
    band: 0.065,
    radial: 12,
  };
}

function footChain(side: 1 | -1): ChainDef {
  // s = 0.045 sits on the ankle, so the chain starts 45 mm behind it (the heel).
  const back = FOOT_AXIS.clone().multiplyScalar(-0.045);
  return {
    origin: [0.085 * side + back.x, CANONICAL_ANKLE_Y + back.y, back.z],
    axis: [FOOT_AXIS.x, FOOT_AXIS.y, FOOT_AXIS.z],
    u: [1, 0, 0],
    v: [FOOT_V.x, FOOT_V.y, FOOT_V.z],
    profile: FOOT_PROFILE,
    joints: [{ bone: side > 0 ? BONE.footL : BONE.footR, s: 0.045 }],
    parentBone: side > 0 ? BONE.lowLegL : BONE.lowLegR,
    band: 0.04,
    radial: 8,
  };
}

const CHAINS: ChainDef[] = [
  TORSO,
  armChain(1),
  armChain(-1),
  legChain(1),
  legChain(-1),
  footChain(1),
  footChain(-1),
];

/** Ring spacing along a chain (m). Fine enough that joints bend smoothly. */
const RING_SPACING = 0.028;

function clamp(n: number, lo: number, hi: number): number {
  return n < lo ? lo : n > hi ? hi : n;
}

/** Piecewise-linear read of an authored profile. */
function sampleProfile(profile: ProfilePoint[], s: number): [number, number] {
  if (s <= profile[0].s) return [profile[0].ru, profile[0].rv];
  const last = profile[profile.length - 1];
  if (s >= last.s) return [last.ru, last.rv];
  for (let i = 1; i < profile.length; i += 1) {
    if (s <= profile[i].s) {
      const a = profile[i - 1];
      const b = profile[i];
      const t = (s - a.s) / Math.max(1e-6, b.s - a.s);
      return [a.ru + (b.ru - a.ru) * t, a.rv + (b.rv - a.rv) * t];
    }
  }
  return [last.ru, last.rv];
}

/**
 * Which bones own a ring at arclength `s`, and how much. Weight is 0.5/0.5 at
 * the joint itself and ramps to 1.0 a band away, which is what stops elbows
 * and knees creasing when they bend.
 */
function bindAt(chain: ChainDef, s: number): [number, number, number] {
  const j = chain.joints;
  let k = 0;
  while (k + 1 < j.length && s >= j[k + 1].s) k += 1;
  const boneA = j[k].bone;
  const startS = j[k].s;
  const endS = k + 1 < j.length ? j[k + 1].s : Number.POSITIVE_INFINITY;
  const prevBone = k === 0 ? chain.parentBone : j[k - 1].bone;
  const nextBone = k + 1 < j.length ? j[k + 1].bone : -1;
  const band = chain.band;

  if (s < startS + band && prevBone >= 0 && prevBone !== boneA) {
    const w = 0.5 + 0.5 * clamp((s - startS) / band, -1, 1);
    return [boneA, prevBone, w];
  }
  if (nextBone >= 0 && s > endS - band) {
    const w = 0.5 + 0.5 * clamp((endS - s) / band, -1, 1);
    return [boneA, nextBone, w];
  }
  return [boneA, boneA, 1];
}

interface Accum {
  pos: number[];
  skinIndex: number[];
  skinWeight: number[];
  index: number[];
}

function buildChain(chain: ChainDef, out: Accum): void {
  const total = chain.profile[chain.profile.length - 1].s;
  const rings = Math.max(4, Math.ceil(total / RING_SPACING));
  const radial = chain.radial;

  const origin = new THREE.Vector3().fromArray(chain.origin);
  const axis = new THREE.Vector3().fromArray(chain.axis).normalize();
  const u = new THREE.Vector3().fromArray(chain.u).normalize();
  const v = new THREE.Vector3().fromArray(chain.v).normalize();

  // Winding depends on whether (u, v) is right- or left-handed about the axis.
  const flip = u.clone().cross(v).dot(axis) < 0;

  // Resample the profile evenly, then round it off with one smoothing pass so
  // the authored breakpoints do not show as facets in the silhouette.
  const ru = new Float32Array(rings + 1);
  const rv = new Float32Array(rings + 1);
  for (let i = 0; i <= rings; i += 1) {
    const [a, b] = sampleProfile(chain.profile, (i / rings) * total);
    ru[i] = a;
    rv[i] = b;
  }
  const ruS = Float32Array.from(ru);
  const rvS = Float32Array.from(rv);
  for (let i = 1; i < rings; i += 1) {
    ruS[i] = 0.25 * ru[i - 1] + 0.5 * ru[i] + 0.25 * ru[i + 1];
    rvS[i] = 0.25 * rv[i - 1] + 0.5 * rv[i] + 0.25 * rv[i + 1];
  }

  const base = out.pos.length / 3;
  const centre = new THREE.Vector3();

  for (let i = 0; i <= rings; i += 1) {
    const s = (i / rings) * total;
    centre.copy(axis).multiplyScalar(s).add(origin);
    const [ba, bb, w] = bindAt(chain, s);
    for (let r = 0; r < radial; r += 1) {
      const th = (r / radial) * Math.PI * 2;
      const c = Math.cos(th) * ruS[i];
      const d = Math.sin(th) * rvS[i];
      out.pos.push(
        centre.x + u.x * c + v.x * d,
        centre.y + u.y * c + v.y * d,
        centre.z + u.z * c + v.z * d,
      );
      out.skinIndex.push(ba, bb, 0, 0);
      out.skinWeight.push(w, 1 - w, 0, 0);
    }
  }

  for (let i = 0; i < rings; i += 1) {
    for (let r = 0; r < radial; r += 1) {
      const r1 = (r + 1) % radial;
      const a = base + i * radial + r;
      const b = base + i * radial + r1;
      const c = base + (i + 1) * radial + r;
      const d = base + (i + 1) * radial + r1;
      if (flip) out.index.push(a, b, d, a, d, c);
      else out.index.push(a, d, b, a, c, d);
    }
  }

  // Fan caps: the profiles taper to a few millimetres, so these are tiny.
  const capStart = out.pos.length / 3;
  centre.copy(origin);
  out.pos.push(centre.x, centre.y, centre.z);
  {
    const [ba, bb, w] = bindAt(chain, 0);
    out.skinIndex.push(ba, bb, 0, 0);
    out.skinWeight.push(w, 1 - w, 0, 0);
  }
  for (let r = 0; r < radial; r += 1) {
    const r1 = (r + 1) % radial;
    if (flip) out.index.push(capStart, base + r1, base + r);
    else out.index.push(capStart, base + r, base + r1);
  }

  const capEnd = out.pos.length / 3;
  centre.copy(axis).multiplyScalar(total).add(origin);
  out.pos.push(centre.x, centre.y, centre.z);
  {
    const [ba, bb, w] = bindAt(chain, total);
    out.skinIndex.push(ba, bb, 0, 0);
    out.skinWeight.push(w, 1 - w, 0, 0);
  }
  const lastRing = base + rings * radial;
  for (let r = 0; r < radial; r += 1) {
    const r1 = (r + 1) % radial;
    if (flip) out.index.push(capEnd, lastRing + r, lastRing + r1);
    else out.index.push(capEnd, lastRing + r1, lastRing + r);
  }
}

// --- Shared assets ----------------------------------------------------------

interface HumanAsset {
  geometry: THREE.BufferGeometry;
  /** Canonical bind matrices; cloned per skeleton. */
  boneInverses: THREE.Matrix4[];
  material: THREE.MeshStandardMaterial;
}

let asset: HumanAsset | null = null;

function makeBones(): THREE.Bone[] {
  const bones = BONE_DEFS.map((def) => {
    const bone = new THREE.Bone();
    bone.name = def.name;
    bone.position.fromArray(def.offset);
    return bone;
  });
  BONE_DEFS.forEach((def, i) => {
    if (def.parent >= 0) bones[def.parent].add(bones[i]);
  });
  return bones;
}

function buildAsset(): HumanAsset {
  const out: Accum = { pos: [], skinIndex: [], skinWeight: [], index: [] };
  for (const chain of CHAINS) buildChain(chain, out);

  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute(
    "position",
    new THREE.Float32BufferAttribute(out.pos, 3),
  );
  geometry.setAttribute(
    "skinIndex",
    new THREE.Uint16BufferAttribute(out.skinIndex, 4),
  );
  geometry.setAttribute(
    "skinWeight",
    new THREE.Float32BufferAttribute(out.skinWeight, 4),
  );
  geometry.setIndex(out.index);
  geometry.computeVertexNormals();
  geometry.computeBoundingSphere();

  // Bind matrices come from the canonical rest pose, so per-person tweaks to
  // bone offsets (longer arms, wider shoulders) deform the shared mesh.
  const bones = makeBones();
  bones[0].updateMatrixWorld(true);
  const boneInverses = bones.map((b) =>
    new THREE.Matrix4().copy(b.matrixWorld).invert(),
  );

  const material = new THREE.MeshStandardMaterial({
    color: "#ffffff",
    roughness: 0.62,
    metalness: 0.0,
    flatShading: false,
  });

  return { geometry, boneInverses, material };
}

function sharedAsset(): HumanAsset {
  if (!asset) asset = buildAsset();
  return asset;
}

/** Triangle count of the shared mesh — handy for the perf notes and tests. */
export function humanMeshStats(): { vertices: number; triangles: number } {
  const g = sharedAsset().geometry;
  return {
    vertices: g.getAttribute("position").count,
    triangles: (g.getIndex()?.count ?? 0) / 3,
  };
}

// --- Ground shadow ----------------------------------------------------------

let shadowTexture: THREE.Texture | null = null;

/** Soft radial blob used as a contact shadow under each figure. */
function groundShadow(): THREE.Texture | null {
  if (shadowTexture) return shadowTexture;
  if (typeof document === "undefined") return null;
  const size = 64;
  const canvas = document.createElement("canvas");
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  const g = ctx.createRadialGradient(
    size / 2,
    size / 2,
    0,
    size / 2,
    size / 2,
    size / 2,
  );
  g.addColorStop(0, "rgba(0,0,0,0.55)");
  g.addColorStop(0.45, "rgba(0,0,0,0.28)");
  g.addColorStop(1, "rgba(0,0,0,0)");
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, size, size);
  shadowTexture = new THREE.CanvasTexture(canvas);
  shadowTexture.colorSpace = THREE.SRGBColorSpace;
  return shadowTexture;
}

// --- Per-person avatar ------------------------------------------------------

/**
 * Proportions as multipliers on the anthropometric defaults. 1 means "use the
 * standard ratio"; everything is clamped so one bad frame cannot make a
 * monster.
 */
export interface HumanProportions {
  height: number;
  shoulderWidth: number;
  hipWidth: number;
  upperArm: number;
  foreArm: number;
  upperLeg: number;
  lowerLeg: number;
  torso: number;
}

export const DEFAULT_PROPORTIONS: HumanProportions = {
  height: CANONICAL_HEIGHT,
  shoulderWidth: 1,
  hipWidth: 1,
  upperArm: 1,
  foreArm: 1,
  upperLeg: 1,
  lowerLeg: 1,
  torso: 1,
};

export interface AvatarAppearance {
  color: string;
  /** WiFi-only presences render translucent — inferred, not seen. */
  translucent: boolean;
  selected: boolean;
  accent: string;
  /** 0..1 fade, used on appear/disappear. */
  opacity: number;
}

export interface HumanAvatar {
  /** The body. Position it at the figure's ground point. */
  body: THREE.Group;
  /** Non-bobbing anchor at the ground point: shadow, selection ring, label. */
  ground: THREE.Group;
  mesh: THREE.SkinnedMesh;
  bones: THREE.Bone[];
  /** Metres — the figure's current overall height. */
  height: number;
  setProportions(p: HumanProportions): void;
  setAppearance(a: AvatarAppearance): void;
  dispose(): void;
}

const CLAMP: Record<keyof Omit<HumanProportions, "height">, [number, number]> = {
  shoulderWidth: [0.78, 1.3],
  hipWidth: [0.8, 1.28],
  upperArm: [0.8, 1.25],
  foreArm: [0.8, 1.25],
  upperLeg: [0.8, 1.25],
  lowerLeg: [0.8, 1.25],
  torso: [0.85, 1.18],
};

export function createHumanAvatar(): HumanAvatar {
  const shared = sharedAsset();
  const bones = makeBones();
  const skeleton = new THREE.Skeleton(
    bones,
    shared.boneInverses.map((m) => m.clone()),
  );

  const material = shared.material.clone();
  const mesh = new THREE.SkinnedMesh(shared.geometry, material);
  mesh.add(bones[0]);
  mesh.bind(skeleton, new THREE.Matrix4());
  // Bones swing well outside the bind bounds; culling on the bind sphere would
  // pop limbs in and out at the screen edge.
  mesh.frustumCulled = false;

  const body = new THREE.Group();
  body.add(mesh);

  const ground = new THREE.Group();
  const shadowMat = new THREE.MeshBasicMaterial({
    map: groundShadow(),
    transparent: true,
    opacity: 0.3,
    depthWrite: false,
    color: "#0b0f12",
  });
  const shadow = new THREE.Mesh(
    new THREE.PlaneGeometry(1, 1),
    shadowMat,
  );
  shadow.rotation.x = -Math.PI / 2;
  shadow.position.y = 0.012;
  shadow.renderOrder = -1;
  ground.add(shadow);

  const ringMat = new THREE.MeshBasicMaterial({
    transparent: true,
    opacity: 0,
    depthWrite: false,
    side: THREE.DoubleSide,
  });
  const ring = new THREE.Mesh(new THREE.RingGeometry(0.3, 0.36, 44), ringMat);
  ring.rotation.x = -Math.PI / 2;
  ring.position.y = 0.016;
  ring.visible = false;
  ground.add(ring);

  let height = CANONICAL_HEIGHT;

  return {
    body,
    ground,
    mesh,
    bones,
    get height() {
      return height;
    },
    setProportions(p) {
      height = clamp(p.height, 0.6, 2.2);
      const k = height / CANONICAL_HEIGHT;
      body.scale.setScalar(k);
      const shadowSize = 0.62 * k;
      shadow.scale.set(shadowSize, shadowSize, 1);
      ring.scale.setScalar(k);

      const f = (key: keyof typeof CLAMP) =>
        clamp(p[key], CLAMP[key][0], CLAMP[key][1]);

      const sw = f("shoulderWidth");
      const hw = f("hipWidth");
      const ua = f("upperArm");
      const fa = f("foreArm");
      const ul = f("upperLeg");
      const ll = f("lowerLeg");
      const to = f("torso");

      bones[BONE.spine].position.y = 0.1275 * to;
      bones[BONE.chest].position.y = 0.1955 * to;
      bones[BONE.neck].position.y = 0.2465 * to;

      bones[BONE.upperArmL].position.set(0.175 * sw, 0.17 * to, 0);
      bones[BONE.upperArmR].position.set(-0.175 * sw, 0.17 * to, 0);
      bones[BONE.foreArmL].position.y = -0.3162 * ua;
      bones[BONE.foreArmR].position.y = -0.3162 * ua;
      bones[BONE.handL].position.y = -0.2482 * fa;
      bones[BONE.handR].position.y = -0.2482 * fa;

      bones[BONE.upLegL].position.x = 0.085 * hw;
      bones[BONE.upLegR].position.x = -0.085 * hw;
      bones[BONE.lowLegL].position.y = -0.4165 * ul;
      bones[BONE.lowLegR].position.y = -0.4165 * ul;
      bones[BONE.footL].position.y = -0.4097 * ll;
      bones[BONE.footR].position.y = -0.4097 * ll;
    },
    setAppearance(a) {
      material.color.set(a.color);
      const base = a.translucent ? 0.42 : 1;
      const o = base * clamp(a.opacity, 0, 1);
      material.opacity = o;
      material.transparent = o < 0.995;
      material.depthWrite = o > 0.6;
      material.emissive.set(a.selected ? a.accent : "#000000");
      material.emissiveIntensity = a.selected ? 0.22 : 0;
      shadowMat.opacity = 0.3 * clamp(a.opacity, 0, 1) * (a.translucent ? 0.5 : 1);
      ring.visible = a.selected;
      ringMat.color.set(a.accent);
      ringMat.opacity = 0.85 * clamp(a.opacity, 0, 1);
    },
    dispose() {
      material.dispose();
      shadowMat.dispose();
      ringMat.dispose();
      shadow.geometry.dispose();
      ring.geometry.dispose();
      skeleton.dispose();
    },
  };
}
