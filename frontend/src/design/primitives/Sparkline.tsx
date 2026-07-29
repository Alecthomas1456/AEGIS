import { useId } from "react";
import { cx } from "../../lib/cx";

export interface SparklineProps {
  /** Values in chronological order. Fewer than two points renders nothing. */
  data: number[];
  width?: number;
  height?: number;
  /** Any CSS colour — pass a token, e.g. `var(--accent)`. */
  color?: string;
  /** Fill the area under the line with a soft gradient. */
  area?: boolean;
  strokeWidth?: number;
  /** Describes the trend to screen readers. Omit inside a labelled Stat. */
  ariaLabel?: string;
  className?: string;
}

/** Tiny inline trend chart. No axes, no ticks — context comes from its label. */
export function Sparkline({
  data,
  width = 96,
  height = 28,
  color = "var(--accent)",
  area = true,
  strokeWidth = 1.5,
  ariaLabel,
  className,
}: SparklineProps) {
  const gradientId = useId();
  if (data.length < 2) return null;

  const pad = strokeWidth;
  const min = Math.min(...data);
  const max = Math.max(...data);
  const span = max - min || 1;
  const stepX = (width - pad * 2) / (data.length - 1);

  const points = data.map((v, i) => {
    const x = pad + i * stepX;
    const y = pad + (1 - (v - min) / span) * (height - pad * 2);
    return `${x.toFixed(2)},${y.toFixed(2)}`;
  });

  const line = `M ${points.join(" L ")}`;
  const fill = `${line} L ${(pad + (data.length - 1) * stepX).toFixed(2)},${height} L ${pad.toFixed(2)},${height} Z`;

  return (
    <svg
      className={cx("sparkline", className)}
      width={width}
      height={height}
      viewBox={`0 0 ${width} ${height}`}
      role={ariaLabel ? "img" : "presentation"}
      aria-label={ariaLabel}
      aria-hidden={ariaLabel ? undefined : true}
      focusable="false"
    >
      {area ? (
        <>
          <defs>
            <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={color} stopOpacity="0.22" />
              <stop offset="100%" stopColor={color} stopOpacity="0" />
            </linearGradient>
          </defs>
          <path d={fill} fill={`url(#${gradientId})`} />
        </>
      ) : null}
      <path
        d={line}
        fill="none"
        stroke={color}
        strokeWidth={strokeWidth}
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

export default Sparkline;
