/**
 * Turning a walkthrough video into the 3D model of the house.
 *
 * Reconstruction needs COLMAP and Brush installed locally. When they are
 * missing this step says exactly that, and exactly what to run — it never
 * offers a button that would fail.
 */
import { ArrowRight, Record, Stop, UploadSimple } from "@phosphor-icons/react";
import { useEffect, useRef, useState } from "react";
import { Button, Skeleton } from "../../../design/primitives";
import { apiGet, apiPostForm, errorMessage } from "../../auth/api";
import type { StepProps } from "../Onboarding";
import { StepFrame } from "../StepFrame";
import { ensureActiveSpace } from "../spaces";

interface ReconStatus {
  available: boolean;
  msg?: string;
  engine?: string;
}

type Mode = "choose" | "recording" | "review";

const INSTALL_HINT = "./setup.sh --recon";

export function ScanStep({ next, skip, back }: StepProps) {
  const [status, setStatus] = useState<ReconStatus | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [mode, setMode] = useState<Mode>("choose");
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [started, setStarted] = useState(false);
  const [clip, setClip] = useState<Blob | null>(null);

  const videoRef = useRef<HTMLVideoElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const fileRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();

    void (async () => {
      try {
        const res = await apiGet<ReconStatus>(
          "/api/spaces/recon/status",
          controller.signal,
        );
        if (!cancelled) setStatus(res);
      } catch (err) {
        if (cancelled || (err instanceof DOMException && err.name === "AbortError")) {
          return;
        }
        setStatusError(errorMessage(err));
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, []);

  // Always release the camera, however this step is left.
  useEffect(() => {
    return () => {
      streamRef.current?.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    };
  }, []);

  async function startRecording() {
    setError(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "environment" },
        audio: false,
      });
      streamRef.current = stream;
      setMode("recording");
      // The element only exists once the recording view is on screen.
      window.setTimeout(() => {
        if (videoRef.current) {
          videoRef.current.srcObject = stream;
          void videoRef.current.play();
        }
      }, 0);

      const recorder = new MediaRecorder(stream);
      chunksRef.current = [];
      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) chunksRef.current.push(e.data);
      };
      recorder.onstop = () => {
        setClip(new Blob(chunksRef.current, { type: recorder.mimeType }));
        setMode("review");
      };
      recorder.start();
      recorderRef.current = recorder;
      setStarted(true);
    } catch {
      setMode("choose");
      setError(
        "This browser could not open a camera. It may be in use by AEGIS itself, or permission was refused. Recording the walkthrough on your phone and uploading the file works just as well.",
      );
    }
  }

  function stopRecording() {
    recorderRef.current?.stop();
    recorderRef.current = null;
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
    setStarted(false);
  }

  async function upload(files: File[] | Blob[]) {
    setUploading(true);
    setError(null);
    try {
      const spaceId = await ensureActiveSpace();
      const form = new FormData();
      files.forEach((file, i) => {
        const name = file instanceof File ? file.name : `walkthrough-${i + 1}.webm`;
        form.append("files", file, name);
      });
      form.set("preset", "fast");
      await apiPostForm(`/api/spaces/${spaceId}/reconstruct`, form);
      next();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setUploading(false);
    }
  }

  const unavailable = status !== null && !status.available;

  return (
    <StepFrame
      id="scan"
      title="Scan the house in 3D"
      lead="Walk through the house filming as you go, and AEGIS rebuilds it as a 3D model. People it sees then appear in the right room, on the right floor."
      onBack={back}
      onSkip={skip}
      wide
      footer={
        <Button
          variant="ghost"
          size="lg"
          iconRight={<ArrowRight size={18} />}
          onClick={skip}
        >
          Do this later
        </Button>
      }
    >
      {status === null && !statusError ? (
        <Skeleton height={72} radius="var(--r-md)" />
      ) : null}

      {statusError ? (
        <p className="t-caption ob-error" role="alert">
          {statusError}
        </p>
      ) : null}

      {unavailable ? (
        <div className="ob-block">
          <p className="t-body">
            Reconstruction is not installed on this machine, so a walkthrough
            cannot be processed yet.
          </p>
          {status?.msg ? <p className="t-caption ob-muted">{status.msg}</p> : null}
          <p className="t-caption ob-muted">Install it with:</p>
          <code className="ob-code">{INSTALL_HINT}</code>
          <p className="t-caption ob-muted">
            That fetches COLMAP and Brush. Come back to this from Settings once
            it finishes.
          </p>
        </div>
      ) : null}

      {status?.available && mode === "choose" ? (
        <div className="ob-choices">
          <button type="button" className="ob-choice" onClick={() => void startRecording()}>
            <Record size={20} aria-hidden="true" />
            <span className="t-label">Record a walkthrough now</span>
            <span className="t-caption ob-muted">
              Uses a camera on this machine. Walk slowly, keep everything in
              frame, and cover each room twice.
            </span>
          </button>

          <button
            type="button"
            className="ob-choice"
            onClick={() => fileRef.current?.click()}
          >
            <UploadSimple size={20} aria-hidden="true" />
            <span className="t-label">Upload a video</span>
            <span className="t-caption ob-muted">
              A clip filmed on your phone is usually better quality than a
              webcam.
            </span>
          </button>

          <input
            ref={fileRef}
            className="sr-only"
            type="file"
            accept="video/*"
            multiple
            aria-label="Choose walkthrough videos"
            onChange={(e) => {
              const files = Array.from(e.target.files ?? []);
              if (files.length > 0) void upload(files);
            }}
          />
        </div>
      ) : null}

      {mode === "recording" ? (
        <div className="ob-block">
          <video ref={videoRef} className="ob-video" muted playsInline />
          <div className="ob-inline-actions">
            <Button
              variant="primary"
              icon={<Stop size={16} />}
              disabled={!started}
              onClick={stopRecording}
            >
              Stop recording
            </Button>
            <span className="t-caption ob-muted">
              Recording. Walk the whole route before stopping.
            </span>
          </div>
        </div>
      ) : null}

      {mode === "review" && clip ? (
        <div className="ob-block">
          <p className="t-body">
            Recorded {(clip.size / 1_000_000).toFixed(1)} MB. Send it for
            reconstruction, or record again.
          </p>
          <div className="ob-inline-actions">
            <Button
              variant="primary"
              loading={uploading}
              onClick={() => void upload([clip])}
            >
              Build the model
            </Button>
            <Button
              onClick={() => {
                setClip(null);
                setMode("choose");
              }}
            >
              Record again
            </Button>
          </div>
        </div>
      ) : null}

      {uploading ? (
        <p className="t-caption ob-muted" role="status">
          Uploading. Reconstruction runs in the background — you can carry on
          with setup and watch it under Spaces.
        </p>
      ) : null}

      {error ? (
        <p className="t-caption ob-error" role="alert">
          {error}
        </p>
      ) : null}
    </StepFrame>
  );
}

export default ScanStep;
