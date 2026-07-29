import { CubeTransparent } from "@phosphor-icons/react";
import { GizmoHelper, GizmoViewport, OrbitControls } from "@react-three/drei";
import { Canvas, type RootState } from "@react-three/fiber";
import { useReducedMotion } from "motion/react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Button, Card, Empty, Glass } from "../../design/primitives";
import { useAegisStore } from "../../store/useAegisStore";
import { CameraGizmos } from "./CameraGizmos";
import { CameraRig } from "./CameraRig";
import { HeatmapFloor } from "./HeatmapFloor";
import { HouseControls, HouseOccupancy } from "./HouseHud";
import { MeshScene } from "./MeshScene";
import { PersonMarker } from "./PersonMarker";
import { sceneColors } from "./sceneTokens";
import { SensorGizmos } from "./SensorGizmos";
import { useActiveSpace, useWorldConfig } from "../spaces/useActiveSpace";
import { useIsCompact } from "./useIsCompact";
import "./house.css";

/**
 * If the GPU context is lost (memory pressure) prevent the default permanent
 * loss so the browser can hand back a fresh one.
 */
function handleCreated({ gl }: RootState) {
  const canvas = gl.domElement;
  canvas.addEventListener(
    "webglcontextlost",
    (e: Event) => {
      e.preventDefault();
      console.warn("[aegis] WebGL context lost — waiting for a restore");
    },
    false,
  );
}

export interface House3DProps {
  /** Suspend the render loop from outside (e.g. behind a crossfade). */
  paused?: boolean;
  /** Allow dragging cameras and sensors. */
  editable?: boolean;
}

/**
 * The house in 3D, lit for the light theme.
 *
 * Rendering is suspended whenever the stage is off-screen or the tab is
 * hidden, and skipped entirely in performance mode — this view has pinned a
 * CPU before, and it must not do so again.
 */
export function House3D({ paused = false, editable = true }: House3DProps) {
  const reduced = useReducedMotion();
  const compact = useIsCompact();
  const colors = sceneColors();

  const perfMode = useAegisStore((s) => s.perfMode);
  const setPerfMode = useAegisStore((s) => s.setPerfMode);
  const persons = useAegisStore((s) => s.persons);
  const world = useWorldConfig();
  const viewMode = useAegisStore((s) => s.viewMode);
  const selectedFloor = useAegisStore((s) => s.selectedFloor);
  const modelStatus = useAegisStore((s) => s.modelStatus);
  const modelError = useAegisStore((s) => s.modelError);
  // A home scanned as a Gaussian splat has no mesh, so there is nothing for
  // this view to load. Saying "no 3D model yet" there would be wrong — they
  // scanned it, it just is not a mesh.
  const activeSpace = useActiveSpace();
  const splatOnly = Boolean(activeSpace?.has_splat && !activeSpace?.has_model);

  const stageRef = useRef<HTMLDivElement>(null);
  const [onScreen, setOnScreen] = useState(true);
  const [tabVisible, setTabVisible] = useState(
    () => typeof document === "undefined" || !document.hidden,
  );

  // Pause the loop when the stage scrolls out of view.
  useEffect(() => {
    const el = stageRef.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(
      ([entry]) => setOnScreen(entry.isIntersecting),
      { threshold: 0.01 },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  // …and when the tab itself is hidden.
  useEffect(() => {
    const onChange = () => setTabVisible(!document.hidden);
    document.addEventListener("visibilitychange", onChange);
    return () => document.removeEventListener("visibilitychange", onChange);
  }, []);

  const floors = useMemo(() => world?.floors ?? [], [world]);

  const floorY = useMemo(() => {
    const out: Record<number, number> = {};
    for (const f of floors) out[f.idx] = f.y_min;
    return out;
  }, [floors]);

  // People seen by an outside camera belong on the map, not inside the model.
  const visiblePeople = useMemo(() => {
    const placement: Record<string, string> = {};
    for (const c of world?.cameras ?? []) {
      placement[c.cam_id] = c.placement ?? "inside";
    }
    return Object.values(persons).filter((p) => {
      if (placement[p.camera_id] === "outside") return false;
      return selectedFloor === "all" || (p.floor ?? 0) === selectedFloor;
    });
  }, [persons, world, selectedFloor]);

  if (perfMode) {
    return (
      <Card padding="none">
        <Empty
          icon={<CubeTransparent size={22} />}
          title="3D rendering is off"
          description="Performance mode is on, so the house model is not rendered. Everything else — cameras, sensing and people — keeps running."
          action={
            <Button variant="primary" onClick={() => setPerfMode(false)}>
              Turn 3D back on
            </Button>
          }
        />
      </Card>
    );
  }

  const running = !paused && onScreen && tabVisible;
  const heatmapOn = viewMode === "heatmap";

  const stage = (
    <div className="house__stage" ref={stageRef}>
      <div className="house__canvas">
        <Canvas
          camera={{ position: [9, 7, 12], fov: 50, near: 0.1, far: 200 }}
          style={{ width: "100%", height: "100%", background: "transparent" }}
          dpr={[1, 1.5]}
          frameloop={running ? "always" : "never"}
          gl={{ antialias: true, powerPreference: "high-performance" }}
          onCreated={handleCreated}
        >
          {/* Light-theme studio rig: bright and even, so a white model reads
              as architecture rather than a silhouette. */}
          <ambientLight intensity={0.75} />
          <hemisphereLight
            args={[colors.surface, colors.surface3, 0.85]}
            position={[0, 20, 0]}
          />
          <directionalLight
            position={[8, 14, 8]}
            intensity={0.95}
            color={colors.surface}
          />
          <directionalLight
            position={[-7, 9, -5]}
            intensity={0.35}
            color={colors.surface}
          />

          <MeshScene />

          {heatmapOn
            ? floors
                .filter((f) => selectedFloor === "all" || selectedFloor === f.idx)
                .map((f) => (
                  <HeatmapFloor key={f.idx} floor={f.idx} yLevel={f.y_min} />
                ))
            : null}

          <CameraGizmos editable={editable} />

          {visiblePeople.map((p) => (
            <PersonMarker key={p.track_id} person={p} hideLabel={compact} />
          ))}

          {editable ? <SensorGizmos floorY={floorY} /> : null}

          <CameraRig instant={Boolean(reduced)} />
          <OrbitControls
            makeDefault
            enableDamping={!reduced}
            dampingFactor={0.08}
            minDistance={2}
            maxDistance={90}
          />
          {/* The orientation gizmo is a pointer affordance and just eats space
              on a phone, so it is desktop-only. */}
          {editable && !compact ? (
            <GizmoHelper alignment="bottom-right" margin={[56, 56]}>
              <GizmoViewport
                axisColors={[colors.danger, colors.ok, colors.accent]}
                labelColor={colors.ink}
              />
            </GizmoHelper>
          ) : null}
        </Canvas>
      </div>

      {compact ? null : (
        <>
          <Glass padding="md" className="house__hud house__hud--controls">
            <HouseControls />
          </Glass>
          <Glass padding="md" className="house__hud house__hud--occupancy">
            <HouseOccupancy />
          </Glass>
        </>
      )}

      {modelStatus === "failed" ? (
        <Glass padding="sm" pill className="house__hint">
          <span className="t-caption">
            The house model could not be loaded
            {modelError ? `: ${modelError.slice(0, 90)}` : "."}
          </span>
        </Glass>
      ) : modelStatus === "idle" ? (
        <Glass padding="sm" pill className="house__hint">
          <span className="t-caption">
            {splatOnly
              ? "This home is a Gaussian splat scan. The house view needs a mesh model, so only people and hardware are drawn here — the scan itself is in Spaces."
              : "No 3D model yet — scan your home in Spaces to see it here."}
          </span>
        </Glass>
      ) : compact ? null : (
        <Glass padding="sm" pill className="house__hint">
          <span className="t-caption">
            Drag to orbit, scroll to zoom. Drag a camera or sensor to reposition
            it.
          </span>
        </Glass>
      )}
    </div>
  );

  if (!compact) return <div className="house">{stage}</div>;

  return (
    <div className="house">
      {stage}
      <div className="house__panels">
        <Card title="View">
          <HouseControls />
        </Card>
        <Card title="Right now">
          <HouseOccupancy />
        </Card>
      </div>
    </div>
  );
}

export default House3D;
