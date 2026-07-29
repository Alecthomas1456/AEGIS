import { cx } from "../../lib/cx";

export interface SpinnerProps {
  /** Outer diameter in pixels. Default 16. */
  size?: number;
  /** Ring thickness in pixels. Default 2. */
  thickness?: number;
  /** Announced to screen readers while busy. */
  label?: string;
  className?: string;
}

/** Indeterminate activity ring. Inherits `currentColor`. */
export function Spinner({
  size = 16,
  thickness = 2,
  label,
  className,
}: SpinnerProps) {
  return (
    <span
      className={cx("spinner", className)}
      style={{ width: size, height: size, borderWidth: thickness }}
      role={label ? "status" : "presentation"}
      aria-label={label}
      aria-hidden={label ? undefined : true}
    />
  );
}

export default Spinner;
