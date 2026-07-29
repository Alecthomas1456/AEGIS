import { forwardRef, type HTMLAttributes, type ReactNode } from "react";
import { cx } from "../../lib/cx";

export type GlassTone = "light" | "dim";
export type GlassPadding = "none" | "sm" | "md" | "lg";

export interface GlassProps extends HTMLAttributes<HTMLDivElement> {
  /** `light` for HUD chips over bright video, `dim` over busy imagery. */
  tone?: GlassTone;
  padding?: GlassPadding;
  /** Fully rounded — for chips and single-line readouts. */
  pill?: boolean;
  children?: ReactNode;
}

/**
 * Frosted panel for HUD content floating over video, 3D or map.
 * Never nest a Glass inside another Glass.
 */
export const Glass = forwardRef<HTMLDivElement, GlassProps>(function Glass(
  {
    tone = "light",
    padding = "sm",
    pill = false,
    className,
    children,
    ...rest
  },
  ref,
) {
  return (
    <div
      {...rest}
      ref={ref}
      className={cx(
        tone === "dim" ? "glass-dim" : "glass",
        "glass-panel",
        `glass-panel--${padding}`,
        pill && "glass-panel--pill",
        className,
      )}
    >
      {children}
    </div>
  );
});

export default Glass;
