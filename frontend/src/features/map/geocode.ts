/**
 * Address search against OpenStreetMap's Nominatim.
 *
 * Nominatim's usage policy caps us at one request per second, so every call —
 * forward or reverse, from any component — queues through one process-wide
 * scheduler. Callers debounce on top of that.
 *
 * The policy also asks for an identifying `User-Agent`. Browsers forbid
 * scripts from setting `User-Agent` or `Referer`, so the request carries the
 * origin the browser sends automatically (we keep the default referrer policy
 * rather than suppressing it) and asks for English results via the documented
 * `accept-language` query parameter — `Accept-Language` is likewise a
 * forbidden header name for fetch.
 */

const NOMINATIM = "https://nominatim.openstreetmap.org";
const MIN_INTERVAL_MS = 1100;

/** Earliest wall-clock time the next request may go out. */
let nextSlotAt = 0;

export type GeocodeFailure = "rate-limit" | "network" | "bad-response";

export class GeocodeError extends Error {
  readonly kind: GeocodeFailure;

  constructor(kind: GeocodeFailure, message: string) {
    super(message);
    this.name = "GeocodeError";
    this.kind = kind;
  }
}

export interface GeocodeResult {
  id: string;
  /** Full display name, e.g. "12 Elm Street, Portland, Oregon, USA". */
  label: string;
  /** The first line, used as the headline in the results list. */
  primary: string;
  /** The rest, used as the second line. */
  secondary: string;
  lat: number;
  lon: number;
}

interface NominatimPlace {
  place_id?: number;
  osm_id?: number;
  lat?: string;
  lon?: string;
  display_name?: string;
}

function delay(ms: number, signal?: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException("Aborted", "AbortError"));
      return;
    }
    const timer = window.setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      window.clearTimeout(timer);
      reject(new DOMException("Aborted", "AbortError"));
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

/** Wait for this request's turn in the ≤1 req/s queue. */
async function takeSlot(signal?: AbortSignal): Promise<void> {
  const now = Date.now();
  const runAt = Math.max(now, nextSlotAt);
  nextSlotAt = runAt + MIN_INTERVAL_MS;
  if (runAt > now) await delay(runAt - now, signal);
}

async function call(path: string, signal?: AbortSignal): Promise<unknown> {
  await takeSlot(signal);
  let res: Response;
  try {
    res = await fetch(`${NOMINATIM}${path}`, {
      signal,
      // Send our origin so Nominatim can identify the caller; scripts are not
      // allowed to set User-Agent or Referer explicitly.
      referrerPolicy: "strict-origin-when-cross-origin",
      headers: { Accept: "application/json" },
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    throw new GeocodeError(
      "network",
      "Could not reach OpenStreetMap. Check this machine's internet connection.",
    );
  }

  if (res.status === 429 || res.status === 403) {
    throw new GeocodeError(
      "rate-limit",
      "OpenStreetMap is rate limiting this search. Wait a few seconds and try again.",
    );
  }
  if (!res.ok) {
    throw new GeocodeError(
      "bad-response",
      `OpenStreetMap search failed (HTTP ${res.status}).`,
    );
  }

  try {
    return (await res.json()) as unknown;
  } catch {
    throw new GeocodeError(
      "bad-response",
      "OpenStreetMap returned something this page could not read.",
    );
  }
}

function splitLabel(label: string): { primary: string; secondary: string } {
  const parts = label.split(",").map((p) => p.trim());
  if (parts.length <= 1) return { primary: label, secondary: "" };
  return { primary: parts[0], secondary: parts.slice(1).join(", ") };
}

function toResult(place: NominatimPlace, index: number): GeocodeResult | null {
  const lat = Number(place.lat);
  const lon = Number(place.lon);
  const label = place.display_name ?? "";
  if (!Number.isFinite(lat) || !Number.isFinite(lon) || !label) return null;
  return {
    id: String(place.place_id ?? place.osm_id ?? `${lat},${lon},${index}`),
    label,
    ...splitLabel(label),
    lat,
    lon,
  };
}

/** Search for an address. Returns at most five candidates, best first. */
export async function geocode(
  query: string,
  signal?: AbortSignal,
): Promise<GeocodeResult[]> {
  const q = query.trim();
  if (q.length < 3) return [];
  const params = new URLSearchParams({
    format: "jsonv2",
    q,
    limit: "5",
    addressdetails: "1",
    "accept-language": "en",
  });
  const data = await call(`/search?${params.toString()}`, signal);
  if (!Array.isArray(data)) {
    throw new GeocodeError("bad-response", "OpenStreetMap sent an unexpected reply.");
  }
  return data
    .map((place, i) => toResult(place as NominatimPlace, i))
    .filter((r): r is GeocodeResult => r !== null);
}

/** The address at a point, used after the pin is dragged. */
export async function reverseGeocode(
  lat: number,
  lon: number,
  signal?: AbortSignal,
): Promise<string | null> {
  const params = new URLSearchParams({
    format: "jsonv2",
    lat: lat.toFixed(6),
    lon: lon.toFixed(6),
    zoom: "18",
    addressdetails: "1",
    "accept-language": "en",
  });
  const data = await call(`/reverse?${params.toString()}`, signal);
  const place = data as NominatimPlace;
  return typeof place.display_name === "string" ? place.display_name : null;
}

/** Six decimal places is roughly 0.1 m — more precision would be a lie. */
export function formatCoords(lat: number, lon: number): string {
  return `${lat.toFixed(6)}, ${lon.toFixed(6)}`;
}
