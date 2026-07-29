import { FloppyDisk, Crosshair } from "@phosphor-icons/react";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  Badge,
  Button,
  Card,
  Modal,
  Segmented,
  TextField,
  useToast,
} from "../../design/primitives";
import { useAegisStore } from "../../store/useAegisStore";
import { useWorldConfig } from "./useActiveSpace";
import type { CameraSpec, WorldConfig, Zone } from "../../world/types";
import "./spaces.css";

/** Plan viewBox is square; world metres map linearly onto it. */
const VIEW = 480;
const SCALE = 16; // pixels per metre

const w2s = (x: number, z: number): [number, number] => [
  VIEW / 2 + x * SCALE,
  VIEW / 2 + z * SCALE,
];

const s2w = (sx: number, sz: number): [number, number] => [
  (sx - VIEW / 2) / SCALE,
  (sz - VIEW / 2) / SCALE,
];

function eventToSvg(
  svg: SVGSVGElement,
  e: { clientX: number; clientY: number },
): [number, number] {
  const pt = svg.createSVGPoint();
  pt.x = e.clientX;
  pt.y = e.clientY;
  const ctm = svg.getScreenCTM();
  if (!ctm) return [0, 0];
  const p = pt.matrixTransform(ctm.inverse());
  return [p.x, p.y];
}

const round1 = (n: number) => Math.round(n * 10) / 10;

/**
 * Top-down plan for the active home: drag room corners, move and aim cameras,
 * then save. Everything edits a local draft so a half-finished change is never
 * broadcast to the running pipelines.
 */
export function PlanEditor() {
  const { toast } = useToast();
  const storeWorld = useWorldConfig();
  const setWorldConfig = useAegisStore((s) => s.setWorldConfig);

  // The editor works on a local draft so a half-finished shape is never
  // broadcast. `null` means "no local edits yet" — the live config shows
  // through until the first change.
  const [draft, setDraft] = useState<WorldConfig | null>(null);
  const [floorOverride, setFloorOverride] = useState<number | null>(null);
  const [selectedCamera, setSelectedCamera] = useState<string | null>(null);
  const [selectedZone, setSelectedZone] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const [saving, setSaving] = useState(false);
  const [calibrating, setCalibrating] = useState<CameraSpec | null>(null);

  const world = draft ?? storeWorld;
  const floor = floorOverride ?? world?.floors[0]?.idx ?? 0;

  const camera = useMemo(
    () => world?.cameras.find((c) => c.cam_id === selectedCamera) ?? null,
    [world, selectedCamera],
  );

  if (!world) {
    return (
      <Card>
        <p className="t-body spaces__muted">Loading the plan for this home…</p>
      </Card>
    );
  }

  /** Start from the live config the first time something is edited. */
  const base = (current: WorldConfig | null): WorldConfig | null =>
    current ?? (storeWorld ? structuredClone(storeWorld) : null);

  const patchCamera = (id: string, patch: Partial<CameraSpec>) => {
    setDraft((d) => {
      const next = base(d);
      if (!next) return d;
      return {
        ...next,
        cameras: next.cameras.map((c) =>
          c.cam_id === id ? { ...c, ...patch } : c,
        ),
      };
    });
    setDirty(true);
  };

  const patchZone = (id: string, polygon: number[][]) => {
    setDraft((d) => {
      const next = base(d);
      if (!next) return d;
      return {
        ...next,
        zones: next.zones.map((z) => (z.id === id ? { ...z, polygon } : z)),
      };
    });
    setDirty(true);
  };

  const save = async () => {
    setSaving(true);
    try {
      const res = await fetch("/api/world/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(world),
      });
      if (!res.ok) throw new Error(`Request failed (${res.status})`);
      setWorldConfig(world);
      setDraft(null);
      setDirty(false);
      toast({ title: "Plan saved", tone: "success" });
    } catch (e) {
      toast({
        title: "Could not save the plan",
        body: e instanceof Error ? e.message : undefined,
        tone: "danger",
      });
    } finally {
      setSaving(false);
    }
  };

  const zones = world.zones.filter((z) => z.floor === floor);
  const cameras = world.cameras.filter((c) => c.floor === floor);

  return (
    <div className="plan">
      <div className="plan__bar">
        {world.floors.length > 1 ? (
          <Segmented
            ariaLabel="Which floor to edit"
            options={world.floors.map((f) => ({
              value: String(f.idx),
              label: f.name,
            }))}
            value={String(floor)}
            onChange={(v) => {
              setFloorOverride(Number(v));
              setSelectedCamera(null);
              setSelectedZone(null);
            }}
          />
        ) : (
          <span className="t-caption spaces__muted">
            {world.floors[0]?.name ?? "Ground floor"}
          </span>
        )}
        <span className="plan__spacer" />
        {camera ? (
          <Button
            size="sm"
            variant="secondary"
            icon={<Crosshair size={16} />}
            onClick={() => setCalibrating(camera)}
          >
            Calibrate camera
          </Button>
        ) : null}
        {dirty || saving ? (
          <Button
            size="sm"
            variant="primary"
            icon={<FloppyDisk size={16} />}
            loading={saving}
            onClick={save}
          >
            Save plan
          </Button>
        ) : (
          <span className="t-caption spaces__muted">No unsaved changes</span>
        )}
      </div>

      <div className="plan__body">
        <PlanCanvas
          zones={zones}
          cameras={cameras}
          selectedZone={selectedZone}
          selectedCamera={selectedCamera}
          onSelectZone={setSelectedZone}
          onSelectCamera={setSelectedCamera}
          onZoneChange={patchZone}
          onCameraChange={patchCamera}
        />

        <Card className="plan__inspector">
          {camera ? (
            <CameraInspector camera={camera} onChange={patchCamera} />
          ) : selectedZone ? (
            <ZoneInspector
              zone={world.zones.find((z) => z.id === selectedZone) ?? null}
            />
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: "var(--s-2)" }}>
              <p className="t-title-3">Nothing selected</p>
              <p className="t-caption spaces__muted">
                Select a camera to move, aim or calibrate it. Select a room to
                reshape it — drag a corner to move it, or double-click an edge
                to add one.
              </p>
            </div>
          )}
        </Card>
      </div>

      {calibrating ? (
        <CalibrateDialog
          camera={calibrating}
          onClose={() => setCalibrating(null)}
          onCalibrated={() => {
            // Pull the server's refined anchor back in and drop local edits so
            // the solved position is what the editor shows.
            fetch("/api/world/config")
              .then((r) => r.json() as Promise<WorldConfig>)
              .then((cfg) => {
                setWorldConfig(cfg);
                setDraft(null);
                setDirty(false);
              })
              .catch(() => {
                /* the solve still succeeded; the next broadcast catches up */
              });
          }}
        />
      ) : null}
    </div>
  );
}

// ── Canvas ───────────────────────────────────────────────────────────────

function PlanCanvas({
  zones,
  cameras,
  selectedZone,
  selectedCamera,
  onSelectZone,
  onSelectCamera,
  onZoneChange,
  onCameraChange,
}: {
  zones: Zone[];
  cameras: CameraSpec[];
  selectedZone: string | null;
  selectedCamera: string | null;
  onSelectZone: (id: string | null) => void;
  onSelectCamera: (id: string | null) => void;
  onZoneChange: (id: string, polygon: number[][]) => void;
  onCameraChange: (id: string, patch: Partial<CameraSpec>) => void;
}) {
  const svgRef = useRef<SVGSVGElement>(null);
  const grid = Array.from({ length: 13 }, (_, i) => i * (VIEW / 12));

  return (
    <svg
      ref={svgRef}
      className="plan__svg"
      viewBox={`0 0 ${VIEW} ${VIEW}`}
      preserveAspectRatio="xMidYMid meet"
      role="application"
      aria-label="Floor plan editor"
      onClick={() => {
        onSelectCamera(null);
        onSelectZone(null);
      }}
    >
      {grid.map((p) => (
        <line
          key={`x${p}`}
          x1={p}
          y1={0}
          x2={p}
          y2={VIEW}
          className="plan__grid"
        />
      ))}
      {grid.map((p) => (
        <line
          key={`y${p}`}
          x1={0}
          y1={p}
          x2={VIEW}
          y2={p}
          className="plan__grid"
        />
      ))}

      {zones.map((zone) => (
        <ZoneShape
          key={zone.id}
          zone={zone}
          selected={selectedZone === zone.id}
          svgRef={svgRef}
          onSelect={() => onSelectZone(zone.id)}
          onChange={(polygon) => onZoneChange(zone.id, polygon)}
        />
      ))}

      {cameras.map((cam) => (
        <CameraShape
          key={cam.cam_id}
          camera={cam}
          selected={selectedCamera === cam.cam_id}
          svgRef={svgRef}
          onSelect={() => onSelectCamera(cam.cam_id)}
          onChange={(patch) => onCameraChange(cam.cam_id, patch)}
        />
      ))}

      {zones.length === 0 && cameras.length === 0 ? (
        <text x={VIEW / 2} y={VIEW / 2} className="plan__empty" textAnchor="middle">
          No rooms or cameras on this floor yet
        </text>
      ) : null}
    </svg>
  );
}

function ZoneShape({
  zone,
  selected,
  svgRef,
  onSelect,
  onChange,
}: {
  zone: Zone;
  selected: boolean;
  svgRef: React.RefObject<SVGSVGElement>;
  onSelect: () => void;
  onChange: (polygon: number[][]) => void;
}) {
  const dragIndex = useRef<number | null>(null);
  const points = zone.polygon.map(([x, z]) => w2s(x, z));
  const attr = points.map(([sx, sy]) => `${sx},${sy}`).join(" ");
  const centroid = points.reduce(
    (acc, [x, y]) => [acc[0] + x / points.length, acc[1] + y / points.length],
    [0, 0],
  );

  const move = (e: React.PointerEvent) => {
    if (dragIndex.current == null || !svgRef.current) return;
    const [sx, sy] = eventToSvg(svgRef.current, e);
    const [wx, wz] = s2w(sx, sy);
    onChange(
      zone.polygon.map((p, i) =>
        i === dragIndex.current ? [round1(wx), round1(wz)] : p,
      ),
    );
  };

  const insertOnEdge = (i: number) => (e: React.MouseEvent) => {
    e.stopPropagation();
    if (!svgRef.current) return;
    const [sx, sy] = eventToSvg(svgRef.current, e);
    const [wx, wz] = s2w(sx, sy);
    const next = [...zone.polygon];
    next.splice(i + 1, 0, [round1(wx), round1(wz)]);
    onChange(next);
  };

  return (
    <g onPointerMove={move} onPointerUp={() => (dragIndex.current = null)}>
      <polygon
        points={attr}
        className={[
          "plan__zone",
          selected ? "plan__zone--selected" : "",
          zone.is_exterior ? "plan__zone--exterior" : "",
        ]
          .filter(Boolean)
          .join(" ")}
        onClick={(e) => {
          e.stopPropagation();
          onSelect();
        }}
      />
      {selected
        ? points.map(([sx, sy], i) => {
            const [nx, ny] = points[(i + 1) % points.length];
            return (
              <line
                key={`edge${i}`}
                x1={sx}
                y1={sy}
                x2={nx}
                y2={ny}
                stroke="transparent"
                strokeWidth={10}
                onDoubleClick={insertOnEdge(i)}
              />
            );
          })
        : null}
      {selected
        ? points.map(([sx, sy], i) => (
            <circle
              key={`vertex${i}`}
              cx={sx}
              cy={sy}
              r={5}
              className="plan__vertex"
              onPointerDown={(e) => {
                e.stopPropagation();
                onSelect();
                dragIndex.current = i;
                (e.target as Element).setPointerCapture(e.pointerId);
              }}
            />
          ))
        : null}
      <text
        x={centroid[0]}
        y={centroid[1]}
        className="plan__zone-label"
        textAnchor="middle"
      >
        {zone.name}
      </text>
    </g>
  );
}

function CameraShape({
  camera,
  selected,
  svgRef,
  onSelect,
  onChange,
}: {
  camera: CameraSpec;
  selected: boolean;
  svgRef: React.RefObject<SVGSVGElement>;
  onSelect: () => void;
  onChange: (patch: Partial<CameraSpec>) => void;
}) {
  const mode = useRef<"move" | "aim" | null>(null);
  const [x, , z] = camera.world_position;
  const [sx, sy] = w2s(x, z);
  const yaw = camera.world_rotation_euler_deg[1] ?? 0;
  const yawRad = (yaw * Math.PI) / 180;
  const handleLength = 26;
  const hx = sx + Math.sin(yawRad) * handleLength;
  const hy = sy + Math.cos(yawRad) * handleLength;

  const half = ((camera.fov_h * Math.PI) / 180) / 2;
  const coneLength = 46;
  const c1x = sx + Math.sin(yawRad - half) * coneLength;
  const c1y = sy + Math.cos(yawRad - half) * coneLength;
  const c2x = sx + Math.sin(yawRad + half) * coneLength;
  const c2y = sy + Math.cos(yawRad + half) * coneLength;

  // Inline arrows in the JSX rather than a handler factory: a factory would be
  // invoked during render, which is not allowed to touch a ref.
  const begin = (e: React.PointerEvent, next: "move" | "aim") => {
    e.stopPropagation();
    onSelect();
    mode.current = next;
    (e.target as Element).setPointerCapture(e.pointerId);
  };

  const move = (e: React.PointerEvent) => {
    if (!mode.current || !svgRef.current) return;
    const [px, py] = eventToSvg(svgRef.current, e);
    if (mode.current === "move") {
      const [wx, wz] = s2w(px, py);
      onChange({
        world_position: [round1(wx), camera.world_position[1], round1(wz)],
      });
    } else {
      const angle = Math.atan2(px - sx, py - sy);
      onChange({
        world_rotation_euler_deg: [
          camera.world_rotation_euler_deg[0] ?? 0,
          Math.round((angle * 180) / Math.PI),
          camera.world_rotation_euler_deg[2] ?? 0,
        ],
      });
    }
  };

  return (
    <g onPointerMove={move} onPointerUp={() => (mode.current = null)}>
      <polygon
        points={`${sx},${sy} ${c1x},${c1y} ${c2x},${c2y}`}
        className="plan__cone"
      />
      <line x1={sx} y1={sy} x2={hx} y2={hy} className="plan__aim" />
      <circle
        cx={hx}
        cy={hy}
        r={5}
        className="plan__aim-handle"
        onPointerDown={(e) => begin(e, "aim")}
      />
      <circle
        cx={sx}
        cy={sy}
        r={selected ? 8 : 6}
        className={selected ? "plan__camera plan__camera--selected" : "plan__camera"}
        onPointerDown={(e) => begin(e, "move")}
        onClick={(e) => {
          e.stopPropagation();
          onSelect();
        }}
      />
      <text x={sx + 11} y={sy + 4} className="plan__camera-label">
        {camera.name || camera.cam_id}
      </text>
    </g>
  );
}

// ── Inspectors ───────────────────────────────────────────────────────────

function CameraInspector({
  camera,
  onChange,
}: {
  camera: CameraSpec;
  onChange: (id: string, patch: Partial<CameraSpec>) => void;
}) {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "var(--s-3)" }}>
      <div>
        <p className="t-title-3">{camera.name || camera.cam_id}</p>
        <p className="t-caption spaces__muted">{camera.source}</p>
      </div>
      <div className="plan__fields">
        {(["X", "Y", "Z"] as const).map((axis, i) => (
          <TextField
            key={axis}
            label={`Position ${axis} (m)`}
            type="number"
            step={0.1}
            value={camera.world_position[i] ?? 0}
            onChange={(e) => {
              const position = [...camera.world_position];
              position[i] = Number.parseFloat(e.target.value) || 0;
              onChange(camera.cam_id, { world_position: position });
            }}
          />
        ))}
        <TextField
          label="Yaw (degrees)"
          type="number"
          value={camera.world_rotation_euler_deg[1] ?? 0}
          onChange={(e) =>
            onChange(camera.cam_id, {
              world_rotation_euler_deg: [
                camera.world_rotation_euler_deg[0] ?? 0,
                Number.parseFloat(e.target.value) || 0,
                camera.world_rotation_euler_deg[2] ?? 0,
              ],
            })
          }
        />
        <TextField
          label="Horizontal field of view (degrees)"
          type="number"
          value={camera.fov_h}
          onChange={(e) =>
            onChange(camera.cam_id, {
              fov_h: Number.parseFloat(e.target.value) || 60,
            })
          }
        />
        <TextField
          label="Room"
          value={camera.zone}
          onChange={(e) => onChange(camera.cam_id, { zone: e.target.value })}
        />
      </div>
    </div>
  );
}

function ZoneInspector({ zone }: { zone: Zone | null }) {
  if (!zone) return null;
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "var(--s-2)" }}>
      <div className="dossier__badges">
        <p className="t-title-3">{zone.name}</p>
        {zone.is_exterior ? <Badge tone="neutral">Outside</Badge> : null}
      </div>
      <p className="t-caption spaces__muted">
        {zone.polygon.length} corners. Drag one to move it, or double-click an
        edge to add another. Save to apply the shape to the running pipelines.
      </p>
    </div>
  );
}

// ── Calibration ──────────────────────────────────────────────────────────

interface Corner {
  x: number;
  y: number;
}

/**
 * Solve a camera's real-world anchor by mapping four points on a known floor
 * rectangle. Assumes a flat ground plane, which the dialog says out loud.
 */
function CalibrateDialog({
  camera,
  onClose,
  onCalibrated,
}: {
  camera: CameraSpec;
  onClose: () => void;
  onCalibrated: () => void;
}) {
  const [width, height] = camera.resolution;
  const [corners, setCorners] = useState<Corner[]>([
    { x: width * 0.3, y: height * 0.4 },
    { x: width * 0.7, y: height * 0.4 },
    { x: width * 0.8, y: height * 0.8 },
    { x: width * 0.2, y: height * 0.8 },
  ]);
  const [rectWidth, setRectWidth] = useState(2);
  const [rectDepth, setRectDepth] = useState(2);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  const dragIndex = useRef<number | null>(null);
  const stageRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const timer = window.setInterval(() => setTick((t) => t + 1), 700);
    return () => window.clearInterval(timer);
  }, []);

  const toImage = (clientX: number, clientY: number): Corner => {
    const el = stageRef.current;
    if (!el) return { x: 0, y: 0 };
    const rect = el.getBoundingClientRect();
    return {
      x: ((clientX - rect.left) / rect.width) * width,
      y: ((clientY - rect.top) / rect.height) * height,
    };
  };

  const solve = async () => {
    setBusy(true);
    setResult(null);
    const [cx, , cz] = camera.world_position;
    const destination = [
      [cx - rectWidth / 2, cz + rectDepth / 2],
      [cx + rectWidth / 2, cz + rectDepth / 2],
      [cx + rectWidth / 2, cz - rectDepth / 2],
      [cx - rectWidth / 2, cz - rectDepth / 2],
    ];
    try {
      const res = await fetch(`/api/world/calibrate/${camera.cam_id}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          src_corners: corners.map((c) => [c.x, c.y]),
          dst_corners: destination,
          resolution: camera.resolution,
          fov_h: camera.fov_h,
          zone: camera.zone,
        }),
      });
      if (!res.ok) throw new Error(`Request failed (${res.status})`);
      const body = (await res.json()) as {
        anchor: { pos: number[]; fov_deg: number };
      };
      setResult(
        `Anchor set to [${body.anchor.pos
          .map((n) => n.toFixed(2))
          .join(", ")}] with a ${body.anchor.fov_deg.toFixed(0)}° field of view.`,
      );
      onCalibrated();
    } catch (e) {
      setResult(
        e instanceof Error ? `Solve failed: ${e.message}` : "Solve failed.",
      );
    } finally {
      setBusy(false);
    }
  };

  return (
    <Modal
      open
      onClose={onClose}
      title={`Calibrate ${camera.name || camera.cam_id}`}
      description="Drag the four markers onto a rectangle you can measure on the floor, then enter its real size."
      footer={
        <>
          <Button variant="ghost" onClick={onClose}>
            Close
          </Button>
          <Button variant="primary" loading={busy} onClick={solve}>
            Solve
          </Button>
        </>
      }
    >
      <div style={{ display: "flex", flexDirection: "column", gap: "var(--s-4)" }}>
        <div
          ref={stageRef}
          className="calibrate__stage"
          onPointerMove={(e) => {
            if (dragIndex.current == null) return;
            const point = toImage(e.clientX, e.clientY);
            setCorners((prev) =>
              prev.map((p, i) => (i === dragIndex.current ? point : p)),
            );
          }}
          onPointerUp={() => (dragIndex.current = null)}
        >
          <img
            src={`/api/snapshots/${camera.cam_id}.jpg?s=${tick}`}
            alt={`Live view from ${camera.name || camera.cam_id}`}
            draggable={false}
          />
          <svg viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none">
            <polygon
              points={corners.map((c) => `${c.x},${c.y}`).join(" ")}
              className="calibrate__quad"
            />
            {corners.map((c, i) => (
              <circle
                key={i}
                cx={c.x}
                cy={c.y}
                r={10}
                className="calibrate__corner"
                onPointerDown={(e) => {
                  dragIndex.current = i;
                  (e.target as Element).setPointerCapture(e.pointerId);
                }}
              />
            ))}
          </svg>
        </div>

        <div className="plan__fields">
          <TextField
            label="Rectangle width (m)"
            type="number"
            step={0.1}
            value={rectWidth}
            onChange={(e) => setRectWidth(Number.parseFloat(e.target.value) || 0)}
          />
          <TextField
            label="Rectangle depth (m)"
            type="number"
            step={0.1}
            value={rectDepth}
            onChange={(e) => setRectDepth(Number.parseFloat(e.target.value) || 0)}
          />
        </div>

        {result ? <p className="t-caption">{result}</p> : null}

        <p className="t-caption spaces__muted">
          This assumes a flat floor. A steeply pitched camera may still need its
          rotation nudged by hand afterwards.
        </p>
      </div>
    </Modal>
  );
}

export default PlanEditor;
