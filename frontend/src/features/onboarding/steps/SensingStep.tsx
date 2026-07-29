/**
 * WiFi sensing boards that are already broadcasting but not yet part of AEGIS.
 * One click adopts them; there is nothing to do here if none are on the air.
 */
import { ArrowRight, WifiHigh } from "@phosphor-icons/react";
import { useCallback, useEffect, useState } from "react";
import { Badge, Button, Skeleton } from "../../../design/primitives";
import { apiGet, apiPost, errorMessage } from "../../auth/api";
import type { StepProps } from "../Onboarding";
import { StepFrame } from "../StepFrame";

interface DiscoveredBoard {
  ruview_node_id: number;
  ip: string;
  present: boolean;
  breathing_bpm: number | null;
  rssi: number;
}

const POLL_MS = 5000;

export function SensingStep({ next, skip, back }: StepProps) {
  const [boards, setBoards] = useState<DiscoveredBoard[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [adopting, setAdopting] = useState<number | null>(null);
  const [adopted, setAdopted] = useState<number[]>([]);

  const poll = useCallback(async (signal?: AbortSignal) => {
    try {
      const rows = await apiGet<DiscoveredBoard[]>(
        "/api/sensors/discovered",
        signal,
      );
      setBoards(rows);
      setError(null);
    } catch (err) {
      if (err instanceof DOMException && err.name === "AbortError") return;
      setError(errorMessage(err));
      setBoards([]);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    let timer = 0;
    const controller = new AbortController();

    const tick = async () => {
      await poll(controller.signal);
      if (!cancelled) timer = window.setTimeout(() => void tick(), POLL_MS);
    };

    void tick();
    return () => {
      cancelled = true;
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [poll]);

  async function adopt(board: DiscoveredBoard) {
    setAdopting(board.ruview_node_id);
    try {
      await apiPost("/api/sensors/adopt", {
        ruview_node_id: board.ruview_node_id,
        name: `WiFi node ${board.ruview_node_id}`,
      });
      setAdopted((prev) => [...prev, board.ruview_node_id]);
      await poll();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setAdopting(null);
    }
  }

  return (
    <StepFrame
      id="sensing"
      title="WiFi sensing"
      lead="ESP32 boards read how a body disturbs the WiFi around it, so AEGIS can tell someone is in a room through a wall and in the dark, with no camera pointed at them."
      onBack={back}
      onSkip={skip}
      footer={
        <Button
          variant="primary"
          size="lg"
          iconRight={<ArrowRight size={18} />}
          onClick={adopted.length > 0 ? next : skip}
        >
          {adopted.length > 0 ? "Continue" : "Skip for now"}
        </Button>
      }
    >
      {boards === null ? (
        <Skeleton height={80} radius="var(--r-md)" />
      ) : boards.length === 0 ? (
        <div className="ob-block">
          <p className="t-body">
            No boards are broadcasting right now. This is optional — AEGIS works
            without it, and you can flash a board later from Settings.
          </p>
          <p className="t-caption ob-muted">
            Still checking every {POLL_MS / 1000} seconds. A board that is
            powered on and on your WiFi shows up here on its own.
          </p>
        </div>
      ) : (
        <ul className="ob-boards">
          {boards.map((board) => (
            <li key={board.ruview_node_id} className="ob-board">
              <WifiHigh size={18} aria-hidden="true" className="ob-board__icon" />
              <span className="ob-board__text">
                <span className="t-label">Board {board.ruview_node_id}</span>
                <span className="t-caption ob-muted tabular">
                  {board.ip || "address unknown"} · {board.rssi} dBm
                  {board.present ? " · someone nearby" : ""}
                </span>
              </span>
              {adopted.includes(board.ruview_node_id) ? (
                <Badge tone="ok" dot>
                  Added
                </Badge>
              ) : (
                <Button
                  size="sm"
                  loading={adopting === board.ruview_node_id}
                  onClick={() => void adopt(board)}
                >
                  Add it
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}

      {error ? (
        <p className="t-caption ob-error" role="alert">
          {error}
        </p>
      ) : null}
    </StepFrame>
  );
}

export default SensingStep;
