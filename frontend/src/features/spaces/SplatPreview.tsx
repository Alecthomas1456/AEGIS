import { useEffect, useRef, useState } from "react";
import { Glass, Spinner } from "../../design/primitives";
import { useAegisStore } from "../../store/useAegisStore";
import { useActiveSpaceId } from "./useActiveSpace";
import "./spaces.css";

/**
 * Minimal surface of `@mkkellogg/gaussian-splats-3d`, which ships no types.
 * Declaring only what we call keeps this file free of `any`.
 */
interface SplatViewer {
  addSplatScene(url: string, options: Record<string, unknown>): Promise<void>;
  start(): void;
  /** Asynchronous: it tears down workers and its own DOM before resolving. */
  dispose?(): void | Promise<void>;
}

interface SplatViewerConstructor {
  new (options: Record<string, unknown>): SplatViewer;
}

interface SplatModule {
  Viewer?: SplatViewerConstructor;
  default?: { Viewer?: SplatViewerConstructor };
  SceneFormat?: { Ply?: number };
}

/** `SceneFormat.Ply` — the viewer's own enum value, hard-coded as a fallback. */
const PLY_FORMAT = 2;

/**
 * Orbit-controllable preview of the active home's Gaussian splat.
 *
 * Three constraints here are load-bearing and were expensive to find:
 *   1. `/api/splat` has no file extension, so the viewer cannot sniff the
 *      format — `format: SceneFormat.Ply` must be passed explicitly.
 *   2. `sharedMemoryForWorkers` defaults to true and needs COOP/COEP headers
 *      the dev server does not send; leaving it on gives a black canvas.
 *   3. The viewer runs self-driven on its own canvas with its built-in
 *      controls. Embedding it in react-three-fiber needs manual per-frame
 *      update()/render() and did not work.
 */
export function SplatPreview() {
  const spaces = useAegisStore((s) => s.spaces);
  const activeId = useActiveSpaceId();
  const splatVersion = useAegisStore((s) => s.splatVersion);
  const active = spaces.find((s) => s.id === activeId);

  const hostRef = useRef<HTMLDivElement>(null);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [message, setMessage] = useState("");

  const hasSplat = Boolean(active?.has_splat);
  const center = active?.splat_center ?? [0, 0, 0];
  const radius = active?.splat_radius ?? 8;

  useEffect(() => {
    if (!hasSplat || !hostRef.current) return;
    const host = hostRef.current;
    let viewer: SplatViewer | null = null;
    let cancelled = false;
    setStatus("loading");
    setMessage("");

    // The viewer owns its own container element, created and removed here.
    // Letting it write into a React-rendered node made React and the viewer
    // fight over the same children on unmount ("removeChild… not a child").
    const mount = document.createElement("div");
    mount.style.position = "absolute";
    mount.style.inset = "0";
    host.appendChild(mount);

    // `dispose()` is asynchronous and removes its own canvas. Pulling the
    // container out from under it first made it throw from a promise nobody
    // was awaiting ("removeChild… not a child"), so wait for it to settle and
    // swallow the failure either way.
    const cleanup = () => {
      const current = viewer;
      viewer = null;
      let finished: Promise<unknown>;
      try {
        finished = Promise.resolve(current?.dispose?.());
      } catch {
        finished = Promise.resolve();
      }
      void finished
        .catch(() => undefined)
        .finally(() => {
          mount.remove();
        });
    };

    void (async () => {
      try {
        const gs = (await import(
          "@mkkellogg/gaussian-splats-3d"
        )) as unknown as SplatModule;
        // Bail BEFORE constructing if this effect was already torn down: React
        // StrictMode mounts effects twice in dev, and two viewers on one host
        // corrupt each other's depth sort and render black.
        if (cancelled) return;
        const Viewer = gs.Viewer ?? gs.default?.Viewer;
        if (!Viewer) throw new Error("the splat viewer failed to load");
        const ply = gs.SceneFormat?.Ply ?? PLY_FORMAT;
        const r = radius || 8;
        const [cx, cy, cz] = [center[0] || 0, center[1] || 0, center[2] || 0];

        viewer = new Viewer({
          rootElement: mount,
          selfDrivenMode: true,
          useBuiltInControls: true,
          sharedMemoryForWorkers: false,
          dynamicScene: false,
          cameraUp: [0, 1, 0],
          initialCameraPosition: [cx + r * 1.7, cy + r * 0.9, cz + r * 1.7],
          initialCameraLookAt: [cx, cy, cz],
          ignoreDevicePixelRatio: false,
        });
        if (cancelled) {
          cleanup();
          return;
        }
        await viewer.addSplatScene(`/api/splat?v=${splatVersion}`, {
          showLoadingUI: false,
          progressiveLoad: false,
          format: ply,
        });
        if (cancelled) {
          cleanup();
          return;
        }
        viewer.start();
        setStatus("ready");
      } catch (e) {
        if (cancelled) return;
        setStatus("error");
        setMessage(
          e instanceof Error ? e.message : "The 3D model could not be loaded",
        );
        console.warn("[aegis] splat preview failed", e);
      }
    })();

    return () => {
      cancelled = true;
      cleanup();
    };
    // `center`/`radius` come from the same space record as `activeId`, so
    // re-running on them would only duplicate work.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hasSplat, splatVersion, activeId]);

  if (!hasSplat) return null;

  return (
    <div className="splat">
      <div ref={hostRef} className="splat__host" />
      {status === "loading" ? (
        <div className="splat__overlay">
          <Spinner size={18} label="Loading your 3D home" />
          <span className="t-caption">Loading your 3D home…</span>
        </div>
      ) : null}
      {status === "error" ? (
        <div className="splat__overlay">
          <span className="t-caption" style={{ color: "var(--danger)" }}>
            {message}
          </span>
        </div>
      ) : null}
      {status === "ready" ? (
        <Glass padding="sm" pill className="splat__hint">
          <span className="t-caption">Drag to orbit, scroll to zoom</span>
        </Glass>
      ) : null}
    </div>
  );
}

export default SplatPreview;
