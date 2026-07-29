import { CaretRight } from "@phosphor-icons/react";
import { Badge } from "../../design/primitives";
import type { IncidentMsg } from "../../types/messages";
import {
  SEVERITY_COLOR,
  STATUS_LABEL,
  STATUS_TONE,
  kindLabel,
  withoutEmoji,
} from "../shared/incident";
import { formatRelative } from "../shared/time";
import "./incidents.css";

export interface IncidentRowProps {
  incident: IncidentMsg;
  /** Current time in epoch seconds, so a whole list agrees on "4 min ago". */
  now: number;
  onOpen: (incident: IncidentMsg) => void;
  /** `compact` drops the status badge — for the dashboard's short feed. */
  variant?: "compact" | "full";
}

/** One incident as a row. Used by the dashboard feed and the full list. */
export function IncidentRow({
  incident,
  now,
  onOpen,
  variant = "full",
}: IncidentRowProps) {
  const title = withoutEmoji(incident.title) || kindLabel(incident.kind);
  const where = [incident.camera_id, incident.zone]
    .filter((v): v is string => Boolean(v) && v !== "Unknown")
    .join(" · ");

  return (
    <button
      type="button"
      className={`inc-row inc-row--${variant}`}
      onClick={() => onOpen(incident)}
      aria-label={`${title}, ${incident.severity} severity, ${formatRelative(incident.ts, now)}. Open details.`}
    >
      <span
        className="inc-row__dot"
        style={{ background: SEVERITY_COLOR[incident.severity] }}
        aria-hidden="true"
      />

      <span className="inc-row__text">
        <span className="inc-row__title t-label">{title}</span>
        <span className="inc-row__meta t-caption">
          {kindLabel(incident.kind)}
          {where ? ` · ${where}` : ""} · {formatRelative(incident.ts, now)}
        </span>
      </span>

      {variant === "full" ? (
        <Badge tone={STATUS_TONE[incident.status]}>
          {STATUS_LABEL[incident.status]}
        </Badge>
      ) : null}

      <CaretRight size={14} className="inc-row__chevron" aria-hidden="true" />
    </button>
  );
}

export default IncidentRow;
