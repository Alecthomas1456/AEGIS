import { useEffect, useState } from "react";
import { useAegisStore } from "../../store/useAegisStore";
import type { SpaceMeta } from "../../types/messages";
import type { WorldConfig } from "../../world/types";

interface SpacesResponse {
  spaces: SpaceMeta[];
  active_id: string | null;
  needs_setup: boolean;
}

/**
 * Which home is currently active.
 *
 * The store is the primary source, but on a cold load it can be missing the id
 * (the bootstrap fetch and the `/api/spaces` payload disagree on the field
 * name — see the report). Rather than leaving the whole Spaces editor and the
 * House view unreachable, resolve it once from the API when the store has
 * nothing.
 */
export function useActiveSpaceId(): string | null {
  const storeId = useAegisStore((s) => s.activeSpaceId);
  const spacesLoaded = useAegisStore((s) => s.spacesLoaded);
  const [fallbackId, setFallbackId] = useState<string | null>(null);

  useEffect(() => {
    if (storeId || !spacesLoaded) return;
    let alive = true;
    fetch("/api/spaces", { credentials: "same-origin" })
      .then((r) => (r.ok ? (r.json() as Promise<SpacesResponse>) : null))
      .then((body) => {
        if (alive && body?.active_id) setFallbackId(body.active_id);
      })
      .catch(() => {
        /* offline — the next websocket `spaces` message will fill this in */
      });
    return () => {
      alive = false;
    };
  }, [storeId, spacesLoaded]);

  return storeId ?? fallbackId;
}

/** The active home's record, or null while nothing is resolved. */
export function useActiveSpace(): SpaceMeta | null {
  const spaces = useAegisStore((s) => s.spaces);
  const activeId = useActiveSpaceId();
  return spaces.find((s) => s.id === activeId) ?? null;
}

/**
 * The world config (floors, rooms, cameras, sensors).
 *
 * The websocket delivers it on every change, but the bootstrap fetch does not
 * currently land it in the store, which leaves floors, rooms and gizmos
 * missing until something happens to change them. Fetch it once when the store
 * is empty and publish it, so every consumer benefits rather than each one
 * carrying its own copy.
 */
export function useWorldConfig(): WorldConfig | null {
  const config = useAegisStore((s) => s.worldConfig);
  const setWorldConfig = useAegisStore((s) => s.setWorldConfig);

  useEffect(() => {
    if (config) return;
    let alive = true;
    fetch("/api/world/config", { credentials: "same-origin" })
      .then((r) => (r.ok ? (r.json() as Promise<unknown>) : null))
      .then((body) => {
        if (!alive || !body || typeof body !== "object") return;
        // The route has been seen returning both the config itself and a
        // `{config: …}` envelope, so accept either.
        const record = body as { config?: WorldConfig } & Partial<WorldConfig>;
        const next = record.config ?? (record.floors ? (record as WorldConfig) : null);
        if (next) setWorldConfig(next);
      })
      .catch(() => {
        /* offline — the next websocket `world_config` message will fill this in */
      });
    return () => {
      alive = false;
    };
  }, [config, setWorldConfig]);

  return config;
}
