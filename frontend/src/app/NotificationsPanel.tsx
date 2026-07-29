/**
 * The bell, and what happens when you press it.
 *
 * Shows open incidents newest-first — the things actually waiting on the
 * user — with enough detail to decide whether to care, and a way through to
 * the full record. Everything here is live store state; nothing is fetched
 * on open, so it appears instantly.
 */
import { Bell, CheckCircle } from "@phosphor-icons/react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useEffect, useId, useRef, useState } from "react";

import { Button, Tooltip } from "../design/primitives";
import { SEVERITY_LABEL, SEVERITY_TONE, withoutEmoji } from "../features/shared/incident";
import { formatRelative, useNow } from "../features/shared/time";
import { useAegisStore } from "../store/useAegisStore";
import type { IncidentMsg } from "../types/messages";
import "./notifications.css";

export interface NotificationsPanelProps {
  /** Jump to the full incidents page. */
  onOpenIncidents: () => void;
}

export function NotificationsPanel({ onOpenIncidents }: NotificationsPanelProps) {
  const reduced = useReducedMotion();
  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);
  const panelId = useId();

  const incidents = useAegisStore((s) => s.incidents);
  const ackAlerts = useAegisStore((s) => s.ackAlerts);

  const openIncidents = incidents.filter(
    (i) => i.status === "open" || i.status === "acknowledged",
  );
  const count = openIncidents.length;

  // Click-away and Escape. Both, because a popover that only closes one way
  // feels stuck.
  useEffect(() => {
    if (!open) return undefined;
    const onPointerDown = (e: PointerEvent) => {
      if (!wrapRef.current?.contains(e.target as Node)) setOpen(false);
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [open]);

  const toggle = () => {
    setOpen((v) => {
      if (!v) ackAlerts();
      return !v;
    });
  };

  return (
    <div className="notif" ref={wrapRef}>
      <Tooltip label="Notifications">
        <button
          type="button"
          className="icon-button"
          onClick={toggle}
          aria-expanded={open}
          aria-controls={panelId}
          aria-haspopup="dialog"
          aria-label={count > 0 ? `Notifications, ${count} open` : "Notifications"}
        >
          <Bell size={18} aria-hidden="true" />
          {count > 0 ? (
            <span className="icon-button__count" aria-hidden="true">
              {count > 99 ? "99+" : count}
            </span>
          ) : null}
        </button>
      </Tooltip>

      <AnimatePresence>
        {open ? (
          <motion.div
            id={panelId}
            className="notif__panel glass"
            role="dialog"
            aria-label="Notifications"
            initial={reduced ? false : { opacity: 0, y: -6, scale: 0.98 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={reduced ? undefined : { opacity: 0, y: -6, scale: 0.98 }}
            transition={{ type: "spring", stiffness: 420, damping: 38, mass: 0.9 }}
          >
            <header className="notif__head">
              <h2 className="t-title-3">Notifications</h2>
              <span className="t-caption notif__muted">
                {count === 0
                  ? "Nothing open"
                  : `${count} open incident${count === 1 ? "" : "s"}`}
              </span>
            </header>

            {count === 0 ? (
              <div className="notif__empty">
                <CheckCircle size={22} weight="regular" aria-hidden="true" />
                <p className="t-label">All clear</p>
                <p className="t-caption notif__muted">
                  Anything AEGIS wants you to see will appear here.
                </p>
              </div>
            ) : (
              <ul className="notif__list">
                {openIncidents.slice(0, 8).map((incident) => (
                  <NotificationRow
                    key={incident.id}
                    incident={incident}
                    onSelect={() => {
                      setOpen(false);
                      onOpenIncidents();
                    }}
                  />
                ))}
              </ul>
            )}

            <footer className="notif__foot">
              <Button
                variant="secondary"
                size="sm"
                onClick={() => {
                  setOpen(false);
                  onOpenIncidents();
                }}
              >
                {count > 8 ? `See all ${count}` : "Open incidents"}
              </Button>
            </footer>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </div>
  );
}

function NotificationRow({
  incident,
  onSelect,
}: {
  incident: IncidentMsg;
  onSelect: () => void;
}) {
  const now = useNow();
  const when = formatRelative(incident.ts, now);
  const tone = SEVERITY_TONE[incident.severity] ?? "neutral";

  return (
    <li>
      <button type="button" className="notif__row" onClick={onSelect}>
        <span className={`notif__dot notif__dot--${tone}`} aria-hidden="true" />
        <span className="notif__row-body">
          <span className="t-label notif__title">{withoutEmoji(incident.title)}</span>
          <span className="t-caption notif__muted">
            {SEVERITY_LABEL[incident.severity] ?? incident.severity}
            {incident.camera_id ? ` · ${incident.camera_id}` : ""} · {when}
          </span>
        </span>
      </button>
    </li>
  );
}

export default NotificationsPanel;
