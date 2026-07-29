import { motion, useReducedMotion } from "motion/react";
import { useId } from "react";
import { cx } from "../../lib/cx";
import { springFast } from "../motion";

export interface SwitchProps {
  checked: boolean;
  onChange: (checked: boolean) => void;
  /** Visible label rendered beside the toggle. */
  label?: string;
  /** One-line explanation under the label. */
  description?: string;
  /** Used when there is no visible label. */
  ariaLabel?: string;
  disabled?: boolean;
  size?: "sm" | "md";
  className?: string;
}

/** iOS-style toggle. Space and Enter both flip it. */
export function Switch({
  checked,
  onChange,
  label,
  description,
  ariaLabel,
  disabled = false,
  size = "md",
  className,
}: SwitchProps) {
  const reduced = useReducedMotion();
  const id = useId();
  const labelId = label ? `${id}-label` : undefined;
  const descId = description ? `${id}-desc` : undefined;

  const control = (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-labelledby={labelId}
      aria-describedby={descId}
      aria-label={label ? undefined : ariaLabel}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className={cx(
        "switch",
        size === "sm" && "switch--sm",
        !label && className,
      )}
      style={{ justifyContent: checked ? "flex-end" : "flex-start" }}
    >
      <motion.span
        className="switch__knob"
        layout
        transition={reduced ? { duration: 0 } : springFast}
      />
    </button>
  );

  if (!label) return control;

  return (
    <div className={cx("switch-row", className)}>
      <span className="switch-row__text">
        <span className="t-label" id={labelId}>
          {label}
        </span>
        {description ? (
          <span
            className="t-caption"
            id={descId}
            style={{ color: "var(--text-2)" }}
          >
            {description}
          </span>
        ) : null}
      </span>
      {control}
    </div>
  );
}

export default Switch;
