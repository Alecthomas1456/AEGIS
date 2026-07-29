import { X } from "@phosphor-icons/react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useEffect, useId, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { cx } from "../../lib/cx";
import { useFocusTrap } from "../../lib/useFocusTrap";
import { springSpatial } from "../motion";

export type OverlayPlacement = "center" | "right" | "bottom";

export interface OverlayProps {
  open: boolean;
  onClose: () => void;
  title: string;
  description?: string;
  placement?: OverlayPlacement;
  /** Footer actions, right-aligned. */
  footer?: ReactNode;
  /** Hide the close button when the caller supplies its own dismissal. */
  hideClose?: boolean;
  className?: string;
  children?: ReactNode;
}

const enterFrom: Record<
  OverlayPlacement,
  { x?: number; y?: number; scale?: number }
> = {
  center: { y: 12, scale: 0.98 },
  right: { x: 32 },
  bottom: { y: 32 },
};

const dialogClass: Record<OverlayPlacement, string> = {
  center: "dialog--modal",
  right: "dialog--sheet-right",
  bottom: "dialog--sheet-bottom",
};

/**
 * Portalled, focus-trapped dialog. Shared implementation behind `Modal`
 * (centred) and `Sheet` (edge-anchored).
 */
export function Overlay({
  open,
  onClose,
  title,
  description,
  placement = "center",
  footer,
  hideClose = false,
  className,
  children,
}: OverlayProps) {
  const reduced = useReducedMotion();
  const panelRef = useRef<HTMLDivElement>(null);
  const id = useId();
  useFocusTrap(panelRef, open);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onClose();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.body.style.overflow = previousOverflow;
    };
  }, [open, onClose]);

  if (typeof document === "undefined") return null;

  const from = enterFrom[placement];
  const transition = reduced ? { duration: 0 } : springSpatial;

  return createPortal(
    <AnimatePresence>
      {open ? (
        <motion.div
          className={cx("overlay", `overlay--${placement}`)}
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: reduced ? 0 : 0.16 }}
          onMouseDown={(e) => {
            if (e.target === e.currentTarget) onClose();
          }}
        >
          <motion.div
            ref={panelRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby={`${id}-title`}
            aria-describedby={description ? `${id}-desc` : undefined}
            tabIndex={-1}
            className={cx("dialog", dialogClass[placement], className)}
            initial={{ opacity: 0, ...from }}
            animate={{ opacity: 1, x: 0, y: 0, scale: 1 }}
            exit={{ opacity: 0, ...from }}
            transition={transition}
          >
            {placement === "bottom" ? (
              <div className="sheet-grabber" aria-hidden="true" />
            ) : null}
            <div className="dialog__header">
              <div className="dialog__titles">
                <h2 className="t-title-2" id={`${id}-title`}>
                  {title}
                </h2>
                {description ? (
                  <p className="dialog__desc t-caption" id={`${id}-desc`}>
                    {description}
                  </p>
                ) : null}
              </div>
              {hideClose ? null : (
                <button
                  type="button"
                  className="dialog__close"
                  onClick={onClose}
                  aria-label="Close"
                >
                  <X size={16} aria-hidden="true" />
                </button>
              )}
            </div>
            <div className="dialog__body">{children}</div>
            {footer ? <div className="dialog__footer">{footer}</div> : null}
          </motion.div>
        </motion.div>
      ) : null}
    </AnimatePresence>,
    document.body,
  );
}

export default Overlay;
