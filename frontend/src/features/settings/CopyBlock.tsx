/**
 * A block of text the user is meant to copy: config, a command, a prompt.
 *
 * The copy button reports what actually happened. When the clipboard API is
 * unavailable — an insecure origin, or the browser refusing — it says so
 * instead of showing a success tick over nothing.
 */
import { Check, Copy, WarningCircle } from "@phosphor-icons/react";
import { motion, useReducedMotion } from "motion/react";
import { useEffect, useState } from "react";
import { springFast } from "../../design/motion";
import { cx } from "../../lib/cx";

export interface CopyBlockProps {
  label: string;
  description?: string;
  value: string;
  /** Fixed height in lines before the block scrolls. Defaults to unbounded. */
  maxLines?: number;
  /** Renders on one line without wrapping, for shell commands. */
  inline?: boolean;
}

type CopyState = "idle" | "copied" | "failed";

export function CopyBlock({
  label,
  description,
  value,
  maxLines,
  inline = false,
}: CopyBlockProps) {
  const reduced = useReducedMotion();
  const [state, setState] = useState<CopyState>("idle");

  useEffect(() => {
    if (state === "idle") return;
    const timer = window.setTimeout(() => setState("idle"), 2400);
    return () => window.clearTimeout(timer);
  }, [state]);

  async function copy() {
    try {
      if (!navigator.clipboard) throw new Error("no clipboard");
      await navigator.clipboard.writeText(value);
      setState("copied");
    } catch {
      setState("failed");
    }
  }

  return (
    <div className="copyblock">
      <div className="copyblock__head">
        <div className="copyblock__labels">
          <span className="t-label">{label}</span>
          {description ? (
            <span className="t-caption set-muted">{description}</span>
          ) : null}
        </div>
        <button
          type="button"
          className={cx("copyblock__btn", state !== "idle" && `copyblock__btn--${state}`)}
          onClick={() => void copy()}
          aria-label={`Copy ${label.toLowerCase()}`}
        >
          <motion.span
            key={state}
            className="copyblock__btn-inner"
            initial={reduced ? false : { opacity: 0, y: -3 }}
            animate={{ opacity: 1, y: 0 }}
            transition={reduced ? { duration: 0 } : springFast}
          >
            {state === "copied" ? (
              <>
                <Check size={14} aria-hidden="true" /> Copied
              </>
            ) : state === "failed" ? (
              <>
                <WarningCircle size={14} aria-hidden="true" /> Select and copy
              </>
            ) : (
              <>
                <Copy size={14} aria-hidden="true" /> Copy
              </>
            )}
          </motion.span>
        </button>
      </div>
      <pre
        className={cx("copyblock__pre", inline && "copyblock__pre--inline")}
        style={maxLines ? { maxHeight: `${maxLines * 1.55}em` } : undefined}
        tabIndex={0}
      >
        <code>{value}</code>
      </pre>
      {state === "failed" ? (
        <p className="t-caption set-warn" role="alert">
          This browser would not let the page write to the clipboard. Select the
          text above and copy it by hand.
        </p>
      ) : null}
    </div>
  );
}

export default CopyBlock;
