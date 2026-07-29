import { ArrowsOut, VideoCameraSlash } from "@phosphor-icons/react";
import { useRef } from "react";
import { Skeleton } from "../../design/primitives";
import { useAegisStore } from "../../store/useAegisStore";
import type { PersonObject, PersonStatus } from "../../types/messages";
import {
  cameraName,
  cameraRoom,
  isStreaming,
  type CameraRecord,
} from "../shared/cameras";
import { useOnScreen, useSnapshot, useTabVisible } from "./useSnapshot";
import "./live.css";

/** Detection box colour. Data state only — never decoration. */
const STATUS_COLOR: Record<PersonStatus, string> = {
  known: "var(--ok)",
  unknown: "var(--warn)",
  repeat_unknown: "var(--warn)",
  watchlist: "var(--danger)",
};

/**
 * What to call the person on the box. Machine ids like `UNKNOWN_AC5D` are a
 * database key, not a name, so they are never shown as one.
 */
export function personLabel(person: PersonObject): string {
  if (person.status === "known" && person.name && !/^unknown/i.test(person.name)) {
    return person.name;
  }
  if (person.status === "watchlist") return "On the watchlist";
  if (person.status === "repeat_unknown") return "Seen before, unnamed";
  return "Unrecognised";
}

export interface CameraTileProps {
  camera: CameraRecord;
  /** Snapshot poll rate. Four is enough to read a room without cooking the CPU. */
  fps?: number;
  /** Draw the detected-person boxes the pipeline reported for this camera. */
  showDetections?: boolean;
  /** Keep polling even when off screen — only for a single expanded view. */
  alwaysActive?: boolean;
  onExpand?: (cameraId: string) => void;
  /** Render taller, for the expanded view. */
  size?: "grid" | "full";
}

/**
 * One camera: a polled snapshot with detection boxes over it.
 *
 * Polling is gated on visibility twice over — the tab must be in front and the
 * tile must be on screen.
 */
export function CameraTile({
  camera,
  fps = 4,
  showDetections = true,
  alwaysActive = false,
  onExpand,
  size = "grid",
}: CameraTileProps) {
  const hostRef = useRef<HTMLDivElement>(null);
  const onScreen = useOnScreen(hostRef);
  const tabVisible = useTabVisible();
  const streaming = isStreaming(camera);
  const active = streaming && tabVisible && (alwaysActive || onScreen);

  const snapshot = useSnapshot(camera.cam_id, active, fps);
  const persons = useAegisStore((s) => s.latestFramePersons[camera.cam_id]);

  const name = cameraName(camera);
  const room = cameraRoom(camera);
  const detections = showDetections ? (persons ?? []) : [];
  const canScaleBoxes = snapshot.width > 0 && snapshot.height > 0;
  const ratio = canScaleBoxes
    ? `${snapshot.width} / ${snapshot.height}`
    : "16 / 9";

  const media = (
    <div className="tile__media" style={{ aspectRatio: ratio }}>
      {snapshot.src ? (
        <img className="tile__img" src={snapshot.src} alt={`Live view of ${name}`} />
      ) : !streaming || snapshot.status === "error" ? (
        <div className="tile__blank">
          <VideoCameraSlash size={20} aria-hidden="true" />
          <p className="t-caption">
            {streaming
              ? "No picture from this camera"
              : "This camera is not streaming"}
          </p>
        </div>
      ) : (
        <Skeleton height="100%" radius="0" />
      )}

      {canScaleBoxes && detections.length > 0 ? (
        <div className="tile__boxes" aria-hidden="true">
          {detections.map((person) => {
            const [x1, y1, x2, y2] = person.bbox;
            const color = STATUS_COLOR[person.status] ?? "var(--warn)";
            return (
              <div
                key={person.track_id}
                className="tile__box"
                style={{
                  left: `${(x1 / snapshot.width) * 100}%`,
                  top: `${(y1 / snapshot.height) * 100}%`,
                  width: `${((x2 - x1) / snapshot.width) * 100}%`,
                  height: `${((y2 - y1) / snapshot.height) * 100}%`,
                  borderColor: color,
                }}
              >
                <span className="tile__box-label t-micro" style={{ background: color }}>
                  {personLabel(person)}
                </span>
              </div>
            );
          })}
        </div>
      ) : null}

      {onExpand ? (
        <span className="tile__expand" aria-hidden="true">
          <ArrowsOut size={16} />
        </span>
      ) : null}
    </div>
  );

  return (
    <div className={`tile tile--${size}`} ref={hostRef}>
      {onExpand ? (
        <button
          type="button"
          className="tile__surface"
          onClick={() => onExpand(camera.cam_id)}
          aria-label={`Expand ${name}${room ? `, ${room}` : ""}`}
        >
          {media}
        </button>
      ) : (
        <div className="tile__surface">{media}</div>
      )}

      <div className="tile__bar">
        <span className="tile__name t-label">{name}</span>
        <span className="tile__meta t-caption">
          {room ?? "Room not set"}
          {detections.length > 0
            ? ` · ${detections.length} ${detections.length === 1 ? "person" : "people"}`
            : ""}
        </span>
      </div>
    </div>
  );
}

export default CameraTile;
