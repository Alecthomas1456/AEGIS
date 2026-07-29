import {
  ArrowsOutCardinal,
  Info,
  Plus,
  Trash,
  WarningCircle,
  WifiHigh,
} from "@phosphor-icons/react";
import { motion, useReducedMotion } from "motion/react";
import { useCallback, useEffect, useMemo, useState } from "react";
import { fadeRise, maybe, stagger } from "../../design/motion";
import {
  Badge,
  Button,
  Card,
  Empty,
  Select,
  Skeleton,
  useToast,
} from "../../design/primitives";
import { useAegisStore } from "../../store/useAegisStore";
import {
  del,
  fetchCalibration,
  formatUptime,
  getJson,
  post,
  postForm,
  type Calibration,
  type DiscoveredBoard,
  type PeopleSnapshot,
  type SensorNode,
} from "./api";
import "./signals.css";

const POLL_MS = 2000;

const SCENARIOS = [
  { value: "auto", label: "Auto — a lively cycle" },
  { value: "empty", label: "Empty room" },
  { value: "sit", label: "One person sitting" },
  { value: "walk", label: "One person walking" },
  { value: "two", label: "Two people" },
  { value: "transient", label: "Transient disturbance" },
];

const ROLES = [
  { value: "presence", label: "Presence" },
  { value: "anchor", label: "Anchor" },
  { value: "vitals", label: "Vitals" },
];

/**
 * WiFi sensing: the nodes, what each room reads, and how far along the layer's
 * automatic self-calibration is.
 *
 * Anything a `mocksensor://` node reports is simulated, and every place that
 * shows one says so — an unlabelled simulated reading would be a lie about the
 * state of the house.
 */
export function SignalsTab() {
  const reduced = useReducedMotion();
  const { toast } = useToast();
  const liveFrames = useAegisStore((s) => s.sensorFrames);

  const [nodes, setNodes] = useState<SensorNode[] | null>(null);
  const [people, setPeople] = useState<PeopleSnapshot | null>(null);
  const [calibration, setCalibration] = useState<Calibration | null>(null);
  const [calibrationError, setCalibrationError] = useState<string | null>(null);
  const [discovered, setDiscovered] = useState<DiscoveredBoard[]>([]);
  const [dismissed, setDismissed] = useState<ReadonlySet<number>>(new Set());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Every update lands in a promise callback, so a slow endpoint never blocks
  // the others and none of them re-render the page synchronously.
  const load = useCallback(() => {
    getJson<SensorNode[]>("/api/sensors")
      .then((rows) => {
        setNodes(rows);
        setError(null);
      })
      .catch((e: unknown) => {
        setNodes((prev) => prev ?? []);
        setError(e instanceof Error ? e.message : "Could not reach the sensors");
      });

    getJson<PeopleSnapshot>("/api/sensors/people")
      .then(setPeople)
      .catch(() => setPeople(null));

    fetchCalibration()
      .then((c) => {
        setCalibration(c);
        setCalibrationError(null);
      })
      .catch((e: unknown) => {
        setCalibration(null);
        setCalibrationError(
          e instanceof Error ? e.message : "Calibration status is unavailable",
        );
      });

    getJson<DiscoveredBoard[]>("/api/sensors/discovered")
      .then((found) => setDiscovered(Array.isArray(found) ? found : []))
      .catch(() => setDiscovered([]));
  }, []);

  useEffect(() => {
    const timer = window.setInterval(load, POLL_MS);
    load();
    return () => window.clearInterval(timer);
  }, [load]);

  const act = async (label: string, run: () => Promise<unknown>) => {
    setBusy(true);
    try {
      await run();
      load();
    } catch (e) {
      toast({
        title: label,
        body: e instanceof Error ? e.message : undefined,
        tone: "danger",
      });
    } finally {
      setBusy(false);
    }
  };

  const online = (nodes ?? []).filter((n) => n.online).length;
  const simulated = (nodes ?? []).filter((n) => n.is_mock).length;
  const unplaced = (nodes ?? []).filter((n) => n.online && n.unplaced);
  const occupiedRooms = (people?.rooms ?? []).filter((r) => r.count > 0);

  const roomFor = useMemo(() => {
    const map = new Map<string, (typeof occupiedRooms)[number]>();
    for (const room of people?.rooms ?? []) map.set(room.room, room);
    return map;
  }, [people]);

  const triangulationLive = Boolean(
    calibration && !calibration.legacy && calibration.rti.geometry_known &&
      calibration.rti.links_total > 0,
  );

  return (
    <div className="signals">
      <div className="signals__toolbar">
        <Button
          variant="secondary"
          icon={<Plus size={16} />}
          disabled={busy}
          onClick={() =>
            act("Could not add a simulated node", () =>
              post("/api/sensors/add", { name: "Simulated node", role: "presence" }),
            )
          }
        >
          Add a simulated node
        </Button>
        {triangulationLive ? (
          <Button
            variant="secondary"
            icon={<ArrowsOutCardinal size={16} />}
            disabled={busy}
            onClick={() =>
              act("Could not auto-place the nodes", () =>
                post("/api/sensors/rti/autoposition"),
              )
            }
          >
            Auto-place nodes
          </Button>
        ) : null}
        <span className="signals__toolbar-spacer" />
        <span className="signals__summary t-caption">
          {nodes ? `${nodes.length} node${nodes.length === 1 ? "" : "s"} · ${online} online` : "Loading nodes"}
        </span>
      </div>

      {error ? (
        <Notice tone="warn" title="The sensor service is not responding">
          {error}
        </Notice>
      ) : null}

      {simulated > 0 ? (
        <Notice
          tone="warn"
          title={`${simulated} simulated node${simulated === 1 ? "" : "s"} in this view`}
        >
          Simulated nodes generate readings locally. Nothing they report reflects
          what is actually happening in your home.
        </Notice>
      ) : null}

      {unplaced.length > 0 ? (
        <Notice
          title={`Place ${unplaced.length === 1 ? "one node" : `${unplaced.length} nodes`} in the house view`}
        >
          {unplaced.map((n) => n.name || n.node_id).join(", ")}{" "}
          {unplaced.length === 1 ? "is" : "are"} still at the origin. AEGIS uses
          the distance between placed nodes to work out where someone is, so
          until they are dragged into position everyone reads as centre of the
          house.
        </Notice>
      ) : null}

      {discovered
        .filter((b) => !dismissed.has(b.ruview_node_id))
        .map((board) => (
          <div key={board.ruview_node_id} className="signals__notice">
            <span style={{ color: "var(--ok)", marginTop: 1 }}>
              <WifiHigh size={18} aria-hidden="true" />
            </span>
            <div className="signals__notice-body">
              <p className="t-label">A board is broadcasting but not added</p>
              <p className="t-caption signals__muted">
                A flashed board at {board.ip || "an address on your network"} is
                already streaming
                {board.present ? " and currently detects presence" : ""}. Add it
                without re-plugging or re-flashing.
              </p>
            </div>
            <div className="signals__notice-actions">
              <Button
                variant="primary"
                size="sm"
                disabled={busy}
                onClick={() =>
                  act("Could not add that board", () =>
                    post("/api/sensors/adopt", {
                      ruview_node_id: board.ruview_node_id,
                      name: `WiFi node ${board.ruview_node_id}`,
                    }),
                  )
                }
              >
                Add it
              </Button>
              <Button
                variant="ghost"
                size="sm"
                onClick={() =>
                  setDismissed((prev) => {
                    const next = new Set(prev);
                    next.add(board.ruview_node_id);
                    return next;
                  })
                }
              >
                Not now
              </Button>
            </div>
          </div>
        ))}

      <Card
        title="Rooms"
        action={
          people ? (
            <span className="t-caption signals__muted tabular">
              {people.approx && people.total > 0 ? "~" : ""}
              {people.total} in the house
            </span>
          ) : null
        }
      >
        {!people ? (
          <Skeleton height={64} />
        ) : occupiedRooms.length === 0 ? (
          <p className="t-body signals__muted">
            No room is reading as occupied right now.
          </p>
        ) : (
          <>
            <div className="rooms">
              {occupiedRooms.map((room) => (
                <div key={`${room.floor}:${room.room}`} className="room">
                  <span className="room__count t-title-2">
                    {room.approx ? "~" : ""}
                    {room.count}
                  </span>
                  <span className="t-label">{room.room}</span>
                  <span className="room__sub t-caption">
                    {room.motion === "active" ? "Moving" : "Still"}
                    {room.people.some((p) => p.breathing_bpm != null)
                      ? ` · ${room.people
                          .map((p) => p.breathing_bpm)
                          .filter((b): b is number => b != null)
                          .map((b) => Math.round(b))
                          .join(", ")} breaths per minute`
                      : ""}
                  </span>
                </div>
              ))}
            </div>
            {people.approx ? (
              <p
                className="t-caption signals__muted"
                style={{ marginTop: "var(--s-3)" }}
              >
                Counts marked with a tilde are best-effort estimates from
                distinct heartbeats, not an exact headcount.
              </p>
            ) : null}
          </>
        )}
      </Card>

      <CalibrationCard
        calibration={calibration}
        error={calibrationError}
        hasNodes={(nodes?.length ?? 0) > 0}
      />

      {nodes === null ? (
        <div className="signals__grid" aria-busy="true">
          {Array.from({ length: 3 }, (_, i) => (
            <Card key={i}>
              <Skeleton height={120} />
            </Card>
          ))}
        </div>
      ) : nodes.length === 0 ? (
        <Card padding="none">
          <Empty
            icon={<WifiHigh size={22} />}
            title="No WiFi sensors yet"
            description="These nodes read the tiny distortions a body makes in ordinary WiFi, so they detect presence, movement and breathing through walls with no camera in the room. A node is a small ESP32-S3 board — about 10 to 15 US dollars each, and two or three cover a typical floor. Flash one with the sensing firmware, put it on your WiFi, and it shows up here on its own."
            action={
              <Button
                variant="primary"
                disabled={busy}
                onClick={() =>
                  act("Could not add a simulated node", () =>
                    post("/api/sensors/add", {
                      name: "Simulated node",
                      role: "presence",
                    }),
                  )
                }
              >
                Add a simulated node to try it
              </Button>
            }
          />
        </Card>
      ) : (
        <motion.div
          className="signals__grid"
          initial={reduced ? false : "initial"}
          animate="animate"
          variants={{
            animate: { transition: { staggerChildren: reduced ? 0 : stagger } },
          }}
        >
          {nodes.map((node) => (
            <motion.div key={node.node_id} variants={maybe(fadeRise, reduced)}>
              <NodeCard
                node={node}
                live={liveFrames[node.node_id] ?? null}
                room={roomFor.get(node.room || node.name || node.node_id) ?? null}
                busy={busy}
                onRename={(name) =>
                  act("Could not rename that node", () =>
                    postForm(`/api/sensors/${node.node_id}/edit`, { name }),
                  )
                }
                onRole={(role) =>
                  act("Could not change the node role", () =>
                    postForm(`/api/sensors/${node.node_id}/edit`, { role }),
                  )
                }
                onScenario={(scenario) =>
                  act("Could not change the simulation", () =>
                    post(`/api/sensors/${node.node_id}/scenario`, { scenario }),
                  )
                }
                onToggle={() =>
                  act("Could not start or stop that node", () =>
                    post(`/api/sensors/${node.node_id}/toggle`),
                  )
                }
                onResetBaseline={() =>
                  act("Could not reset the baseline", () =>
                    post(`/api/sensors/${node.node_id}/calibrate`),
                  )
                }
                onRemove={() =>
                  act("Could not remove that node", () =>
                    del(`/api/sensors/${node.node_id}`),
                  )
                }
              />
            </motion.div>
          ))}
        </motion.div>
      )}
    </div>
  );
}

// ── Pieces ───────────────────────────────────────────────────────────────

function Notice({
  title,
  tone = "neutral",
  children,
}: {
  title: string;
  tone?: "neutral" | "warn";
  children: React.ReactNode;
}) {
  const Icon = tone === "warn" ? WarningCircle : Info;
  return (
    <div
      className={
        tone === "warn"
          ? "signals__notice signals__notice--warn"
          : "signals__notice"
      }
    >
      <span
        style={{
          color: tone === "warn" ? "var(--warn)" : "var(--text-3)",
          marginTop: 1,
        }}
      >
        <Icon size={18} aria-hidden="true" />
      </span>
      <div className="signals__notice-body">
        <p className="t-label">{title}</p>
        <p className="t-caption signals__muted">{children}</p>
      </div>
    </div>
  );
}

function CalibrationCard({
  calibration,
  error,
  hasNodes,
}: {
  calibration: Calibration | null;
  error: string | null;
  hasNodes: boolean;
}) {
  return (
    <Card
      title="Learning your house"
      action={
        calibration ? (
          <Badge tone={calibration.ready ? "ok" : "accent"} dot>
            {calibration.ready ? "Calibrated" : `${calibration.overall_pct}%`}
          </Badge>
        ) : null
      }
    >
      {error ? (
        <p className="t-body signals__muted">
          Calibration status is unavailable: {error}
        </p>
      ) : !calibration ? (
        <Skeleton height={44} />
      ) : (
        <>
          <div className="progress">
            <div
              className="progress__fill"
              style={{ width: `${Math.max(2, calibration.overall_pct)}%` }}
              role="progressbar"
              aria-valuenow={calibration.overall_pct}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-label="Self-calibration progress"
            />
          </div>
          <p
            className="t-caption signals__muted"
            style={{ marginTop: "var(--s-2)" }}
          >
            {calibration.eta_hint}
          </p>

          {calibration.blocking.length > 0 ? (
            <div className="blocking">
              <p className="t-label">What is still needed</p>
              {calibration.blocking.map((item) => (
                <p key={item} className="blocking__item t-caption">
                  <span className="blocking__icon">
                    <WarningCircle size={14} aria-hidden="true" />
                  </span>
                  {item}
                </p>
              ))}
            </div>
          ) : hasNodes && !calibration.ready ? (
            <p
              className="t-caption signals__muted"
              style={{ marginTop: "var(--s-2)" }}
            >
              Nothing is blocking — there is no calibration step to run.
            </p>
          ) : null}

          {calibration.legacy ? (
            <p
              className="t-caption signals__muted"
              style={{ marginTop: "var(--s-3)" }}
            >
              This backend only reports the older learning summary, so per-node
              and per-link detail is not available.
            </p>
          ) : null}
        </>
      )}
    </Card>
  );
}

interface LiveFrame {
  breathing_bpm?: number | null;
  heart_bpm?: number | null;
  motion?: string;
}

function NodeCard({
  node,
  live,
  room,
  busy,
  onRename,
  onRole,
  onScenario,
  onToggle,
  onResetBaseline,
  onRemove,
}: {
  node: SensorNode;
  live: LiveFrame | null;
  room: { count: number; approx: boolean; motion: string } | null;
  busy: boolean;
  onRename: (name: string) => void;
  onRole: (role: string) => void;
  onScenario: (scenario: string) => void;
  onToggle: () => void;
  onResetBaseline: () => void;
  onRemove: () => void;
}) {
  const count = room?.count ?? 0;
  const occupied = count > 0;
  const motion = room?.motion ?? node.motion;
  const breathing = live?.breathing_bpm ?? node.breathing_bpm;
  const heart = live?.heart_bpm ?? node.heart_bpm;
  const hasReadings = occupied || breathing != null || node.streaming;

  const state = !node.online
    ? "Connecting"
    : !hasReadings
      ? "Settling in"
      : occupied
        ? motion === "active"
          ? "Movement"
          : "Someone present"
        : "Clear";

  const stateDetail = !node.online
    ? "Not reaching AEGIS. Check power and that it is on your 2.4 GHz network."
    : !hasReadings
      ? "Connected, waiting for its first clean readings."
      : occupied
        ? `${room?.approx ? "About " : ""}${count} ${count === 1 ? "person" : "people"} in ${node.room || "this room"}`
        : "Nobody detected in this room.";

  const bars = occupied
    ? Math.max(1, node.signal_bars)
    : node.online
      ? Math.max(1, Math.round((node.sensing_strength || 0) * 4))
      : 0;

  return (
    <Card>
      <div className="node">
        <div className="node__head">
          <div className="node__title">
            <span className="node__name t-title-3">
              {node.name || node.node_id}
            </span>
            <span className="node__room t-caption">
              {/* The room is only worth repeating when it differs from the
                  node's own name, which is usually the room. */}
              {!node.room
                ? "No room set"
                : node.room === (node.name || node.node_id)
                  ? `Floor ${node.floor}`
                  : `${node.room} · floor ${node.floor}`}
            </span>
          </div>
          <div
            style={{
              display: "flex",
              flexDirection: "column",
              alignItems: "flex-end",
              gap: "var(--s-1)",
            }}
          >
            <Badge tone={node.online ? "ok" : "neutral"} dot>
              {node.online ? "Online" : "Offline"}
            </Badge>
            {node.is_mock ? <Badge tone="warn">Simulated</Badge> : null}
          </div>
        </div>

        <div className="node__state">
          <span
            className={
              occupied ? "node__count node__count--occupied" : "node__count"
            }
            aria-hidden="true"
          >
            {occupied ? `${room?.approx ? "~" : ""}${count}` : "0"}
          </span>
          <div className="node__state-text">
            <span className="t-label">{state}</span>
            <span className="t-caption signals__muted">{stateDetail}</span>
            {breathing != null || heart != null ? (
              <span className="node__vitals t-caption">
                {breathing != null
                  ? `${Math.round(breathing)} breaths per minute`
                  : ""}
                {heart != null
                  ? `${breathing != null ? " · " : ""}about ${Math.round(heart)} bpm (rough WiFi estimate)`
                  : ""}
              </span>
            ) : null}
          </div>
          <span
            className="bars"
            role="img"
            aria-label={`Sensing strength ${bars} of 4`}
          >
            {[0, 1, 2, 3].map((i) => (
              <span
                key={i}
                className={i < bars ? "bars__bar bars__bar--on" : "bars__bar"}
                style={{ height: 4 + i * 3 }}
              />
            ))}
          </span>
        </div>

        <NameField
          value={node.name || ""}
          placeholder={node.node_id}
          onSave={onRename}
        />

        <Select
          label="Role"
          value={node.role}
          options={ROLES}
          onChange={(e) => onRole(e.target.value)}
        />

        {node.is_mock ? (
          <Select
            label="What this simulated node pretends to see"
            value={node.scenario || "auto"}
            options={SCENARIOS}
            onChange={(e) => onScenario(e.target.value)}
          />
        ) : null}

        <div className="node__meta t-micro">
          <span>
            {node.fw ? `Firmware ${node.fw}` : `Source ${node.source}`}
          </span>
          {node.uptime_s ? <span>Up {formatUptime(node.uptime_s)}</span> : null}
          {node.ip ? <span>{node.ip}</span> : null}
          {node.needs_update ? (
            <span style={{ color: "var(--warn)" }}>
              Update available ({node.current_fw})
            </span>
          ) : null}
        </div>

        <div className="node__actions">
          <Button size="sm" variant="secondary" disabled={busy} onClick={onToggle}>
            {node.online ? "Stop" : "Start"}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            disabled={busy}
            onClick={onResetBaseline}
            title="Records the current room as its empty baseline"
          >
            Reset baseline
          </Button>
          <Button
            size="sm"
            variant="ghost"
            icon={<Trash size={14} />}
            disabled={busy}
            onClick={onRemove}
          >
            Remove
          </Button>
        </div>
      </div>
    </Card>
  );
}

function NameField({
  value,
  placeholder,
  onSave,
}: {
  value: string;
  placeholder: string;
  onSave: (name: string) => void;
}) {
  // Null until the field is touched, so a name changed elsewhere shows through
  // without an effect syncing prop into state.
  const [draft, setDraft] = useState<string | null>(null);
  const text = draft ?? value;

  return (
    <label style={{ display: "flex", flexDirection: "column", gap: "var(--s-1)" }}>
      <span className="t-label">Name</span>
      <input
        className="input"
        value={text}
        placeholder={placeholder}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={() => {
          const next = text.trim();
          setDraft(null);
          if (next && next !== value) onSave(next);
        }}
        onKeyDown={(e) => {
          if (e.key === "Enter") e.currentTarget.blur();
        }}
      />
    </label>
  );
}

export default SignalsTab;
