import type { PersonView } from "../../store/useAegisStore";

/**
 * Names the backend uses as a stand-in when it has no real one. They arrive
 * upper-cased, which the design system does not allow on screen, so they are
 * replaced with a sentence-case label rather than printed raw.
 */
const PLACEHOLDER_NAMES = new Set([
  "presence",
  "person",
  "people",
  "pet",
  "unknown",
  "unidentified",
]);

/** What to print above a marker, and in the occupancy list. */
export function personLabel(person: PersonView): string {
  const raw = (person.name ?? "").trim();
  const isPlaceholder =
    !raw || raw.startsWith("UNKNOWN_") || PLACEHOLDER_NAMES.has(raw.toLowerCase());
  if (!isPlaceholder) return raw;
  if (person.kind === "pet") return "Pet";
  return person.source === "camera" ? "Unrecognised" : "Presence";
}
