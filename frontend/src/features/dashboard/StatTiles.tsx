import { Card, Skeleton, Stat } from "../../design/primitives";
import { useResource } from "../../hooks/useApi";
import "./dashboard.css";

/** `GET /api/stats`. Only the fields this row shows. */
interface StatsResponse {
  events_today: number;
  events_week: number;
  total_persons: number;
  known: number;
  unknown: number;
  /** Events per hour for today, midnight first. */
  hourly: number[];
}

interface ClipRow {
  id: string;
}

/** Above this the count is shown as "50+" rather than pretending to be exact. */
const CLIP_LIMIT = 50;

export interface StatTilesProps {
  camerasOnline: number;
  camerasTotal: number;
}

/**
 * Four numbers worth glancing at. Only the events tile has a sparkline —
 * that is the only series the backend actually keeps.
 */
export function StatTiles({ camerasOnline, camerasTotal }: StatTilesProps) {
  const stats = useResource<StatsResponse>("/api/stats", 60_000);
  const clips = useResource<ClipRow[]>(`/api/clips?limit=${CLIP_LIMIT}`, 120_000);

  if (stats.loading && !stats.data) {
    return (
      <div className="tiles">
        {[0, 1, 2, 3].map((i) => (
          <Card key={i} padding="md">
            <Skeleton height={12} width="52%" />
            <div style={{ height: "var(--s-3)" }} />
            <Skeleton height={30} width="38%" />
          </Card>
        ))}
      </div>
    );
  }

  const data = stats.data;
  const clipCount = clips.data?.length ?? 0;
  const clipLabel =
    clipCount >= CLIP_LIMIT ? `${CLIP_LIMIT}+` : String(clipCount);

  return (
    <div className="tiles">
      <Card padding="md">
        <Stat
          size="md"
          label="People known"
          value={data ? data.known : "—"}
        />
      </Card>
      <Card padding="md">
        <Stat
          size="md"
          label="Events today"
          value={data ? data.events_today : "—"}
          sparkline={data?.hourly}
        />
      </Card>
      <Card padding="md">
        <Stat
          size="md"
          label="Clips recorded"
          value={clips.error ? "—" : clipLabel}
        />
      </Card>
      <Card padding="md">
        <Stat
          size="md"
          label="Cameras online"
          value={camerasOnline}
          unit={`of ${camerasTotal}`}
        />
      </Card>
    </div>
  );
}

export default StatTiles;
