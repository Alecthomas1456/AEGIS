import { ArrowRight, Check, Circle } from "@phosphor-icons/react";
import { useEffect, useState } from "react";
import { Button } from "../../../design/primitives";
import { STEPS } from "../progress";
import type { StepProps } from "../Onboarding";
import { StepFrame } from "../StepFrame";

export interface DoneStepProps extends StepProps {
  onFinish: () => void;
  onRestart: () => void;
}

export function DoneStep({ progress, back, onFinish, onRestart }: DoneStepProps) {
  // The local record says what the user *clicked*, which drifts from reality:
  // skip the passcode, go Back, set one, and the summary still called it
  // skipped. Ask the backend what is actually true before claiming an install
  // is unprotected.
  const [passcodeSet, setPasscodeSet] = useState<boolean | null>(null);
  useEffect(() => {
    let alive = true;
    fetch("/api/auth/status", { credentials: "same-origin" })
      .then((r) => (r.ok ? (r.json() as Promise<{ configured: boolean }>) : null))
      .then((body) => {
        if (alive && body) setPasscodeSet(body.configured);
      })
      .catch(() => {
        /* offline — fall back to what the user clicked */
      });
    return () => {
      alive = false;
    };
  }, []);

  const done = STEPS.filter(
    (s) =>
      (progress.completed.includes(s.id) ||
        (s.id === "passcode" && passcodeSet === true)) &&
      s.id !== "welcome" &&
      s.id !== "done",
  );
  const skipped = STEPS.filter(
    (s) =>
      progress.skipped.includes(s.id) &&
      !(s.id === "passcode" && passcodeSet === true),
  );

  return (
    <StepFrame
      id="done"
      title={progress.name ? `You’re set, ${progress.name}` : "You’re set"}
      lead="AEGIS is watching with whatever you have given it. Everything below can be changed in Settings at any time."
      onBack={back}
      footer={
        <div className="ob-inline-actions">
          <Button
            variant="primary"
            size="lg"
            iconRight={<ArrowRight size={18} />}
            onClick={onFinish}
          >
            Open the dashboard
          </Button>
          <Button variant="ghost" size="lg" onClick={onRestart}>
            Start setup again
          </Button>
        </div>
      }
    >
      <div className="ob-summary">
        <section>
          <h2 className="t-title-3">Set up</h2>
          {done.length === 0 ? (
            <p className="t-caption ob-muted">
              Nothing yet. Settings has all of it whenever you want to come back.
            </p>
          ) : (
            <ul className="ob-summary__list">
              {done.map((s) => (
                <li key={s.id} className="ob-summary__item ob-summary__item--done">
                  <Check size={16} aria-hidden="true" />
                  <span className="t-label">{s.label}</span>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section>
          <h2 className="t-title-3">Left for later</h2>
          {skipped.length === 0 ? (
            <p className="t-caption ob-muted">Nothing skipped.</p>
          ) : (
            <ul className="ob-summary__list">
              {skipped.map((s) => (
                <li key={s.id} className="ob-summary__item">
                  <Circle size={16} aria-hidden="true" />
                  <span className="ob-summary__text">
                    <span className="t-label">{s.label}</span>
                    <span className="t-caption ob-muted">{s.outstanding}</span>
                  </span>
                </li>
              ))}
            </ul>
          )}
          {skipped.length > 0 ? (
            <p className="t-caption ob-muted">
              These are waiting in Settings, under Setup checklist.
            </p>
          ) : null}
        </section>
      </div>
    </StepFrame>
  );
}

export default DoneStep;
