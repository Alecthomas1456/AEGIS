/**
 * The single door onto the AEGIS HTTP API.
 *
 * Everything the onboarding, auth, settings and map features fetch goes
 * through here so that three things are true everywhere: the session cookie is
 * sent, a 401 flips the store into "sign in" rather than failing silently, and
 * FastAPI's `detail` becomes a sentence a person can read.
 */
import { useAegisStore } from "../../store/useAegisStore";

/** A failed request. `status` is 0 when the backend could not be reached. */
export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }

  /** True when the call failed because nobody is signed in. */
  get isUnauthorized(): boolean {
    return this.status === 401;
  }

  /** True when the backend is unreachable rather than unhappy. */
  get isOffline(): boolean {
    return this.status === 0;
  }
}

/**
 * Paths that legitimately answer 401 during normal use. A 401 from these must
 * not flip the whole console into the lock screen — the lock screen is what is
 * asking.
 */
const PUBLIC_PATHS = new Set([
  "/api/auth/status",
  "/api/auth/login",
  "/api/auth/bootstrap",
]);

/** FastAPI puts a string here, or a list of validation objects. Read both. */
function readDetail(payload: unknown, status: number): string {
  if (typeof payload === "string" && payload.trim()) return payload;
  if (payload && typeof payload === "object") {
    const detail = (payload as { detail?: unknown }).detail;
    if (typeof detail === "string" && detail.trim()) return detail;
    if (Array.isArray(detail)) {
      const first = detail[0] as { msg?: unknown; loc?: unknown } | undefined;
      if (first && typeof first.msg === "string") {
        const field = Array.isArray(first.loc)
          ? String(first.loc[first.loc.length - 1])
          : "";
        return field ? `${field}: ${first.msg}` : first.msg;
      }
    }
  }
  return `The backend refused that request (HTTP ${status}).`;
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, { credentials: "same-origin", ...init });
  } catch {
    throw new ApiError(
      0,
      "AEGIS is not responding. Check the backend is running on port 8000.",
    );
  }

  if (res.status === 401 && !PUBLIC_PATHS.has(path.split("?")[0])) {
    useAegisStore.getState().setAuthRequired(true);
  }

  const text = await res.text();
  let payload: unknown = null;
  if (text) {
    try {
      payload = JSON.parse(text) as unknown;
    } catch {
      payload = text;
    }
  }

  if (!res.ok) throw new ApiError(res.status, readDetail(payload, res.status));
  return payload as T;
}

const JSON_HEADERS = { "Content-Type": "application/json" };

export function apiGet<T>(path: string, signal?: AbortSignal): Promise<T> {
  return request<T>(path, { method: "GET", signal });
}

export function apiPost<T>(path: string, body?: unknown): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: JSON_HEADERS,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

export function apiPut<T>(path: string, body: unknown): Promise<T> {
  return request<T>(path, {
    method: "PUT",
    headers: JSON_HEADERS,
    body: JSON.stringify(body),
  });
}

export function apiDelete<T>(path: string): Promise<T> {
  return request<T>(path, { method: "DELETE" });
}

/** For the handful of routes that take multipart form data. */
export function apiPostForm<T>(path: string, form: FormData): Promise<T> {
  return request<T>(path, { method: "POST", body: form });
}

/** Turn anything thrown by a fetch into a sentence for the UI. */
export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.message;
  if (err instanceof Error && err.message) return err.message;
  return "Something went wrong.";
}
