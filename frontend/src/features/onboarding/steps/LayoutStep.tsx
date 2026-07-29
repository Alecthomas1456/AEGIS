import { ArrowRight, Plus, X } from "@phosphor-icons/react";
import { useState, type FormEvent } from "react";
import {
  Button,
  Segmented,
  Switch,
  TextField,
} from "../../../design/primitives";
import { errorMessage } from "../../auth/api";
import type { StepProps } from "../Onboarding";
import { StepFrame } from "../StepFrame";
import { buildFloors, buildZones, ensureActiveSpace, saveLayout } from "../spaces";

const SUGGESTIONS = [
  "Front door",
  "Hallway",
  "Kitchen",
  "Living room",
  "Bedroom",
  "Garage",
  "Back door",
];

const FLOOR_OPTIONS = [
  { value: "1", label: "One" },
  { value: "2", label: "Two" },
  { value: "3", label: "Three" },
  { value: "4", label: "Four" },
];

export function LayoutStep({ progress, update, next, skip, back }: StepProps) {
  const [floorCount, setFloorCount] = useState(progress.floorCount || 1);
  const [hasBasement, setHasBasement] = useState(progress.hasBasement);
  const [rooms, setRooms] = useState<string[]>(progress.rooms);
  const [draft, setDraft] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function addRoom(name: string) {
    const value = name.trim();
    if (!value) return;
    if (rooms.some((r) => r.toLowerCase() === value.toLowerCase())) return;
    setRooms([...rooms, value]);
    setDraft("");
  }

  function submitRoom(e: FormEvent) {
    e.preventDefault();
    addRoom(draft);
  }

  async function save() {
    setSaving(true);
    setError(null);
    try {
      const spaceId = await ensureActiveSpace();
      await saveLayout(
        spaceId,
        buildFloors(floorCount, hasBasement),
        buildZones(rooms),
      );
      update({ floorCount, hasBasement, rooms });
      next();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  const unused = SUGGESTIONS.filter(
    (s) => !rooms.some((r) => r.toLowerCase() === s.toLowerCase()),
  );

  return (
    <StepFrame
      id="layout"
      title="How is the house laid out?"
      lead="Enough for AEGIS to say which floor and which room something happened on."
      onBack={back}
      onSkip={skip}
      footer={
        <Button
          variant="primary"
          size="lg"
          iconRight={<ArrowRight size={18} />}
          loading={saving}
          onClick={() => void save()}
        >
          Continue
        </Button>
      }
    >
      <div className="ob-fields">
        <div className="ob-field">
          <span className="t-label">Floors above ground</span>
          <Segmented
            ariaLabel="Floors above ground"
            value={String(floorCount)}
            onChange={(v) => setFloorCount(Number(v))}
            options={FLOOR_OPTIONS}
          />
        </div>

        <Switch
          label="There is a basement"
          description="A floor below ground level, counted separately."
          checked={hasBasement}
          onChange={setHasBasement}
        />

        <div className="ob-field">
          <form className="ob-roomform" onSubmit={submitRoom}>
            <TextField
              label="Rooms"
              description="Name the places you care about. You draw their outlines later in the House view."
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
            />
            <Button type="submit" icon={<Plus size={16} />} disabled={!draft.trim()}>
              Add
            </Button>
          </form>

          {rooms.length > 0 ? (
            <ul className="ob-chips">
              {rooms.map((room) => (
                <li key={room} className="ob-chip ob-chip--on">
                  {room}
                  <button
                    type="button"
                    className="ob-chip__x"
                    aria-label={`Remove ${room}`}
                    onClick={() => setRooms(rooms.filter((r) => r !== room))}
                  >
                    <X size={12} aria-hidden="true" />
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="t-caption ob-muted">
              No rooms yet. Add your own, or pick from the common ones below.
            </p>
          )}

          {unused.length > 0 ? (
            <ul className="ob-chips">
              {unused.map((name) => (
                <li key={name}>
                  <button
                    type="button"
                    className="ob-chip ob-chip--add"
                    onClick={() => addRoom(name)}
                  >
                    <Plus size={12} aria-hidden="true" />
                    {name}
                  </button>
                </li>
              ))}
            </ul>
          ) : null}
        </div>

        {error ? (
          <p className="t-caption ob-error" role="alert">
            {error}
          </p>
        ) : null}
      </div>
    </StepFrame>
  );
}

export default LayoutStep;
