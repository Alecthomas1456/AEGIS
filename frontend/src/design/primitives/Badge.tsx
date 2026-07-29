import type { ReactNode } from "react";
import { cx } from "../../lib/cx";

export type BadgeTone =
  "neutral" | "accent" | "ok" | "warn" | "danger" | "violet";

export interface BadgeProps {
  tone?: BadgeTone;
  /** Leading status dot in the badge colour. */
  dot?: boolean;
  size?: "sm" | "lg";
  children: ReactNode;
  className?: string;
}

/** Compact status label. Colour carries data state only, never decoration. */
export function Badge({
  tone = "neutral",
  dot = false,
  size = "sm",
  children,
  className,
}: BadgeProps) {
  return (
    <span
      className={cx(
        "badge",
        `badge--${tone}`,
        size === "lg" && "badge--lg",
        className,
      )}
    >
      {dot ? <span className="badge__dot" aria-hidden="true" /> : null}
      {children}
    </span>
  );
}

export default Badge;
