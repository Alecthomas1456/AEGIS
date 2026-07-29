/**
 * Incident reads and writes.
 *
 * Live incidents already arrive over the websocket and land in the store, so
 * the socket is the source of truth for anything currently on screen. The REST
 * call exists only to bring in history the socket never replayed (resolved and
 * dismissed records from before this session).
 */
import { useCallback, useMemo, useState } from "react";
import { useToast } from "../design/primitives";
import { useAegisStore } from "../store/useAegisStore";
import type { IncidentMsg, IncidentStatus } from "../types/messages";
import { apiGet, apiPost, usePolling } from "./useApi";

interface IncidentListResponse {
  incidents: IncidentMsg[];
  open_count: number;
  waiters: number;
}

export interface IncidentFeed {
  incidents: IncidentMsg[];
  /** How many are still open, straight from the backend. */
  openCount: number;
  loading: boolean;
  /** Set when the last fetch failed; live data may still be flowing. */
  error: string | null;
  reload: () => void;
}

/**
 * Every incident AEGIS knows about, newest first: the stored history merged
 * with whatever the socket has pushed since. The socket copy always wins — it
 * is the one that reflects a status change made a second ago.
 */
export function useIncidentHistory(pollMs = 30_000): IncidentFeed {
  const live = useAegisStore((s) => s.incidents);
  const [stored, setStored] = useState<IncidentMsg[]>([]);
  const [openCount, setOpenCount] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    const res = await apiGet<IncidentListResponse>("/api/incidents?limit=200");
    if (res.ok) {
      setStored(res.data.incidents ?? []);
      setOpenCount(res.data.open_count ?? 0);
      setError(null);
    } else {
      setError(res.error);
    }
    setLoading(false);
  }, []);

  usePolling(load, pollMs);

  const incidents = useMemo(() => {
    const byId = new Map<string, IncidentMsg>();
    for (const inc of stored) byId.set(inc.id, inc);
    for (const inc of live) byId.set(inc.id, inc);
    return [...byId.values()].sort((a, b) => b.ts - a.ts);
  }, [stored, live]);

  const derivedOpen = useMemo(
    () => incidents.filter((i) => i.status === "open").length,
    [incidents],
  );

  return {
    incidents,
    openCount: openCount ?? derivedOpen,
    loading,
    error,
    reload: () => void load(),
  };
}

/** Open incidents from the live store, newest first. */
export function useOpenIncidents(): IncidentMsg[] {
  const incidents = useAegisStore((s) => s.incidents);
  return useMemo(
    () => incidents.filter((i) => i.status === "open"),
    [incidents],
  );
}

export interface IncidentActions {
  /** Id of the incident currently being written, for button spinners. */
  busyId: string | null;
  setStatus: (
    incident: IncidentMsg,
    status: IncidentStatus,
    note?: string,
  ) => Promise<boolean>;
  addNote: (incident: IncidentMsg, text: string) => Promise<boolean>;
}

/**
 * Status changes and notes, applied optimistically and rolled back with an
 * explanation if the backend refuses. Nothing here silently swallows a failure.
 */
export function useIncidentActions(): IncidentActions {
  const update = useAegisStore((s) => s.updateIncident);
  const { toast } = useToast();
  const [busyId, setBusyId] = useState<string | null>(null);

  const setStatus = useCallback(
    async (incident: IncidentMsg, status: IncidentStatus, note?: string) => {
      const previous = incident;
      setBusyId(incident.id);
      update({ ...incident, status });
      try {
        if (note && note.trim()) {
          const noted = await apiPost<IncidentMsg>(
            `/api/incidents/${incident.id}/note`,
            { text: note.trim() },
          );
          if (!noted.ok) {
            update(previous);
            toast({
              tone: "danger",
              title: "Could not save the reason",
              body: noted.error,
            });
            return false;
          }
        }
        const res = await apiPost<IncidentMsg>(
          `/api/incidents/${incident.id}/status`,
          { status },
        );
        if (!res.ok) {
          update(previous);
          toast({
            tone: "danger",
            title: `Could not mark this ${status}`,
            body: res.error,
          });
          return false;
        }
        update(res.data);
        return true;
      } finally {
        setBusyId(null);
      }
    },
    [toast, update],
  );

  const addNote = useCallback(
    async (incident: IncidentMsg, text: string) => {
      const body = text.trim();
      if (!body) return false;
      const previous = incident;
      setBusyId(incident.id);
      update({
        ...incident,
        agent_notes: [
          ...incident.agent_notes,
          { ts: Date.now() / 1000, author: "you", text: body },
        ],
      });
      try {
        const res = await apiPost<IncidentMsg>(
          `/api/incidents/${incident.id}/note`,
          { text: body },
        );
        if (!res.ok) {
          update(previous);
          toast({
            tone: "danger",
            title: "Could not add the note",
            body: res.error,
          });
          return false;
        }
        update(res.data);
        return true;
      } finally {
        setBusyId(null);
      }
    },
    [toast, update],
  );

  return { busyId, setStatus, addNote };
}
