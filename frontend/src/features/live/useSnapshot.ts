/**
 * Camera imagery.
 *
 * There is no MJPEG stream — `/api/snapshots/{id}.jpg` returns the latest
 * frame, so the UI polls it. Two rules make that safe rather than ruinous:
 * a tile only polls while it is **on screen** and only while the tab is
 * **visible**. This app has locked up a Mac before by decoding video nobody
 * was looking at; the gating is not optional.
 */
import { useEffect, useState, type RefObject } from "react";

export type SnapshotStatus = "idle" | "loading" | "live" | "error";

export interface SnapshotState {
  /** The last frame that decoded successfully. Kept during a later failure. */
  src: string | null;
  /** Natural pixel size of that frame — detection boxes are in these units. */
  width: number;
  height: number;
  status: SnapshotStatus;
}

interface HeldSnapshot extends SnapshotState {
  /** Which camera the held frame belongs to. */
  cameraId: string | null;
}

const IDLE: HeldSnapshot = {
  src: null,
  width: 0,
  height: 0,
  status: "idle",
  cameraId: null,
};
/** After a failure, back off hard: a dead camera must not become a hot loop. */
const ERROR_DELAY_MS = 3000;

/**
 * Poll one camera's snapshot at `fps`, but only while `active`.
 *
 * Each frame is decoded off-screen first and only then swapped in, so the tile
 * never flashes an empty box mid-refresh.
 */
export function useSnapshot(
  cameraId: string | null,
  active: boolean,
  fps = 4,
): SnapshotState {
  const [state, setState] = useState<HeldSnapshot>(IDLE);

  useEffect(() => {
    if (!cameraId || !active) return;

    const intervalMs = Math.max(100, Math.round(1000 / Math.max(0.5, fps)));
    let cancelled = false;
    let timer = 0;
    let image: HTMLImageElement | null = null;

    const load = () => {
      if (cancelled) return;
      const started = Date.now();
      const img = new Image();
      image = img;
      img.decoding = "async";

      const next = (delay: number) => {
        if (cancelled) return;
        timer = window.setTimeout(load, delay);
      };

      img.onload = () => {
        if (cancelled) return;
        setState({
          src: img.src,
          width: img.naturalWidth,
          height: img.naturalHeight,
          status: "live",
          cameraId,
        });
        next(Math.max(0, intervalMs - (Date.now() - started)));
      };

      img.onerror = () => {
        if (cancelled) return;
        setState((prev) =>
          prev.cameraId === cameraId
            ? { ...prev, status: "error" }
            : { ...IDLE, status: "error", cameraId },
        );
        next(ERROR_DELAY_MS);
      };

      // The cache-buster is what makes this a live view rather than one frame.
      img.src = `/api/snapshots/${encodeURIComponent(cameraId)}.jpg?t=${started}`;
    };

    load();

    return () => {
      cancelled = true;
      window.clearTimeout(timer);
      if (image) {
        image.onload = null;
        image.onerror = null;
        // Abandon an in-flight decode so a hidden tile stops costing anything.
        image.src = "";
      }
    };
  }, [cameraId, active, fps]);

  // A frame belonging to the previous camera is not this camera's picture, so
  // switching sources reads as "loading" rather than briefly showing the wrong
  // room. Derived, not stored, so there is no extra render on the swap.
  if (state.cameraId === cameraId) return state;
  return { ...IDLE, status: cameraId ? "loading" : "idle" };
}

/** True while the element is anywhere near the viewport. */
export function useOnScreen<T extends Element>(
  ref: RefObject<T | null>,
  rootMargin = "150px",
): boolean {
  // Without IntersectionObserver (jsdom, ancient browsers) everything counts
  // as on screen — better a working view than a permanently blank one.
  const [onScreen, setOnScreen] = useState(
    () => typeof IntersectionObserver === "undefined",
  );

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) setOnScreen(entry.isIntersecting);
      },
      { rootMargin },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, [ref, rootMargin]);

  return onScreen;
}

/** True while the tab is in the foreground. */
export function useTabVisible(): boolean {
  const [visible, setVisible] = useState(
    () => typeof document === "undefined" || document.visibilityState === "visible",
  );

  useEffect(() => {
    const onChange = () => setVisible(document.visibilityState === "visible");
    document.addEventListener("visibilitychange", onChange);
    return () => document.removeEventListener("visibilitychange", onChange);
  }, []);

  return visible;
}
