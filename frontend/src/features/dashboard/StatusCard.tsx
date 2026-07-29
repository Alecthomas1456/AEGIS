import { Card } from "../../design/primitives";
import type { IncidentKind, IncidentMsg } from "../../types/messages";
import {
  SEVERITY_COLOR,
  SEVERITY_LABEL,
  kindLabel,
  worstSeverity,
} from "../shared/incident";
import { formatRelative } from "../shared/time";
import "./dashboard.css";

/** How a group of open incidents of one kind reads as a sentence. */
function phraseFor(kind: IncidentKind, count: number): string {
  const plural = count !== 1;
  switch (kind) {
    case "unknown_person":
      return plural ? `${count} unrecognised people` : "1 unrecognised person";
    case "masked_person":
      return plural
        ? `${count} people with covered faces`
        : "Someone with their face covered";
    case "watchlist":
      return plural ? `${count} watchlist matches` : "Someone on the watchlist";
    case "loitering":
      return plural ? `${count} people loitering` : "Someone loitering";
    case "perimeter":
      return plural
        ? `${count} movements on the perimeter`
        : "Movement on the perimeter";
    case "forced_entry":
      return "Possible forced entry";
    case "weapon":
      return "A weapon was seen";
    case "fall":
      return plural ? `${count} possible falls` : "Someone may have fallen";
    case "vehicle":
      return plural ? `${count} vehicles seen` : "A vehicle was seen";
    case "occupancy_anomaly":
      return "Someone is in the house";
    case "audio_alarm":
      return "An alarm sounded";
    case "person_detected":
      return plural ? `${count} people seen` : "Someone was seen";
    default:
      return plural
        ? `${count} ${kindLabel(kind).toLowerCase()} incidents`
        : kindLabel(kind);
  }
}

export interface StatusCardProps {
  openIncidents: IncidentMsg[];
  /** People the cameras can see right now. */
  peopleOnCamera: number;
  camerasRunning: number;
  now: number;
  /** The backend could not be reached on the last try. */
  offline: boolean;
}

/**
 * The one sentence that matters, in the largest type on the page, coloured by
 * the worst thing currently open.
 */
export function StatusCard({
  openIncidents,
  peopleOnCamera,
  camerasRunning,
  now,
  offline,
}: StatusCardProps) {
  if (offline) {
    return (
      <Card padding="lg" className="status status--offline">
        <p className="t-caption status__eyebrow">Status</p>
        <p className="t-display status__line">AEGIS is not responding</p>
        <p className="t-body status__sub">
          The console cannot reach the backend, so nothing on this page is
          live.
        </p>
      </Card>
    );
  }

  const worst = worstSeverity(openIncidents);
  const newest = openIncidents[0] ?? null;

  const kinds = new Set(openIncidents.map((i) => i.kind));
  let line: string;
  if (openIncidents.length === 0) {
    line = "All clear";
  } else if (kinds.size === 1 && newest) {
    line = phraseFor(newest.kind, openIncidents.length);
  } else {
    line = `${openIncidents.length} open incidents`;
  }

  const sub =
    openIncidents.length === 0
      ? peopleOnCamera > 0
        ? `${peopleOnCamera} ${peopleOnCamera === 1 ? "person" : "people"} on camera, all accounted for. ${camerasRunning} ${camerasRunning === 1 ? "camera is" : "cameras are"} watching.`
        : `Nothing open. ${camerasRunning} ${camerasRunning === 1 ? "camera is" : "cameras are"} watching.`
      : `${worst ? SEVERITY_LABEL[worst] : "Unknown"} severity · newest ${
          newest ? formatRelative(newest.ts, now) : "unknown"
        }${newest?.camera_id ? ` on ${newest.camera_id}` : ""}`;

  return (
    <Card padding="lg" className="status">
      <p className="t-caption status__eyebrow">Status</p>
      <p
        className="t-display status__line"
        style={{ color: worst ? SEVERITY_COLOR[worst] : "var(--text)" }}
      >
        {line}
      </p>
      <p className="t-body status__sub">{sub}</p>
    </Card>
  );
}

export default StatusCard;
