import {
  CheckCircle,
  Info,
  WarningCircle,
  WarningOctagon,
  X,
} from "@phosphor-icons/react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { cx } from "../../lib/cx";
import { uid } from "../../lib/id";
import { springFast } from "../motion";

export type ToastTone = "info" | "success" | "warn" | "danger";

export interface ToastOptions {
  title: string;
  /** Optional second line. Keep it to one plain sentence. */
  body?: string;
  tone?: ToastTone;
  /** Milliseconds before auto-dismiss. Pass 0 to keep it until dismissed. */
  duration?: number;
}

export interface ToastRecord extends ToastOptions {
  id: string;
}

interface ToastApi {
  /** Show a toast. Returns its id so it can be dismissed early. */
  toast: (options: ToastOptions) => string;
  dismiss: (id: string) => void;
  clear: () => void;
}

const ToastContext = createContext<ToastApi | null>(null);

const ICONS: Record<ToastTone, typeof Info> = {
  info: Info,
  success: CheckCircle,
  warn: WarningCircle,
  danger: WarningOctagon,
};

const DEFAULT_DURATION = 5000;
const MAX_VISIBLE = 4;

/** Access the toast API. Must be used under `<ToastProvider>`. */
export function useToast(): ToastApi {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error("useToast must be used inside <ToastProvider>");
  return ctx;
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastRecord[]>([]);

  const dismiss = useCallback((id: string) => {
    setItems((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const clear = useCallback(() => setItems([]), []);

  const toast = useCallback((options: ToastOptions) => {
    const id = uid("toast");
    setItems((prev) => [...prev, { ...options, id }].slice(-MAX_VISIBLE));
    return id;
  }, []);

  const api = useMemo<ToastApi>(
    () => ({ toast, dismiss, clear }),
    [toast, dismiss, clear],
  );

  return (
    <ToastContext.Provider value={api}>
      {children}
      <div className="toast-region" role="region" aria-label="Notifications">
        <AnimatePresence initial={false}>
          {items.map((item) => (
            <ToastItem key={item.id} toast={item} onDismiss={dismiss} />
          ))}
        </AnimatePresence>
      </div>
    </ToastContext.Provider>
  );
}

interface ToastItemProps {
  toast: ToastRecord;
  onDismiss: (id: string) => void;
}

/**
 * One toast owns exactly one timer, created on mount and cleared on unmount.
 * Hovering or focusing the toast pauses the countdown.
 */
function ToastItem({ toast, onDismiss }: ToastItemProps) {
  const reduced = useReducedMotion();
  const duration = toast.duration ?? DEFAULT_DURATION;
  const [paused, setPaused] = useState(false);
  const remainingRef = useRef(duration);
  const startedRef = useRef(0);

  useEffect(() => {
    if (duration <= 0 || paused) return;
    startedRef.current = Date.now();
    const timer = window.setTimeout(
      () => onDismiss(toast.id),
      remainingRef.current,
    );
    return () => {
      window.clearTimeout(timer);
      remainingRef.current = Math.max(
        0,
        remainingRef.current - (Date.now() - startedRef.current),
      );
    };
  }, [duration, paused, toast.id, onDismiss]);

  const tone = toast.tone ?? "info";
  const Icon = ICONS[tone];

  return (
    <motion.div
      layout={!reduced}
      initial={reduced ? { opacity: 0 } : { opacity: 0, y: 12, scale: 0.98 }}
      animate={{ opacity: 1, y: 0, scale: 1 }}
      exit={reduced ? { opacity: 0 } : { opacity: 0, scale: 0.98 }}
      transition={reduced ? { duration: 0 } : springFast}
      drag={reduced ? false : "x"}
      dragConstraints={{ left: 0, right: 0 }}
      dragElastic={0.6}
      onDragEnd={(_, info) => {
        if (Math.abs(info.offset.x) > 80) onDismiss(toast.id);
      }}
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      onFocus={() => setPaused(true)}
      onBlur={() => setPaused(false)}
    >
      <div
        role="status"
        aria-live={tone === "danger" ? "assertive" : "polite"}
        className={cx("toast", `toast--${tone}`)}
        onClick={() => onDismiss(toast.id)}
      >
        <span className="toast__icon" aria-hidden="true">
          <Icon size={18} />
        </span>
        <span className="toast__text">
          <span className="toast__title t-label">{toast.title}</span>
          {toast.body ? (
            <span className="toast__body t-caption">{toast.body}</span>
          ) : null}
        </span>
        <button
          type="button"
          className="toast__close"
          aria-label={`Dismiss notification: ${toast.title}`}
          onClick={(e) => {
            e.stopPropagation();
            onDismiss(toast.id);
          }}
        >
          <X size={14} aria-hidden="true" />
        </button>
      </div>
    </motion.div>
  );
}

export default ToastProvider;
