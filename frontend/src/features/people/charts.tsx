import { Info, WarningCircle } from "@phosphor-icons/react";
import type { ReactNode } from "react";

export interface BarChartProps {
  /** One bar per entry, in chronological order. */
  bars: { key: string; value: number; label: string }[];
  /** Left and right axis captions. Keep them to a few characters. */
  axis?: [string, string];
  /** Describes the whole chart to assistive tech. */
  ariaLabel: string;
}

/**
 * A plain column chart. No animation, no gradient — the number of sightings is
 * the only thing it is allowed to say.
 */
export function BarChart({ bars, axis, ariaLabel }: BarChartProps) {
  const max = Math.max(1, ...bars.map((b) => b.value));
  return (
    <div className="chart">
      <div className="chart__bars" role="img" aria-label={ariaLabel}>
        {bars.map((b) => (
          <div
            key={b.key}
            className={b.value > 0 ? "chart__bar" : "chart__bar chart__bar--empty"}
            style={{ height: `${b.value > 0 ? Math.max(6, (b.value / max) * 100) : 4}%` }}
            title={b.label}
          />
        ))}
      </div>
      {axis ? (
        <div className="chart__axis t-micro tabular">
          <span>{axis[0]}</span>
          <span>{axis[1]}</span>
        </div>
      ) : null}
    </div>
  );
}

export interface NoticeProps {
  tone?: "neutral" | "warn";
  children: ReactNode;
}

/**
 * The "we do not have enough to say anything yet" block. Used instead of an
 * empty chart, never alongside one.
 */
export function Notice({ tone = "neutral", children }: NoticeProps) {
  const Icon = tone === "warn" ? WarningCircle : Info;
  return (
    <div
      className={tone === "warn" ? "dossier__thin dossier__thin--warn" : "dossier__thin"}
    >
      <span className="dossier__thin-icon">
        <Icon size={16} aria-hidden="true" />
      </span>
      <p className="t-caption">{children}</p>
    </div>
  );
}

export interface RowListProps {
  rows: { key: string; label: ReactNode; value: ReactNode }[];
}

/** Label/value list used by Places, vitals and the metadata blocks. */
export function RowList({ rows }: RowListProps) {
  return (
    <ul className="rowlist">
      {rows.map((r) => (
        <li key={r.key} className="rowlist__row">
          <span className="rowlist__label t-body">{r.label}</span>
          <span className="rowlist__value t-caption">{r.value}</span>
        </li>
      ))}
    </ul>
  );
}
