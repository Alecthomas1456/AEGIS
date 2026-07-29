import { ArrowClockwise, ShieldCheck, WifiSlash } from "@phosphor-icons/react";
import { motion, useReducedMotion } from "motion/react";
import { useMemo, useState } from "react";
import { fadeRise, maybe, stagger } from "../../design/motion";
import {
  Button,
  Card,
  Empty,
  Segmented,
  SkeletonText,
} from "../../design/primitives";
import { describeFailure } from "../../hooks/useApi";
import { useIncidentHistory } from "../../hooks/useIncidents";
import type { IncidentMsg, Severity } from "../../types/messages";
import { SEVERITIES, SEVERITY_LABEL } from "../shared/incident";
import { dayKey, formatDayHeading, useNow } from "../shared/time";
import { IncidentDetail } from "./IncidentDetail";
import { IncidentRow } from "./IncidentRow";
import "./incidents.css";

type StatusFilter = "all" | "open" | "resolved";
type SeverityFilter = Severity | "any";

const STATUS_OPTIONS: Array<{ value: StatusFilter; label: string }> = [
  { value: "open", label: "Open" },
  { value: "resolved", label: "Resolved" },
  { value: "all", label: "All" },
];

function matchesStatus(incident: IncidentMsg, filter: StatusFilter): boolean {
  if (filter === "all") return true;
  if (filter === "open") {
    return incident.status === "open" || incident.status === "acknowledged";
  }
  return incident.status === "resolved";
}

/** Every incident, grouped by day, with the filters you actually reach for. */
export function IncidentFeed() {
  const reduced = useReducedMotion();
  const now = useNow();
  const { incidents, loading, error, reload } = useIncidentHistory();

  const [status, setStatus] = useState<StatusFilter>("open");
  const [severity, setSeverity] = useState<SeverityFilter>("any");
  const [detailId, setDetailId] = useState<string | null>(null);
  const [detailOpen, setDetailOpen] = useState(false);

  const filtered = useMemo(
    () =>
      incidents.filter(
        (inc) =>
          matchesStatus(inc, status) &&
          (severity === "any" || inc.severity === severity),
      ),
    [incidents, status, severity],
  );

  const groups = useMemo(() => {
    const out: Array<{ key: string; ts: number; items: IncidentMsg[] }> = [];
    for (const inc of filtered) {
      const key = dayKey(inc.ts);
      const last = out[out.length - 1];
      if (last && last.key === key) last.items.push(inc);
      else out.push({ key, ts: inc.ts, items: [inc] });
    }
    return out;
  }, [filtered]);

  const detailIncident = incidents.find((i) => i.id === detailId) ?? null;

  const openDetail = (incident: IncidentMsg) => {
    setDetailId(incident.id);
    setDetailOpen(true);
  };

  return (
    <div className="incfeed">
      <div className="incfeed__filters">
        <Segmented<StatusFilter>
          ariaLabel="Filter by status"
          value={status}
          onChange={setStatus}
          options={STATUS_OPTIONS}
        />

        <div className="chips" role="group" aria-label="Filter by severity">
          <button
            type="button"
            className={`chip${severity === "any" ? " chip--on" : ""}`}
            aria-pressed={severity === "any"}
            onClick={() => setSeverity("any")}
          >
            Any severity
          </button>
          {[...SEVERITIES].reverse().map((s) => (
            <button
              key={s}
              type="button"
              className={`chip${severity === s ? " chip--on" : ""}`}
              aria-pressed={severity === s}
              onClick={() => setSeverity(s)}
            >
              {SEVERITY_LABEL[s]}
            </button>
          ))}
        </div>
      </div>

      {loading && incidents.length === 0 ? (
        <Card>
          <SkeletonText lines={6} />
        </Card>
      ) : incidents.length === 0 ? (
        <Card padding="none">
          {error ? (
            <Empty
              icon={<WifiSlash size={22} />}
              title="AEGIS is not responding"
              description={describeFailure("Incidents", error)}
              action={
                <Button
                  variant="secondary"
                  icon={<ArrowClockwise size={16} />}
                  onClick={reload}
                >
                  Try again
                </Button>
              }
            />
          ) : (
            <Empty
              icon={<ShieldCheck size={22} />}
              title="Nothing has needed your attention"
              description="Incidents appear here the moment AEGIS raises one."
            />
          )}
        </Card>
      ) : filtered.length === 0 ? (
        <Card padding="none">
          <Empty
            title="No incidents match this filter"
            description="Try a wider severity, or look at all statuses."
            action={
              <Button
                variant="secondary"
                onClick={() => {
                  setStatus("all");
                  setSeverity("any");
                }}
              >
                Clear filters
              </Button>
            }
          />
        </Card>
      ) : (
        <motion.div
          className="incfeed__groups"
          initial={reduced ? false : "initial"}
          animate="animate"
          transition={{ staggerChildren: reduced ? 0 : stagger }}
        >
          {groups.map((group) => (
            <section key={group.key} className="incfeed__group">
              <h2 className="incfeed__day t-caption">
                {formatDayHeading(group.ts, now)}
              </h2>
              <Card padding="sm">
                <div className="incfeed__rows">
                  {group.items.map((incident) => (
                    <motion.div
                      key={incident.id}
                      variants={maybe(fadeRise, reduced)}
                    >
                      <IncidentRow
                        incident={incident}
                        now={now}
                        onOpen={openDetail}
                      />
                    </motion.div>
                  ))}
                </div>
              </Card>
            </section>
          ))}
        </motion.div>
      )}

      {detailIncident ? (
        <IncidentDetail
          key={detailIncident.id}
          incident={detailIncident}
          open={detailOpen}
          onClose={() => setDetailOpen(false)}
        />
      ) : null}
    </div>
  );
}

export default IncidentFeed;
