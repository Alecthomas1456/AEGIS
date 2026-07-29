import { ShieldCheck, WifiSlash } from "@phosphor-icons/react";
import { motion, useReducedMotion } from "motion/react";
import { useState } from "react";
import { fadeRise, maybe, stagger } from "../../design/motion";
import { Badge, Card, Empty, SkeletonText } from "../../design/primitives";
import type { IncidentMsg } from "../../types/messages";
import { IncidentDetail } from "../incidents/IncidentDetail";
import { IncidentRow } from "../incidents/IncidentRow";
import "./dashboard.css";

const SHOWN = 5;

export interface DashboardIncidentsProps {
  incidents: IncidentMsg[];
  now: number;
  loading: boolean;
  /** Set when the list could not be loaded — "nothing open" would be a guess. */
  error?: string | null;
}

/** The five open incidents you would look at first. */
export function DashboardIncidents({
  incidents,
  now,
  loading,
  error = null,
}: DashboardIncidentsProps) {
  const reduced = useReducedMotion();
  const [detailId, setDetailId] = useState<string | null>(null);
  const [detailOpen, setDetailOpen] = useState(false);

  const shown = incidents.slice(0, SHOWN);
  const detail = incidents.find((i) => i.id === detailId) ?? null;

  return (
    <>
      <Card
        padding="sm"
        title="Open incidents"
        action={
          incidents.length > 0 ? (
            <Badge tone="warn">{incidents.length}</Badge>
          ) : null
        }
        className="dashfeed"
      >
        {loading && incidents.length === 0 ? (
          <div className="dashfeed__loading">
            <SkeletonText lines={4} />
          </div>
        ) : shown.length === 0 && error ? (
          <Empty
            icon={<WifiSlash size={22} />}
            title="Incidents could not be loaded"
            description="This list is not current while the backend is unreachable."
          />
        ) : shown.length === 0 ? (
          <Empty
            icon={<ShieldCheck size={22} />}
            title="Nothing open"
            description="Anything AEGIS raises will show up here first."
          />
        ) : (
          <motion.div
            className="dashfeed__rows"
            initial={reduced ? false : "initial"}
            animate="animate"
            transition={{ staggerChildren: reduced ? 0 : stagger }}
          >
            {shown.map((incident) => (
              <motion.div key={incident.id} variants={maybe(fadeRise, reduced)}>
                <IncidentRow
                  incident={incident}
                  now={now}
                  variant="compact"
                  onOpen={(inc) => {
                    setDetailId(inc.id);
                    setDetailOpen(true);
                  }}
                />
              </motion.div>
            ))}
            {incidents.length > SHOWN ? (
              <p className="t-caption dashfeed__more">
                {incidents.length - SHOWN} more open on the Incidents page
              </p>
            ) : null}
          </motion.div>
        )}
      </Card>

      {detail ? (
        <IncidentDetail
          key={detail.id}
          incident={detail}
          open={detailOpen}
          onClose={() => setDetailOpen(false)}
        />
      ) : null}
    </>
  );
}

export default DashboardIncidents;
