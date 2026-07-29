import {
  ArrowClockwise,
  Cube,
  House,
  Image as ImageIcon,
  Plus,
  Trash,
} from "@phosphor-icons/react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useRef, useState } from "react";
import { fadeRise, maybe, stagger } from "../../design/motion";
import {
  Badge,
  Button,
  Card,
  Empty,
  Modal,
  Segmented,
  TextField,
  useToast,
} from "../../design/primitives";
import { useAegisStore } from "../../store/useAegisStore";
import type { SpaceMeta } from "../../types/messages";
import { PlanEditor } from "./PlanEditor";
import { ScanWizard } from "./ScanWizard";
import { SplatPreview } from "./SplatPreview";
import { useActiveSpaceId } from "./useActiveSpace";
import "./spaces.css";

const STAGE_LABEL: Record<string, string> = {
  queued: "Queued",
  frames: "Reading video",
  sfm: "Mapping the camera path",
  train: "Building 3D detail",
  finalize: "Finishing up",
};

type EditorView = "model" | "plan";

/**
 * Multi-home management. Each home ("space") owns its own 3D scan, floors,
 * rooms and camera placements; activating one swaps the running world live.
 */
export function SpacesTab() {
  const reduced = useReducedMotion();
  const { toast } = useToast();
  const spaces = useAegisStore((s) => s.spaces);
  const activeId = useActiveSpaceId();
  const setWizardOpen = useAegisStore((s) => s.setWizardOpen);

  const [busy, setBusy] = useState(false);
  const [view, setView] = useState<EditorView>("model");
  const [renaming, setRenaming] = useState<SpaceMeta | null>(null);
  const [deleting, setDeleting] = useState<SpaceMeta | null>(null);

  const scanInput = useRef<HTMLInputElement>(null);
  const aerialInput = useRef<HTMLInputElement>(null);
  const uploadTarget = useRef<string | null>(null);

  const run = async (label: string, work: () => Promise<Response | void>) => {
    setBusy(true);
    try {
      const res = await work();
      if (res && !res.ok) throw new Error(`Request failed (${res.status})`);
    } catch (e) {
      toast({
        title: label,
        body: e instanceof Error ? e.message : undefined,
        tone: "danger",
      });
    } finally {
      setBusy(false);
    }
  };

  const upload = async (file: File, kind: "splat" | "outside") => {
    const target = uploadTarget.current;
    uploadTarget.current = null;
    if (!target) return;
    const form = new FormData();
    form.append("file", file);
    // A "scan" may be a mesh or a splat; they are stored differently, so pick
    // the endpoint from the file itself rather than assuming.
    const endpoint =
      kind === "splat" && /\.(glb|gltf|obj)$/i.test(file.name) ? "model" : kind;
    await run(
      kind === "splat" ? "The scan could not be uploaded" : "The aerial image could not be uploaded",
      () => fetch(`/api/spaces/${target}/${endpoint}`, { method: "POST", body: form }),
    );
  };

  const active = spaces.find((s) => s.id === activeId) ?? null;
  const canShowModel = Boolean(active?.has_splat || active?.has_model);
  const showModel = view === "model" && canShowModel;

  return (
    <div className="spaces">
      <input
        ref={scanInput}
        type="file"
        accept=".glb,.gltf,.obj,.ply,.splat,.ksplat"
        hidden
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) void upload(file, "splat");
          e.currentTarget.value = "";
        }}
      />
      <input
        ref={aerialInput}
        type="file"
        accept="image/*"
        hidden
        onChange={(e) => {
          const file = e.target.files?.[0];
          if (file) void upload(file, "outside");
          e.currentTarget.value = "";
        }}
      />

      <div className="spaces__toolbar">
        <span className="t-caption spaces__muted">
          {spaces.length === 0
            ? "No homes yet"
            : `${spaces.length} home${spaces.length === 1 ? "" : "s"}`}
        </span>
        <span className="spaces__spacer" />
        <Button
          variant="primary"
          icon={<Plus size={16} />}
          onClick={() => setWizardOpen(true)}
        >
          Add a home
        </Button>
      </div>

      {spaces.length === 0 ? (
        <Card padding="none">
          <Empty
            icon={<House size={22} />}
            title="Build your first home"
            description="AEGIS keeps a 3D scan of each home you look after. Import a scan from a phone app, or record a walkthrough and let AEGIS reconstruct it locally."
            action={
              <Button variant="primary" onClick={() => setWizardOpen(true)}>
                Add a home
              </Button>
            }
          />
        </Card>
      ) : (
        <motion.div
          className="spaces__grid"
          initial={reduced ? false : "initial"}
          animate="animate"
          variants={{
            animate: { transition: { staggerChildren: reduced ? 0 : stagger } },
          }}
        >
          <AnimatePresence initial={false}>
            {spaces.map((space) => (
              <motion.div
                key={space.id}
                layout={!reduced}
                variants={maybe(fadeRise, reduced)}
                exit={reduced ? { opacity: 0 } : { opacity: 0, scale: 0.98 }}
              >
                <SpaceCard
                  space={space}
                  active={space.id === activeId}
                  busy={busy}
                  onActivate={() =>
                    run("Could not switch home", () =>
                      fetch(`/api/spaces/${space.id}/activate`, { method: "POST" }),
                    )
                  }
                  onScan={() => {
                    uploadTarget.current = space.id;
                    scanInput.current?.click();
                  }}
                  onAerial={() => {
                    uploadTarget.current = space.id;
                    aerialInput.current?.click();
                  }}
                  onRename={() => setRenaming(space)}
                  onReset={() =>
                    run("Could not reset that home", () =>
                      fetch(`/api/spaces/${space.id}/reset`, { method: "POST" }),
                    )
                  }
                  onCancel={() =>
                    run("Could not cancel the scan", () =>
                      fetch(`/api/spaces/${space.id}/reconstruct/cancel`, {
                        method: "POST",
                      }),
                    )
                  }
                  onRetry={() => setWizardOpen(true)}
                  onDelete={() => setDeleting(space)}
                />
              </motion.div>
            ))}
          </AnimatePresence>
        </motion.div>
      )}

      {active ? (
        <Card
          padding="md"
          title={active.name}
          action={
            <Segmented
              ariaLabel="What to show for this home"
              options={[
                { value: "model", label: "3D model", disabled: !canShowModel },
                { value: "plan", label: "Rooms and cameras" },
              ]}
              value={showModel ? "model" : "plan"}
              onChange={(v) => setView(v as EditorView)}
            />
          }
        >
          {showModel ? <SplatPreview /> : <PlanEditor />}
        </Card>
      ) : null}

      <ScanWizard />

      <RenameDialog
        space={renaming}
        onClose={() => setRenaming(null)}
        onRename={async (name) => {
          const space = renaming;
          setRenaming(null);
          if (!space) return;
          await run("Could not rename that home", () =>
            fetch(`/api/spaces/${space.id}/rename`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ name }),
            }),
          );
        }}
      />

      <Modal
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        title={`Delete ${deleting?.name ?? "this home"}?`}
        description="Its 3D scan, rooms and camera placements are removed."
        footer={
          <>
            <Button variant="ghost" onClick={() => setDeleting(null)}>
              Cancel
            </Button>
            <Button
              variant="danger"
              onClick={async () => {
                const space = deleting;
                setDeleting(null);
                if (!space) return;
                await run("Could not delete that home", () =>
                  fetch(`/api/spaces/${space.id}`, { method: "DELETE" }),
                );
              }}
            >
              Delete home
            </Button>
          </>
        }
      >
        <p className="t-body">
          Cameras and sensors stay configured, but they lose the room they were
          placed in until another home is active.
        </p>
      </Modal>
    </div>
  );
}

function SpaceCard({
  space,
  active,
  busy,
  onActivate,
  onScan,
  onAerial,
  onRename,
  onReset,
  onCancel,
  onRetry,
  onDelete,
}: {
  space: SpaceMeta;
  active: boolean;
  busy: boolean;
  onActivate: () => void;
  onScan: () => void;
  onAerial: () => void;
  onRename: () => void;
  onReset: () => void;
  onCancel: () => void;
  onRetry: () => void;
  onDelete: () => void;
}) {
  const job = space.job;
  const building = Boolean(job && (job.status === "running" || job.status === "queued"));
  const failed = Boolean(job && (job.status === "error" || job.status === "interrupted"));
  // A finished-but-partial scan still has a usable model: an amber note, not a
  // red failure, and every normal action stays available.
  const partial = Boolean(space.has_splat && job?.status === "done" && job?.warning);

  const state = building
    ? (STAGE_LABEL[job?.stage ?? ""] ?? "Building")
    : failed
      ? "Needs attention"
      : partial
        ? "3D scan ready, partial"
        : space.has_splat
          ? "3D scan ready"
          : "No scan yet";

  return (
    <Card padding="none" className="space-card">
      <div className="space-card__preview" aria-hidden="true">
        {space.has_splat ? <Cube size={28} /> : <House size={28} />}
      </div>

      <div className="space-card__body">
        <div className="space-card__head">
          <span className="space-card__name t-title-3">{space.name}</span>
          {active ? (
            <Badge tone="accent" dot>
              Active
            </Badge>
          ) : null}
        </div>

        <p className="t-caption spaces__muted">
          {state}
          {!building && !failed
            ? ` · ${space.floors} floor${space.floors === 1 ? "" : "s"} · ${space.zones} room${space.zones === 1 ? "" : "s"}`
            : ""}
          {space.has_outside ? " · aerial image added" : ""}
        </p>

        {building && job ? (
          <>
            <div
              className="progressbar"
              role="progressbar"
              aria-valuenow={job.pct}
              aria-valuemin={0}
              aria-valuemax={100}
              aria-label={`Scan progress for ${space.name}`}
            >
              <div
                className="progressbar__fill"
                style={{ width: `${Math.max(3, job.pct)}%` }}
              />
            </div>
            <p className="t-micro spaces__muted tabular">
              {job.msg || "Working…"} · {job.pct}%
            </p>
          </>
        ) : null}

        {failed && job ? (
          <p className="space-card__fail t-caption">
            {job.error || "The reconstruction did not finish."}
          </p>
        ) : null}

        {partial && job?.warning ? (
          <p className="space-card__warn t-caption">{job.warning}</p>
        ) : null}

        <div className="space-card__actions">
          {building ? (
            <Button size="sm" variant="danger" disabled={busy} onClick={onCancel}>
              Cancel scan
            </Button>
          ) : (
            <>
              {!active ? (
                <Button size="sm" variant="primary" disabled={busy} onClick={onActivate}>
                  Make active
                </Button>
              ) : null}
              {failed ? (
                <Button
                  size="sm"
                  variant="secondary"
                  icon={<ArrowClockwise size={14} />}
                  disabled={busy}
                  onClick={onRetry}
                >
                  Try again
                </Button>
              ) : null}
              <Button size="sm" variant="secondary" disabled={busy} onClick={onScan}>
                {space.has_splat ? "Replace scan" : "Add scan"}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                icon={<ImageIcon size={14} />}
                disabled={busy}
                onClick={onAerial}
              >
                {space.has_outside ? "Replace aerial" : "Add aerial"}
              </Button>
              <Button size="sm" variant="ghost" disabled={busy} onClick={onRename}>
                Rename
              </Button>
              <Button size="sm" variant="ghost" disabled={busy} onClick={onReset}>
                Reset
              </Button>
              <Button
                size="sm"
                variant="ghost"
                icon={<Trash size={14} />}
                disabled={busy}
                onClick={onDelete}
              >
                Delete
              </Button>
            </>
          )}
        </div>
      </div>
    </Card>
  );
}

function RenameDialog({
  space,
  onClose,
  onRename,
}: {
  space: SpaceMeta | null;
  onClose: () => void;
  onRename: (name: string) => void;
}) {
  // Null until edited, so reopening the dialog always shows the current name
  // rather than a stale draft from a cancelled edit.
  const [draft, setDraft] = useState<string | null>(null);
  const current = space?.name ?? "";
  const value = draft ?? current;

  const dismiss = () => {
    setDraft(null);
    onClose();
  };

  return (
    <Modal
      open={space !== null}
      onClose={dismiss}
      title="Rename home"
      footer={
        <>
          <Button variant="ghost" onClick={dismiss}>
            Cancel
          </Button>
          <Button
            variant="primary"
            onClick={() => {
              const next = value.trim();
              setDraft(null);
              if (next) onRename(next);
            }}
          >
            Save
          </Button>
        </>
      }
    >
      <TextField
        label="Name"
        value={value}
        onChange={(e) => setDraft(e.target.value)}
      />
    </Modal>
  );
}

export default SpacesTab;
