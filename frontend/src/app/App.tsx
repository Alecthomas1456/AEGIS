import { Suspense, lazy, useCallback, useEffect, useMemo, useState } from "react";

import { WarningCircle } from "@phosphor-icons/react";
import { Button, Spinner } from "../design/primitives";

// Route-level code splitting. The 3D house pulls in three.js and the map pulls
// in maplibre-gl; neither is needed to render the dashboard, which is the page
// people actually open. They load on first navigation instead.
const House3D = lazy(() =>
  import("../features/house").then((m) => ({ default: m.House3D })),
);
const GeoMap = lazy(() => import("../features/map").then((m) => ({ default: m.GeoMap })));
const SpacesTab = lazy(() =>
  import("../features/spaces").then((m) => ({ default: m.SpacesTab })),
);
import { LockScreen, useAuth } from "../features/auth";
import { Dashboard } from "../features/dashboard";
import { IncidentFeed } from "../features/incidents";
import { LivePage } from "../features/live";
import { Onboarding } from "../features/onboarding";
import { PeoplePage } from "../features/people";
import { Settings } from "../features/settings";
import { SignalsTab } from "../features/signals";
import { useAegisStore } from "../store/useAegisStore";
import { restartAegisClients, startAegisClients, stopAegisClients } from "../ws/client";
import { NotificationsPanel } from "./NotificationsPanel";
import { Preloader } from "./Preloader";
import { Shell } from "./Shell";
import { routeFromHash, subrouteFromHash, type RouteId } from "./routes";

/**
 * The application root.
 *
 * Three states, in order of precedence:
 *   1. nothing configured yet  → onboarding
 *   2. configured, signed out  → the lock screen
 *   3. signed in               → the console
 *
 * The live WebSocket only opens once we are actually authenticated. Opening it
 * earlier just earns a 4401 close and a pointless reconnect cycle.
 */
export function App() {
  const { status, loading, error, refresh } = useAuth();
  const [active, setActive] = useState<RouteId>(() => routeFromHash(window.location.hash));
  const [section, setSection] = useState<string | null>(() =>
    subrouteFromHash(window.location.hash),
  );

  const authRequired = useAegisStore((s) => s.authRequired);
  const connected = useAegisStore((s) => s.wsConnected);
  const mode = useAegisStore((s) => s.mode);
  const signedIn = Boolean(status?.authenticated) && !authRequired;

  // Onboarding shows until the user has been through it and chosen to leave —
  // NOT until a passcode exists. Every setup step is skippable, so gating on
  // `setup_required` (which only means "no passcode") sent anyone who skipped
  // the passcode straight back into setup when they pressed "Open the
  // dashboard": an inescapable loop.
  const needsOnboarding = status !== null && !status.setup_completed;

  // A console anyone on the network can open is worth saying out loud, on
  // every page, until it is fixed.
  const passcodeMissing = status !== null && !status.configured;

  useEffect(() => {
    const onHashChange = () => {
      setActive(routeFromHash(window.location.hash));
      setSection(subrouteFromHash(window.location.hash));
    };
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  useEffect(() => {
    if (!signedIn) return undefined;
    startAegisClients();
    return () => stopAegisClients();
  }, [signedIn]);

  const navigate = useCallback((id: RouteId, sub?: string) => {
    window.location.hash = sub ? `#/${id}/${sub}` : `#/${id}`;
    setActive(id);
    setSection(sub ?? null);
  }, []);

  const handleSignedIn = useCallback(async () => {
    await refresh();
    restartAegisClients();
  }, [refresh]);

  const page = useMemo(() => {
    switch (active) {
      case "live":
        return <LivePage />;
      case "people":
        return <PeoplePage />;
      case "incidents":
        return <IncidentFeed />;
      case "house":
        return <House3D />;
      case "map":
        return <GeoMap />;
      case "signals":
        return <SignalsTab />;
      case "spaces":
        return <SpacesTab />;
      case "settings":
        return <Settings section={section} />;
      case "dashboard":
      default:
        return <Dashboard />;
    }
  }, [active, section]);

  if (loading) {
    return <Preloader status="Connecting to AEGIS" />;
  }

  // No status at all means the backend never answered. Saying so — and saying
  // what to do about it — beats a lock screen that cannot possibly work.
  if (status === null) {
    return (
      <Preloader
        error={
          error ??
          "AEGIS is not responding. Start the backend with ./run.sh, then try again."
        }
      >
        <Button onClick={() => void refresh()}>Try again</Button>
      </Preloader>
    );
  }

  if (needsOnboarding) {
    return <Onboarding onFinish={handleSignedIn} />;
  }

  if (!signedIn) {
    return <LockScreen onUnlocked={handleSignedIn} />;
  }

  return (
    <Shell
      active={active}
      onNavigate={navigate}
      mode={mode?.label ?? "Home"}
      connection={connected ? "online" : "connecting"}
      notificationsSlot={
        <NotificationsPanel onOpenIncidents={() => navigate("incidents")} />
      }
      animateLogo
    >
      {passcodeMissing ? (
        <div className="app-warning" role="status">
          <WarningCircle size={18} weight="fill" aria-hidden="true" />
          <span className="t-label">
            No passcode is set, so anyone on your network can open this console.
          </span>
          <Button size="sm" variant="secondary" onClick={() => navigate("settings", "security")}>
            Set one
          </Button>
        </div>
      ) : null}
      <Suspense fallback={<RouteLoading />}>{page}</Suspense>
    </Shell>
  );
}

function RouteLoading() {
  return (
    <div className="route-loading" role="status" aria-live="polite">
      <Spinner size={20} />
      <span className="t-caption">Loading</span>
    </div>
  );
}

export default App;
