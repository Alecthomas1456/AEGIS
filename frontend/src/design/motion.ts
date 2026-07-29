/**
 * Shared motion constants (spec §2.5). Every feature imports from here so the
 * whole console moves with one physical personality.
 *
 * Components must still call `useReducedMotion()` and fall back to no motion —
 * these constants describe *how* to move, not *whether* to.
 */
import type { Transition, Variants } from "motion/react";

/** Ordinary transitions: ~200 ms, critically damped. */
export const springFast: Transition = {
  type: "spring",
  stiffness: 420,
  damping: 38,
  mass: 0.9,
};

/** Spatial / layout moves: ~380 ms, a little more travel. */
export const springSpatial: Transition = {
  type: "spring",
  stiffness: 260,
  damping: 34,
};

/** List stagger, in seconds. */
export const stagger = 0.024;

/** Enter: fade + 6px rise. Exit: fade only. */
export const fadeRise: Variants = {
  initial: { opacity: 0, y: 6 },
  animate: { opacity: 1, y: 0, transition: springFast },
  exit: { opacity: 0, transition: { duration: 0.14 } },
};

/** Parent variant that staggers `fadeRise` children. */
export const staggerChildren: Variants = {
  initial: {},
  animate: { transition: { staggerChildren: stagger } },
  exit: {},
};

/** Page-level transition: fade + rise over 180 ms. */
export const pageTransition: Variants = {
  initial: { opacity: 0, y: 6 },
  animate: {
    opacity: 1,
    y: 0,
    transition: { duration: 0.18, ease: [0.16, 1, 0.3, 1] },
  },
  exit: { opacity: 0, transition: { duration: 0.12 } },
};

/**
 * Returns the given variants, or a motionless stand-in when the user has asked
 * for reduced motion. Keeps `initial`/`animate`/`exit` keys so callers do not
 * need to branch.
 */
export function maybe(variants: Variants, reduced: boolean | null): Variants {
  if (!reduced) return variants;
  return {
    initial: { opacity: 1 },
    animate: { opacity: 1, transition: { duration: 0 } },
    exit: { opacity: 1, transition: { duration: 0 } },
  };
}
