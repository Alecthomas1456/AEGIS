/**
 * Design tokens for the WebGL layer.
 *
 * three.js materials cannot read CSS custom properties, so this module reads
 * them once from `:root` at runtime. `tokens.css` stays the single source of
 * truth; the literals below are only a pre-paint fallback for the frame before
 * stylesheets resolve.
 */
const cache = new Map<string, string>();

function token(name: string, fallback: string): string {
  const hit = cache.get(name);
  if (hit) return hit;
  if (typeof document === "undefined") return fallback;
  const value = getComputedStyle(document.documentElement)
    .getPropertyValue(name)
    .trim();
  const resolved = value || fallback;
  cache.set(name, resolved);
  return resolved;
}

export interface SceneColors {
  accent: string;
  ok: string;
  warn: string;
  danger: string;
  violet: string;
  ink: string;
  line: string;
  surface: string;
  surface3: string;
}

/** Call inside render — never at module scope, so styles are already applied. */
export function sceneColors(): SceneColors {
  return {
    accent: token("--accent", "#0FA3B1"),
    ok: token("--ok", "#12A05C"),
    warn: token("--warn", "#C77A19"),
    danger: token("--danger", "#D42E38"),
    violet: token("--violet", "#6E5BE0"),
    ink: token("--text", "#0B0F12"),
    line: token("--text-3", "#8B98A3"),
    surface: token("--surface", "#FFFFFF"),
    surface3: token("--surface-3", "#EEF2F4"),
  };
}

/** Marker colour for a person, by status. Pets get their own hue. */
export function personColor(
  status: string,
  isPet: boolean,
  colors: SceneColors,
): string {
  if (isPet) return colors.violet;
  if (status === "watchlist") return colors.danger;
  if (status === "known") return colors.ok;
  return colors.warn;
}
