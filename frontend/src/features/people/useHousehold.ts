import { useEffect, useRef, useState } from "react";
import { getJson, type PersonListItem, type PersonProfile } from "./api";

/**
 * Household ("family") membership is stored on the person row but `GET
 * /api/persons` does not return it, so the grid has to ask per person. Only
 * `known` and `watchlist` people can be household members, the answer is
 * cached for the session, and requests are capped — so this stays a handful of
 * calls once, not a poll.
 */
const MAX_LOOKUPS = 60;

export function useHousehold(
  people: PersonListItem[] | null,
): ReadonlySet<string> {
  const [household, setHousehold] = useState<ReadonlySet<string>>(
    () => new Set<string>(),
  );
  const resolved = useRef(new Map<string, boolean>());

  useEffect(() => {
    if (!people) return;
    const pending = people
      .filter((p) => p.status === "known" || p.status === "watchlist")
      .filter((p) => !resolved.current.has(p.id))
      .slice(0, MAX_LOOKUPS);
    if (pending.length === 0) return;

    let alive = true;
    void (async () => {
      const results = await Promise.all(
        pending.map(async (p) => {
          try {
            const profile = await getJson<PersonProfile>(
              `/api/persons/${encodeURIComponent(p.id)}`,
            );
            return [p.id, Boolean(profile.is_family)] as const;
          } catch {
            // A failed lookup means "unknown", not "not household". Record it
            // as false so one broken profile cannot retry forever.
            return [p.id, false] as const;
          }
        }),
      );
      if (!alive) return;
      for (const [id, isFamily] of results) resolved.current.set(id, isFamily);
      setHousehold(
        new Set(
          [...resolved.current.entries()]
            .filter(([, isFamily]) => isFamily)
            .map(([id]) => id),
        ),
      );
    })();

    return () => {
      alive = false;
    };
  }, [people]);

  return household;
}
