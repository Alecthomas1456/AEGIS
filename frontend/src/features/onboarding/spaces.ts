/**
 * The Space (a home) that setup writes into.
 *
 * Floors and rooms genuinely persist: they are part of `WorldConfig`, which
 * `PUT /api/spaces/{id}/world` stores against the Space and broadcasts to
 * every client. Reads go through `GET /api/spaces/{id}` so we can merge rather
 * than overwrite the cameras and sensors already on the Space.
 */
import type { Floor, WorldConfig, Zone } from "../../world/types";
import { apiGet, apiPost, apiPut } from "../auth/api";

interface SpacesList {
  spaces: { id: string; name: string }[];
  active_id: string | null;
  needs_setup: boolean;
}

interface SpaceDetail {
  space: { id: string; name: string };
  world: WorldConfig;
}

/** The active Space, creating one when this install has none yet. */
export async function ensureActiveSpace(name = "My home"): Promise<string> {
  const list = await apiGet<SpacesList>("/api/spaces");
  if (list.active_id) return list.active_id;
  if (list.spaces.length > 0) {
    const first = list.spaces[0];
    await apiPost(`/api/spaces/${first.id}/activate`);
    return first.id;
  }
  const created = await apiPost<{ space: { id: string } }>("/api/spaces", {
    name,
    activate: true,
  });
  return created.space.id;
}

export async function loadWorld(spaceId: string): Promise<WorldConfig> {
  const detail = await apiGet<SpaceDetail>(`/api/spaces/${spaceId}`);
  return detail.world;
}

/** Replace floors and zones, leaving cameras and sensors untouched. */
export async function saveLayout(
  spaceId: string,
  floors: Floor[],
  zones: Zone[],
): Promise<void> {
  const world = await loadWorld(spaceId);
  await apiPut(`/api/spaces/${spaceId}/world`, {
    ...world,
    floors,
    zones,
  } satisfies WorldConfig);
}

const FLOOR_NAMES = [
  "Ground floor",
  "Upstairs",
  "Second floor",
  "Third floor",
];

/** Storey height in metres — the same 2.8 m the world model defaults to. */
const STOREY_M = 2.8;
const GAP_M = 0.2;

export function buildFloors(count: number, hasBasement: boolean): Floor[] {
  const floors: Floor[] = [];
  if (hasBasement) {
    floors.push({
      idx: -1,
      name: "Basement",
      y_min: -(STOREY_M + GAP_M),
      y_max: -GAP_M,
    });
  }
  for (let i = 0; i < count; i += 1) {
    floors.push({
      idx: i,
      name: FLOOR_NAMES[i] ?? `Floor ${i + 1}`,
      y_min: i * (STOREY_M + GAP_M),
      y_max: i * (STOREY_M + GAP_M) + STOREY_M,
    });
  }
  return floors;
}

export function slugify(name: string): string {
  return (
    name
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_|_$/g, "") || "room"
  );
}

/**
 * A zone per named room. The polygon is left empty on purpose: setup asks for
 * names, not floor plans, and an invented outline would put people in rooms
 * they were never in. The House view is where outlines get drawn.
 */
export function buildZones(rooms: string[], floorIdx = 0): Zone[] {
  const used = new Set<string>();
  return rooms
    .map((name) => name.trim())
    .filter(Boolean)
    .map((name) => {
      let id = slugify(name);
      let n = 2;
      while (used.has(id)) {
        id = `${slugify(name)}_${n}`;
        n += 1;
      }
      used.add(id);
      return {
        id,
        floor: floorIdx,
        name,
        polygon: [],
        is_exterior: false,
        watch_after_hour: null,
      } satisfies Zone;
    });
}
