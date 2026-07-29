import { cx } from "../../lib/cx";

export interface SkeletonProps {
  width?: number | string;
  height?: number | string;
  /** Overrides the default small radius, e.g. `var(--r-pill)` for avatars. */
  radius?: string;
  className?: string;
}

/**
 * Shimmer placeholder for content that is still loading. The shimmer is
 * suppressed under reduced motion (see primitives.css).
 */
export function Skeleton({
  width = "100%",
  height = 16,
  radius,
  className,
}: SkeletonProps) {
  return (
    <span
      className={cx("skeleton", className)}
      style={{ width, height, borderRadius: radius, display: "block" }}
      aria-hidden="true"
    />
  );
}

export interface SkeletonTextProps {
  /** Number of lines. The last line is rendered short, as real text reads. */
  lines?: number;
  className?: string;
}

export function SkeletonText({ lines = 3, className }: SkeletonTextProps) {
  return (
    <span
      className={className}
      style={{ display: "flex", flexDirection: "column", gap: "var(--s-2)" }}
      role="status"
      aria-label="Loading"
    >
      {Array.from({ length: lines }, (_, i) => (
        <Skeleton
          key={i}
          height={12}
          width={i === lines - 1 ? "58%" : "100%"}
        />
      ))}
    </span>
  );
}

export default Skeleton;
