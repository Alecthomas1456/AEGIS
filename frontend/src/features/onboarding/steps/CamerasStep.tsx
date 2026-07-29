/**
 * Adding the first camera, and proving it works: nothing here is trusted until
 * a real frame has come back from `/api/snapshots/{id}.jpg`.
 */
import { ArrowRight, Plus, VideoCamera } from "@phosphor-icons/react";
import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  Badge,
  Button,
  Segmented,
  Select,
  Skeleton,
  TextField,
} from "../../../design/primitives";
import { apiGet, apiPost, apiPostForm, errorMessage } from "../../auth/api";
import type { StepProps } from "../Onboarding";
import { StepFrame } from "../StepFrame";

interface CameraRow {
  cam_id: string;
  source: string;
  name: string;
  placement: string;
  zone: string;
  floor: number;
  kind: string;
  online: boolean;
  streaming: boolean;
}

type SourceKind = "builtin" | "rtsp";

export function CamerasStep({ progress, next, skip, back }: StepProps) {
  const [cameras, setCameras] = useState<CameraRow[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  const [kind, setKind] = useState<SourceKind>("builtin");
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [room, setRoom] = useState("");
  const [adding, setAdding] = useState(false);
  const [addError, setAddError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();

    void (async () => {
      try {
        const rows = await apiGet<CameraRow[]>("/api/cameras", controller.signal);
        if (!cancelled) {
          setCameras(rows);
          setListError(null);
        }
      } catch (err) {
        if (cancelled || (err instanceof DOMException && err.name === "AbortError")) {
          return;
        }
        setListError(errorMessage(err));
        setCameras([]);
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [reloadKey]);

  const reload = useCallback(() => setReloadKey((n) => n + 1), []);

  async function add(e: FormEvent) {
    e.preventDefault();
    const source = kind === "builtin" ? "cv://0" : url.trim();
    if (kind === "rtsp" && !/^rtsp:\/\/\S+/i.test(source)) {
      setAddError("An RTSP address starts with rtsp:// — check the camera's manual.");
      return;
    }
    setAdding(true);
    setAddError(null);
    try {
      const res = await apiPost<{ cam_id: string; streaming: boolean }>(
        "/api/cameras/add",
        { source, zone: room, floor: 0 },
      );
      const label = name.trim();
      if (label) {
        const form = new FormData();
        form.set("name", label);
        form.set("placement", "inside");
        await apiPostForm(`/api/cameras/${res.cam_id}/edit`, form);
      }
      setName("");
      setUrl("");
      reload();
    } catch (err) {
      setAddError(errorMessage(err));
    } finally {
      setAdding(false);
    }
  }

  const roomOptions = [
    { value: "", label: "Not assigned" },
    ...progress.rooms.map((r) => ({ value: r, label: r })),
  ];

  return (
    <StepFrame
      id="cameras"
      title="Add a camera"
      lead="AEGIS can use this Mac’s own camera or any RTSP stream on your network."
      onBack={back}
      onSkip={skip}
      wide
      footer={
        <Button
          variant="primary"
          size="lg"
          iconRight={<ArrowRight size={18} />}
          onClick={next}
        >
          Continue
        </Button>
      }
    >
      <div className="ob-fields">
        <section className="ob-block">
          <h2 className="t-title-3">Cameras AEGIS knows about</h2>
          {cameras === null ? (
            <Skeleton height={96} radius="var(--r-md)" />
          ) : cameras.length === 0 ? (
            <p className="t-caption ob-muted">
              None yet. Add one below and its picture appears here.
            </p>
          ) : (
            <ul className="ob-cams">
              {cameras.map((cam) => (
                <li key={cam.cam_id} className="ob-cam">
                  <CameraThumb camId={cam.cam_id} live={cam.streaming} />
                  <div className="ob-cam__text">
                    <span className="t-label">{cam.name || cam.cam_id}</span>
                    <span className="t-caption ob-muted">
                      {cam.zone || "no room"} · {cam.kind}
                    </span>
                    <Badge tone={cam.streaming ? "ok" : cam.online ? "warn" : "neutral"} dot>
                      {cam.streaming
                        ? "Sending frames"
                        : cam.online
                          ? "Starting up"
                          : "Not running"}
                    </Badge>
                  </div>
                </li>
              ))}
            </ul>
          )}
          {listError ? (
            <p className="t-caption ob-error" role="alert">
              {listError}
            </p>
          ) : null}
        </section>

        <form className="ob-block" onSubmit={add}>
          <h2 className="t-title-3">Add one</h2>
          <div className="ob-field">
            <span className="t-label">Where does the picture come from?</span>
            <Segmented
              ariaLabel="Camera source"
              value={kind}
              onChange={setKind}
              options={[
                { value: "builtin", label: "This Mac’s camera" },
                { value: "rtsp", label: "RTSP stream" },
              ]}
            />
          </div>

          {kind === "rtsp" ? (
            <TextField
              label="RTSP address"
              description="Usually printed in the camera’s app, under advanced or stream settings."
              value={url}
              placeholder="rtsp://192.168.1.40:554/stream1"
              spellCheck={false}
              onChange={(e) => setUrl(e.target.value)}
            />
          ) : (
            <p className="t-caption ob-muted">
              Uses <code>cv://0</code>, the built-in camera. macOS will ask for
              camera permission the first time it runs.
            </p>
          )}

          <TextField
            label="Camera name"
            value={name}
            placeholder="Front door"
            onChange={(e) => setName(e.target.value)}
          />

          <Select
            label="Room"
            description={
              progress.rooms.length === 0
                ? "No rooms yet — you can set this later in Settings."
                : undefined
            }
            value={room}
            options={roomOptions}
            onChange={(e) => setRoom(e.target.value)}
          />

          {addError ? (
            <p className="t-caption ob-error" role="alert">
              {addError}
            </p>
          ) : null}

          <div>
            <Button type="submit" icon={<Plus size={16} />} loading={adding}>
              Add camera
            </Button>
          </div>
        </form>
      </div>
    </StepFrame>
  );
}

/**
 * A live thumbnail, refreshed every few seconds.
 *
 * The snapshot is only requested once the camera reports that it has produced
 * a frame, and it is fetched rather than set as an `<img src>`, so a camera
 * that is still warming up leaves no failed request behind.
 */
function CameraThumb({ camId, live }: { camId: string; live: boolean }) {
  const [url, setUrl] = useState<string | null>(null);

  useEffect(() => {
    if (!live) return;
    let cancelled = false;
    let objectUrl: string | null = null;
    let timer = 0;

    const load = async () => {
      try {
        const res = await fetch(`/api/snapshots/${camId}.jpg?t=${Date.now()}`, {
          credentials: "same-origin",
        });
        if (!res.ok) throw new Error(String(res.status));
        const blob = await res.blob();
        if (cancelled) return;
        const next = URL.createObjectURL(blob);
        if (objectUrl) URL.revokeObjectURL(objectUrl);
        objectUrl = next;
        setUrl(next);
      } catch {
        if (!cancelled) setUrl(null);
      } finally {
        if (!cancelled) timer = window.setTimeout(() => void load(), 3000);
      }
    };

    void load();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [camId, live]);

  if (!live || !url) {
    return (
      <div className="ob-cam__thumb ob-cam__thumb--empty">
        <VideoCamera size={20} aria-hidden="true" />
        <span className="t-micro">No frame yet</span>
      </div>
    );
  }

  return <img className="ob-cam__thumb" src={url} alt={`Latest frame from ${camId}`} />;
}

export default CamerasStep;
