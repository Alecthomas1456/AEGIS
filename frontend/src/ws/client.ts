/**
 * The live connection to AEGIS.
 *
 * One socket (`/ws/stream`) carries everything: frames, events, incidents,
 * sensor data, mode changes and agent activity. The v1 `/ws/brain` and
 * `/ws/chat` sockets are gone with the local LLM.
 */
import { useAegisStore } from "../store/useAegisStore";
import type { WsMessage } from "../types/messages";

const BASE_DELAY_MS = 800;
const MAX_DELAY_MS = 20_000;

type Handler = (msg: WsMessage) => void;

/** Auth failure closes with 4401 — that means "sign in", not "retry harder". */
const CLOSE_UNAUTHORIZED = 4401;

class Channel {
  private ws: WebSocket | null = null;
  private attempt = 0;
  private timer: number | null = null;
  private closed = false;

  constructor(
    private readonly path: string,
    private readonly onMessage: Handler,
    private readonly onOpen?: () => void,
    private readonly onClose?: (unauthorized: boolean) => void,
  ) {
    this.connect();
  }

  private url(): string {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    return `${proto}//${location.host}${this.path}`;
  }

  private connect(): void {
    if (this.closed) return;
    try {
      this.ws = new WebSocket(this.url());
    } catch {
      this.scheduleReconnect(false);
      return;
    }

    this.ws.onopen = () => {
      this.attempt = 0;
      this.onOpen?.();
    };

    this.ws.onmessage = (ev) => {
      try {
        this.onMessage(JSON.parse(ev.data) as WsMessage);
      } catch {
        // A single malformed frame must not tear down the socket.
        console.warn("[aegis] dropped an unparseable message");
      }
    };

    this.ws.onclose = (ev) => {
      const unauthorized = ev.code === CLOSE_UNAUTHORIZED;
      this.onClose?.(unauthorized);
      this.scheduleReconnect(unauthorized);
    };

    // onerror always precedes onclose; letting close drive reconnection keeps
    // one path rather than two racing ones.
    this.ws.onerror = () => this.ws?.close();
  }

  private scheduleReconnect(unauthorized: boolean): void {
    if (this.closed) return;
    if (unauthorized) {
      // Reconnecting in a tight loop against an auth wall achieves nothing and
      // buries the real problem. Wait for a sign-in, then restartAegisClients().
      return;
    }
    this.attempt += 1;
    // Exponential backoff with jitter. v1 retried on a flat 1.5s forever,
    // which hammered a backend that was down or restarting.
    const capped = Math.min(BASE_DELAY_MS * 2 ** (this.attempt - 1), MAX_DELAY_MS);
    const delay = capped * (0.7 + Math.random() * 0.6);
    this.timer = window.setTimeout(() => this.connect(), delay);
  }

  close(): void {
    this.closed = true;
    if (this.timer !== null) window.clearTimeout(this.timer);
    this.ws?.close();
    this.ws = null;
  }
}

let stream: Channel | null = null;
let pruneTimer: number | null = null;

/** Open the live connection. Safe to call twice (StrictMode double-mounts). */
export function startAegisClients(): void {
  if (stream) return;

  const ingest = (msg: WsMessage) => useAegisStore.getState().ingest(msg);
  const setConnected = (v: boolean) => useAegisStore.getState().setWsConnected(v);

  stream = new Channel(
    "/ws/stream",
    ingest,
    () => setConnected(true),
    (unauthorized) => {
      setConnected(false);
      if (unauthorized) useAegisStore.getState().setAuthRequired(true);
    },
  );

  void bootstrapState();

  // Persons whose camera has gone quiet are dropped from the live scene, so
  // the UI cannot show a ghost standing in an empty room.
  pruneTimer = window.setInterval(() => {
    useAegisStore.getState().pruneStale(Date.now() / 1000);
  }, 1000);
}

export function stopAegisClients(): void {
  stream?.close();
  stream = null;
  if (pruneTimer !== null) window.clearInterval(pruneTimer);
  pruneTimer = null;
}

/** Reconnect after signing in. */
export function restartAegisClients(): void {
  stopAegisClients();
  useAegisStore.getState().setAuthRequired(false);
  startAegisClients();
}

/** Initial state the socket does not replay on connect. */
export async function bootstrapState(): Promise<void> {
  const store = useAegisStore.getState();
  const load = async <T,>(path: string): Promise<T | null> => {
    try {
      const r = await fetch(path, { credentials: "same-origin" });
      if (r.status === 401) {
        store.setAuthRequired(true);
        return null;
      }
      if (!r.ok) return null;
      return (await r.json()) as T;
    } catch {
      return null;
    }
  };

  const [world, spaces, mode, incidents, agent] = await Promise.all([
    // GET returns the WorldConfig itself, not a `{config: …}` envelope — the
    // envelope is only used by the `world_config` websocket message. Reading
    // `.config` here left the store's worldConfig null on every cold load,
    // which silently emptied the floor selector, gizmos and heatmap floors.
    load<Record<string, unknown>>("/api/world/config"),
    // The API field is `active_id` (see backend/schemas.py SpacesMsg). Reading
    // `active_space_id` here left the store's activeSpaceId permanently null,
    // which is why the House and Spaces views needed a fallback fetch.
    load<{ spaces: unknown[]; active_id: string | null; needs_setup: boolean }>(
      "/api/spaces",
    ),
    load<Record<string, unknown>>("/api/mode"),
    load<{ incidents: unknown[]; open_count: number }>(
      "/api/incidents?status=open&limit=50",
    ),
    load<Record<string, unknown>>("/api/agent"),
  ]);

  if (world?.floors) store.setWorldConfig(world as never);
  if (spaces) {
    store.setSpacesState(spaces.spaces as never, spaces.active_id, spaces.needs_setup);
  }
  if (mode) store.setMode(mode as never);
  if (incidents) store.setIncidents(incidents.incidents as never);
  if (agent) store.setAgentStatus(agent as never);
}
