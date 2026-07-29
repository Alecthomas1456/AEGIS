/**
 * Incident vocabulary: how a severity, kind or status is coloured, ordered and
 * named in the interface. One place, so the dashboard, the feed and the detail
 * sheet can never disagree about what "high" looks like.
 */
import type { BadgeTone } from "../../design/primitives";
import type {
  IncidentKind,
  IncidentMsg,
  IncidentStatus,
  Severity,
} from "../../types/messages";

/** Least to most serious. Index doubles as the comparison rank. */
export const SEVERITIES: readonly Severity[] = [
  "info",
  "low",
  "medium",
  "high",
  "critical",
] as const;

export function severityRank(severity: Severity): number {
  const i = SEVERITIES.indexOf(severity);
  return i < 0 ? 0 : i;
}

export const SEVERITY_LABEL: Record<Severity, string> = {
  info: "Info",
  low: "Low",
  medium: "Medium",
  high: "High",
  critical: "Critical",
};

/** Badge tone. Colour carries the data state, nothing else. */
export const SEVERITY_TONE: Record<Severity, BadgeTone> = {
  info: "neutral",
  low: "accent",
  medium: "warn",
  high: "danger",
  critical: "danger",
};

/** A colour token for dots, rules and big status type. */
export const SEVERITY_COLOR: Record<Severity, string> = {
  info: "var(--text-3)",
  low: "var(--accent)",
  medium: "var(--warn)",
  high: "var(--danger)",
  critical: "var(--danger)",
};

export const STATUS_LABEL: Record<IncidentStatus, string> = {
  open: "Open",
  acknowledged: "Acknowledged",
  resolved: "Resolved",
  dismissed: "Dismissed",
};

export const STATUS_TONE: Record<IncidentStatus, BadgeTone> = {
  open: "warn",
  acknowledged: "accent",
  resolved: "ok",
  dismissed: "neutral",
};

const KIND_LABEL: Record<IncidentKind, string> = {
  person_detected: "Person seen",
  unknown_person: "Unrecognised person",
  masked_person: "Face covered",
  watchlist: "Watchlist match",
  loitering: "Loitering",
  perimeter: "Perimeter",
  forced_entry: "Forced entry",
  weapon: "Weapon",
  vehicle: "Vehicle",
  fall: "Fall",
  occupancy_anomaly: "Unexpected occupancy",
  audio_alarm: "Alarm sound",
  manual: "Raised by hand",
  agent: "Raised by the agent",
};

export function kindLabel(kind: IncidentKind | string): string {
  const known = KIND_LABEL[kind as IncidentKind];
  if (known) return known;
  // An unrecognised kind is still readable: "forced_entry" → "Forced entry".
  const words = String(kind).replace(/[_-]+/g, " ").trim();
  return words ? words[0].toUpperCase() + words.slice(1) : "Incident";
}

/**
 * Strip emoji from backend-authored strings. The design system uses icons, not
 * pictographs, and some incident titles still arrive with a leading glyph. The
 * words themselves are never altered.
 */
export function withoutEmoji(text: string): string {
  return text
    .replace(/[\p{Extended_Pictographic}️‍]/gu, "")
    .replace(/\s{2,}/g, " ")
    .trim();
}

/** The most serious severity in a list, or null if the list is empty. */
export function worstSeverity(incidents: IncidentMsg[]): Severity | null {
  let worst: Severity | null = null;
  for (const inc of incidents) {
    if (worst === null || severityRank(inc.severity) > severityRank(worst)) {
      worst = inc.severity;
    }
  }
  return worst;
}

/** Open and acknowledged both still need someone; resolved and dismissed do not. */
export function isLive(incident: IncidentMsg): boolean {
  return incident.status === "open" || incident.status === "acknowledged";
}
