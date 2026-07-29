import {
  ArrowLeft,
  Car,
  Check,
  Image as ImageIcon,
  PencilSimple,
  Trash,
  UserCircle,
  UsersThree,
  X,
} from "@phosphor-icons/react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Badge,
  Button,
  Card,
  Modal,
  Skeleton,
  Switch,
  useToast,
} from "../../design/primitives";
import {
  del,
  getJson,
  postEmpty,
  postForm,
  type Capture,
  type ClipMeta,
  type Dossier,
  type FaceCoverage,
  type PersonListItem,
  type PersonProfile,
} from "./api";
import { BarChart, Notice, RowList } from "./charts";
import { FaceModelViewer } from "./FaceModelViewer";
import {
  displayName,
  formatDateTime,
  formatDuration,
  isPlaceholderName,
  samplesNote,
  shortId,
  STATUS_LABEL,
  STATUS_TONE,
  swatchFor,
  timeAgo,
} from "./format";
import "./people.css";

const TIMELINE_DAYS = 30;

export interface PersonDossierProps {
  personId: string;
  onBack: () => void;
  /** Navigate to another person (associates, and after a merge). */
  onOpenPerson?: (personId: string) => void;
  /** Called after this person is deleted or merged away. */
  onGone?: () => void;
}

/**
 * Everything AEGIS knows about one person.
 *
 * `/api/intel/dossier/{id}` is the rich source; `/api/persons/{id}` and its
 * screenshots are the always-available fallback. When the rich layer is down
 * the page says so and still renders the parts it can, rather than looking
 * empty or inventing values.
 *
 * Render this with `key={personId}` so switching person remounts it rather
 * than briefly showing the previous person's data under a new name.
 */
export function PersonDossier({
  personId,
  onBack,
  onOpenPerson,
  onGone,
}: PersonDossierProps) {
  const { toast } = useToast();
  const [profile, setProfile] = useState<PersonProfile | null>(null);
  const [profileError, setProfileError] = useState<string | null>(null);
  const [captures, setCaptures] = useState<Capture[]>([]);
  const [clips, setClips] = useState<ClipMeta[]>([]);
  const [dossier, setDossier] = useState<Dossier | null>(null);
  const [dossierError, setDossierError] = useState<string | null>(null);
  const [coverage, setCoverage] = useState<FaceCoverage | null>(null);
  const [coverageError, setCoverageError] = useState<string | null>(null);
  const [coverageNonce, setCoverageNonce] = useState(0);
  const [viewerIndex, setViewerIndex] = useState<number | null>(null);
  const [mergeOpen, setMergeOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);

  const reloadProfile = useCallback(() => {
    getJson<PersonProfile>(`/api/persons/${encodeURIComponent(personId)}`)
      .then((p) => {
        setProfile(p);
        setProfileError(null);
      })
      .catch((e: unknown) =>
        setProfileError(
          e instanceof Error ? e.message : "Could not load this profile",
        ),
      );
  }, [personId]);

  const reloadCaptures = useCallback(() => {
    getJson<Capture[]>(
      `/api/persons/${encodeURIComponent(personId)}/screenshots`,
    )
      .then(setCaptures)
      .catch(() => setCaptures([]));
  }, [personId]);

  useEffect(() => {
    let alive = true;
    const guard =
      <T,>(apply: (value: T) => void) =>
      (value: T) => {
        if (alive) apply(value);
      };

    reloadProfile();
    reloadCaptures();

    getJson<Dossier>(`/api/intel/dossier/${encodeURIComponent(personId)}`)
      .then(
        guard<Dossier>((d) => {
          if (d.found) setDossier(d);
          else setDossierError("This person is no longer in the database.");
        }),
      )
      .catch(
        guard<unknown>((e) =>
          setDossierError(
            e instanceof Error
              ? e.message
              : "The intelligence layer is unavailable",
          ),
        ),
      );

    getJson<ClipMeta[]>(`/api/clips/for-person/${encodeURIComponent(personId)}`)
      .then(guard<ClipMeta[]>(setClips))
      .catch(guard<unknown>(() => setClips([])));

    return () => {
      alive = false;
    };
  }, [personId, reloadProfile, reloadCaptures]);

  useEffect(() => {
    let alive = true;
    getJson<FaceCoverage>(
      `/api/intel/face-model/${encodeURIComponent(personId)}/coverage`,
    )
      .then((c) => {
        if (!alive) return;
        setCoverage(c);
        setCoverageError(null);
      })
      .catch((e: unknown) => {
        if (!alive) return;
        setCoverage(null);
        setCoverageError(
          e instanceof Error ? e.message : "Face coverage is unavailable",
        );
      });
    return () => {
      alive = false;
    };
  }, [personId, coverageNonce]);

  const name = profile
    ? displayName(profile)
    : dossier
      ? displayName(dossier.identity)
      : "Loading";

  const heroImage = captures[0]?.url ?? null;

  const setName = async (next: string) => {
    try {
      await postForm(`/api/persons/${encodeURIComponent(personId)}/rename`, {
        name: next,
      });
      await reloadProfile();
      toast({ title: `Renamed to ${next}`, tone: "success" });
    } catch (e) {
      toast({
        title: "Rename failed",
        body: e instanceof Error ? e.message : undefined,
        tone: "danger",
      });
    }
  };

  const setWatchlist = async (on: boolean) => {
    try {
      if (on) {
        await postEmpty(`/api/persons/${encodeURIComponent(personId)}/promote`);
      } else {
        await postForm(`/api/persons/${encodeURIComponent(personId)}/status`, {
          status: "known",
        });
      }
      await reloadProfile();
    } catch (e) {
      toast({
        title: "Could not change the watchlist setting",
        body: e instanceof Error ? e.message : undefined,
        tone: "danger",
      });
    }
  };

  const setHousehold = async (on: boolean) => {
    try {
      await postForm(`/api/persons/${encodeURIComponent(personId)}/family`, {
        is_family: String(on),
      });
      await reloadProfile();
    } catch (e) {
      toast({
        title: "Could not change the household setting",
        body: e instanceof Error ? e.message : undefined,
        tone: "danger",
      });
    }
  };

  const status = profile?.status ?? dossier?.identity.status ?? "unknown";
  const household = profile?.is_family ?? dossier?.identity.is_family ?? false;
  const firstSeen = profile?.first_seen ?? dossier?.timeline.first_seen ?? 0;
  const lastSeen = profile?.last_seen ?? dossier?.timeline.last_seen ?? 0;
  const visits = profile?.visit_count ?? dossier?.timeline.visit_count ?? 0;

  return (
    <div className="dossier">
      <Button
        variant="ghost"
        size="sm"
        icon={<ArrowLeft size={16} />}
        className="dossier__back"
        onClick={onBack}
      >
        All people
      </Button>

      {profileError ? (
        <Card>
          <Notice tone="warn">
            This person could not be loaded: {profileError}
          </Notice>
        </Card>
      ) : null}

      <Card padding="lg">
        <div className="dossier__header">
          <div className="dossier__face">
            {heroImage ? (
              <img src={heroImage} alt={`Face capture of ${name}`} />
            ) : (
              <UserCircle size={44} aria-hidden="true" />
            )}
          </div>

          <div className="dossier__ident">
            {profile ? (
              <NameField
                value={isPlaceholderName(profile.name) ? "" : profile.name}
                placeholder={`Unrecognised ${shortId(personId)}`}
                onSave={setName}
              />
            ) : (
              <Skeleton height={30} width="40%" />
            )}

            <div className="dossier__badges">
              <Badge tone={STATUS_TONE[status]} size="lg" dot>
                {STATUS_LABEL[status]}
              </Badge>
              {household ? (
                <Badge tone="accent" size="lg" dot>
                  Household
                </Badge>
              ) : null}
              {dossier?.identity.name_is_placeholder ? (
                <Badge tone="neutral" size="lg">
                  No name yet
                </Badge>
              ) : null}
              {dossier && dossier.risk.open_incidents > 0 ? (
                <Badge tone="danger" size="lg" dot>
                  {dossier.risk.open_incidents} open incident
                  {dossier.risk.open_incidents === 1 ? "" : "s"}
                </Badge>
              ) : null}
            </div>

            <div className="dossier__facts t-caption tabular">
              <span>First seen {formatDateTime(firstSeen)}</span>
              <span>Last seen {timeAgo(lastSeen)}</span>
              <span>
                {visits} visit{visits === 1 ? "" : "s"}
              </span>
            </div>

            <div className="dossier__controls">
              <Switch
                checked={status === "watchlist"}
                onChange={setWatchlist}
                label="Watchlist"
                description="Every sighting raises a priority incident"
              />
              <Switch
                checked={household}
                onChange={setHousehold}
                label="Household"
                description="Trusted — routine sightings stay silent"
              />
            </div>
          </div>
        </div>
      </Card>

      {dossierError ? (
        <Notice tone="warn">
          The intelligence layer could not be reached ({dossierError}), so the
          timeline, appearance, speech and vehicle sections are unavailable.
          Everything below comes from the person database directly.
        </Notice>
      ) : null}

      <div className="dossier__grid">
        <TimelineCard dossier={dossier} loading={!dossier && !dossierError} />
        <PlacesCard dossier={dossier} />
        <AppearanceCard dossier={dossier} />
        <FaceModelViewer
          personId={personId}
          coverage={coverage}
          coverageError={coverageError}
          onRefresh={() => setCoverageNonce((n) => n + 1)}
        />
        <SpeechCard dossier={dossier} />
        <VehiclesCard dossier={dossier} />
        {dossier && dossier.associates.people.length > 0 ? (
          <AssociatesCard dossier={dossier} onOpenPerson={onOpenPerson} />
        ) : null}
      </div>

      <MediaCard
        captures={captures}
        clips={clips}
        onOpenCapture={(i) => setViewerIndex(i)}
      />

      <Card title="Danger zone" className="danger-zone">
        <div className="danger-zone__row">
          <span className="danger-zone__text">
            <span className="t-label">Merge into another person</span>
            <span className="t-caption dossier__note">
              Use this when the same person has two profiles. Every capture and
              sighting moves across; this profile disappears.
            </span>
          </span>
          <Button variant="secondary" onClick={() => setMergeOpen(true)}>
            Merge…
          </Button>
        </div>
        <div className="danger-zone__row">
          <span className="danger-zone__text">
            <span className="t-label">Delete this person</span>
            <span className="t-caption dossier__note">
              Removes the profile and its face model. Their captures move to the
              recycle bin.
            </span>
          </span>
          <Button
            variant="danger"
            icon={<Trash size={16} />}
            onClick={() => setDeleteOpen(true)}
          >
            Delete
          </Button>
        </div>
      </Card>

      <MergeDialog
        open={mergeOpen}
        personId={personId}
        personName={name}
        onClose={() => setMergeOpen(false)}
        onMerged={(intoId) => {
          setMergeOpen(false);
          toast({ title: `Merged ${name} into that profile`, tone: "success" });
          if (onOpenPerson) onOpenPerson(intoId);
          else onGone?.();
        }}
      />

      <Modal
        open={deleteOpen}
        onClose={() => setDeleteOpen(false)}
        title={`Delete ${name}?`}
        description="This cannot be undone from here."
        footer={
          <>
            <Button variant="ghost" onClick={() => setDeleteOpen(false)}>
              Cancel
            </Button>
            <Button
              variant="danger"
              onClick={async () => {
                try {
                  await del(`/api/persons/${encodeURIComponent(personId)}`);
                  setDeleteOpen(false);
                  toast({ title: `Deleted ${name}`, tone: "success" });
                  (onGone ?? onBack)();
                } catch (e) {
                  toast({
                    title: "Delete failed",
                    body: e instanceof Error ? e.message : undefined,
                    tone: "danger",
                  });
                }
              }}
            >
              Delete person
            </Button>
          </>
        }
      >
        <p className="t-body">
          AEGIS will stop recognising this face. If they are seen again a fresh,
          unnamed profile is created.
        </p>
      </Modal>

      {viewerIndex !== null && captures[viewerIndex] ? (
        <CaptureViewer
          captures={captures}
          index={viewerIndex}
          personName={name}
          onIndex={setViewerIndex}
          onClose={() => setViewerIndex(null)}
          onDeleted={async (id) => {
            try {
              await del(`/api/persons/screenshot/${id}`);
              setViewerIndex(null);
              await reloadCaptures();
            } catch (e) {
              toast({
                title: "Could not remove that capture",
                body: e instanceof Error ? e.message : undefined,
                tone: "danger",
              });
            }
          }}
        />
      ) : null}
    </div>
  );
}

// ── Header name field ────────────────────────────────────────────────────

function NameField({
  value,
  placeholder,
  onSave,
}: {
  value: string;
  placeholder: string;
  onSave: (name: string) => Promise<void>;
}) {
  // `draft` is null until the field is touched, so a rename that lands from
  // elsewhere is picked up without an effect syncing prop into state.
  const [draft, setDraft] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const text = draft ?? value;

  useEffect(() => {
    if (editing) inputRef.current?.select();
  }, [editing]);

  if (!editing) {
    return (
      <div className="dossier__name-row">
        <h2 className="t-title-1">{text || placeholder}</h2>
        <Button
          variant="ghost"
          size="sm"
          icon={<PencilSimple size={16} />}
          aria-label="Rename this person"
          onClick={() => setEditing(true)}
        >
          Rename
        </Button>
      </div>
    );
  }

  const cancel = () => {
    setDraft(null);
    setEditing(false);
  };

  const commit = () => {
    const next = text.trim();
    setEditing(false);
    setDraft(null);
    if (next && next !== value) void onSave(next);
  };

  return (
    <form
      className="dossier__name-edit"
      onSubmit={(e) => {
        e.preventDefault();
        commit();
      }}
    >
      <label style={{ display: "flex", flexDirection: "column", gap: "var(--s-1)" }}>
        <span className="t-label">Name</span>
        <input
          ref={inputRef}
          className="input"
          value={text}
          placeholder={placeholder}
          onChange={(e) => setDraft(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Escape") cancel();
          }}
        />
      </label>
      <Button type="submit" variant="primary" icon={<Check size={16} />}>
        Save
      </Button>
      <Button variant="ghost" icon={<X size={16} />} onClick={cancel}>
        Cancel
      </Button>
    </form>
  );
}

// ── Sections ─────────────────────────────────────────────────────────────

function TimelineCard({
  dossier,
  loading,
}: {
  dossier: Dossier | null;
  loading: boolean;
}) {
  const perDay = useMemo(() => {
    if (!dossier) return [];
    const counts = new Map(dossier.timeline.per_day.map((d) => [d.date, d.count]));
    const out: { key: string; value: number; label: string }[] = [];
    const today = new Date();
    for (let i = TIMELINE_DAYS - 1; i >= 0; i -= 1) {
      const d = new Date(today);
      d.setDate(today.getDate() - i);
      const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
      const value = counts.get(key) ?? 0;
      out.push({
        key,
        value,
        label: `${d.toLocaleDateString([], { day: "numeric", month: "short" })}: ${value} sighting${value === 1 ? "" : "s"}`,
      });
    }
    return out;
  }, [dossier]);

  return (
    <Card title="Timeline">
      {loading ? (
        <Skeleton height={88} />
      ) : !dossier ? (
        <Notice>Visit history needs the intelligence layer.</Notice>
      ) : dossier.timeline.insufficient_data ? (
        <Notice>
          No timestamped sightings recorded yet, so there is nothing to chart.
          Sightings are written as cameras see this person.
        </Notice>
      ) : (
        <>
          <p className="t-caption dossier__note" style={{ marginBottom: "var(--s-2)" }}>
            Sightings per day over the last {dossier.timeline.per_day_window_days}{" "}
            days · {samplesNote(dossier.timeline.sighting_count)}
          </p>
          <BarChart
            bars={perDay}
            axis={[`${TIMELINE_DAYS} days ago`, "Today"]}
            ariaLabel={`Sightings per day for the last ${TIMELINE_DAYS} days`}
          />
          <hr className="hairline" style={{ margin: "var(--s-5) 0 var(--s-4)" }} />
          <p className="t-caption dossier__note" style={{ marginBottom: "var(--s-2)" }}>
            When they usually show up
          </p>
          {dossier.presence.insufficient_data ? (
            <Notice>
              {dossier.presence.insufficient_data_note ??
                "Not enough sightings yet for an hour-of-day pattern."}
            </Notice>
          ) : (
            <BarChart
              bars={dossier.presence.typical_hours.map((count, hour) => ({
                key: String(hour),
                value: count,
                label: `${String(hour).padStart(2, "0")}:00 — ${count} sighting${count === 1 ? "" : "s"}`,
              }))}
              axis={["00:00", "23:00"]}
              ariaLabel="Sightings by hour of day"
            />
          )}
        </>
      )}
    </Card>
  );
}

function PlacesCard({ dossier }: { dossier: Dossier | null }) {
  if (!dossier) {
    return (
      <Card title="Places">
        <Notice>Camera and room history needs the intelligence layer.</Notice>
      </Card>
    );
  }
  const { presence } = dossier;
  const nothing = presence.cameras.length === 0 && presence.zones.length === 0;

  return (
    <Card title="Places">
      {nothing ? (
        <Notice>
          No camera or room history yet. Rooms are recorded once zones are drawn
          in Spaces and a camera sees this person inside one.
        </Notice>
      ) : (
        <>
          {presence.cameras.length > 0 ? (
            <>
              <p className="t-label" style={{ marginBottom: "var(--s-2)" }}>
                Cameras
              </p>
              <RowList
                rows={presence.cameras.map((c) => ({
                  key: c.camera_id,
                  label: c.camera_id,
                  value: `${c.count} sighting${c.count === 1 ? "" : "s"}`,
                }))}
              />
            </>
          ) : null}
          {presence.zones.length > 0 ? (
            <>
              <p
                className="t-label"
                style={{ margin: "var(--s-5) 0 var(--s-2)" }}
              >
                Rooms
              </p>
              <RowList
                rows={presence.zones.map((z) => ({
                  key: z.zone,
                  label: z.zone,
                  value:
                    z.dwell_samples > 0
                      ? `${formatDuration(z.dwell_seconds_total)} over ${z.visits} visit${z.visits === 1 ? "" : "s"}`
                      : `${z.visits} visit${z.visits === 1 ? "" : "s"}, no dwell recorded`,
                }))}
              />
              {presence.favourite_zone ? (
                <p
                  className="t-caption dossier__note"
                  style={{ marginTop: "var(--s-3)" }}
                >
                  Most often in {presence.favourite_zone} ·{" "}
                  {samplesNote(presence.favourite_zone_visits, "visit")}
                </p>
              ) : null}
            </>
          ) : null}
        </>
      )}
    </Card>
  );
}

function AppearanceCard({ dossier }: { dossier: Dossier | null }) {
  if (!dossier) {
    return (
      <Card title="Appearance">
        <Notice>Clothing and stature need the intelligence layer.</Notice>
      </Card>
    );
  }
  const { appearance } = dossier;

  return (
    <Card title="Appearance">
      {appearance.insufficient_data ? (
        <Notice>
          No appearance records yet. Clothing colour and height are measured
          while cameras are running, so this fills in as they are seen.
        </Notice>
      ) : (
        <>
          <p className="t-label" style={{ marginBottom: "var(--s-2)" }}>
            Clothing seen
          </p>
          <div className="swatches">
            {appearance.outfits.slice(0, 8).map((outfit, i) => (
              <span
                key={`${outfit.upper_color}-${outfit.lower_color}-${i}`}
                className="swatch t-caption"
              >
                <ColourDot name={outfit.upper_color} />
                {outfit.lower_color ? <ColourDot name={outfit.lower_color} /> : null}
                <span>
                  {[outfit.upper_color, outfit.lower_color]
                    .filter(Boolean)
                    .join(" over ") || "unclassified"}
                </span>
                <span className="swatch__count">×{outfit.count}</span>
              </span>
            ))}
          </div>
          <p
            className="t-caption dossier__note"
            style={{ marginTop: "var(--s-2)" }}
          >
            {appearance.most_frequent_outfit
              ? `Usually ${[appearance.most_frequent_outfit.upper_color, appearance.most_frequent_outfit.lower_color].filter(Boolean).join(" over ")} · ${samplesNote(appearance.most_frequent_outfit.count, "observation")}`
              : (appearance.most_frequent_outfit_note ??
                "No outfit repeated often enough to call usual.")}
          </p>

          <hr className="hairline" style={{ margin: "var(--s-5) 0 var(--s-4)" }} />

          <p className="t-label" style={{ marginBottom: "var(--s-2)" }}>
            Height
          </p>
          {appearance.height.insufficient_data ? (
            <Notice>
              {appearance.height.note ??
                `Only ${appearance.height.samples} height estimate${appearance.height.samples === 1 ? "" : "s"} so far — not enough to average.`}
            </Notice>
          ) : (
            <>
              <p className="t-title-2 tabular">
                {appearance.height.value?.toFixed(2)} m
              </p>
              <div className="meter" style={{ margin: "var(--s-2) 0" }}>
                <div
                  className="meter__fill"
                  style={{
                    width: `${Math.round(appearance.height.confidence * 100)}%`,
                  }}
                />
              </div>
              <p className="t-caption dossier__note">
                Confidence {Math.round(appearance.height.confidence * 100)}% ·{" "}
                {samplesNote(appearance.height.samples, "estimate")}
                {appearance.height.stdev_m != null
                  ? `, spread ±${(appearance.height.stdev_m * 100).toFixed(0)} cm`
                  : ""}
              </p>
            </>
          )}

          {appearance.accessories.length > 0 ? (
            <p
              className="t-caption dossier__note"
              style={{ marginTop: "var(--s-3)" }}
            >
              Carried or worn:{" "}
              {appearance.accessories
                .map((a) => `${a.kind} (×${a.count})`)
                .join(", ")}
            </p>
          ) : null}

          <hr className="hairline" style={{ margin: "var(--s-5) 0 var(--s-4)" }} />

          <p className="t-label" style={{ marginBottom: "var(--s-2)" }}>
            Face covering
          </p>
          {appearance.face_covering.count === 0 ? (
            <p className="t-caption dossier__note">
              Their face has never been recorded as covered.
            </p>
          ) : (
            <Notice tone="warn">
              Face recorded as covered on {appearance.face_covering.count}{" "}
              occasion
              {appearance.face_covering.count === 1 ? "" : "s"}
              {appearance.face_covering.kinds.length
                ? ` (${appearance.face_covering.kinds.join(", ")})`
                : ""}
              . Most recent{" "}
              {formatDateTime(appearance.face_covering.incidents[0]?.ts)}.
            </Notice>
          )}
        </>
      )}
    </Card>
  );
}

function ColourDot({ name }: { name: string | null }) {
  const hex = swatchFor(name);
  return (
    <span
      className="swatch__dot"
      style={hex ? { background: hex } : { background: "var(--surface-3)" }}
      aria-hidden="true"
    />
  );
}

function SpeechCard({ dossier }: { dossier: Dossier | null }) {
  if (!dossier) {
    return (
      <Card title="Speech">
        <Notice>Quotes need the intelligence layer.</Notice>
      </Card>
    );
  }
  const { speech } = dossier;
  return (
    <Card title="Speech">
      {speech.quote_count === 0 ? (
        <Notice>
          Nothing attributed to this person. Quotes only appear when audio is
          enabled and exactly one person was on camera at the time.
        </Notice>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: "var(--s-2)" }}>
          {speech.quotes.slice(0, 8).map((q) => (
            <blockquote key={q.transcript_id} className="quote">
              <p className="quote__text t-body">“{q.text}”</p>
              <p className="quote__meta t-micro tabular">
                {formatDateTime(q.ts)}
                {q.confidence != null
                  ? ` · transcription confidence ${Math.round(q.confidence * 100)}%`
                  : ""}
              </p>
            </blockquote>
          ))}
          <p className="t-caption dossier__note">{speech.note}</p>
        </div>
      )}
    </Card>
  );
}

function VehiclesCard({ dossier }: { dossier: Dossier | null }) {
  if (!dossier) {
    return (
      <Card title="Vehicles">
        <Notice>Vehicle links need the intelligence layer.</Notice>
      </Card>
    );
  }
  const { vehicles } = dossier;
  return (
    <Card title="Vehicles">
      {vehicles.vehicles.length === 0 ? (
        <Notice>
          No vehicle has been seen alongside this person.
        </Notice>
      ) : (
        <>
          <RowList
            rows={vehicles.vehicles.map((v) => ({
              key: v.vehicle_id,
              label: (
                <span
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: "var(--s-2)",
                  }}
                >
                  <Car size={16} aria-hidden="true" />
                  {[v.color, v.make, v.model, v.body_type]
                    .filter(Boolean)
                    .join(" ") || "Unidentified vehicle"}
                  {v.plate ? ` · ${v.plate}` : ""}
                </span>
              ),
              value: `${v.count} co-sighting${v.count === 1 ? "" : "s"}`,
            }))}
          />
          <p
            className="t-caption dossier__note"
            style={{ marginTop: "var(--s-3)" }}
          >
            {vehicles.note}. Counted within {Math.round(vehicles.window_s)}{" "}
            seconds on the same camera.
          </p>
        </>
      )}
    </Card>
  );
}

function AssociatesCard({
  dossier,
  onOpenPerson,
}: {
  dossier: Dossier;
  onOpenPerson?: (personId: string) => void;
}) {
  return (
    <Card title="Seen with">
      <RowList
        rows={dossier.associates.people.slice(0, 8).map((a) => ({
          key: a.person_id,
          label: onOpenPerson ? (
            <button
              type="button"
              className="rowlist__link"
              onClick={() => onOpenPerson(a.person_id)}
            >
              {a.name && !a.name.startsWith("UNKNOWN_")
                ? a.name
                : `Unrecognised ${shortId(a.person_id)}`}
            </button>
          ) : (
            (a.name ?? a.person_id)
          ),
          value: a.confident
            ? `${a.count} times together`
            : `${a.count} time — not enough to call it a pattern`,
        }))}
      />
      <p className="t-caption dossier__note" style={{ marginTop: "var(--s-3)" }}>
        {dossier.associates.note}
      </p>
    </Card>
  );
}

function MediaCard({
  captures,
  clips,
  onOpenCapture,
}: {
  captures: Capture[];
  clips: ClipMeta[];
  onOpenCapture: (index: number) => void;
}) {
  return (
    <Card
      title="Media"
      action={
        <span className="t-caption dossier__note tabular">
          {captures.length} capture{captures.length === 1 ? "" : "s"} ·{" "}
          {clips.length} clip{clips.length === 1 ? "" : "s"}
        </span>
      }
    >
      {captures.length === 0 && clips.length === 0 ? (
        <Notice>
          No captures or clips stored for this person yet.
        </Notice>
      ) : null}

      {captures.length > 0 ? (
        <div className="media-grid">
          {captures.map((c, i) => (
            <button
              key={c.id}
              type="button"
              className="media-tile"
              onClick={() => onOpenCapture(i)}
              aria-label={`Open capture from ${formatDateTime(c.ts)}`}
            >
              <img src={c.url} alt="" loading="lazy" />
              <span className="media-tile__caption t-micro tabular">
                {formatDateTime(c.ts)}
              </span>
            </button>
          ))}
        </div>
      ) : null}

      {clips.length > 0 ? (
        <>
          <p className="t-label" style={{ margin: "var(--s-5) 0 var(--s-2)" }}>
            Clips
          </p>
          <div className="media-grid">
            {clips.map((clip) => (
              <a
                key={clip.id}
                className="media-tile"
                href={`/api/clips/${encodeURIComponent(clip.id)}/video.mp4`}
                target="_blank"
                rel="noreferrer"
                aria-label={`Open the clip recorded ${formatDateTime(clip.ts)} on ${clip.camera_id}`}
              >
                {clip.frame_urls?.[0] ? (
                  <img src={clip.frame_urls[0]} alt="" loading="lazy" />
                ) : (
                  <span
                    style={{
                      display: "grid",
                      placeItems: "center",
                      height: "100%",
                      color: "var(--text-3)",
                    }}
                  >
                    <ImageIcon size={22} aria-hidden="true" />
                  </span>
                )}
                <span className="media-tile__caption t-micro tabular">
                  {clip.camera_id} · {Math.round(clip.frames / (clip.fps || 1))}s
                </span>
              </a>
            ))}
          </div>
        </>
      ) : null}
    </Card>
  );
}

// ── Merge ────────────────────────────────────────────────────────────────

function MergeDialog({
  open,
  personId,
  personName,
  onClose,
  onMerged,
}: {
  open: boolean;
  personId: string;
  personName: string;
  onClose: () => void;
  onMerged: (intoId: string) => void;
}) {
  const { toast } = useToast();
  const [candidates, setCandidates] = useState<PersonListItem[]>([]);
  const [target, setTarget] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open) return;
    let alive = true;
    getJson<PersonListItem[]>("/api/persons")
      .then((rows) => {
        if (alive) setCandidates(rows.filter((p) => p.id !== personId));
      })
      .catch(() => {
        if (alive) setCandidates([]);
      });
    return () => {
      alive = false;
    };
  }, [open, personId]);

  const targetPerson = candidates.find((c) => c.id === target) ?? null;

  const dismiss = () => {
    setTarget(null);
    onClose();
  };

  return (
    <Modal
      open={open}
      onClose={dismiss}
      title={`Merge ${personName} into…`}
      description="Pick the profile that is really the same person. Check the faces first — a merge cannot be undone."
      footer={
        <>
          <Button variant="ghost" onClick={dismiss}>
            Cancel
          </Button>
          <Button
            variant="primary"
            disabled={!target}
            loading={busy}
            onClick={async () => {
              if (!target) return;
              setBusy(true);
              try {
                await postForm(
                  `/api/persons/${encodeURIComponent(personId)}/merge`,
                  { into: target },
                );
                setTarget(null);
                onMerged(target);
              } catch (e) {
                toast({
                  title: "Merge failed",
                  body: e instanceof Error ? e.message : undefined,
                  tone: "danger",
                });
              } finally {
                setBusy(false);
              }
            }}
          >
            {targetPerson
              ? `Merge into ${displayName(targetPerson)}`
              : "Merge"}
          </Button>
        </>
      }
    >
      {candidates.length === 0 ? (
        <p className="t-body">There is no other profile to merge into.</p>
      ) : (
        <div className="merge-list">
          {candidates.map((c) => (
            <button
              key={c.id}
              type="button"
              className="merge-option"
              aria-pressed={target === c.id}
              onClick={() => setTarget(c.id)}
            >
              <span className="merge-option__face">
                {c.thumbnail ? (
                  <img src={c.thumbnail} alt="" loading="lazy" />
                ) : (
                  <UsersThree size={22} aria-hidden="true" />
                )}
              </span>
              <span className="merge-option__name t-caption">
                {displayName(c)}
              </span>
              <span className="t-micro" style={{ color: "var(--text-3)" }}>
                {c.visit_count} visit{c.visit_count === 1 ? "" : "s"}
              </span>
            </button>
          ))}
        </div>
      )}
    </Modal>
  );
}

// ── Capture viewer ───────────────────────────────────────────────────────

function CaptureViewer({
  captures,
  index,
  personName,
  onIndex,
  onClose,
  onDeleted,
}: {
  captures: Capture[];
  index: number;
  personName: string;
  onIndex: (i: number) => void;
  onClose: () => void;
  onDeleted: (screenshotId: number) => void;
}) {
  const shot = captures[index];
  // Record which capture failed rather than resetting a boolean on every move,
  // so paging back and forth does not need an effect.
  const [brokenScene, setBrokenScene] = useState<number | null>(null);
  const sceneMissing = brokenScene === index;

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "ArrowRight" && index < captures.length - 1) onIndex(index + 1);
      if (e.key === "ArrowLeft" && index > 0) onIndex(index - 1);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [index, captures.length, onIndex]);

  if (!shot) return null;
  const src = !sceneMissing && shot.full_url ? shot.full_url : shot.url;

  return (
    <Modal
      open
      onClose={onClose}
      title={`${personName} · capture ${index + 1} of ${captures.length}`}
      footer={
        <Button
          variant="danger"
          icon={<Trash size={16} />}
          onClick={() => onDeleted(shot.id)}
        >
          Move to recycle bin
        </Button>
      }
    >
      <div className="lightbox">
        <div className="lightbox__stage">
          <img
            src={src}
            alt={`Capture of ${personName} taken ${formatDateTime(shot.ts)}`}
            onError={() => setBrokenScene(index)}
          />
        </div>
        <div className="lightbox__nav">
          <Button
            variant="secondary"
            size="sm"
            disabled={index === 0}
            onClick={() => onIndex(index - 1)}
          >
            Previous
          </Button>
          <span className="t-caption dossier__note">
            {sceneMissing || !shot.full_url ? "Face crop only" : "Full frame"}
          </span>
          <Button
            variant="secondary"
            size="sm"
            disabled={index >= captures.length - 1}
            onClick={() => onIndex(index + 1)}
          >
            Next
          </Button>
        </div>
        <div className="lightbox__meta t-caption tabular">
          <span>{formatDateTime(shot.ts)}</span>
          <span>Camera {shot.camera_id || "unknown"}</span>
          {shot.confidence != null ? (
            <span>Match confidence {Math.round(shot.confidence * 100)}%</span>
          ) : null}
        </div>
      </div>
    </Modal>
  );
}

export default PersonDossier;
