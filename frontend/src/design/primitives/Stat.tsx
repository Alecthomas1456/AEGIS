import { ArrowDown, ArrowRight, ArrowUp } from "@phosphor-icons/react";
import type { ReactNode } from "react";
import { cx } from "../../lib/cx";
import { Sparkline } from "./Sparkline";

export type StatSize = "md" | "lg";

export interface StatProps {
  label: string;
  value: ReactNode;
  /** Rendered small and muted after the value, e.g. "people" or "ms". */
  unit?: string;
  /**
   * Change since the previous period. Positive renders green, negative red —
   * pass `invertDelta` when a rise is bad.
   */
  delta?: number;
  /** Formats the delta. Defaults to a signed one-decimal percentage. */
  formatDelta?: (delta: number) => string;
  /** Treat a rising delta as a regression (e.g. incident count). */
  invertDelta?: boolean;
  /** Trend history, oldest first. */
  sparkline?: number[];
  size?: StatSize;
  className?: string;
}

const defaultFormat = (d: number) => `${d > 0 ? "+" : ""}${d.toFixed(1)}%`;

/** Big tabular readout with an optional delta and trend line. */
export function Stat({
  label,
  value,
  unit,
  delta,
  formatDelta = defaultFormat,
  invertDelta = false,
  sparkline,
  size = "lg",
  className,
}: StatProps) {
  const direction =
    delta === undefined || delta === 0 ? "flat" : delta > 0 ? "up" : "down";
  const good = invertDelta ? direction === "down" : direction === "up";
  const tone =
    direction === "flat"
      ? "flat"
      : good
        ? "up"
        : ("down" as "up" | "down" | "flat");
  const DeltaIcon =
    direction === "up"
      ? ArrowUp
      : direction === "down"
        ? ArrowDown
        : ArrowRight;

  return (
    <div className={cx("stat", className)}>
      <span className="stat__label t-caption">{label}</span>
      <span
        className={cx("stat__value", size === "lg" ? "t-display" : "t-title-1")}
      >
        {value}
        {unit ? <span className="stat__unit">{unit}</span> : null}
        {delta !== undefined ? (
          <span className={cx("stat__delta t-caption", `stat__delta--${tone}`)}>
            <DeltaIcon size={12} aria-hidden="true" />
            {formatDelta(delta)}
          </span>
        ) : null}
      </span>
      {sparkline && sparkline.length > 1 ? (
        <Sparkline
          data={sparkline}
          className="stat__spark"
          color="var(--accent)"
        />
      ) : null}
    </div>
  );
}

export default Stat;
