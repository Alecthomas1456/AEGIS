/**
 * Reading and writing `/api/settings`.
 *
 * The rules that matter here: only changed keys are sent, writes are coalesced
 * so dragging a slider does not fire twenty requests, the UI updates
 * optimistically but is corrected by whatever the backend echoes back, and a
 * failure says why instead of quietly reverting.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { apiPost, errorMessage } from "../auth/api";
import { apiGet } from "../auth/api";
import type { RuntimeConfig, SettingsResponse } from "./types";

const FLUSH_DELAY_MS = 400;

export type SaveState =
  | { kind: "idle" }
  | { kind: "saving" }
  | { kind: "saved"; at: number }
  | { kind: "error"; message: string };

export interface UseSettingsResult {
  runtime: RuntimeConfig | null;
  loading: boolean;
  /** Why the initial load failed. Null when it worked. */
  error: string | null;
  save: SaveState;
  /** Queue a change. Coalesced and sent after a short pause. */
  patch: (changes: Partial<RuntimeConfig>) => void;
  /** Send anything queued right now. */
  flush: () => void;
  reload: () => void;
}

export function useSettings(): UseSettingsResult {
  const [runtime, setRuntime] = useState<RuntimeConfig | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [save, setSave] = useState<SaveState>({ kind: "idle" });
  const [reloadKey, setReloadKey] = useState(0);

  const pending = useRef<Partial<RuntimeConfig>>({});
  const timer = useRef<number | null>(null);
  const mounted = useRef(true);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();

    void (async () => {
      try {
        const res = await apiGet<SettingsResponse>(
          "/api/settings",
          controller.signal,
        );
        if (cancelled) return;
        setRuntime(res.runtime);
        setError(null);
      } catch (err) {
        if (cancelled || (err instanceof DOMException && err.name === "AbortError")) {
          return;
        }
        setError(errorMessage(err));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [reloadKey]);

  const send = useCallback(async () => {
    const body = pending.current;
    pending.current = {};
    if (Object.keys(body).length === 0) return;
    if (mounted.current) setSave({ kind: "saving" });
    try {
      const res = await apiPost<{ ok: boolean; runtime: RuntimeConfig }>(
        "/api/settings",
        body,
      );
      if (!mounted.current) return;
      if (res.runtime) setRuntime(res.runtime);
      setSave({ kind: "saved", at: Date.now() });
    } catch (err) {
      if (!mounted.current) return;
      setSave({ kind: "error", message: errorMessage(err) });
    }
  }, []);

  const flush = useCallback(() => {
    if (timer.current !== null) {
      window.clearTimeout(timer.current);
      timer.current = null;
    }
    void send();
  }, [send]);

  const patch = useCallback(
    (changes: Partial<RuntimeConfig>) => {
      setRuntime((prev) => (prev ? { ...prev, ...changes } : prev));
      pending.current = { ...pending.current, ...changes };
      if (timer.current !== null) window.clearTimeout(timer.current);
      timer.current = window.setTimeout(() => {
        timer.current = null;
        void send();
      }, FLUSH_DELAY_MS);
    },
    [send],
  );

  const reload = useCallback(() => {
    setLoading(true);
    setReloadKey((n) => n + 1);
  }, []);

  // Unmounting with a change still queued would silently drop it.
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      if (timer.current !== null) window.clearTimeout(timer.current);
      void send();
    };
  }, [send]);

  return { runtime, loading, error, save, patch, flush, reload };
}

export default useSettings;
