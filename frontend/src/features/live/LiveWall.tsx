import { ArrowClockwise, VideoCamera, WifiSlash } from "@phosphor-icons/react";
import { motion, useReducedMotion } from "motion/react";
import { useState } from "react";
import { describeFailure } from "../../hooks/useApi";
import { fadeRise, maybe, stagger } from "../../design/motion";
import { Button, Card, Empty, Modal, Skeleton } from "../../design/primitives";
import {
  cameraName,
  cameraRoom,
  useCameras,
  useVisibleCameras,
} from "../shared/cameras";
import { useScene } from "../shared/scene";
import { CameraTile } from "./CameraTile";
import "./live.css";

/**
 * Every camera, side by side. Tiles poll their own snapshot and stop the
 * moment they scroll out of view or the tab loses focus.
 */
export function LiveWall() {
  const reduced = useReducedMotion();
  const { data, error, loading, reload } = useCameras();
  // A camera that is streaming but not in settings still belongs on the wall.
  const scene = useScene(5000);
  const cameras = useVisibleCameras(data, scene.data);
  const [expandedId, setExpandedId] = useState<string | null>(null);

  const expanded = cameras.find((c) => c.cam_id === expandedId) ?? null;

  if (loading && cameras.length === 0) {
    return (
      <div className="wall">
        {[0, 1, 2, 3].map((i) => (
          <Card key={i} padding="none" className="tile-skeleton">
            <Skeleton height={168} radius="0" />
            <div className="tile-skeleton__bar">
              <Skeleton height={13} width="42%" />
              <Skeleton height={11} width="28%" />
            </div>
          </Card>
        ))}
      </div>
    );
  }

  if (cameras.length === 0) {
    return (
      <Card padding="none">
        {error ? (
          <Empty
            icon={<WifiSlash size={22} />}
            title="AEGIS is not responding"
            description={describeFailure("The camera list", error)}
            action={
              <Button
                variant="secondary"
                icon={<ArrowClockwise size={16} />}
                onClick={reload}
              >
                Try again
              </Button>
            }
          />
        ) : (
          <Empty
            icon={<VideoCamera size={22} />}
            title="No cameras yet"
            description="Add a webcam or an RTSP stream in Settings, and it will appear here."
          />
        )}
      </Card>
    );
  }

  return (
    <>
      <motion.div
        className="wall"
        initial={reduced ? false : "initial"}
        animate="animate"
        transition={{ staggerChildren: reduced ? 0 : stagger }}
      >
        {cameras.map((camera) => (
          <motion.div key={camera.cam_id} variants={maybe(fadeRise, reduced)}>
            <CameraTile camera={camera} onExpand={setExpandedId} />
          </motion.div>
        ))}
      </motion.div>

      <Modal
        open={expanded !== null}
        onClose={() => setExpandedId(null)}
        title={expanded ? cameraName(expanded) : ""}
        description={expanded ? (cameraRoom(expanded) ?? "Room not set") : undefined}
        className="wall__zoom"
      >
        {expanded ? (
          <CameraTile
            camera={expanded}
            alwaysActive
            size="full"
            fps={6}
          />
        ) : null}
      </Modal>
    </>
  );
}

export default LiveWall;
