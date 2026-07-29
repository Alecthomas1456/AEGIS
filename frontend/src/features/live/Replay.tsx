import {
  ArrowClockwise,
  DownloadSimple,
  FilmSlate,
  Pause,
  Play,
  WifiSlash,
} from "@phosphor-icons/react";
import { motion, useMotionValue, useTransform } from "motion/react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Button,
  Card,
  Empty,
  Skeleton,
  SkeletonText,
  useToast,
} from "../../design/primitives";
import { apiGet, describeFailure, useResource } from "../../hooks/useApi";
import { withoutEmoji } from "../shared/incident";
import { formatRelative, useNow } from "../shared/time";
import "./live.css";

/** One row of `GET /api/clips`. */
interface ClipRecord {
  id: string;
  ts: number;
  camera_id: string;
  label: string;
  person_id: string | null;
  frames: number;
  fps: number;
  person_ids: string[];
  video_url: string;
}

interface ClipFrame {
  index: number;
  name: string;
  url: string;
}

interface FramesResponse {
  clip_id: string;
  total_frames: number;
  frames: ClipFrame[];
}

/** Ceiling on the frames endpoint; a clip longer than this is sampled evenly. */
const MAX_FRAMES = 64;

function clamp01(value: number): number {
  return Math.min(1, Math.max(0, value));
}

/** Recorded clips, scrubbable frame by frame. */
export function Replay() {
  const now = useNow();
  const { toast } = useToast();

  const clips = useResource<ClipRecord[]>("/api/clips?limit=40", 60_000);

  const list = useMemo(() => clips.data ?? [], [clips.data]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const activeId = selectedId ?? list[0]?.id ?? null;
  const active = list.find((c) => c.id === activeId) ?? null;

  const [loaded, setLoaded] = useState<{ clipId: string; frames: ClipFrame[] } | null>(
    null,
  );
  const [framesError, setFramesError] = useState<{
    clipId: string;
    message: string;
  } | null>(null);
  const [index, setIndex] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [downloading, setDownloading] = useState(false);

  const frames = loaded?.clipId === activeId ? loaded.frames : [];
  const loadingFrames =
    activeId !== null &&
    loaded?.clipId !== activeId &&
    framesError?.clipId !== activeId;

  // Continuous scrub position, 0–1. A motion value rather than state so
  // dragging drives the DOM directly and never renders React per pointer move.
  const scrub = useMotionValue(0);
  const scrubPercent = useTransform(scrub, (v) => `${v * 100}%`);
  const dragging = useRef(false);
  const trackRef = useRef<HTMLDivElement>(null);

  // Load the selected clip's frames, then preload every image so scrubbing is
  // instant rather than a slideshow of network requests.
  useEffect(() => {
    if (!activeId) return;
    let cancelled = false;

    void (async () => {
      const res = await apiGet<FramesResponse>(
        `/api/clips/${encodeURIComponent(activeId)}/frames?count=${MAX_FRAMES}`,
      );
      if (cancelled) return;
      if (!res.ok) {
        setFramesError({ clipId: activeId, message: res.error });
        return;
      }
      setFramesError(null);
      setLoaded({ clipId: activeId, frames: res.data.frames ?? [] });
      setIndex(0);
      setPlaying(false);
      scrub.set(0);
      for (const frame of res.data.frames ?? []) {
        const img = new Image();
        img.decoding = "async";
        img.src = frame.url;
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [activeId, scrub]);

  // Playback advances frames at the clip's own rate.
  useEffect(() => {
    if (!playing || frames.length < 2) return;
    const fps = active?.fps && active.fps > 0 ? active.fps : 4;
    const timer = window.setInterval(
      () => setIndex((i) => (i + 1) % frames.length),
      1000 / fps,
    );
    return () => window.clearInterval(timer);
  }, [playing, frames.length, active?.fps]);

  // Keep the knob in step with playback, but never fight an active drag.
  useEffect(() => {
    if (dragging.current) return;
    scrub.set(frames.length > 1 ? index / (frames.length - 1) : 0);
  }, [index, frames.length, scrub]);

  const seekToRatio = useCallback(
    (ratio: number) => {
      const value = clamp01(ratio);
      scrub.set(value);
      if (frames.length > 0) setIndex(Math.round(value * (frames.length - 1)));
    },
    [frames.length, scrub],
  );

  const seekFromPointer = useCallback(
    (clientX: number) => {
      const el = trackRef.current;
      if (!el) return;
      const rect = el.getBoundingClientRect();
      if (rect.width === 0) return;
      seekToRatio((clientX - rect.left) / rect.width);
    },
    [seekToRatio],
  );

  const download = useCallback(async () => {
    if (!active) return;
    setDownloading(true);
    try {
      const res = await fetch(`/api/clips/${active.id}/video.mp4`, {
        credentials: "same-origin",
      });
      if (res.status === 503) {
        toast({
          tone: "warn",
          title: "Video export needs ffmpeg",
          body: "Install ffmpeg on this machine to save clips as MP4. The frames above still play.",
          duration: 8000,
        });
        return;
      }
      if (!res.ok) {
        toast({
          tone: "danger",
          title: "Could not export this clip",
          body: `The server answered ${res.status}.`,
        });
        return;
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `${active.id}.mp4`;
      anchor.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      toast({
        tone: "danger",
        title: "Could not export this clip",
        body: "AEGIS is not responding.",
      });
    } finally {
      setDownloading(false);
    }
  }, [active, toast]);

  if (clips.loading && list.length === 0) {
    return (
      <div className="replay">
        <Card padding="sm" className="replay__list">
          <SkeletonText lines={5} />
        </Card>
        <Card padding="none" className="replay__stage">
          <Skeleton height={320} radius="0" />
        </Card>
      </div>
    );
  }

  if (list.length === 0) {
    return (
      <Card padding="none">
        {clips.error ? (
          <Empty
            icon={<WifiSlash size={22} />}
            title="AEGIS is not responding"
            description={describeFailure("Recorded clips", clips.error)}
            action={
              <Button
                variant="secondary"
                icon={<ArrowClockwise size={16} />}
                onClick={clips.reload}
              >
                Try again
              </Button>
            }
          />
        ) : (
          <Empty
            icon={<FilmSlate size={22} />}
            title="Nothing recorded yet"
            description="AEGIS records a clip when a camera sees movement. They will appear here."
          />
        )}
      </Card>
    );
  }

  const frame = frames[Math.min(index, Math.max(0, frames.length - 1))];
  const seconds =
    active && active.fps > 0 ? Math.round(active.frames / active.fps) : 0;

  return (
    <div className="replay">
      <Card padding="sm" className="replay__list" title="Clips">
        <ul className="cliplist">
          {list.map((clip) => {
            const selected = clip.id === activeId;
            return (
              <li key={clip.id}>
                <button
                  type="button"
                  className={`cliplist__item${selected ? " cliplist__item--on" : ""}`}
                  aria-current={selected ? "true" : undefined}
                  onClick={() => setSelectedId(clip.id)}
                >
                  <span className="cliplist__title t-label">
                    {withoutEmoji(clip.label) || "Motion"}
                  </span>
                  <span className="cliplist__meta t-caption">
                    {formatRelative(clip.ts, now)} · {clip.camera_id} ·{" "}
                    {clip.frames} frames
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      </Card>

      <Card padding="none" className="replay__stage">
        <div className="replay__screen">
          {loadingFrames ? (
            <Skeleton height="100%" radius="0" />
          ) : framesError?.clipId === activeId ? (
            <Empty
              icon={<WifiSlash size={22} />}
              title="This clip would not load"
              description={framesError.message}
            />
          ) : frame ? (
            <img
              className="replay__img"
              src={frame.url}
              alt={`Frame ${frame.index + 1} of ${frames.length}`}
            />
          ) : (
            <Empty
              icon={<FilmSlate size={22} />}
              title="This clip has no frames"
              description="The recording exists but its images are missing from disk."
            />
          )}
        </div>

        <div className="replay__controls">
          <Button
            variant="secondary"
            size="sm"
            icon={playing ? <Pause size={16} /> : <Play size={16} />}
            onClick={() => setPlaying((p) => !p)}
            disabled={frames.length < 2}
            aria-label={playing ? "Pause" : "Play"}
          >
            {playing ? "Pause" : "Play"}
          </Button>

          <div
            className="scrub"
            ref={trackRef}
            role="slider"
            tabIndex={0}
            aria-label="Clip position"
            aria-valuemin={1}
            aria-valuemax={Math.max(1, frames.length)}
            aria-valuenow={Math.min(index + 1, Math.max(1, frames.length))}
            aria-valuetext={`Frame ${Math.min(index + 1, Math.max(1, frames.length))} of ${Math.max(1, frames.length)}`}
            onPointerDown={(e) => {
              if (frames.length < 2) return;
              dragging.current = true;
              e.currentTarget.setPointerCapture(e.pointerId);
              setPlaying(false);
              seekFromPointer(e.clientX);
            }}
            onPointerMove={(e) => {
              if (!dragging.current) return;
              seekFromPointer(e.clientX);
            }}
            onPointerUp={(e) => {
              dragging.current = false;
              e.currentTarget.releasePointerCapture(e.pointerId);
            }}
            onPointerCancel={() => {
              dragging.current = false;
            }}
            onKeyDown={(e) => {
              if (frames.length < 2) return;
              if (e.key === "ArrowRight" || e.key === "ArrowUp") {
                e.preventDefault();
                setPlaying(false);
                setIndex((i) => Math.min(frames.length - 1, i + 1));
              } else if (e.key === "ArrowLeft" || e.key === "ArrowDown") {
                e.preventDefault();
                setPlaying(false);
                setIndex((i) => Math.max(0, i - 1));
              } else if (e.key === "Home") {
                e.preventDefault();
                setIndex(0);
              } else if (e.key === "End") {
                e.preventDefault();
                setIndex(frames.length - 1);
              } else if (e.key === " " || e.key === "Enter") {
                e.preventDefault();
                setPlaying((p) => !p);
              }
            }}
          >
            <div className="scrub__track">
              <motion.div className="scrub__fill" style={{ width: scrubPercent }} />
            </div>
            <motion.div className="scrub__knob" style={{ left: scrubPercent }} />
          </div>

          <span className="replay__count t-caption tabular">
            {frames.length > 0
              ? `${Math.min(index + 1, frames.length)} / ${frames.length}`
              : "—"}
          </span>

          <Button
            variant="secondary"
            size="sm"
            icon={<DownloadSimple size={16} />}
            loading={downloading}
            onClick={() => void download()}
          >
            Download MP4
          </Button>
        </div>

        {active ? (
          <p className="replay__caption t-caption">
            {withoutEmoji(active.label) || "Motion"} · {active.camera_id} ·{" "}
            {formatRelative(active.ts, now)}
            {seconds > 0 ? ` · about ${seconds}s at ${active.fps} fps` : ""}
          </p>
        ) : null}
      </Card>
    </div>
  );
}

export default Replay;
