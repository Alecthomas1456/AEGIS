/**
 * Quiet hours as a window on a 24-hour day rather than two bare numbers.
 *
 * Two handles over one track, so the shape of the night is visible. Both
 * handles are native range inputs, which keeps them draggable, keyboard
 * reachable and screen-reader friendly for free. The window may wrap past
 * midnight — that is the normal case, so the fill is drawn in two pieces.
 */
import { useId } from "react";

export interface TimeRangeProps {
  /** Hour the quiet window opens, 0–23. */
  start: number;
  /** Hour it closes, 0–23. Equal to `start` means "off". */
  end: number;
  onChange: (next: { start: number; end: number }) => void;
  startLabel?: string;
  endLabel?: string;
  disabled?: boolean;
}

/** 23 → "11 pm". Whole hours only, matching what the backend stores. */
export function formatHour(hour: number): string {
  const h = ((hour % 24) + 24) % 24;
  if (h === 0) return "midnight";
  if (h === 12) return "noon";
  const suffix = h < 12 ? "am" : "pm";
  const display = h % 12 === 0 ? 12 : h % 12;
  return `${display} ${suffix}`;
}

export function windowLength(start: number, end: number): number {
  return ((end - start + 24) % 24) || 0;
}

export function TimeRange({
  start,
  end,
  onChange,
  startLabel = "Starts",
  endLabel = "Ends",
  disabled = false,
}: TimeRangeProps) {
  const id = useId();
  const wraps = end < start;
  const hours = windowLength(start, end);

  const startPct = (start / 24) * 100;
  const endPct = (end / 24) * 100;

  return (
    <div className="set-timerange">
      <div className="set-timerange__track" aria-hidden="true">
        {start === end ? null : wraps ? (
          <>
            <span
              className="set-timerange__fill"
              style={{ left: `${startPct}%`, right: "0%" }}
            />
            <span
              className="set-timerange__fill"
              style={{ left: "0%", right: `${100 - endPct}%` }}
            />
          </>
        ) : (
          <span
            className="set-timerange__fill"
            style={{ left: `${startPct}%`, right: `${100 - endPct}%` }}
          />
        )}
        <span className="set-timerange__ticks">
          {[0, 6, 12, 18].map((h) => (
            <span key={h} className="set-timerange__tick" style={{ left: `${(h / 24) * 100}%` }} />
          ))}
        </span>
      </div>

      <div className="set-timerange__scale t-micro set-muted" aria-hidden="true">
        <span>midnight</span>
        <span>noon</span>
        <span>midnight</span>
      </div>

      <div className="set-timerange__inputs">
        <div className="set-timerange__field">
          <label className="t-label" htmlFor={`${id}-start`}>
            {startLabel}
          </label>
          <input
            id={`${id}-start`}
            type="range"
            className="set-range"
            min={0}
            max={23}
            step={1}
            value={start}
            disabled={disabled}
            aria-valuetext={formatHour(start)}
            style={{ ["--fill" as string]: `${(start / 23) * 100}%` }}
            onChange={(e) => onChange({ start: Number(e.target.value), end })}
          />
          <span className="t-caption tabular set-timerange__value">
            {formatHour(start)}
          </span>
        </div>

        <div className="set-timerange__field">
          <label className="t-label" htmlFor={`${id}-end`}>
            {endLabel}
          </label>
          <input
            id={`${id}-end`}
            type="range"
            className="set-range"
            min={0}
            max={23}
            step={1}
            value={end}
            disabled={disabled}
            aria-valuetext={formatHour(end)}
            style={{ ["--fill" as string]: `${(end / 23) * 100}%` }}
            onChange={(e) => onChange({ start, end: Number(e.target.value) })}
          />
          <span className="t-caption tabular set-timerange__value">
            {formatHour(end)}
          </span>
        </div>
      </div>

      <p className="t-caption set-muted" role="status">
        {start === end
          ? "Quiet hours are off: notifications arrive at any time."
          : `Quiet from ${formatHour(start)} to ${formatHour(end)} — ${hours} hour${hours === 1 ? "" : "s"}. Critical alerts still come through.`}
      </p>
    </div>
  );
}

export default TimeRange;
