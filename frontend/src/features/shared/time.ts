/**
 * Time formatting shared by every feature.
 *
 * Backend timestamps are seconds since the epoch (floats). Everything here
 * takes seconds and returns something a person would actually say out loud.
 */
import { useEffect, useState } from "react";

const MINUTE = 60;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

function clockOf(ts: number): string {
  return new Date(ts * 1000).toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** Midnight-aligned difference in whole days between two epoch seconds. */
function calendarDaysApart(ts: number, now: number): number {
  const a = new Date(ts * 1000);
  const b = new Date(now * 1000);
  a.setHours(0, 0, 0, 0);
  b.setHours(0, 0, 0, 0);
  return Math.round((b.getTime() - a.getTime()) / (DAY * 1000));
}

/**
 * "just now" · "4 min ago" · "3 h ago" · "yesterday 23:12" · "Mon 23:12" ·
 * "14 Mar 23:12".
 *
 * `now` is passed in (not read from the clock) so a list re-renders every row
 * consistently, and so tests are deterministic.
 */
export function formatRelative(ts: number, now: number): string {
  const delta = now - ts;
  if (!Number.isFinite(ts) || ts <= 0) return "unknown time";
  // A clock skew of a few seconds should not read as "in the future", and
  // "0 min ago" is not something anyone says.
  if (delta < MINUTE) return "just now";
  if (delta < HOUR) return `${Math.floor(delta / MINUTE)} min ago`;

  const days = calendarDaysApart(ts, now);
  if (days === 0 && delta < 6 * HOUR) return `${Math.floor(delta / HOUR)} h ago`;
  if (days === 0) return `today ${clockOf(ts)}`;
  if (days === 1) return `yesterday ${clockOf(ts)}`;

  const d = new Date(ts * 1000);
  if (days < 7) {
    const weekday = d.toLocaleDateString(undefined, { weekday: "short" });
    return `${weekday} ${clockOf(ts)}`;
  }
  const sameYear = d.getFullYear() === new Date(now * 1000).getFullYear();
  const date = d.toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    year: sameYear ? undefined : "numeric",
  });
  return `${date} ${clockOf(ts)}`;
}

/** Sticky day heading for a grouped feed: "Today", "Yesterday", "Mon 14 Jul". */
export function formatDayHeading(ts: number, now: number): string {
  const days = calendarDaysApart(ts, now);
  if (days === 0) return "Today";
  if (days === 1) return "Yesterday";
  const d = new Date(ts * 1000);
  const sameYear = d.getFullYear() === new Date(now * 1000).getFullYear();
  return d.toLocaleDateString(undefined, {
    weekday: "short",
    day: "numeric",
    month: "short",
    year: sameYear ? undefined : "numeric",
  });
}

/** Stable key for grouping a feed by calendar day. */
export function dayKey(ts: number): string {
  const d = new Date(ts * 1000);
  return `${d.getFullYear()}-${d.getMonth() + 1}-${d.getDate()}`;
}

/** Full, unambiguous timestamp for tooltips and detail views. */
export function formatAbsolute(ts: number): string {
  return new Date(ts * 1000).toLocaleString(undefined, {
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

/** "142 ms" · "1.4 s" · "1 min 6 s" — for how long a tool call took. */
export function formatDuration(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) return "—";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(s < 10 ? 1 : 0)} s`;
  const mins = Math.floor(s / 60);
  return `${mins} min ${Math.round(s - mins * 60)} s`;
}

/** Elapsed time as a sentence fragment: "for 3 h", "for 12 min". */
export function formatElapsed(sinceTs: number, now: number): string {
  const delta = Math.max(0, now - sinceTs);
  if (delta < MINUTE) return "just now";
  if (delta < HOUR) return `${Math.floor(delta / MINUTE)} min`;
  if (delta < DAY) return `${Math.floor(delta / HOUR)} h`;
  return `${Math.floor(delta / DAY)} d`;
}

/**
 * A clock in epoch seconds that ticks every `intervalMs`, so relative times
 * stay honest without every component owning a timer. Pauses while the tab is
 * hidden and catches up the moment it comes back.
 */
export function useNow(intervalMs = 30_000): number {
  const [now, setNow] = useState(() => Date.now() / 1000);

  useEffect(() => {
    const tick = () => setNow(Date.now() / 1000);
    let timer = window.setInterval(tick, intervalMs);
    const onVisibility = () => {
      window.clearInterval(timer);
      if (document.visibilityState === "visible") {
        tick();
        timer = window.setInterval(tick, intervalMs);
      }
    };
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [intervalMs]);

  return now;
}
