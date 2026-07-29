import { CaretLeft, Record, Stop } from "@phosphor-icons/react";
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useEffect, useRef, useState } from "react";
import { maybe, pageTransition } from "../../design/motion";
import { Button, Modal, TextField } from "../../design/primitives";
import { useAegisStore } from "../../store/useAegisStore";
import "./spaces.css";

type Phase = "method" | "import" | "video" | "live" | "building" | "done";
type Preset = "fast" | "balanced" | "high";

const PRESETS: { id: Preset; label: string; note: string }[] = [
  { id: "fast", label: "Fast", note: "A few minutes, preview quality" },
  { id: "balanced", label: "Balanced", note: "Sharper, takes longer" },
  { id: "high", label: "High", note: "Best detail, slowest" },
];

const STAGE_LABEL: Record<string, string> = {
  queued: "Queued",
  frames: "Reading your video",
  sfm: "Working out the camera path",
  train: "Building the 3D detail",
  finalize: "Finishing up",
};

function stageLabel(stage?: string): string {
  return (stage && STAGE_LABEL[stage]) || "Preparing";
}

function safeJson(text: string): { detail?: string } {
  try {
    return JSON.parse(text) as { detail?: string };
  } catch {
    return {};
  }
}

/** POST a multipart form with real upload progress. */
function uploadWithProgress(
  url: string,
  form: FormData,
  onProgress: (pct: number) => void,
): Promise<void> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress(Math.round((e.loaded / e.total) * 100));
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) resolve();
      else
        reject(
          new Error(safeJson(xhr.responseText).detail ?? `Request failed (${xhr.status})`),
        );
    };
    xhr.onerror = () => reject(new Error("The upload could not reach AEGIS"));
    xhr.send(form);
  });
}

async function createSpace(name: string): Promise<string> {
  const res = await fetch("/api/spaces", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name, activate: true }),
  });
  if (!res.ok) throw new Error("The home could not be created");
  const body = (await res.json()) as { space: { id: string } };
  return body.space.id;
}

/**
 * First-run and "add a home" wizard.
 *
 * Reconstruction runs server-side and keeps going after this dialog closes, so
 * the wizard hands off to the home's card rather than holding the user here.
 */
export function ScanWizard() {
  const open = useAegisStore((s) => s.wizardOpen);
  // Mounted only while open, so each run starts from a clean slate without an
  // effect resetting six pieces of state.
  return open ? <WizardBody /> : null;
}

function WizardBody() {
  const reduced = useReducedMotion();
  const setOpen = useAegisStore((s) => s.setWizardOpen);
  const progress = useAegisStore((s) => s.reconstruct);
  const needsSetup = useAegisStore((s) => s.needsSetup);

  const [phase, setPhase] = useState<Phase>("method");
  const [name, setName] = useState("My home");
  const [preset, setPreset] = useState<Preset>("fast");
  const [busy, setBusy] = useState(false);
  const [pct, setPct] = useState(0);
  const [error, setError] = useState<string | null>(null);
  const [recording, setRecording] = useState(false);

  const fileRef = useRef<HTMLInputElement>(null);
  const videoRef = useRef<HTMLInputElement>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const previewRef = useRef<HTMLVideoElement>(null);

  const stopStream = () => {
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
  };

  // Never leave the camera light on: stop the recorder and release the stream
  // when the wizard closes.
  useEffect(() => {
    const recorder = recorderRef;
    const stream = streamRef;
    return () => {
      if (recorder.current?.state === "recording") recorder.current.stop();
      stream.current?.getTracks().forEach((t) => t.stop());
      stream.current = null;
    };
  }, []);

  // Reconstruction progress arrives over the websocket. Subscribing to the
  // store (rather than reading it during render and reacting in an effect)
  // keeps the state update inside an external-event callback.
  const phaseRef = useRef<Phase>(phase);
  useEffect(() => {
    phaseRef.current = phase;
  }, [phase]);

  useEffect(
    () =>
      useAegisStore.subscribe((state, previous) => {
        const p = state.reconstruct;
        if (!p || p === previous.reconstruct) return;
        if (phaseRef.current !== "building") return;
        if (p.error) {
          setError(p.error);
          setPhase("video");
          setBusy(false);
        } else if (p.done) {
          setPhase("done");
        } else {
          setPct(p.pct);
        }
      }),
    [],
  );

  const close = () => setOpen(false);

  const doImport = async (file: File) => {
    setError(null);
    setBusy(true);
    try {
      const id = await createSpace(name);
      const form = new FormData();
      form.append("file", file);
      // A home can arrive as either representation, and they are stored
      // differently: a Gaussian splat is a point cloud for the viewer, a mesh
      // is real geometry the 3D house can place people inside. Route on the
      // extension so a Polycam/Scaniverse .glb export just works.
      const isMesh = /\.(glb|gltf|obj)$/i.test(file.name);
      await uploadWithProgress(
        `/api/spaces/${id}/${isMesh ? "model" : "splat"}`,
        form,
        setPct,
      );
      setPhase("done");
    } catch (e) {
      setError(e instanceof Error ? e.message : "The import failed");
    } finally {
      setBusy(false);
    }
  };

  const doVideos = async (files: File[]) => {
    setError(null);
    setBusy(true);
    try {
      const id = await createSpace(name);
      const form = new FormData();
      files.forEach((f) => form.append("files", f));
      form.append("preset", preset);
      setPhase("building");
      await uploadWithProgress(`/api/spaces/${id}/reconstruct`, form, setPct);
    } catch (e) {
      setError(e instanceof Error ? e.message : "The scan could not be started");
      setPhase("video");
      setBusy(false);
    }
  };

  const startRecording = async () => {
    setError(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "environment", width: 1280, height: 720 },
        audio: false,
      });
      streamRef.current = stream;
      if (previewRef.current) {
        previewRef.current.srcObject = stream;
        void previewRef.current.play().catch(() => undefined);
      }
      const recorder = new MediaRecorder(stream);
      chunksRef.current = [];
      recorder.ondataavailable = (e) => {
        if (e.data.size) chunksRef.current.push(e.data);
      };
      recorder.onstop = () => {
        const blob = new Blob(chunksRef.current, { type: "video/webm" });
        stopStream();
        if (blob.size > 0) {
          void doVideos([
            new File([blob], "walkthrough.webm", { type: "video/webm" }),
          ]);
        }
      };
      recorder.start();
      recorderRef.current = recorder;
      setRecording(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : "The camera is unavailable");
    }
  };

  const stopRecording = () => {
    if (recorderRef.current?.state === "recording") recorderRef.current.stop();
    setRecording(false);
  };

  return (
    <Modal
      open
      onClose={close}
      hideClose={needsSetup && phase !== "building"}
      title={phase === "building" ? "Building your home" : "Set up your home"}
      description={
        phase === "building"
          ? "This runs locally on your Mac. You can close this window."
          : "AEGIS maps your home as a 3D model so cameras, rooms and alerts line up with real space."
      }
    >
      <AnimatePresence mode="wait" initial={false}>
        <motion.div
          key={phase}
          variants={maybe(pageTransition, reduced)}
          initial="initial"
          animate="animate"
          exit="exit"
          className="wizard"
        >
          {phase === "method" ? (
            <>
              <TextField
                label="Name this home"
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
              <Choice
                title="Import a scan"
                tag="Easiest"
                description="Scan with Polycam, Scaniverse or Luma, then drop the file in."
                onClick={() => setPhase("import")}
              />
              <Choice
                title="Reconstruct from video"
                description="Upload a walkthrough and AEGIS builds the 3D home locally."
                onClick={() => setPhase("video")}
              />
              <Choice
                title="Record here"
                description="Use this device's camera, or scan with an iPhone Pro for the best result."
                onClick={() => setPhase("live")}
              />
            </>
          ) : null}

          {phase === "import" ? (
            <>
              <p className="t-body spaces__muted">
                Choose a 3D model of your home — a mesh (.glb, .gltf, .obj)
                or a Gaussian splat (.ply, .splat, .ksplat).
              </p>
              <input
                ref={fileRef}
                type="file"
                accept=".glb,.gltf,.obj,.ply,.splat,.ksplat"
                hidden
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (file) void doImport(file);
                }}
              />
              <Button
                variant="primary"
                block
                loading={busy}
                onClick={() => fileRef.current?.click()}
              >
                {busy ? `Uploading ${pct}%` : "Choose a file"}
              </Button>
              {busy ? <ProgressBar pct={pct} /> : null}
              <BackButton onClick={() => setPhase("method")} />
            </>
          ) : null}

          {phase === "video" ? (
            <>
              <p className="t-body spaces__muted">
                Walk slowly through each room and keep the camera steady — a
                pure spin cannot be reconstructed. Upstairs and downstairs clips
                stitch into one home if they overlap on the stairs.
              </p>
              <div className="wizard__presets" role="radiogroup" aria-label="Scan quality">
                {PRESETS.map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    role="radio"
                    aria-checked={preset === p.id}
                    className="wizard__preset"
                    onClick={() => setPreset(p.id)}
                  >
                    <span className="t-label">{p.label}</span>
                    <span className="t-caption spaces__muted">{p.note}</span>
                  </button>
                ))}
              </div>
              <input
                ref={videoRef}
                type="file"
                accept="video/*,.jpg,.jpeg,.png"
                multiple
                hidden
                onChange={(e) => {
                  const files = e.target.files;
                  if (files?.length) void doVideos(Array.from(files));
                }}
              />
              <Button
                variant="primary"
                block
                loading={busy}
                onClick={() => videoRef.current?.click()}
              >
                Choose videos or photos
              </Button>
              <BackButton onClick={() => setPhase("method")} />
            </>
          ) : null}

          {phase === "live" ? (
            <>
              <p className="t-body spaces__muted">
                An iPhone Pro with lidar gives the best result: scan in Polycam,
                Scaniverse, Polycam or Luma, export a .glb or .ply, then import it.
              </p>
              <Button variant="secondary" block onClick={() => setPhase("import")}>
                I already have a file
              </Button>
              <p className="t-caption spaces__muted">Or record a walkthrough here</p>
              <video
                ref={previewRef}
                muted
                playsInline
                className="wizard__preview"
                style={{ display: recording ? "block" : "none" }}
              />
              {recording ? (
                <Button
                  variant="danger"
                  block
                  icon={<Stop size={16} />}
                  onClick={stopRecording}
                >
                  Stop and build
                </Button>
              ) : (
                <Button
                  variant="primary"
                  block
                  icon={<Record size={16} />}
                  onClick={startRecording}
                >
                  Record a walkthrough
                </Button>
              )}
              <BackButton onClick={() => setPhase("method")} />
            </>
          ) : null}

          {phase === "building" ? (
            <>
              <p className="t-body">{stageLabel(progress?.stage)}</p>
              <ProgressBar pct={pct} />
              {progress?.msg ? (
                <p className="t-caption spaces__muted">{progress.msg}</p>
              ) : null}
              <p className="t-caption spaces__muted">
                Progress also shows on this home's card, and the build continues
                even if you close this tab.
              </p>
              <Button variant="primary" block onClick={close}>
                Continue in the background
              </Button>
            </>
          ) : null}

          {phase === "done" ? (
            <>
              <p className="t-body">Your home is ready.</p>
              <p className="t-caption spaces__muted">
                Next, draw the rooms and place your cameras on the plan.
              </p>
              <Button variant="primary" block onClick={close}>
                Done
              </Button>
            </>
          ) : null}

          {error ? <p className="wizard__error t-caption">{error}</p> : null}
        </motion.div>
      </AnimatePresence>
    </Modal>
  );
}

function Choice({
  title,
  description,
  tag,
  onClick,
}: {
  title: string;
  description: string;
  tag?: string;
  onClick: () => void;
}) {
  return (
    <button type="button" className="wizard__choice" onClick={onClick}>
      <span className="wizard__choice-head">
        <span className="t-title-3">{title}</span>
        {tag ? <span className="wizard__tag t-micro">{tag}</span> : null}
      </span>
      <span className="t-caption spaces__muted">{description}</span>
    </button>
  );
}

function ProgressBar({ pct }: { pct: number }) {
  return (
    <div
      className="progressbar"
      role="progressbar"
      aria-valuenow={pct}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-label="Scan progress"
    >
      <div
        className="progressbar__fill"
        style={{ width: `${Math.max(3, pct)}%` }}
      />
    </div>
  );
}

function BackButton({ onClick }: { onClick: () => void }) {
  return (
    <Button
      variant="ghost"
      size="sm"
      icon={<CaretLeft size={14} />}
      onClick={onClick}
    >
      Back
    </Button>
  );
}

export default ScanWizard;
