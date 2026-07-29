import { Bell, ShieldCheck } from "@phosphor-icons/react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import type { ReactNode } from "react";
import { Logo } from "../design/Logo";
import { pageTransition } from "../design/motion";
import { Badge, Tooltip } from "../design/primitives";
import { Nav, NavRail } from "./Nav";
import { routeById, type RouteId } from "./routes";
import "./shell.css";

export type ConnectionStatus = "online" | "connecting" | "offline";

const CONNECTION_LABEL: Record<ConnectionStatus, string> = {
  online: "Connected",
  connecting: "Connecting",
  offline: "Offline",
};

export interface ShellProps {
  active: RouteId;
  onNavigate: (id: RouteId) => void;
  children: ReactNode;

  /** Current security mode, e.g. "Home" or "Away". Rendered as a chip. */
  mode?: string;
  /** Called when the mode chip is activated. Omit to render it read-only. */
  onModeClick?: () => void;
  /** Replaces the default mode chip entirely. */
  modeSlot?: ReactNode;

  /** Unread notification count shown on the bell. */
  unreadCount?: number;
  onNotificationsClick?: () => void;
  /** Replaces the default bell. */
  notificationsSlot?: ReactNode;

  /** Live connection state to the backend. */
  connection?: ConnectionStatus;

  /** Extra controls rendered at the far right of the header pill. */
  headerExtra?: ReactNode;
  /** Draw the logo on once at boot. */
  animateLogo?: boolean;
  /** Repeat the route name as a heading above the page. Off by default: the
   *  nav already says where you are, so it was pure duplication. */
  showPageHeader?: boolean;
  /** Right-aligned controls in the page title row. */
  pageActions?: ReactNode;
}

/**
 * The application chrome: floating header pill, primary navigation, and the
 * page area. It knows nothing about any feature — pages are passed in as
 * `children` and the header slots take plain data or nodes.
 */
export function Shell({
  active,
  onNavigate,
  children,
  mode,
  onModeClick,
  modeSlot,
  unreadCount = 0,
  onNotificationsClick,
  notificationsSlot,
  connection = "connecting",
  headerExtra,
  animateLogo = false,
  showPageHeader = false,
  pageActions,
}: ShellProps) {
  const reduced = useReducedMotion();
  const route = routeById(active);

  return (
    <div className="shell">
      <header className="shell__header">
        <div className="headerbar">
          <div className="headerbar__brand">
            <Logo size={26} animate={animateLogo} />
          </div>

          <div className="headerbar__nav">
            <Nav active={active} onNavigate={onNavigate} />
          </div>

          <div className="headerbar__aside">
            {modeSlot ??
              (mode ? <ModeChip mode={mode} onClick={onModeClick} /> : null)}

            {notificationsSlot ?? (
              <Tooltip label="Notifications">
                <button
                  type="button"
                  className="icon-button"
                  onClick={onNotificationsClick}
                  aria-label={
                    unreadCount > 0
                      ? `Notifications, ${unreadCount} unread`
                      : "Notifications"
                  }
                >
                  <Bell size={18} aria-hidden="true" />
                  {unreadCount > 0 ? (
                    <span className="icon-button__count" aria-hidden="true">
                      {unreadCount > 99 ? "99+" : unreadCount}
                    </span>
                  ) : null}
                </button>
              </Tooltip>
            )}

            <ConnectionDot status={connection} />
            {headerExtra}
          </div>
        </div>
      </header>

      <main className="shell__main" id="main">
        {showPageHeader ? (
          <div className="page-header">
            <div className="page-header__text">
              <h1 className="t-title-1">{route.label}</h1>
              <p className="page-header__summary t-caption">{route.summary}</p>
            </div>
            {pageActions ? <div>{pageActions}</div> : null}
          </div>
        ) : null}

        <AnimatePresence mode="wait" initial={false}>
          <motion.div
            key={active}
            variants={pageTransition}
            initial={reduced ? false : "initial"}
            animate="animate"
            exit={reduced ? undefined : "exit"}
          >
            {children}
          </motion.div>
        </AnimatePresence>
      </main>

      <NavRail active={active} onNavigate={onNavigate} />
    </div>
  );
}

function ModeChip({ mode, onClick }: { mode: string; onClick?: () => void }) {
  const content = (
    <Badge tone="accent" size="lg">
      <ShieldCheck size={13} aria-hidden="true" />
      {mode}
    </Badge>
  );

  if (!onClick) {
    return <span aria-label={`Security mode: ${mode}`}>{content}</span>;
  }

  return (
    <Tooltip label="Change security mode">
      <button
        type="button"
        onClick={onClick}
        aria-label={`Security mode: ${mode}. Change it.`}
        style={{ display: "inline-flex", borderRadius: "var(--r-pill)" }}
      >
        {content}
      </button>
    </Tooltip>
  );
}

function ConnectionDot({ status }: { status: ConnectionStatus }) {
  const label = CONNECTION_LABEL[status];
  return (
    <Tooltip label={label}>
      <span
        className={`conn conn--${status}`}
        role="status"
        aria-label={`Backend connection: ${label}`}
      >
        <span className="conn__dot" aria-hidden="true" />
        <span className="conn__label t-caption">{label}</span>
      </span>
    </Tooltip>
  );
}

export default Shell;
