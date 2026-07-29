import { FilmSlate, VideoCamera } from "@phosphor-icons/react";
import { useState } from "react";
import { Segmented } from "../../design/primitives";
import { LiveWall } from "./LiveWall";
import { Replay } from "./Replay";
import "./live.css";

type LiveView = "cameras" | "replay";

/**
 * The Live destination: every camera now, or the clips AEGIS kept. One control
 * switches between them so the two never fight for the same screen.
 */
export function LivePage() {
  const [view, setView] = useState<LiveView>("cameras");

  return (
    <div className="livepage">
      <div className="livepage__switch">
        <Segmented<LiveView>
          ariaLabel="Live view"
          value={view}
          onChange={setView}
          options={[
            { value: "cameras", label: "Cameras", icon: <VideoCamera size={16} /> },
            { value: "replay", label: "Replay", icon: <FilmSlate size={16} /> },
          ]}
        />
      </div>
      {view === "cameras" ? <LiveWall /> : <Replay />}
    </div>
  );
}

export default LivePage;
