let counter = 0;

/** Short unique id for toasts, list keys and similar ephemeral records. */
export function uid(prefix = "id"): string {
  counter += 1;
  return `${prefix}_${Date.now().toString(36)}_${counter.toString(36)}`;
}
