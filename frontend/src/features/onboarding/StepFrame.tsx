/**
 * The shell every setup step is poured into: back, progress, the question in
 * big type, the answer, and one clear way forward.
 *
 * "Set up later" is deliberately as reachable as the primary action — a step
 * you cannot escape is a step people abandon the whole flow on.
 */
import { ArrowLeft } from "@phosphor-icons/react";
import type { ReactNode } from "react";
import { Button } from "../../design/primitives";
import { cx } from "../../lib/cx";
import { STEPS, stepIndex, type StepId } from "./progress";

export interface StepFrameProps {
  id: StepId;
  title: string;
  /** One or two sentences under the title. */
  lead?: string;
  onBack?: () => void;
  /** Omit on steps that cannot be skipped. */
  onSkip?: () => void;
  /** Primary (and optional secondary) actions. */
  footer: ReactNode;
  /** Give the body more room — used by the map and camera steps. */
  wide?: boolean;
  children?: ReactNode;
}

export function StepFrame({
  id,
  title,
  lead,
  onBack,
  onSkip,
  footer,
  wide = false,
  children,
}: StepFrameProps) {
  const index = stepIndex(id);
  const total = STEPS.length;

  return (
    <div className={cx("ob-step", wide && "ob-step--wide")}>
      <div className="ob-step__bar">
        <div className="ob-step__bar-left">
          {onBack ? (
            <Button
              variant="ghost"
              size="sm"
              icon={<ArrowLeft size={16} />}
              onClick={onBack}
            >
              Back
            </Button>
          ) : null}
        </div>

        <ol className="ob-dots" aria-label={`Step ${index + 1} of ${total}`}>
          {STEPS.map((step, i) => (
            <li
              key={step.id}
              className={cx(
                "ob-dot",
                i === index && "ob-dot--current",
                i < index && "ob-dot--done",
              )}
              aria-current={i === index ? "step" : undefined}
            >
              <span className="sr-only">{step.label}</span>
            </li>
          ))}
        </ol>

        <div className="ob-step__bar-right">
          {onSkip ? (
            <Button variant="ghost" size="sm" onClick={onSkip}>
              Set up later
            </Button>
          ) : null}
        </div>
      </div>

      <div className="ob-step__head">
        <h1 className="t-display">{title}</h1>
        {lead ? <p className="t-body ob-lead">{lead}</p> : null}
      </div>

      {children ? <div className="ob-step__body">{children}</div> : null}

      <div className="ob-step__footer">{footer}</div>
    </div>
  );
}

export default StepFrame;
