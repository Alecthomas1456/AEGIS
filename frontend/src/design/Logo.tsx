/**
 * The AEGIS mark: a heater shield with two rising signal chevrons — protection
 * plus sensing, drawn as flat geometry in the single accent colour.
 *
 * `animate` draws the outline on once over ~600 ms. Under reduced motion the
 * draw-on is skipped entirely and the mark simply appears.
 */
import { motion, useReducedMotion } from "motion/react";

/** 32×32 outline of the shield. */
const SHIELD_PATH =
  "M16 3.2 L26.8 7.4 V15.6 C26.8 22.3 22.4 27.4 16 29.4 C9.6 27.4 5.2 22.3 5.2 15.6 V7.4 Z";
/** Upper signal chevron. */
const CHEVRON_UP = "M10.6 16.9 L16 11.8 L21.4 16.9";
/** Lower signal chevron. */
const CHEVRON_DOWN = "M10.6 21.9 L16 16.8 L21.4 21.9";

export interface LogoMarkProps {
  /** Pixel size of the square glyph. Default 28. */
  size?: number;
  /** Draw the outline on once over ~600 ms. Ignored under reduced motion. */
  animate?: boolean;
  /** Accessible label. Pass null when the mark sits next to the wordmark. */
  title?: string | null;
  className?: string;
}

export function LogoMark({
  size = 28,
  animate = false,
  title = "AEGIS",
  className,
}: LogoMarkProps) {
  const reduced = useReducedMotion();
  const draw = animate && !reduced;

  const stroke = {
    fill: "none",
    stroke: "var(--accent)",
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
  };

  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      className={className}
      role={title ? "img" : "presentation"}
      aria-label={title ?? undefined}
      aria-hidden={title ? undefined : true}
      focusable="false"
    >
      <motion.path
        d={SHIELD_PATH}
        {...stroke}
        strokeWidth={2.1}
        initial={draw ? { pathLength: 0, opacity: 0 } : false}
        animate={draw ? { pathLength: 1, opacity: 1 } : undefined}
        transition={{ duration: 0.42, ease: [0.16, 1, 0.3, 1] }}
      />
      <motion.path
        d={CHEVRON_UP}
        {...stroke}
        strokeWidth={2.1}
        initial={draw ? { pathLength: 0, opacity: 0 } : false}
        animate={draw ? { pathLength: 1, opacity: 1 } : undefined}
        transition={{ duration: 0.24, delay: 0.24, ease: [0.16, 1, 0.3, 1] }}
      />
      <motion.path
        d={CHEVRON_DOWN}
        {...stroke}
        strokeWidth={2.1}
        opacity={0.45}
        initial={draw ? { pathLength: 0, opacity: 0 } : false}
        animate={draw ? { pathLength: 1, opacity: 0.45 } : undefined}
        transition={{ duration: 0.24, delay: 0.36, ease: [0.16, 1, 0.3, 1] }}
      />
    </svg>
  );
}

export interface LogoProps extends LogoMarkProps {
  /** Render the "AEGIS" wordmark beside the glyph. Default true. */
  showWordmark?: boolean;
}

export function Logo({
  size = 28,
  animate = false,
  showWordmark = true,
  className,
}: LogoProps) {
  const reduced = useReducedMotion();
  const draw = animate && !reduced;

  if (!showWordmark) {
    return <LogoMark size={size} animate={animate} className={className} />;
  }

  return (
    <span
      className={className}
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: "var(--s-2)",
      }}
    >
      <LogoMark size={size} animate={animate} title={null} />
      <motion.span
        className="t-title-3 logo__wordmark"
        style={{ letterSpacing: "0.06em", color: "var(--text)" }}
        initial={draw ? { opacity: 0, x: -4 } : false}
        animate={draw ? { opacity: 1, x: 0 } : undefined}
        transition={{ duration: 0.24, delay: 0.3, ease: [0.16, 1, 0.3, 1] }}
      >
        AEGIS
      </motion.span>
    </span>
  );
}

export default Logo;
