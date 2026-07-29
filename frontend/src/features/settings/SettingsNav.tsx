/**
 * The section rail beside Settings.
 *
 * Settings is one long page on purpose — everything is searchable with the
 * browser and nothing is hidden two clicks deep — but a long page needs a map.
 * This is that map: it tracks which section is actually in view, and it is how
 * "Set one" on the no-passcode warning lands you directly on Security.
 */
import { useEffect, useRef, useState } from "react";
import { motion, useReducedMotion } from "motion/react";

import "./settings-nav.css";

export interface SettingsNavItem {
  id: string;
  label: string;
  /** Shown as a small dot: something here needs the user's attention. */
  attention?: boolean;
}

export interface SettingsNavProps {
  items: readonly SettingsNavItem[];
  /** Section to scroll to on mount, from the URL. */
  initial?: string | null;
}

export function SettingsNav({ items, initial }: SettingsNavProps) {
  const reduced = useReducedMotion();
  const [active, setActive] = useState<string>(items[0]?.id ?? "");
  // While a click-scroll is in flight the observer would fight it, flicking
  // the highlight through every section on the way past.
  const scrolling = useRef(false);

  useEffect(() => {
    const sections = items
      .map((i) => document.getElementById(i.id))
      .filter((el): el is HTMLElement => el !== null);
    if (!sections.length) return undefined;

    const observer = new IntersectionObserver(
      (entries) => {
        if (scrolling.current) return;
        // The topmost section that is meaningfully on screen wins.
        const visible = entries
          .filter((e) => e.isIntersecting)
          .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
        if (visible[0]) setActive(visible[0].target.id);
      },
      // Bias the band towards the upper half so the highlight matches what
      // the eye is reading, not what is scrolling off the bottom.
      { rootMargin: "-96px 0px -55% 0px", threshold: 0 },
    );
    sections.forEach((el) => observer.observe(el));
    return () => observer.disconnect();
  }, [items]);

  const goTo = (id: string) => {
    const el = document.getElementById(id);
    if (!el) return;
    scrolling.current = true;
    setActive(id);
    el.scrollIntoView({
      behavior: reduced ? "auto" : "smooth",
      block: "start",
    });
    // Give focus to the section so keyboard and screen-reader users land
    // there too, not just the viewport.
    el.setAttribute("tabindex", "-1");
    el.focus({ preventScroll: true });
    window.setTimeout(() => {
      scrolling.current = false;
    }, reduced ? 0 : 600);
  };

  useEffect(() => {
    if (!initial) return;
    if (!items.some((i) => i.id === initial)) return;
    // Wait a frame for the sections to exist before scrolling to one.
    const t = window.setTimeout(() => goTo(initial), 60);
    return () => window.clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initial]);

  return (
    <nav className="set-nav" aria-label="Settings sections">
      <ul className="set-nav__list">
        {items.map((item) => {
          const isActive = item.id === active;
          return (
            <li key={item.id}>
              <button
                type="button"
                className={`set-nav__item${isActive ? " is-active" : ""}`}
                aria-current={isActive ? "true" : undefined}
                onClick={() => goTo(item.id)}
              >
                {isActive ? (
                  <motion.span
                    layoutId="set-nav-active"
                    className="set-nav__pill"
                    aria-hidden="true"
                    transition={
                      reduced
                        ? { duration: 0 }
                        : { type: "spring", stiffness: 420, damping: 38 }
                    }
                  />
                ) : null}
                <span className="set-nav__label">{item.label}</span>
                {item.attention ? (
                  <span className="set-nav__dot" aria-label="needs attention" />
                ) : null}
              </button>
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

export default SettingsNav;
