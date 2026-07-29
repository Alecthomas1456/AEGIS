import {
  Broadcast,
  Cube,
  Gauge,
  GearSix,
  MapTrifold,
  ShieldWarning,
  Users,
  VideoCamera,
  WifiHigh,
  type Icon,
} from "@phosphor-icons/react";

/** Every top-level destination in the console. */
export type RouteId =
  | "dashboard"
  | "live"
  | "people"
  | "incidents"
  | "house"
  | "map"
  | "signals"
  | "spaces"
  | "settings";

export interface RouteDef {
  id: RouteId;
  /** Sentence case, one word where possible — this is the nav label. */
  label: string;
  icon: Icon;
  /** One-line description used for tooltips and empty placeholders. */
  summary: string;
}

export const ROUTES: readonly RouteDef[] = [
  {
    id: "dashboard",
    label: "Dashboard",
    icon: Gauge,
    summary: "Live overview of the house right now",
  },
  {
    id: "live",
    label: "Live",
    icon: VideoCamera,
    summary: "Every camera, side by side, with replay",
  },
  {
    id: "people",
    label: "People",
    icon: Users,
    summary: "Everyone AEGIS has seen, and what it knows about them",
  },
  {
    id: "incidents",
    label: "Incidents",
    icon: ShieldWarning,
    summary: "Things worth your attention, newest first",
  },
  {
    id: "house",
    label: "House",
    icon: Cube,
    summary: "The house in 3D, with people placed in real time",
  },
  {
    id: "map",
    label: "Map",
    icon: MapTrifold,
    summary: "Where the property sits, in streets and satellite",
  },
  {
    id: "signals",
    label: "Signals",
    icon: WifiHigh,
    summary: "WiFi sensing: presence, movement and vitals",
  },
  {
    id: "spaces",
    label: "Spaces",
    icon: Broadcast,
    summary: "Scanned 3D captures of your homes",
  },
  {
    id: "settings",
    label: "Settings",
    icon: GearSix,
    summary: "Cameras, sensors, modes and your agent connection",
  },
] as const;

export const DEFAULT_ROUTE: RouteId = "dashboard";

export function routeById(id: RouteId): RouteDef {
  const found = ROUTES.find((r) => r.id === id);
  if (!found) throw new Error(`Unknown route: ${id}`);
  return found;
}

/** Reads a route id from the URL hash, falling back to the dashboard. */
export function routeFromHash(hash: string): RouteId {
  // Only the first segment names the page. A second one addresses something
  // within it — `#/settings/security` deep-links to the Security section —
  // so it must not stop the route from resolving.
  const [candidate] = hash.replace(/^#\/?/, "").split("/");
  const found = ROUTES.find((r) => r.id === candidate);
  return found ? found.id : DEFAULT_ROUTE;
}

/** The part after the route, e.g. "security" in `#/settings/security`. */
export function subrouteFromHash(hash: string): string | null {
  const parts = hash.replace(/^#\/?/, "").split("/");
  return parts.length > 1 && parts[1] ? parts[1] : null;
}
