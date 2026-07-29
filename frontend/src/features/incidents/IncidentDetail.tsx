import { Check, FilmSlate, Prohibit, ShieldCheck } from "@phosphor-icons/react";
import { useEffect, useState } from "react";
import {
  Badge,
  Button,
  Sheet,
  TextArea,
  TextField,
} from "../../design/primitives";
import { apiGet } from "../../hooks/useApi";
import { useIncidentActions } from "../../hooks/useIncidents";
import type { IncidentMsg } from "../../types/messages";
import {
  SEVERITY_LABEL,
  SEVERITY_TONE,
  STATUS_LABEL,
  STATUS_TONE,
  kindLabel,
  withoutEmoji,
} from "../shared/incident";
import { formatAbsolute, formatRelative, useNow } from "../shared/time";
import "./incidents.css";

interface ClipFrame {
  index: number;
  url: string;
}

/**
 * Turn a stored evidence path into something the browser can fetch.
 * Captures are served per person; clip frames are static files.
 */
export function evidenceUrl(path: string): string {
  if (/^https?:\/\//.test(path) || path.startsWith("/")) return path;
  const clean = path.replace(/^\.?\//, "");
  if (clean.startsWith("clips/")) return `/${clean}`;
  const parts = clean.replace(/^captures\//, "").split("/").filter(Boolean);
  if (parts.length >= 2) {
    const [personId, file] = parts.slice(-2);
    return `/api/captures/${encodeURIComponent(personId)}/${encodeURIComponent(file)}`;
  }
  // A bare filename still resolves: the backend looks one level under captures.
  return `/api/captures/_/${encodeURIComponent(parts[0] ?? "")}`;
}

export interface IncidentDetailProps {
  incident: IncidentMsg;
  open: boolean;
  onClose: () => void;
}

/**
 * The full record: what was seen, the evidence, what the agent wrote, and the
 * three things you can do about it.
 *
 * Mount this with `key={incident.id}` — the draft note and the dismiss reason
 * belong to one incident and must not follow you to the next.
 */
export function IncidentDetail({ incident, open, onClose }: IncidentDetailProps) {
  const now = useNow();
  const { busyId, setStatus, addNote } = useIncidentActions();
  const [note, setNote] = useState("");
  const [reason, setReason] = useState("");
  const [dismissing, setDismissing] = useState(false);
  const [frames, setFrames] = useState<ClipFrame[]>([]);

  const busy = busyId === incident.id;
  const title = withoutEmoji(incident.title) || kindLabel(incident.kind);
  const detail = withoutEmoji(incident.detail);

  useEffect(() => {
    const clipId = incident.clip_id;
    if (!clipId || !open) return;
    let cancelled = false;
    void (async () => {
      const res = await apiGet<{ frames: ClipFrame[] }>(
        `/api/clips/${encodeURIComponent(clipId)}/frames?count=6`,
      );
      if (!cancelled && res.ok) setFrames(res.data.frames ?? []);
    })();
    return () => {
      cancelled = true;
    };
  }, [incident.clip_id, open]);

  const facts: Array<[string, string]> = [
    ["When", formatAbsolute(incident.ts)],
    ["Camera", incident.camera_id ?? "Not from a camera"],
    ["Room", incident.zone && incident.zone !== "Unknown" ? incident.zone : "Not set"],
    ["Security mode", incident.mode],
  ];
  if (incident.floor !== null) facts.push(["Floor", String(incident.floor)]);
  if (incident.person_ids.length > 0) {
    facts.push(["People", incident.person_ids.join(", ")]);
  }

  const footer = dismissing ? (
    <>
      <Button variant="ghost" onClick={() => setDismissing(false)}>
        Cancel
      </Button>
      <Button
        variant="danger"
        loading={busy}
        disabled={reason.trim().length === 0}
        onClick={async () => {
          const ok = await setStatus(incident, "dismissed", reason);
          if (ok) {
            setDismissing(false);
            onClose();
          }
        }}
      >
        Dismiss incident
      </Button>
    </>
  ) : (
    <>
      <Button
        variant="ghost"
        icon={<Prohibit size={16} />}
        onClick={() => setDismissing(true)}
        disabled={incident.status === "dismissed"}
      >
        Dismiss
      </Button>
      <Button
        variant="secondary"
        icon={<ShieldCheck size={16} />}
        loading={busy}
        disabled={incident.status !== "open"}
        onClick={() => void setStatus(incident, "acknowledged")}
      >
        Acknowledge
      </Button>
      <Button
        variant="primary"
        icon={<Check size={16} />}
        loading={busy}
        disabled={incident.status === "resolved"}
        onClick={() => void setStatus(incident, "resolved")}
      >
        Resolve
      </Button>
    </>
  );

  return (
    <Sheet
      open={open}
      onClose={onClose}
      title={title}
      description={`${kindLabel(incident.kind)} · ${formatRelative(incident.ts, now)}`}
      footer={footer}
    >
      <div className="inc-detail">
        <div className="inc-detail__badges">
          <Badge tone={SEVERITY_TONE[incident.severity]} dot size="lg">
            {SEVERITY_LABEL[incident.severity]}
          </Badge>
          <Badge tone={STATUS_TONE[incident.status]} size="lg">
            {STATUS_LABEL[incident.status]}
          </Badge>
        </div>

        {detail ? <p className="t-body inc-detail__lede">{detail}</p> : null}

        <dl className="inc-detail__facts">
          {facts.map(([label, value]) => (
            <div key={label} className="inc-detail__fact">
              <dt className="t-caption">{label}</dt>
              <dd className="t-label">{value}</dd>
            </div>
          ))}
        </dl>

        {incident.evidence.length > 0 ? (
          <section className="inc-detail__section">
            <h3 className="t-title-3">Evidence</h3>
            <div className="inc-detail__shots">
              {incident.evidence.map((path) => (
                <img
                  key={path}
                  className="inc-detail__shot"
                  src={evidenceUrl(path)}
                  alt="Captured at the time of the incident"
                  loading="lazy"
                />
              ))}
            </div>
          </section>
        ) : null}

        {incident.clip_id ? (
          <section className="inc-detail__section">
            <h3 className="t-title-3">From the clip</h3>
            {frames.length > 0 ? (
              <div className="inc-detail__shots">
                {frames.map((f) => (
                  <img
                    key={f.index}
                    className="inc-detail__shot"
                    src={f.url}
                    alt={`Clip frame ${f.index + 1}`}
                    loading="lazy"
                  />
                ))}
              </div>
            ) : (
              <p className="t-caption inc-detail__muted">
                <FilmSlate size={14} aria-hidden="true" /> Clip{" "}
                {incident.clip_id} is attached, but its frames could not be
                read.
              </p>
            )}
          </section>
        ) : null}

        <section className="inc-detail__section">
          <h3 className="t-title-3">Notes</h3>
          {incident.agent_notes.length === 0 ? (
            <p className="t-caption inc-detail__muted">
              Nothing written yet. Notes from you and from the agent appear
              here.
            </p>
          ) : (
            <ol className="timeline">
              {incident.agent_notes.map((n, i) => (
                <li key={`${n.ts}-${i}`} className="timeline__item">
                  <span className="timeline__marker" aria-hidden="true" />
                  <span className="timeline__body">
                    <span className="timeline__head t-caption">
                      {n.author} · {formatRelative(n.ts, now)}
                    </span>
                    <span className="t-body">{n.text}</span>
                  </span>
                </li>
              ))}
            </ol>
          )}

          <div className="inc-detail__compose">
            <TextArea
              label="Add a note"
              rows={3}
              value={note}
              placeholder="What did you find?"
              onChange={(e) => setNote(e.target.value)}
            />
            <Button
              variant="secondary"
              loading={busy}
              disabled={note.trim().length === 0}
              onClick={async () => {
                const ok = await addNote(incident, note);
                if (ok) setNote("");
              }}
            >
              Save note
            </Button>
          </div>
        </section>

        {dismissing ? (
          <div className="inc-detail__reason">
            <TextField
              label="Why are you dismissing this?"
              description="Saved as a note, so the record still explains itself later."
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              autoFocus
            />
          </div>
        ) : null}
      </div>
    </Sheet>
  );
}

export default IncidentDetail;
