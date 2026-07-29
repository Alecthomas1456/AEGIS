/**
 * The REST side of the data layer.
 *
 * The websocket already pushes frames, incidents, mode changes and agent
 * activity into the store — reach for these helpers only for the things it
 * does not push (camera list, scene snapshot, stats, clips).
 *
 * Errors are *returned*, never thrown: a security console that blanks a panel
 * because a fetch rejected is worse than one that says the backend is quiet.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useAegisStore } from "../store/useAegisStore";

export type ApiResult<T> =
  | { ok: true; data: T }
  | { ok: false; error: string; status: number };

/** status 0 means the request never reached the backend. */
const NETWORK_STATUS = 0;
const OFFLINE_MESSAGE = "AEGIS is not responding.";

/**
 * One sentence for a failed load. When the backend is simply unreachable the
 * panel title already says so, so the generic message is not repeated.
 */
export function describeFailure(subject: string, error: string): string {
  const base = `${subject} could not be loaded.`;
  return error === OFFLINE_MESSAGE ? base : `${base} ${error}`;
}

async function readError(res: Response): Promise<string> {
  try {
    const text = await res.text();
    if (!text) return `Request failed (${res.status}).`;
    try {
      const parsed: unknown = JSON.parse(text);
      if (parsed && typeof parsed === "object" && "detail" in parsed) {
        const detail = (parsed as { detail: unknown }).detail;
        if (typeof detail === "string" && detail) return detail;
      }
    } catch {
      // Not JSON — fall through to the raw body.
    }
    return text.slice(0, 300);
  } catch {
    return `Request failed (${res.status}).`;
  }
}

async function request<T>(
  path: string,
  init: RequestInit,
): Promise<ApiResult<T>> {
  try {
    const res = await fetch(path, { credentials: "same-origin", ...init });
    if (res.status === 401) {
      useAegisStore.getState().setAuthRequired(true);
      return { ok: false, error: "Sign in to continue.", status: 401 };
    }
    if (!res.ok) {
      return { ok: false, error: await readError(res), status: res.status };
    }
    if (res.status === 204) return { ok: true, data: undefined as T };
    return { ok: true, data: (await res.json()) as T };
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      return { ok: false, error: "Cancelled.", status: NETWORK_STATUS };
    }
    return { ok: false, error: OFFLINE_MESSAGE, status: NETWORK_STATUS };
  }
}

export function apiGet<T>(path: string, signal?: AbortSignal): Promise<ApiResult<T>> {
  return request<T>(path, { method: "GET", signal });
}

export function apiPost<T>(
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<ApiResult<T>> {
  return request<T>(path, {
    method: "POST",
    signal,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

/** True while the document is in the foreground. */
function isVisible(): boolean {
  return typeof document === "undefined" || document.visibilityState === "visible";
}

/**
 * Run `fn` now and every `intervalMs`, but only while the tab is visible.
 *
 * The interval is re-armed *after* each run finishes, so a slow backend can
 * never queue up overlapping requests. Hiding the tab stops the loop entirely;
 * showing it again runs `fn` immediately so the user never looks at stale data.
 *
 * An `intervalMs` of 0 means "once, on mount" — still visibility-gated.
 */
export function usePolling(
  fn: () => void | Promise<void>,
  intervalMs: number,
  enabled = true,
): void {
  const fnRef = useRef(fn);

  useEffect(() => {
    fnRef.current = fn;
  });

  useEffect(() => {
    if (!enabled) return;

    let cancelled = false;
    let running = false;
    let timer = 0;

    const tick = async () => {
      if (cancelled || running) return;
      if (!isVisible()) return;
      running = true;
      try {
        await fnRef.current();
      } finally {
        running = false;
      }
      if (intervalMs > 0 && !cancelled && isVisible()) {
        timer = window.setTimeout(() => void tick(), intervalMs);
      }
    };

    const onVisibility = () => {
      window.clearTimeout(timer);
      if (isVisible()) void tick();
    };

    void tick();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [intervalMs, enabled]);
}

export interface Resource<T> {
  data: T | null;
  /** Present only when the last attempt failed. */
  error: string | null;
  /** True until the first attempt settles — drive skeletons from this. */
  loading: boolean;
  reload: () => void;
}

/**
 * A polled GET with the three states every panel needs: loading, loaded and
 * failed. Keeps the last good value on a later failure so a blip does not
 * empty the screen.
 */
export function useResource<T>(
  path: string,
  intervalMs = 0,
  enabled = true,
): Resource<T> {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const load = useCallback(async () => {
    const res = await apiGet<T>(path);
    if (res.ok) {
      setData(res.data);
      setError(null);
    } else {
      setError(res.error);
    }
    setLoading(false);
  }, [path]);

  // One code path for both the first fetch and every refresh after it.
  usePolling(load, intervalMs, enabled);

  const reload = useCallback(() => {
    void load();
  }, [load]);

  return { data, error, loading, reload };
}
