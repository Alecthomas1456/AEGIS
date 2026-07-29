import { useEffect, useState } from "react";

/**
 * True on narrow viewports, where floating HUD panels would cover most of the
 * model and the layout stacks instead.
 */
export function useIsCompact(maxWidth = 760): boolean {
  const [compact, setCompact] = useState(
    () =>
      typeof window !== "undefined" &&
      window.matchMedia(`(max-width: ${maxWidth}px)`).matches,
  );

  // The initial value already comes from `matchMedia`, so the effect only has
  // to subscribe — re-reading here would be a redundant render.
  useEffect(() => {
    const query = window.matchMedia(`(max-width: ${maxWidth}px)`);
    const onChange = (e: MediaQueryListEvent) => setCompact(e.matches);
    query.addEventListener("change", onChange);
    return () => query.removeEventListener("change", onChange);
  }, [maxWidth]);

  return compact;
}
