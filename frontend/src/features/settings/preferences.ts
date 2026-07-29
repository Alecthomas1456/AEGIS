/**
 * Your name and where the house is.
 *
 * These four values have no home in `backend/runtime.py::RuntimeConfig`, and
 * `RuntimeConfig.update` drops any key it does not already have. So we post
 * them anyway — if a later backend adds the fields this starts persisting
 * server-side with no frontend change — and check the runtime that comes back
 * to find out which happened. When the backend dropped them we keep them in
 * this browser and say so, rather than pretending they were saved.
 */
import { apiPost } from "../auth/api";
import type { RuntimeConfig, SettingsResponse } from "./types";

/** Where a preference actually ended up. */
export type PrefStorage = "backend" | "browser";

export interface HomePreferences {
  /** What AEGIS calls you. Empty when never set. */
  name: string;
  /** Postal address as chosen in the map picker. Empty when never set. */
  address: string;
  lat: number | null;
  lon: number | null;
}

export const EMPTY_PREFERENCES: HomePreferences = {
  name: "",
  address: "",
  lat: null,
  lon: null,
};

const LOCAL_KEY = "aegis.preferences.v1";

const BACKEND_KEY = {
  name: "user_name",
  address: "home_address",
  lat: "home_lat",
  lon: "home_lon",
} as const;

type RuntimeLike = RuntimeConfig & Partial<Record<string, unknown>>;

function readLocal(): Partial<HomePreferences> {
  try {
    const raw = localStorage.getItem(LOCAL_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as Partial<HomePreferences>;
    return typeof parsed === "object" && parsed !== null ? parsed : {};
  } catch {
    return {};
  }
}

function writeLocal(next: HomePreferences): void {
  try {
    localStorage.setItem(LOCAL_KEY, JSON.stringify(next));
  } catch {
    // Private browsing with storage denied. The values stay in memory for
    // this session; nothing else we can honestly do.
  }
}

function str(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

function num(value: unknown): number | null {
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() !== "") {
    const parsed = Number(value);
    if (Number.isFinite(parsed)) return parsed;
  }
  return null;
}

/** Merge what the backend knows with what this browser remembers. */
export function preferencesFrom(runtime: RuntimeConfig | null): {
  prefs: HomePreferences;
  storage: PrefStorage;
} {
  const rt = (runtime ?? {}) as RuntimeLike;
  const backend: Partial<HomePreferences> = {
    name: str(rt[BACKEND_KEY.name]) ?? undefined,
    address: str(rt[BACKEND_KEY.address]) ?? undefined,
    lat: num(rt[BACKEND_KEY.lat]),
    lon: num(rt[BACKEND_KEY.lon]),
  };
  const backendKnows =
    runtime !== null && Object.prototype.hasOwnProperty.call(rt, BACKEND_KEY.address);

  const local = readLocal();
  return {
    storage: backendKnows ? "backend" : "browser",
    prefs: {
      name: backend.name ?? local.name ?? "",
      address: backend.address ?? local.address ?? "",
      lat: backend.lat ?? local.lat ?? null,
      lon: backend.lon ?? local.lon ?? null,
    },
  };
}

/** Read without touching the network — used before settings has loaded. */
export function cachedPreferences(): HomePreferences {
  const local = readLocal();
  return { ...EMPTY_PREFERENCES, ...local };
}

/**
 * Save a partial update. Resolves with where it landed so the caller can tell
 * the user the truth.
 */
export async function savePreferences(
  patch: Partial<HomePreferences>,
): Promise<{ prefs: HomePreferences; storage: PrefStorage }> {
  const merged: HomePreferences = { ...cachedPreferences(), ...patch };

  const body: Record<string, unknown> = {};
  if (patch.name !== undefined) body[BACKEND_KEY.name] = patch.name;
  if (patch.address !== undefined) body[BACKEND_KEY.address] = patch.address;
  if (patch.lat !== undefined) body[BACKEND_KEY.lat] = patch.lat;
  if (patch.lon !== undefined) body[BACKEND_KEY.lon] = patch.lon;

  let storage: PrefStorage;
  try {
    const res = await apiPost<Pick<SettingsResponse, "runtime"> & { ok: boolean }>(
      "/api/settings",
      body,
    );
    const rt = (res.runtime ?? {}) as RuntimeLike;
    storage = Object.prototype.hasOwnProperty.call(rt, BACKEND_KEY.address)
      ? "backend"
      : "browser";
  } catch {
    // The backend is down or refused. Keeping the value locally is still
    // better than losing what the user typed; the caller surfaces the state.
    storage = "browser";
  }

  writeLocal(merged);
  return { prefs: merged, storage };
}

/** One sentence explaining where these values live, for the UI to render. */
export const BROWSER_STORAGE_NOTE =
  "Saved in this browser. The backend has no field for it yet, so it will not follow you to another device.";
