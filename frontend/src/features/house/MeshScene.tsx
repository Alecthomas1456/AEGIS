import { useGLTF } from "@react-three/drei";
import { Component, Suspense, useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import * as THREE from "three";
import { useAegisStore } from "../../store/useAegisStore";
import { houseCollider } from "./houseCollider";

interface ModelInfo {
  present: boolean;
  entry: string | null;
  models: { entry: string; kind: string }[];
  navmesh: string | null;
}

/**
 * Loads the house model(s) from data/model/ (served at /model/). Every
 * .glb/.gltf is rendered; a file named "navmesh*.glb" loads invisibly and
 * becomes the collider's clean walkable surface. Files whose name contains
 * "upper" / "_f1" / "floor1" are stacked one storey up.
 */
export function MeshScene() {
  const [info, setInfo] = useState<ModelInfo | null>(null);
  const setStatus = useAegisStore((s) => s.setModelStatus);

  useEffect(() => {
    let alive = true;
    fetch("/api/model/info")
      .then((r) => (r.ok ? r.json() : null))
      .then((j: ModelInfo | null) => {
        if (!alive) return;
        setInfo(j);
        if (j?.present) {
          setStatus("loading");
          for (const m of j.models) {
            try {
              useGLTF.preload(`/model/${m.entry}`);
            } catch {
              /* best-effort: the Suspense load will report the real failure */
            }
          }
          if (j.navmesh) {
            try {
              useGLTF.preload(`/model/${j.navmesh}`);
            } catch {
              /* best-effort */
            }
          }
        } else {
          setStatus("idle");
        }
      })
      .catch(() => {
        if (alive) setStatus("idle");
      });
    return () => {
      alive = false;
    };
  }, [setStatus]);

  if (!info?.present) return null;

  return (
    <MeshErrorBoundary>
      <Suspense fallback={null}>
        {info.models.map((m, i) => (
          <GLTFModel
            key={m.entry}
            url={`/model/${m.entry}`}
            primary={i === 0}
            yOffset={storeyOffset(m.entry)}
          />
        ))}
        {info.navmesh ? <NavMesh url={`/model/${info.navmesh}`} /> : null}
      </Suspense>
    </MeshErrorBoundary>
  );
}

/** Detect a storey hint in the filename and offset upward 3 m per storey. */
function storeyOffset(name: string): number {
  const n = name.toLowerCase();
  if (/upper|_f2|floor2|second/.test(n)) return 6;
  if (/_f1|floor1|upstairs/.test(n)) return 3;
  return 0;
}

/** Imperative three.js writes, kept outside component bodies. */
function hide(object: THREE.Object3D): void {
  object.visible = false;
}

function fit(scene: THREE.Object3D, yOffset: number) {
  const root: THREE.Object3D = scene.clone(true);
  const box = new THREE.Box3().setFromObject(root);
  const size = new THREE.Vector3();
  const center = new THREE.Vector3();
  box.getSize(size);
  box.getCenter(center);
  root.position.x -= center.x;
  root.position.z -= center.z;
  root.position.y -= box.min.y - yOffset;
  const maxDim = Math.max(size.x, size.y, size.z) || 1;
  if (maxDim > 80) root.scale.setScalar(40 / maxDim);
  else if (maxDim < 0.5) root.scale.setScalar(4 / maxDim);
  return { root, size };
}

function GLTFModel({
  url,
  primary,
  yOffset,
}: {
  url: string;
  primary: boolean;
  yOffset: number;
}) {
  const { scene } = useGLTF(url);
  const setStatus = useAegisStore((s) => s.setModelStatus);
  const fitted = useMemo(() => fit(scene, yOffset), [scene, yOffset]);

  useEffect(() => {
    const s = fitted.size;
    setStatus(
      "loaded",
      `${s.x.toFixed(1)}×${s.y.toFixed(1)}×${s.z.toFixed(1)} m`,
    );
    fitted.root.updateWorldMatrix(true, true);
    // The first/largest model is the collider surface.
    if (primary) {
      houseCollider.setObject(fitted.root);
      return () => houseCollider.clear();
    }
    return undefined;
  }, [fitted, setStatus, primary]);

  return <primitive object={fitted.root} />;
}

/** Optional clean navmesh — invisible, drives floor + walkable containment. */
function NavMesh({ url }: { url: string }) {
  const { scene } = useGLTF(url);
  const fitted = useMemo(() => fit(scene, 0), [scene]);

  useEffect(() => {
    hide(fitted.root);
    fitted.root.updateWorldMatrix(true, true);
    houseCollider.setNavmesh(fitted.root);
    return () => houseCollider.setNavmesh(null);
  }, [fitted]);

  return <primitive object={fitted.root} />;
}

class MeshErrorBoundary extends Component<
  { children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  componentDidCatch(err: unknown) {
    console.warn("[aegis] house model failed to load:", err);
    useAegisStore
      .getState()
      .setModelStatus("failed", null, String((err as Error)?.message ?? err));
  }

  render() {
    return this.state.failed ? null : this.props.children;
  }
}

export default MeshScene;
