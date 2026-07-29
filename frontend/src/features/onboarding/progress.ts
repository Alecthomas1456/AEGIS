/**
 * Setup steps, and what the user has done with them.
 *
 * Progress is mirrored into localStorage after every step so a refresh — or a
 * backend restart mid-setup — does not throw away answers. Secrets are never
 * written here: the passcode and the MCP token exist only in component state,
 * and step 10 re-reads the token from `/api/auth/mcp-config` when it needs it.
 *
 * Settings reads `skippedSteps()` to build its setup checklist.
 */

export type StepId =
  | "welcome"
  | "name"
  | "passcode"
  | "address"
  | "layout"
  | "cameras"
  | "sensing"
  | "scan"
  | "modes"
  | "agent"
  | "done";

export interface StepMeta {
  id: StepId;
  /** Short name for progress dots and the checklist. */
  label: string;
  /** Can this step be left for later? */
  skippable: boolean;
  /** What is still missing, written for the checklist in Settings. */
  outstanding: string;
}

export const STEPS: readonly StepMeta[] = [
  {
    id: "welcome",
    label: "Welcome",
    skippable: false,
    outstanding: "",
  },
  {
    id: "name",
    label: "Your name",
    skippable: true,
    outstanding: "AEGIS does not know what to call you.",
  },
  {
    id: "passcode",
    label: "Passcode",
    skippable: true,
    outstanding:
      "No passcode is set, so anyone on your network can open this console.",
  },
  {
    id: "address",
    label: "Address",
    skippable: true,
    outstanding: "Without an address the map page has nothing to draw.",
  },
  {
    id: "layout",
    label: "Home layout",
    skippable: true,
    outstanding: "Floors and rooms are unset, so events cannot be placed.",
  },
  {
    id: "cameras",
    label: "Cameras",
    skippable: true,
    outstanding: "No camera has been added, so AEGIS cannot see anything.",
  },
  {
    id: "sensing",
    label: "WiFi sensing",
    skippable: true,
    outstanding: "No WiFi sensing board has been adopted.",
  },
  {
    id: "scan",
    label: "3D scan",
    skippable: true,
    outstanding: "The house has not been scanned, so the 3D view is empty.",
  },
  {
    id: "modes",
    label: "Modes",
    skippable: true,
    outstanding: "Sleep hours are still on their defaults.",
  },
  {
    id: "agent",
    label: "Your agent",
    skippable: true,
    outstanding:
      "No agent is connected, so nothing will investigate an incident for you.",
  },
  { id: "done", label: "Done", skippable: false, outstanding: "" },
] as const;

export function stepIndex(id: StepId): number {
  return STEPS.findIndex((s) => s.id === id);
}

export function stepMeta(id: StepId): StepMeta {
  const found = STEPS.find((s) => s.id === id);
  if (!found) throw new Error(`Unknown setup step: ${id}`);
  return found;
}

/** Everything setup remembers between reloads. No secrets, ever. */
export interface SetupProgress {
  version: 1;
  current: StepId;
  completed: StepId[];
  skipped: StepId[];
  name: string;
  address: string;
  lat: number | null;
  lon: number | null;
  floorCount: number;
  hasBasement: boolean;
  rooms: string[];
  finished: boolean;
}

export const EMPTY_PROGRESS: SetupProgress = {
  version: 1,
  current: "welcome",
  completed: [],
  skipped: [],
  name: "",
  address: "",
  lat: null,
  lon: null,
  floorCount: 1,
  hasBasement: false,
  rooms: [],
  finished: false,
};

const KEY = "aegis.setup.v1";

function isStepId(value: unknown): value is StepId {
  return typeof value === "string" && STEPS.some((s) => s.id === value);
}

export function loadProgress(): SetupProgress {
  try {
    const raw = localStorage.getItem(KEY);
    if (!raw) return { ...EMPTY_PROGRESS };
    const parsed = JSON.parse(raw) as Partial<SetupProgress>;
    if (!parsed || typeof parsed !== "object") return { ...EMPTY_PROGRESS };
    return {
      ...EMPTY_PROGRESS,
      ...parsed,
      version: 1,
      current: isStepId(parsed.current) ? parsed.current : "welcome",
      completed: (parsed.completed ?? []).filter(isStepId),
      skipped: (parsed.skipped ?? []).filter(isStepId),
      rooms: Array.isArray(parsed.rooms)
        ? parsed.rooms.filter((r): r is string => typeof r === "string")
        : [],
    };
  } catch {
    return { ...EMPTY_PROGRESS };
  }
}

export function saveProgress(next: SetupProgress): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(next));
  } catch {
    // Storage denied. Setup still works; it just will not survive a reload.
  }
}

export function clearProgress(): void {
  try {
    localStorage.removeItem(KEY);
  } catch {
    // Nothing to do — the caller does not depend on this succeeding.
  }
}

/** The steps left for later, in setup order, for the Settings checklist. */
export function skippedSteps(progress: SetupProgress = loadProgress()): StepMeta[] {
  const skipped = new Set(progress.skipped);
  const completed = new Set(progress.completed);
  return STEPS.filter((s) => skipped.has(s.id) && !completed.has(s.id));
}
