/**
 * Session state for the browser: is a passcode set, and are we signed in.
 *
 * Backed by `/api/auth/status`, `/api/auth/login` and `/api/auth/logout`. The
 * passcode itself is never held here beyond the call that submits it.
 */
import { useCallback, useEffect, useState } from "react";
import { apiGet, apiPost, errorMessage } from "./api";

export interface AuthPrincipal {
  kind: string;
  name: string;
}

export interface AuthStatus {
  /** A household passcode has been set. A security property, nothing more. */
  configured: boolean;
  /** No passcode yet. Do NOT use this to decide whether setup is finished —
   *  the passcode step is skippable, and treating it as "setup unfinished"
   *  trapped anyone who skipped it in the setup flow forever. */
  setup_required: boolean;
  /** The user has been through setup and left it. This is the signal that
   *  decides whether to show onboarding. Persisted server-side so finishing
   *  setup on a laptop does not make it reappear on a phone. */
  setup_completed: boolean;
  authenticated: boolean;
  principal: AuthPrincipal | null;
}

export interface UseAuthResult {
  status: AuthStatus | null;
  loading: boolean;
  /** Why the last status read or sign-in failed, in plain words. */
  error: string | null;
  login: (passcode: string) => Promise<AuthStatus>;
  logout: () => Promise<void>;
  /** Re-read `/api/auth/status`. Resolves with the fresh status. */
  refresh: () => Promise<AuthStatus | null>;
}

const STATUS_PATH = "/api/auth/status";

export function useAuth(): UseAuthResult {
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  // Bumped only by the mount read; `refresh` fetches directly.
  const [reloadKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();

    void (async () => {
      try {
        const next = await apiGet<AuthStatus>(STATUS_PATH, controller.signal);
        if (cancelled) return;
        setStatus(next);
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

  /**
   * Re-read `/api/auth/status`. Called from event handlers, never from an
   * effect — the mount read above is the effect's job.
   */
  const refresh = useCallback(async (): Promise<AuthStatus | null> => {
    setLoading(true);
    try {
      const next = await apiGet<AuthStatus>(STATUS_PATH);
      setStatus(next);
      setError(null);
      return next;
    } catch (err) {
      setError(errorMessage(err));
      return null;
    } finally {
      setLoading(false);
    }
  }, []);

  const login = useCallback(async (passcode: string): Promise<AuthStatus> => {
    await apiPost<{ ok: boolean }>("/api/auth/login", { passcode });
    const next = await apiGet<AuthStatus>(STATUS_PATH);
    setStatus(next);
    setError(null);
    return next;
  }, []);

  const logout = useCallback(async (): Promise<void> => {
    await apiPost<{ ok: boolean }>("/api/auth/logout");
    const next = await apiGet<AuthStatus>(STATUS_PATH);
    setStatus(next);
  }, []);

  return { status, loading, error, login, logout, refresh };
}

export default useAuth;
