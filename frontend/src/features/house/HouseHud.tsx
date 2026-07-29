import { useMemo } from "react";
import { Badge, Segmented, Select, Switch } from "../../design/primitives";
import { useAegisStore } from "../../store/useAegisStore";
import type { FloorSel } from "../../world/types";
import { HEATMAP_LEGEND_GRADIENT } from "./HeatmapFloor";
import { personLabel } from "./labels";
import { personColor, sceneColors } from "./sceneTokens";

/**
 * Floor selector + heatmap toggle.
 *
 * Both write to the store slices the scene already reads (`selectedFloor`,
 * `viewMode`). Nothing else in the app sets them, so without these controls
 * both features are unreachable.
 */
export function HouseControls() {
  const world = useAegisStore((s) => s.worldConfig);
  const selectedFloor = useAegisStore((s) => s.selectedFloor);
  const setSelectedFloor = useAegisStore((s) => s.setSelectedFloor);
  const viewMode = useAegisStore((s) => s.viewMode);
  const setViewMode = useAegisStore((s) => s.setViewMode);

  const floors = useMemo(() => world?.floors ?? [], [world]);
  const options = useMemo(
    () => [
      { value: "all", label: "All floors" },
      ...floors.map((f) => ({ value: String(f.idx), label: f.name })),
    ],
    [floors],
  );

  const heatmapOn = viewMode === "heatmap";

  return (
    <div className="house-hud__stack">
      {/* Two floors fit a segmented control; more than that has to be a menu
          or it overflows the panel. */}
      {floors.length > 2 ? (
        <Select
          label="Floor"
          options={options}
          value={selectedFloor === "all" ? "all" : String(selectedFloor)}
          onChange={(e) =>
            setSelectedFloor(
              (e.target.value === "all"
                ? "all"
                : Number(e.target.value)) as FloorSel,
            )
          }
        />
      ) : floors.length > 0 ? (
        <Segmented
          ariaLabel="Which floor to show"
          options={options}
          value={selectedFloor === "all" ? "all" : String(selectedFloor)}
          onChange={(value) =>
            setSelectedFloor(
              (value === "all" ? "all" : Number(value)) as FloorSel,
            )
          }
          block
        />
      ) : (
        <p className="t-caption house-hud__muted">
          No floors defined yet — add them in Spaces.
        </p>
      )}

      <Switch
        checked={heatmapOn}
        onChange={(on) => setViewMode(on ? "heatmap" : "normal")}
        label="Movement heatmap"
        description="Where people have spent time"
      />

      {heatmapOn ? (
        <div className="house-legend">
          <span className="t-micro house-hud__muted">Quiet</span>
          <span
            className="house-legend__ramp"
            style={{ background: HEATMAP_LEGEND_GRADIENT }}
            aria-hidden="true"
          />
          <span className="t-micro house-hud__muted">Busy</span>
        </div>
      ) : null}
    </div>
  );
}

/**
 * Who is in the house right now: the WiFi room counts (the authoritative
 * "how many, where") plus the individually tracked people, which are
 * selectable so the view can fly to them.
 */
export function HouseOccupancy() {
  const roomCounts = useAegisStore((s) => s.roomCounts);
  const persons = useAegisStore((s) => s.persons);
  const selectedTrackId = useAegisStore((s) => s.selectedTrackId);
  const selectTrack = useAegisStore((s) => s.selectTrack);
  const colors = sceneColors();

  const tracked = Object.values(persons);
  const occupied = (roomCounts?.rooms ?? []).filter((r) => r.count > 0);
  const total = roomCounts?.total ?? 0;
  const approx = roomCounts?.approx ?? false;

  // Two independent sources: WiFi sensing counts bodies per room, cameras
  // track people they can see. Showing only the WiFi total read "0 people in
  // the house" directly above a list of two tracked people — a contradiction
  // that makes the whole panel untrustworthy. Lead with whichever source
  // actually knows something, and say which one it is.
  const headline = Math.max(total, tracked.length);
  const source =
    tracked.length > total
      ? tracked.length === 1
        ? "person on camera"
        : "people on camera"
      : total === 1
        ? "person sensed in the house"
        : "people sensed in the house";

  return (
    <div className="house-hud__stack">
      <div className="house-hud__headline">
        <span className="t-title-2 tabular">
          {roomCounts || tracked.length
            ? `${approx && headline > 0 && tracked.length <= total ? "~" : ""}${headline}`
            : "—"}
        </span>
        <span className="t-caption house-hud__muted">
          {roomCounts || tracked.length ? source : "waiting for sensor data"}
        </span>
      </div>

      {approx && total > 0 && tracked.length <= total ? (
        <p className="t-micro house-hud__muted">
          Estimated from WiFi sensing, not an exact count.
        </p>
      ) : null}

      {occupied.length > 0 ? (
        <ul className="house-hud__rooms">
          {occupied.map((room) => (
            <li key={`${room.floor}:${room.room}`} className="house-hud__room">
              <span className="t-label">{room.room}</span>
              <span className="t-caption house-hud__muted tabular">
                {room.approx ? "~" : ""}
                {room.count} · {room.motion === "active" ? "moving" : "still"}
              </span>
            </li>
          ))}
        </ul>
      ) : null}

      {tracked.length > 0 ? (
        <>
          <p className="t-micro house-hud__muted">Tracked right now</p>
          <ul className="house-hud__people">
            {tracked.map((person) => {
              const isPet = person.kind === "pet";
              const color = personColor(person.status, isPet, colors);
              const label = personLabel(person);
              return (
                <li key={person.track_id}>
                  <button
                    type="button"
                    className="house-person"
                    aria-pressed={selectedTrackId === person.track_id}
                    onClick={() =>
                      selectTrack(
                        selectedTrackId === person.track_id
                          ? null
                          : person.track_id,
                      )
                    }
                  >
                    <span
                      className="house-person__dot"
                      style={{ background: color }}
                      aria-hidden="true"
                    />
                    <span className="house-person__name t-label">{label}</span>
                    {person.zone ? (
                      <span className="t-caption house-hud__muted">
                        {person.zone}
                      </span>
                    ) : null}
                    {person.source && person.source !== "camera" ? (
                      <Badge tone="neutral">
                        {person.source === "fused" ? "WiFi + camera" : "WiFi"}
                      </Badge>
                    ) : null}
                  </button>
                </li>
              );
            })}
          </ul>
        </>
      ) : (
        <p className="t-caption house-hud__muted">
          Nobody is being tracked right now.
        </p>
      )}
    </div>
  );
}
