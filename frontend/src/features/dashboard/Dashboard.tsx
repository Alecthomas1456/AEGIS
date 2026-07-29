import { ArrowClockwise, VideoCamera, WifiSlash } from "@phosphor-icons/react";
import { useMemo, useState } from "react";
import { Button, Card, Empty } from "../../design/primitives";
import { useIncidentHistory } from "../../hooks/useIncidents";
import {
  isStreaming,
  useCameras,
  useVisibleCameras,
} from "../shared/cameras";
import { severityRank } from "../shared/incident";
import { personsByCamera, useScene } from "../shared/scene";
import { useNow } from "../shared/time";
import { DashboardIncidents } from "./DashboardIncidents";
import { HeroCamera } from "./HeroCamera";
import { ModeCard } from "./ModeCard";
import { StatTiles } from "./StatTiles";
import { StatusCard } from "./StatusCard";
import "./dashboard.css";

/** Beyond this the newest frame is old enough that "live" would be a lie. */
const STALE_AFTER_S = 8;

/** The house, right now: one big picture and the three things you act on. */
export function Dashboard() {
  const now = useNow();
  const scene = useScene();
  const configured = useCameras();
  const cameras = useVisibleCameras(configured.data, scene.data);
  const {
    incidents,
    loading: incidentsLoading,
    error: incidentsError,
  } = useIncidentHistory(30_000);

  const [chosenId, setChosenId] = useState<string | null>(null);

  const open = useMemo(
    () =>
      incidents.filter(
        (i) => i.status === "open" || i.status === "acknowledged",
      ),
    [incidents],
  );

  // What deserves the big frame: the camera behind the worst open incident,
  // else the busiest camera, else the first one.
  const priorityId = useMemo(() => {
    // Only cameras that can actually show a picture are candidates.
    const live = cameras.filter(isStreaming);
    const ids = new Set(live.map((c) => c.cam_id));
    const ranked = [...open].sort(
      (a, b) =>
        severityRank(b.severity) - severityRank(a.severity) || b.ts - a.ts,
    );
    const fromIncident = ranked.find(
      (i) => i.camera_id !== null && ids.has(i.camera_id),
    )?.camera_id;
    if (fromIncident) return fromIncident;

    let busiest: string | null = null;
    let mostPeople = 0;
    for (const [camId, count] of personsByCamera(scene.data)) {
      if (count > mostPeople && ids.has(camId)) {
        busiest = camId;
        mostPeople = count;
      }
    }
    return busiest ?? live[0]?.cam_id ?? cameras[0]?.cam_id ?? null;
  }, [cameras, open, scene.data]);

  const heroId =
    chosenId && cameras.some((c) => c.cam_id === chosenId)
      ? chosenId
      : priorityId;

  const heroPersons = heroId
    ? (scene.data?.by_camera[heroId]?.persons ?? [])
    : [];
  const peopleOnHero = heroPersons.length;
  const unrecognisedOnHero = heroPersons.filter(
    (p) => p.status !== "known",
  ).length;
  const peopleTotal = scene.data?.persons.length ?? 0;
  const stale =
    scene.data !== null && scene.data.scene_age_s > STALE_AFTER_S;
  const offline = scene.error !== null && scene.data === null;
  const camerasOnline = scene.data?.cameras_running ?? 0;

  // The hero's own caption — the page-wide picture belongs to the status card.
  const heroLine =
    peopleOnHero === 0
      ? `${camerasOnline} ${camerasOnline === 1 ? "camera is" : "cameras are"} watching`
      : unrecognisedOnHero > 0
        ? `${unrecognisedOnHero} not recognised`
        : "Everyone recognised";

  return (
    <div className="dash">
      <div className="dash__grid">
        <div className="dash__hero">
          {configured.loading && cameras.length === 0 ? (
            <div className="hero hero--loading" />
          ) : cameras.length === 0 ? (
            <Card padding="none" className="dash__hero-empty">
              {offline ? (
                <Empty
                  icon={<WifiSlash size={22} />}
                  title="AEGIS is not responding"
                  description="There is no live view while the backend is unreachable."
                  action={
                    <Button
                      variant="secondary"
                      icon={<ArrowClockwise size={16} />}
                      onClick={configured.reload}
                    >
                      Try again
                    </Button>
                  }
                />
              ) : (
                <Empty
                  icon={<VideoCamera size={22} />}
                  title="No cameras yet"
                  description="Add a webcam or an RTSP stream in Settings and the live view starts here."
                />
              )}
            </Card>
          ) : (
            <HeroCamera
              cameras={cameras}
              activeId={heroId}
              onSelect={setChosenId}
              statusLine={heroLine}
              personCount={peopleOnHero}
              stale={stale}
            />
          )}
        </div>

        <div className="dash__side">
          <StatusCard
            openIncidents={open}
            peopleOnCamera={peopleTotal}
            camerasRunning={camerasOnline}
            now={now}
            offline={offline}
          />
          <ModeCard />
          <DashboardIncidents
            incidents={open}
            now={now}
            loading={incidentsLoading && !incidentsError}
            error={incidentsError}
          />
        </div>
      </div>

      <StatTiles
        camerasOnline={camerasOnline}
        camerasTotal={cameras.length}
      />
    </div>
  );
}

export default Dashboard;
