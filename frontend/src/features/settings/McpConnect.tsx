/**
 * Connecting an agent — the point of the whole system.
 *
 * Shows the MCP client config, a one-line CLI alternative, the standing-orders
 * prompt, and a live indicator that flips the moment an agent attaches. Shared
 * by onboarding's last real step and the Agent access section of Settings.
 */
import { Plugs, PlugsConnected } from "@phosphor-icons/react";
import { motion, useReducedMotion } from "motion/react";
import { useEffect, useState } from "react";
import { springFast, springSpatial } from "../../design/motion";
import { Button, Skeleton } from "../../design/primitives";
import { apiGet, errorMessage } from "../auth/api";
import { CopyBlock } from "./CopyBlock";
import type { AgentSummary, McpConfigResponse } from "./types";

const POLL_MS = 3000;

export interface McpConnectProps {
  /** "onboarding" gives the moment more room and a larger live indicator. */
  variant?: "onboarding" | "settings";
  /** Called the first time an agent is seen, so setup can celebrate once. */
  onAgentConnected?: () => void;
}

export function McpConnect({
  variant = "settings",
  onAgentConnected,
}: McpConnectProps) {
  const reduced = useReducedMotion();
  const [config, setConfig] = useState<McpConfigResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);
  const [agent, setAgent] = useState<AgentSummary | null>(null);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();

    void (async () => {
      try {
        const res = await apiGet<McpConfigResponse>(
          "/api/auth/mcp-config",
          controller.signal,
        );
        if (!cancelled) {
          setConfig(res);
          setError(null);
        }
      } catch (err) {
        if (cancelled || (err instanceof DOMException && err.name === "AbortError")) {
          return;
        }
        setError(errorMessage(err));
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [reloadKey]);

  // Poll for an agent. This is the loop closing, so it is worth the traffic.
  useEffect(() => {
    let cancelled = false;
    let timer = 0;

    const tick = async () => {
      try {
        const res = await apiGet<AgentSummary>("/api/agent");
        if (!cancelled) setAgent(res);
      } catch {
        // A failed poll is not worth showing; the next one is 3 seconds away.
      } finally {
        if (!cancelled) timer = window.setTimeout(() => void tick(), POLL_MS);
      }
    };

    void tick();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, []);

  const connected = Boolean(
    agent && (agent.connected || agent.waiting_for_incidents > 0),
  );

  useEffect(() => {
    if (connected) onAgentConnected?.();
  }, [connected, onAgentConnected]);

  const configJson = config ? JSON.stringify(config.config, null, 2) : "";

  return (
    <div className="mcp">
      <p className="t-body set-muted">
        Connecting an agent is what makes AEGIS act: it gets woken the moment an
        incident is raised, looks at the footage itself, and tells you what it
        found.
      </p>

      <motion.div
        className={`mcp-live ${connected ? "mcp-live--on" : "mcp-live--off"} ${
          variant === "onboarding" ? "mcp-live--large" : ""
        }`}
        layout={!reduced}
        transition={reduced ? { duration: 0 } : springSpatial}
        role="status"
      >
        <motion.span
          key={connected ? "on" : "off"}
          className="mcp-live__icon"
          initial={reduced ? false : { scale: 0.7, opacity: 0 }}
          animate={{ scale: 1, opacity: 1 }}
          transition={reduced ? { duration: 0 } : springFast}
        >
          {connected ? (
            <PlugsConnected size={variant === "onboarding" ? 22 : 18} aria-hidden="true" />
          ) : (
            <Plugs size={variant === "onboarding" ? 22 : 18} aria-hidden="true" />
          )}
        </motion.span>
        <span className="mcp-live__text">
          <span className={variant === "onboarding" ? "t-title-3" : "t-label"}>
            {connected ? "Agent connected" : "Waiting for an agent"}
          </span>
          <span className="t-caption">
            {connected
              ? agentDetail(agent)
              : "Paste the config into your MCP client. This flips as soon as one attaches."}
          </span>
        </span>
      </motion.div>

      {error ? (
        <div className="set-inline-error" role="alert">
          <p className="t-caption">{error}</p>
          <Button size="sm" onClick={() => setReloadKey((n) => n + 1)}>
            Try again
          </Button>
        </div>
      ) : null}

      {!config && !error ? (
        <div className="mcp__loading">
          <Skeleton height={140} radius="var(--r-md)" />
          <Skeleton height={64} radius="var(--r-md)" />
        </div>
      ) : null}

      {config ? (
        <>
          <CopyBlock
            label="MCP client config"
            description="Add this to your MCP client’s servers file, then restart it."
            value={configJson}
            maxLines={14}
          />
          <CopyBlock
            label="Or add it with one command"
            description="For clients with a CLI, such as Claude Code."
            value={config.cli_command}
            inline
          />
          <CopyBlock
            label="Standing orders"
            description="Paste this to your agent to put it on watch."
            value={config.agent_prompt}
            maxLines={12}
          />
          <p className="t-caption set-muted">
            The config contains an API token with full access to this install.
            Treat it like the passcode. You can revoke it under Agent access.
          </p>
        </>
      ) : null}
    </div>
  );
}

function agentDetail(agent: AgentSummary | null): string {
  if (!agent) return "";
  const names = agent.agents
    .filter((a) => a.connected)
    .map((a) => a.name)
    .join(", ");
  const waiting = agent.waiting_for_incidents;
  const who = names || "An agent";
  if (waiting > 0) {
    return `${who} is waiting for incidents and will be woken by the next one.`;
  }
  return `${who} has called AEGIS ${agent.call_count} time${agent.call_count === 1 ? "" : "s"}.`;
}

export default McpConnect;
