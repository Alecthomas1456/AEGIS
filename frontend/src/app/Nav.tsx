import { motion, useReducedMotion } from "motion/react";
import { useId } from "react";
import { Tooltip } from "../design/primitives";
import { springFast } from "../design/motion";
import { ROUTES, type RouteId } from "./routes";

export interface NavProps {
  active: RouteId;
  onNavigate: (id: RouteId) => void;
}

/**
 * Primary navigation. Rendered twice by the shell: as the centre of the header
 * pill on wide screens, and as a bottom rail below 900px. Both share one
 * `layoutId` group per instance so the active pill slides.
 */
export function Nav({ active, onNavigate }: NavProps) {
  const reduced = useReducedMotion();
  const groupId = useId();

  return (
    <nav className="nav" aria-label="Primary">
      {ROUTES.map((route) => {
        const Icon = route.icon;
        const current = route.id === active;
        return (
          // Tooltips sit below the pill: above, they would be clipped by the
          // top of the viewport. They carry the labels in the icon-only range.
          <Tooltip key={route.id} label={route.label} side="bottom">
            <button
              type="button"
              className="nav__item"
              aria-current={current ? "page" : undefined}
              onClick={() => onNavigate(route.id)}
            >
              {current ? (
                <motion.span
                  layoutId={`nav-pill-${groupId}`}
                  className="nav__pill"
                  transition={reduced ? { duration: 0 } : springFast}
                />
              ) : null}
              <span className="nav__content">
                <Icon size={18} aria-hidden="true" />
                <span className="nav__label">{route.label}</span>
              </span>
            </button>
          </Tooltip>
        );
      })}
    </nav>
  );
}

/** Compact icon rail shown at the bottom of small screens. */
export function NavRail({ active, onNavigate }: NavProps) {
  return (
    <div className="rail">
      <nav className="rail__scroller" aria-label="Primary">
        {ROUTES.map((route) => {
          const Icon = route.icon;
          const current = route.id === active;
          return (
            <button
              key={route.id}
              type="button"
              className="rail__item"
              aria-current={current ? "page" : undefined}
              onClick={() => onNavigate(route.id)}
            >
              <Icon size={20} aria-hidden="true" />
              {route.label}
            </button>
          );
        })}
      </nav>
    </div>
  );
}

export default Nav;
