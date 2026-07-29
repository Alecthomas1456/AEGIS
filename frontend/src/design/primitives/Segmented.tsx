import { motion, useReducedMotion } from "motion/react";
import { useId, type ReactNode } from "react";
import { cx } from "../../lib/cx";
import { springFast } from "../motion";

export interface SegmentedOption<T extends string> {
  value: T;
  label: string;
  icon?: ReactNode;
  disabled?: boolean;
}

export interface SegmentedProps<T extends string> {
  options: SegmentedOption<T>[];
  value: T;
  onChange: (value: T) => void;
  /** Describes the group for screen readers. */
  ariaLabel: string;
  /** Fill the container width, splitting evenly. */
  block?: boolean;
  className?: string;
}

/** Apple segmented control. Arrow keys move between segments. */
export function Segmented<T extends string>({
  options,
  value,
  onChange,
  ariaLabel,
  block = false,
  className,
}: SegmentedProps<T>) {
  const reduced = useReducedMotion();
  const layoutId = useId();

  const move = (dir: 1 | -1, from: number) => {
    const n = options.length;
    for (let step = 1; step <= n; step += 1) {
      const next = options[(from + dir * step + n * step) % n];
      if (next && !next.disabled) {
        onChange(next.value);
        return;
      }
    }
  };

  return (
    <div
      role="tablist"
      aria-label={ariaLabel}
      className={cx("segmented", block && "segmented--block", className)}
    >
      {options.map((opt, i) => {
        const selected = opt.value === value;
        return (
          <button
            key={opt.value}
            type="button"
            role="tab"
            aria-selected={selected}
            tabIndex={selected ? 0 : -1}
            disabled={opt.disabled}
            className="segmented__item"
            onClick={() => onChange(opt.value)}
            onKeyDown={(e) => {
              if (e.key === "ArrowRight" || e.key === "ArrowDown") {
                e.preventDefault();
                move(1, i);
              } else if (e.key === "ArrowLeft" || e.key === "ArrowUp") {
                e.preventDefault();
                move(-1, i);
              }
            }}
          >
            {selected ? (
              <motion.span
                layoutId={`segmented-${layoutId}`}
                className="segmented__pill"
                transition={reduced ? { duration: 0 } : springFast}
              />
            ) : null}
            <span className="segmented__label">
              {opt.icon ? (
                <span aria-hidden="true" style={{ display: "inline-flex" }}>
                  {opt.icon}
                </span>
              ) : null}
              {opt.label}
            </span>
          </button>
        );
      })}
    </div>
  );
}

export default Segmented;
