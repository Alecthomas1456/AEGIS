import { formatRelative } from "../shared/time";
import type { PersonListItem, PersonStatus } from "./api";

/**
 * Backend-generated placeholder names all start with this. They are an id, not
 * a name, so the UI never shows them raw.
 */
const PLACEHOLDER_PREFIX = "UNKNOWN_";

/** A stable, short, human-quotable handle for someone with no real name. */
export function shortId(personId: string): string {
  const tail = personId.replace(/[^a-zA-Z0-9]/g, "").slice(-4);
  return tail ? tail.toUpperCase() : personId.slice(0, 4).toUpperCase();
}

export function isPlaceholderName(name: string): boolean {
  return name.startsWith(PLACEHOLDER_PREFIX);
}

/** What to print as the person's name. Never a raw `UNKNOWN_…` token. */
export function displayName(person: {
  id: string;
  name: string;
}): string {
  return isPlaceholderName(person.name)
    ? `Unrecognised ${shortId(person.id)}`
    : person.name;
}

export const STATUS_LABEL: Record<PersonStatus, string> = {
  known: "Known",
  unknown: "Unrecognised",
  repeat_unknown: "Seen before, unnamed",
  watchlist: "Watchlist",
};

export type Tone = "neutral" | "accent" | "ok" | "warn" | "danger" | "violet";

export const STATUS_TONE: Record<PersonStatus, Tone> = {
  known: "ok",
  unknown: "neutral",
  repeat_unknown: "warn",
  watchlist: "danger",
};

/** Absolute date + time, e.g. "12 Mar, 14:05". */
export function formatDateTime(ts: number | null | undefined): string {
  if (!ts) return "Never";
  return new Date(ts * 1000).toLocaleString([], {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/**
 * Relative time. Delegates to the shared formatter so "last seen" reads the
 * same here as it does on the dashboard and in the incident feed.
 */
export function timeAgo(ts: number | null | undefined): string {
  if (!ts) return "Never seen";
  return formatRelative(ts, Date.now() / 1000);
}

/** Seconds → "3 minutes" / "1.4 hours". Never false precision. */
export function formatDuration(seconds: number): string {
  if (seconds < 90) return `${Math.round(seconds)} seconds`;
  const minutes = seconds / 60;
  if (minutes < 60) {
    const m = Math.round(minutes);
    return `${m} minute${m === 1 ? "" : "s"}`;
  }
  return `${(minutes / 60).toFixed(1)} hours`;
}

/** "based on 3 sightings" — always attached to a derived number. */
export function samplesNote(count: number, noun = "sighting"): string {
  return `Based on ${count} ${noun}${count === 1 ? "" : "s"}`;
}

/**
 * The curated clothing swatches from `backend/intel/colors.py`. The backend
 * stores the resolved *name*, so this is the matching hex for that name — not
 * an invented colour.
 */
export const CLOTHING_SWATCH: Record<string, string> = {
  black: "#1A1A1C",
  grey: "#8A8F94",
  white: "#F2F3F4",
  navy: "#1F2E52",
  blue: "#2F6FD0",
  green: "#2E7D4F",
  red: "#C0392B",
  orange: "#E07B24",
  yellow: "#E8C531",
  brown: "#6B4A2F",
  tan: "#C2A276",
  purple: "#6B4C9A",
  pink: "#E48AA8",
};

export function swatchFor(colorName: string | null | undefined): string | null {
  if (!colorName) return null;
  return CLOTHING_SWATCH[colorName.toLowerCase()] ?? null;
}

/** Matches a person against the grid's status filter. */
export function matchesFilter(
  person: PersonListItem,
  filter: string,
  household: ReadonlySet<string>,
): boolean {
  switch (filter) {
    case "known":
      return person.status === "known" && !household.has(person.id);
    case "household":
      return household.has(person.id);
    case "unrecognised":
      return person.status === "unknown" || person.status === "repeat_unknown";
    case "watchlist":
      return person.status === "watchlist";
    default:
      return true;
  }
}
