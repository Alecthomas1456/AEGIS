import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useId, useState, type ReactNode } from "react";
import { cx } from "../../lib/cx";
import { springFast } from "../motion";

export type TooltipSide = "top" | "bottom" | "left" | "right";

export interface TooltipProps {
  /** Short plain-language hint. One phrase, no full stop. */
  label: string;
  side?: TooltipSide;
  children: ReactNode;
  className?: string;
}

/**
 * Hover and focus hint. The label is also exposed via `aria-describedby`, so it
 * reaches keyboard and screen-reader users, not just pointers.
 */
export function Tooltip({
  label,
  side = "top",
  children,
  className,
}: TooltipProps) {
  const reduced = useReducedMotion();
  const [open, setOpen] = useState(false);
  const id = useId();

  return (
    <span
      className={cx("tooltip-anchor", className)}
      onMouseEnter={() => setOpen(true)}
      onMouseLeave={() => setOpen(false)}
      onFocusCapture={() => setOpen(true)}
      onBlurCapture={() => setOpen(false)}
      aria-describedby={id}
    >
      {children}
      <AnimatePresence>
        {open ? (
          <motion.span
            role="tooltip"
            id={id}
            className={cx("tooltip", `tooltip--${side}`)}
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={reduced ? { duration: 0 } : springFast}
          >
            {label}
          </motion.span>
        ) : null}
      </AnimatePresence>
    </span>
  );
}

export default Tooltip;
