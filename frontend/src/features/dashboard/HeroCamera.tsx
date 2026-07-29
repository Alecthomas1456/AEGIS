import { VideoCameraSlash } from "@phosphor-icons/react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useRef } from "react";
import { Glass, Skeleton } from "../../design/primitives";
import { useOnScreen, useSnapshot, useTabVisible } from "../live/useSnapshot";
import {
  cameraName,
  cameraRoom,
  isStreaming,
  type CameraRecord,
} from "../shared/cameras";
import "./dashboard.css";

export interface HeroCameraProps {
  cameras: CameraRecord[];
  /** The camera shown large. */
  activeId: string | null;
  onSelect: (cameraId: string) => void;
  /** Sentence under the count, e.g. "All clear" or "1 unrecognised person". */
  statusLine: string;
  /** People the pipeline can see on this camera right now. */
  personCount: number;
  /** True when the newest frame is too old to call live. */
  stale: boolean;
}

/**
 * The primary camera, full-bleed, with the instrumentation floating over it in
 * glass — the one place in the console where glass is allowed.
 */
export function HeroCamera({
  cameras,
  activeId,
  onSelect,
  statusLine,
  personCount,
  stale,
}: HeroCameraProps) {
  const reduced = useReducedMotion();
  const hostRef = useRef<HTMLDivElement>(null);
  const onScreen = useOnScreen(hostRef);
  const tabVisible = useTabVisible();

  const active = cameras.find((c) => c.cam_id === activeId) ?? null;
  const streaming = active ? isStreaming(active) : false;
  const snapshot = useSnapshot(activeId, streaming && onScreen && tabVisible, 4);

  const name = active ? cameraName(active) : "No camera";
  const room = active ? cameraRoom(active) : null;

  return (
    <div className="hero" ref={hostRef}>
      <div className="hero__frame">
        {/* Under-layer: what you see before the first frame of a source
            arrives. The outgoing image sits on top of it while it fades. */}
        <div className="hero__under">
          {snapshot.status === "error" || !activeId || !streaming ? (
            <div className="hero__blank">
              <VideoCameraSlash size={24} aria-hidden="true" />
              <p className="t-body">
                {!activeId
                  ? "No camera is selected"
                  : streaming
                    ? "This camera has not sent a picture yet"
                    : "This camera is not streaming"}
              </p>
            </div>
          ) : (
            <Skeleton height="100%" radius="0" />
          )}
        </div>

        <AnimatePresence initial={false}>
          {snapshot.src ? (
            <motion.img
              key={activeId ?? "none"}
              className="hero__img"
              src={snapshot.src}
              alt={`Live view of ${name}`}
              initial={reduced ? { opacity: 1 } : { opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={{ duration: reduced ? 0 : 0.32 }}
            />
          ) : null}
        </AnimatePresence>

        <Glass pill padding="sm" className="hero__pill">
          <span className="t-label">{name}</span>
          {room ? <span className="t-caption hero__pill-room">{room}</span> : null}
        </Glass>

        <Glass padding="md" className="hero__readout">
          <span className="t-display tabular hero__count">{personCount}</span>
          <span className="hero__readout-text">
            <span className="t-label">
              {personCount === 1 ? "person on camera" : "people on camera"}
            </span>
            <span className="t-caption hero__readout-sub">
              {stale ? "Waiting for a fresh frame" : statusLine}
            </span>
          </span>
        </Glass>

      </div>

      {cameras.length > 1 ? (
        <div className="hero__rail" role="group" aria-label="Switch camera">
          {cameras.map((cam) => (
            <HeroThumb
              key={cam.cam_id}
              camera={cam}
              selected={cam.cam_id === activeId}
              onSelect={onSelect}
              active={onScreen && tabVisible}
            />
          ))}
        </div>
      ) : null}
    </div>
  );
}

interface HeroThumbProps {
  camera: CameraRecord;
  selected: boolean;
  active: boolean;
  onSelect: (cameraId: string) => void;
}

/** One camera in the bottom rail. Polls slowly — it is a thumbnail, not a feed. */
function HeroThumb({ camera, selected, active, onSelect }: HeroThumbProps) {
  const snapshot = useSnapshot(
    camera.cam_id,
    active && !selected && isStreaming(camera),
    1,
  );
  const name = cameraName(camera);

  return (
    <button
      type="button"
      className={`hero__thumb${selected ? " hero__thumb--on" : ""}`}
      onClick={() => onSelect(camera.cam_id)}
      aria-pressed={selected}
      aria-label={`Show ${name} large`}
    >
      {snapshot.src ? (
        <img className="hero__thumb-img" src={snapshot.src} alt="" />
      ) : (
        <span className="hero__thumb-blank" aria-hidden="true">
          <VideoCameraSlash size={16} />
        </span>
      )}
      <span className="hero__thumb-name t-micro">{name}</span>
    </button>
  );
}

export default HeroCamera;
