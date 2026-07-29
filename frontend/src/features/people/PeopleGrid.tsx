import { MagnifyingGlass, UserCircle, Users } from "@phosphor-icons/react";
import { motion, useReducedMotion } from "motion/react";
import { useEffect, useMemo, useState } from "react";
import { fadeRise, maybe, stagger } from "../../design/motion";
import { Badge, Card, Empty, Skeleton } from "../../design/primitives";
import { getJson, type PeopleFilter, type PersonListItem } from "./api";
import { useHousehold } from "./useHousehold";
import {
  displayName,
  matchesFilter,
  STATUS_LABEL,
  STATUS_TONE,
  timeAgo,
} from "./format";
import "./people.css";

const REFRESH_MS = 8000;

const FILTERS: { id: PeopleFilter; label: string }[] = [
  { id: "all", label: "Everyone" },
  { id: "household", label: "Household" },
  { id: "known", label: "Known" },
  { id: "unrecognised", label: "Unrecognised" },
  { id: "watchlist", label: "Watchlist" },
];

export interface PeopleGridProps {
  /** Called when a card is activated. Receives the person id. */
  onSelect: (personId: string) => void;
}

/**
 * A photo-led index of everyone AEGIS has seen. The list itself comes from
 * `/api/persons`; household membership is not in that payload, so it is
 * resolved separately (see `useHousehold`) and cached.
 */
export function PeopleGrid({ onSelect }: PeopleGridProps) {
  const reduced = useReducedMotion();
  const [people, setPeople] = useState<PersonListItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<PeopleFilter>("all");
  const [query, setQuery] = useState("");

  useEffect(() => {
    let alive = true;
    const load = async () => {
      try {
        const rows = await getJson<PersonListItem[]>("/api/persons");
        if (!alive) return;
        setPeople(rows);
        setError(null);
      } catch (e) {
        if (!alive) return;
        setPeople((prev) => prev ?? []);
        setError(e instanceof Error ? e.message : "Could not load people");
      }
    };
    void load();
    const timer = window.setInterval(load, REFRESH_MS);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, []);

  const household = useHousehold(people);

  const counts = useMemo(() => {
    const out: Record<PeopleFilter, number> = {
      all: people?.length ?? 0,
      known: 0,
      household: 0,
      unrecognised: 0,
      watchlist: 0,
    };
    for (const p of people ?? []) {
      for (const f of FILTERS) {
        if (f.id !== "all" && matchesFilter(p, f.id, household)) out[f.id] += 1;
      }
    }
    return out;
  }, [people, household]);

  const shown = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return (people ?? [])
      .filter((p) => matchesFilter(p, filter, household))
      .filter(
        (p) =>
          !needle ||
          displayName(p).toLowerCase().includes(needle) ||
          p.id.toLowerCase().includes(needle),
      )
      .sort((a, b) => (b.last_seen || 0) - (a.last_seen || 0));
  }, [people, filter, query, household]);

  return (
    <div>
      <div className="people__toolbar">
        <label className="people__search">
          <span className="sr-only">Search people</span>
          <MagnifyingGlass
            size={16}
            className="people__search-icon"
            aria-hidden="true"
          />
          <input
            className="input"
            type="search"
            value={query}
            placeholder="Search by name or id"
            onChange={(e) => setQuery(e.target.value)}
          />
        </label>

        <div
          className="people__chips"
          role="group"
          aria-label="Filter people by status"
        >
          {FILTERS.map((f) => (
            <button
              key={f.id}
              type="button"
              className="chip"
              aria-pressed={filter === f.id}
              onClick={() => setFilter(f.id)}
            >
              {f.label}
              <span className="chip__count">{counts[f.id]}</span>
            </button>
          ))}
        </div>
      </div>

      {error ? (
        <Card padding="md" style={{ marginBottom: "var(--s-4)" }}>
          <p className="t-body dossier__note">
            Could not reach the person database: {error}
          </p>
        </Card>
      ) : null}

      {people === null ? (
        <div className="people__grid" aria-busy="true">
          {Array.from({ length: 8 }, (_, i) => (
            <Card key={i} padding="none" className="person-card">
              <Skeleton height="180px" radius="0" />
              <div className="person-card__body">
                <Skeleton height={14} width="70%" />
                <Skeleton height={12} width="45%" />
              </div>
            </Card>
          ))}
        </div>
      ) : shown.length === 0 ? (
        <Card padding="none">
          <Empty
            icon={<Users size={22} />}
            title={
              people.length === 0
                ? "Nobody here yet"
                : "No one matches those filters"
            }
            description={
              people.length === 0
                ? "People appear here automatically the first time a camera sees a face. AEGIS keeps a profile per person, names the ones you name, and files every later sighting against it."
                : "Try a different filter, or clear the search box."
            }
          />
        </Card>
      ) : (
        <motion.ul
          className="people__grid"
          initial={reduced ? false : "initial"}
          animate="animate"
          variants={{
            animate: { transition: { staggerChildren: reduced ? 0 : stagger } },
          }}
        >
          {shown.map((person) => (
            <motion.li key={person.id} variants={maybe(fadeRise, reduced)}>
              <PersonCard
                person={person}
                household={household.has(person.id)}
                onSelect={onSelect}
              />
            </motion.li>
          ))}
        </motion.ul>
      )}
    </div>
  );
}

function PersonCard({
  person,
  household,
  onSelect,
}: {
  person: PersonListItem;
  household: boolean;
  onSelect: (personId: string) => void;
}) {
  const [imageBroken, setImageBroken] = useState(false);
  const name = displayName(person);
  const tone = household ? "accent" : STATUS_TONE[person.status];
  const label = household ? "Household" : STATUS_LABEL[person.status];

  return (
    <Card
      padding="none"
      interactive
      className="person-card"
      role="button"
      tabIndex={0}
      aria-label={`${name}. ${label}. ${person.visit_count} visits. Last seen ${timeAgo(person.last_seen)}.`}
      onClick={() => onSelect(person.id)}
      onKeyDown={(e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          onSelect(person.id);
        }
      }}
    >
      <div className="person-card__face">
        {person.thumbnail && !imageBroken ? (
          <img
            src={person.thumbnail}
            alt=""
            loading="lazy"
            onError={() => setImageBroken(true)}
          />
        ) : (
          <UserCircle size={40} aria-hidden="true" />
        )}
        <span className="person-card__badge">
          <Badge tone={tone} dot>
            {label}
          </Badge>
        </span>
      </div>
      <div className="person-card__body">
        <span className="person-card__name t-title-3">{name}</span>
        <span className="person-card__meta t-caption">
          <span>
            {person.visit_count} visit{person.visit_count === 1 ? "" : "s"}
          </span>
          <span className="person-card__sep" aria-hidden="true">
            ·
          </span>
          <span>{timeAgo(person.last_seen)}</span>
        </span>
      </div>
    </Card>
  );
}

export default PeopleGrid;
