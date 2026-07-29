/**
 * The first thing anyone sees.
 *
 * It exists for one honest reason: reaching the backend, loading the vision
 * models and opening the live socket takes a moment, and a white flash
 * followed by a jolt of content feels broken. So the mark draws itself on, a
 * hairline fills as the work completes, and the whole thing hands over with a
 * single soft fade.
 *
 * There is no fake progress. The bar advances on real milestones, and if a
 * step is slow it says which one rather than pretending.
 */
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useEffect, useState } from "react";

import { LogoMark } from "../design/Logo";
import "./preloader.css";

export interface PreloaderProps {
  /** What is happening right now, in plain words. */
  status?: string;
  /** 0–1. Omit for an indeterminate shimmer. */
  progress?: number;
  /** Rendered instead of the status once something has gone wrong. */
  error?: string | null;
  children?: React.ReactNode;
}

export function Preloader({ status, progress, error, children }: PreloaderProps) {
  const reduced = useReducedMotion();
  // A spinner that appears instantly for a 60 ms load is worse than no
  // spinner. Hold the whole thing back until the wait is real.
  const [visible, setVisible] = useState(false);

  useEffect(() => {
    const t = window.setTimeout(() => setVisible(true), 140);
    return () => window.clearTimeout(t);
  }, []);

  if (!visible && !error) return null;

  return (
    <motion.div
      className="preloader"
      initial={reduced ? false : { opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={reduced ? undefined : { opacity: 0 }}
      transition={{ duration: 0.32, ease: [0.16, 1, 0.3, 1] }}
      role={error ? "alert" : "status"}
      aria-live="polite"
    >
      <div className="preloader__stack">
        <motion.div
          className="preloader__mark"
          initial={reduced ? false : { scale: 0.94, opacity: 0 }}
          animate={{ scale: 1, opacity: 1 }}
          transition={{ type: "spring", stiffness: 260, damping: 30 }}
        >
          <LogoMark size={52} animate title={null} />
          {!error && !reduced ? (
            // A slow breath behind the mark, so a long wait still feels alive.
            <motion.span
              className="preloader__pulse"
              aria-hidden="true"
              animate={{ opacity: [0.16, 0.36, 0.16], scale: [1, 1.18, 1] }}
              transition={{ duration: 2.6, repeat: Infinity, ease: "easeInOut" }}
            />
          ) : null}
        </motion.div>

        <motion.p
          className="preloader__wordmark"
          initial={reduced ? false : { opacity: 0, y: 6 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ delay: 0.1, duration: 0.4, ease: [0.16, 1, 0.3, 1] }}
        >
          AEGIS
        </motion.p>

        {error ? null : (
          <div
            className="preloader__track"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={progress === undefined ? undefined : Math.round(progress * 100)}
            aria-label="Starting AEGIS"
          >
            <motion.span
              className={
                progress === undefined
                  ? "preloader__bar preloader__bar--indeterminate"
                  : "preloader__bar"
              }
              initial={false}
              animate={
                progress === undefined
                  ? undefined
                  : { transform: `scaleX(${Math.min(Math.max(progress, 0.04), 1)})` }
              }
              transition={{ type: "spring", stiffness: 120, damping: 26 }}
            />
          </div>
        )}

        <AnimatePresence mode="wait">
          <motion.p
            key={error ?? status ?? "idle"}
            className={error ? "preloader__error" : "preloader__status"}
            initial={reduced ? false : { opacity: 0, y: 4 }}
            animate={{ opacity: 1, y: 0 }}
            exit={reduced ? undefined : { opacity: 0, y: -4 }}
            transition={{ duration: 0.22 }}
          >
            {error ?? status ?? "Starting"}
          </motion.p>
        </AnimatePresence>

        {children ? <div className="preloader__actions">{children}</div> : null}
      </div>
    </motion.div>
  );
}

export default Preloader;
