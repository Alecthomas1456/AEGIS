import { useState } from "react";
import { Card, Segmented, useToast } from "../../design/primitives";
import { apiPost } from "../../hooks/useApi";
import { useAegisStore, type ModeState } from "../../store/useAegisStore";
import type { SecurityMode } from "../../types/messages";
import "./dashboard.css";

const FALLBACK: Array<{ mode: SecurityMode; label: string }> = [
  { mode: "disarmed", label: "Disarmed" },
  { mode: "home", label: "Home" },
  { mode: "away", label: "Away" },
  { mode: "sleep", label: "Sleep" },
  { mode: "vacation", label: "Vacation" },
];

/** What this mode will actually do, in plain words. */
function escalation(mode: ModeState | null): string[] {
  if (!mode) return [];
  const out: string[] = [];
  out.push(`Notifies at ${mode.policy.notify_floor} severity and above`);
  if (mode.policy.empty_house) {
    out.push("Treats anyone indoors as an intrusion");
  }
  if (mode.policy.unknown_escalation > 0) {
    out.push(
      `Raises unrecognised people by ${mode.policy.unknown_escalation} ${
        mode.policy.unknown_escalation === 1 ? "level" : "levels"
      }`,
    );
  }
  out.push(mode.policy.records_audio ? "Records audio" : "Does not record audio");
  return out;
}

/** The security mode switch. Optimistic, with a rollback if the POST fails. */
export function ModeCard() {
  const mode = useAegisStore((s) => s.mode);
  const setMode = useAegisStore((s) => s.setMode);
  const { toast } = useToast();
  const [saving, setSaving] = useState(false);

  const options = (mode?.available.length ? mode.available : FALLBACK).map(
    (m) => ({ value: m.mode, label: m.label }),
  );
  const current: SecurityMode = mode?.mode ?? "home";

  const change = async (next: SecurityMode) => {
    if (!mode || next === mode.mode || saving) return;
    const previous = mode;
    const match = mode.available.find((a) => a.mode === next);
    setSaving(true);
    setMode({
      ...mode,
      mode: next,
      label: match?.label ?? next,
      description: match?.description ?? "",
      since: Date.now() / 1000,
    });

    const res = await apiPost<ModeState>("/api/mode", {
      mode: next,
      note: "changed from the dashboard",
    });
    setSaving(false);

    if (!res.ok) {
      setMode(previous);
      toast({
        tone: "danger",
        title: "Could not change the security mode",
        body: res.error,
      });
      return;
    }
    setMode(res.data);
  };

  return (
    <Card padding="md" title="Security mode" className="modecard">
      <div className="modecard__modes">
        <Segmented<SecurityMode>
          ariaLabel="Security mode"
          value={current}
          onChange={(next) => void change(next)}
          options={options}
          block
        />
      </div>
      {mode ? (
        <>
          <p className="t-body modecard__desc">{mode.description}</p>
          <ul className="modecard__rules">
            {escalation(mode).map((rule) => (
              <li key={rule} className="t-caption">
                {rule}
              </li>
            ))}
          </ul>
        </>
      ) : (
        <p className="t-caption modecard__desc">
          Waiting for the current mode from AEGIS.
        </p>
      )}
    </Card>
  );
}

export default ModeCard;
