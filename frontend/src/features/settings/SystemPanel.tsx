/**
 * What is genuinely working on this machine.
 *
 * Capabilities come from `/api/capabilities`; the self-test is on demand
 * because it touches the database and the camera pipelines. Anything that is
 * unavailable shows the command that would fix it rather than a shrug.
 */
import { CheckCircle, Stethoscope, WarningCircle } from "@phosphor-icons/react";
import { useEffect, useState } from "react";
import { Badge, Button, Skeleton } from "../../design/primitives";
import { apiGet, errorMessage } from "../auth/api";
import type {
  CapabilitiesResponse,
  Capability,
  SelfTestResponse,
} from "./types";

interface Line {
  name: string;
  ok: boolean;
  detail: string;
  hint?: string | null;
}

function line(name: string, cap: Capability | undefined): Line | null {
  if (!cap) return null;
  return {
    name,
    ok: cap.available,
    detail: cap.detail ?? cap.reason ?? (cap.available ? "ready" : "unavailable"),
    hint: cap.hint,
  };
}

export interface SystemPanelProps {
  /** Lets the parent react to a capability read, e.g. to gate the audio switch. */
  onCapabilities?: (caps: CapabilitiesResponse) => void;
}

export function SystemPanel({ onCapabilities }: SystemPanelProps) {
  const [caps, setCaps] = useState<CapabilitiesResponse | null>(null);
  const [capError, setCapError] = useState<string | null>(null);
  const [test, setTest] = useState<SelfTestResponse | null>(null);
  const [testing, setTesting] = useState(false);
  const [testError, setTestError] = useState<string | null>(null);
  const [reloadKey, setReloadKey] = useState(0);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();

    void (async () => {
      try {
        const res = await apiGet<CapabilitiesResponse>(
          "/api/capabilities",
          controller.signal,
        );
        if (cancelled) return;
        setCaps(res);
        setCapError(null);
        onCapabilities?.(res);
      } catch (err) {
        if (cancelled || (err instanceof DOMException && err.name === "AbortError")) {
          return;
        }
        setCapError(errorMessage(err));
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [reloadKey, onCapabilities]);

  async function runSelfTest() {
    setTesting(true);
    setTestError(null);
    try {
      setTest(await apiGet<SelfTestResponse>("/api/self-test"));
    } catch (err) {
      setTestError(errorMessage(err));
    } finally {
      setTesting(false);
    }
  }

  const lines: Line[] = [];
  if (caps) {
    if (caps.vision) {
      lines.push({
        name: "Vision backend",
        ok: !caps.vision.is_mock,
        detail: caps.vision.is_mock
          ? `${caps.vision.backend} — simulated data`
          : caps.vision.backend,
        hint: caps.vision.is_mock ? "Run AEGIS in live mode to use real cameras." : null,
      });
      lines.push({
        name: "Face recognition",
        ok: caps.vision.face_recognition.available,
        detail: caps.vision.face_recognition.detail,
        hint: "pip install insightface onnxruntime",
      });
    }
    for (const [key, label] of [
      ["audio", "Audio transcription"],
      ["plates", "Licence plates"],
      ["attributes", "Appearance attributes"],
      ["face3d", "Multi-view face models"],
      ["vehicles", "Vehicles"],
    ] as const) {
      const l = line(label, caps.intel?.[key]);
      if (l) lines.push(l);
    }
    if (caps.video_export) {
      lines.push({
        name: "Video export",
        ok: caps.video_export.available,
        detail: caps.video_export.available ? "ffmpeg present" : "ffmpeg missing",
        hint: caps.video_export.hint,
      });
    }
    if (caps.reconstruction) {
      lines.push({
        name: "3D reconstruction",
        ok: caps.reconstruction.available,
        detail: caps.reconstruction.detail ?? "not configured",
        hint: caps.reconstruction.hint,
      });
    }
    if (caps.sensing) {
      lines.push({
        name: "WiFi sensing",
        ok: caps.sensing.enabled && !caps.sensing.is_mock,
        detail: caps.sensing.enabled
          ? `${caps.sensing.node_count} node${caps.sensing.node_count === 1 ? "" : "s"}${
              caps.sensing.is_mock ? " — simulated data" : ""
            }`
          : "off",
        hint: caps.sensing.is_mock
          ? "Turn off test mode once real boards are adopted."
          : null,
      });
    }
  }

  return (
    <div className="set-stack">
      {caps === null && !capError ? (
        <Skeleton height={160} radius="var(--r-md)" />
      ) : null}

      {capError ? (
        <div className="set-inline-error" role="alert">
          <p className="t-caption">{capError}</p>
          <Button size="sm" onClick={() => setReloadKey((n) => n + 1)}>
            Try again
          </Button>
        </div>
      ) : null}

      {lines.length > 0 ? (
        <ul className="set-checks">
          {lines.map((l) => (
            <CheckLine key={l.name} line={l} />
          ))}
        </ul>
      ) : null}

      {caps?.platform ? (
        <p className="t-caption set-muted">
          Running on {caps.platform.system} {caps.platform.release}.
        </p>
      ) : null}

      <div className="set-selftest">
        <Button
          icon={<Stethoscope size={16} />}
          loading={testing}
          onClick={() => void runSelfTest()}
        >
          Run self-test
        </Button>
        {test ? (
          <Badge tone={test.ok ? "ok" : "warn"} dot>
            {test.ok ? "Everything passed" : `${test.failed.length} need attention`}
          </Badge>
        ) : null}
      </div>

      {testError ? (
        <p className="t-caption set-warn" role="alert">
          {testError}
        </p>
      ) : null}

      {test ? (
        <ul className="set-checks">
          {test.checks.map((c) => (
            <CheckLine
              key={c.name}
              line={{
                name: c.name.replace(/_/g, " "),
                ok: c.ok,
                detail: c.detail,
                hint: c.hint,
              }}
            />
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function CheckLine({ line: l }: { line: Line }) {
  return (
    <li className={`set-check ${l.ok ? "set-check--ok" : "set-check--bad"}`}>
      {l.ok ? (
        <CheckCircle size={17} aria-hidden="true" />
      ) : (
        <WarningCircle size={17} aria-hidden="true" />
      )}
      <span className="set-check__text">
        <span className="t-label">{l.name}</span>
        <span className="t-caption set-muted">{l.detail}</span>
        {!l.ok && l.hint ? <code className="set-hint t-caption">{l.hint}</code> : null}
      </span>
    </li>
  );
}

export default SystemPanel;
