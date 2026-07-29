import {
  CheckCircle,
  Eye,
  EyeSlash,
  Plugs,
  WarningCircle,
} from "@phosphor-icons/react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useCallback, useMemo, useState } from "react";
import { springFast } from "../../design/motion";
import { Badge, Card, Empty, SkeletonText } from "../../design/primitives";
import { apiGet, usePolling } from "../../hooks/useApi";
import { useAegisStore, type AgentStatus } from "../../store/useAegisStore";
import type { AgentActivityMsg } from "../../types/messages";
import { formatDuration, formatRelative, useNow } from "../shared/time";
import "./agent.css";

/** One logged call. The websocket copy carries a `type`; the REST copy does not. */
type ActivityEntry = Omit<AgentActivityMsg, "type">;

interface AgentSummary extends Omit<AgentStatus, "agents"> {
  agents: { name: string; last_seen: number; connected: boolean; idle_s: number }[];
  recent?: ActivityEntry[];
}

const MAX_SHOWN = 40;

function entryKey(entry: ActivityEntry): string {
  return `${entry.ts}-${entry.tool}-${entry.path}`;
}

/**
 * What the connected MCP agent is doing — and, more importantly, whether one
 * is actually parked on `wait_for_incident`. That number is the only honest
 * answer to "will anything wake it at 3am".
 */
export function AgentPanel() {
  const reduced = useReducedMotion();
  const now = useNow(10_000);

  const status = useAegisStore((s) => s.agentStatus);
  const liveActivity = useAegisStore((s) => s.agentActivity);
  const setAgentStatus = useAegisStore((s) => s.setAgentStatus);

  const [seed, setSeed] = useState<ActivityEntry[] | null>(null);

  const refresh = useCallback(async () => {
    const summary = await apiGet<AgentSummary>("/api/agent");
    if (summary.ok) {
      setAgentStatus({
        connected: summary.data.connected,
        waiting_for_incidents: summary.data.waiting_for_incidents,
        agents: summary.data.agents ?? [],
        call_count: summary.data.call_count,
      });
    }
    const recent = await apiGet<{ activity: ActivityEntry[] }>(
      "/api/agent/activity?limit=50",
    );
    if (recent.ok) setSeed(recent.data.activity ?? []);
  }, [setAgentStatus]);

  usePolling(refresh, 5000);

  // The socket pushes new calls; the fetch fills in what happened before this
  // page was opened. Newest first, no duplicates.
  const activity = useMemo(() => {
    const byKey = new Map<string, ActivityEntry>();
    for (const entry of seed ?? []) byKey.set(entryKey(entry), entry);
    for (const entry of liveActivity) byKey.set(entryKey(entry), entry);
    return [...byKey.values()].sort((a, b) => b.ts - a.ts).slice(0, MAX_SHOWN);
  }, [seed, liveActivity]);

  const watching = status.waiting_for_incidents > 0;
  const everConnected =
    status.connected || status.call_count > 0 || status.agents.length > 0;
  const watcher = status.agents.find((a) => a.connected) ?? status.agents[0];

  if (!everConnected && seed !== null && activity.length === 0) {
    return (
      <Card padding="none">
        <Empty
          icon={<Plugs size={22} />}
          title="No agent has connected yet"
          description="AEGIS exposes itself over MCP so an agent can be woken by an incident and investigate it. The connection details are in Settings, under Agent access."
        />
      </Card>
    );
  }

  return (
    <div className="agent">
      <Card padding="lg" className="agent__state">
        <span
          className={`agent__eye${watching ? " agent__eye--on" : ""}`}
          aria-hidden="true"
        >
          {watching ? <Eye size={22} /> : <EyeSlash size={22} />}
        </span>

        <div className="agent__state-text">
          <p className="t-title-2">
            {watching
              ? `${watcher?.name ?? "An agent"} is on watch`
              : status.connected
                ? "Connected, but nothing is waiting"
                : "No agent is watching"}
          </p>
          <p className="t-body agent__muted">
            {watching
              ? `${status.waiting_for_incidents} ${status.waiting_for_incidents === 1 ? "agent is" : "agents are"} parked on wait_for_incident. AEGIS will wake ${status.waiting_for_incidents === 1 ? "it" : "them"} the moment an incident is raised.`
              : status.connected
                ? "An agent has called AEGIS recently, but none is holding a wait_for_incident call — an alert will not reach anyone."
                : "Nothing is holding a wait_for_incident call. Incidents will still be recorded here, but no agent will be woken."}
          </p>
        </div>

        <Badge tone={watching ? "ok" : "warn"} dot size="lg">
          {watching ? "On watch" : "Not watching"}
        </Badge>
      </Card>

      <div className="agent__grid">
        <Card title="Agents" padding="md">
          {status.agents.length === 0 ? (
            <p className="t-caption agent__muted">
              No agent has identified itself in this session.
            </p>
          ) : (
            <ul className="agent__list">
              {status.agents.map((a) => (
                <li key={a.name} className="agent__row">
                  <span className="agent__row-text">
                    <span className="t-label">{a.name}</span>
                    <span className="t-caption agent__muted">
                      Last call {formatRelative(a.last_seen, now)}
                    </span>
                  </span>
                  <Badge tone={a.connected ? "ok" : "neutral"} dot>
                    {a.connected ? "Active" : "Idle"}
                  </Badge>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card
          title="What it did"
          padding="md"
          action={
            <span className="t-caption agent__muted tabular">
              {status.call_count} {status.call_count === 1 ? "call" : "calls"}
            </span>
          }
        >
          {seed === null ? (
            <SkeletonText lines={4} />
          ) : activity.length === 0 ? (
            <p className="t-caption agent__muted">
              Nothing yet. Every tool the agent calls shows up here as it
              happens.
            </p>
          ) : (
            <ul className="agent__feed">
              <AnimatePresence initial={false}>
                {activity.map((entry) => (
                  <motion.li
                    key={entryKey(entry)}
                    layout={!reduced}
                    initial={reduced ? { opacity: 0 } : { opacity: 0, y: -6 }}
                    animate={{ opacity: 1, y: 0 }}
                    exit={{ opacity: 0 }}
                    transition={reduced ? { duration: 0 } : springFast}
                    className="agent__call"
                  >
                    <span
                      className={`agent__call-icon${entry.ok ? "" : " agent__call-icon--bad"}`}
                      aria-hidden="true"
                    >
                      {entry.ok ? (
                        <CheckCircle size={16} />
                      ) : (
                        <WarningCircle size={16} />
                      )}
                    </span>
                    <span className="agent__call-text">
                      <span className="t-label">{entry.tool}</span>
                      <span className="t-caption agent__muted">
                        {entry.agent} · {formatRelative(entry.ts, now)}
                        {entry.ok ? "" : ` · failed with ${entry.status}`}
                      </span>
                    </span>
                    <span className="t-caption agent__muted tabular">
                      {formatDuration(entry.duration_ms)}
                    </span>
                  </motion.li>
                ))}
              </AnimatePresence>
            </ul>
          )}
        </Card>
      </div>
    </div>
  );
}

export default AgentPanel;
