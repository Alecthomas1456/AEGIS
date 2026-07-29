/**
 * A labelled slider that always shows the number it is on — a threshold you
 * cannot read is a threshold you cannot reason about.
 */
import { useId } from "react";

export interface SliderProps {
  label: string;
  description?: string;
  value: number;
  min: number;
  max: number;
  step: number;
  onChange: (value: number) => void;
  /** Renders the readout. Defaults to the raw number. */
  format?: (value: number) => string;
  /** Text under the left and right ends of the track. */
  scaleLabels?: [string, string];
  disabled?: boolean;
}

export function Slider({
  label,
  description,
  value,
  min,
  max,
  step,
  onChange,
  format,
  scaleLabels,
  disabled = false,
}: SliderProps) {
  const id = useId();
  const descId = description ? `${id}-desc` : undefined;
  const readout = format ? format(value) : String(value);
  const pct = ((value - min) / (max - min)) * 100;

  return (
    <div className="set-slider">
      <div className="set-slider__head">
        <label className="t-label" htmlFor={id}>
          {label}
        </label>
        <output className="t-label tabular set-slider__value" htmlFor={id}>
          {readout}
        </output>
      </div>
      {description ? (
        <p className="t-caption set-muted" id={descId}>
          {description}
        </p>
      ) : null}
      <input
        id={id}
        type="range"
        className="set-range"
        min={min}
        max={max}
        step={step}
        value={value}
        disabled={disabled}
        aria-describedby={descId}
        aria-valuetext={readout}
        style={{ ["--fill" as string]: `${pct}%` }}
        onChange={(e) => onChange(Number(e.target.value))}
      />
      {scaleLabels ? (
        <div className="set-slider__scale t-caption set-muted">
          <span>{scaleLabels[0]}</span>
          <span>{scaleLabels[1]}</span>
        </div>
      ) : null}
    </div>
  );
}

export default Slider;
