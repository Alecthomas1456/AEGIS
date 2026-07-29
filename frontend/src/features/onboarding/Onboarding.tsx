/**
 * First-run setup: one question per screen, every one of them skippable.
 *
 * This component owns which step is showing, what has been answered, and
 * writing that to localStorage after every change so a reload — or a backend
 * restart halfway through — does not lose the answers. It holds no secrets:
 * the passcode lives only in its step, and the MCP token stays in memory for
 * as long as this component is mounted.
 */
import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useCallback, useMemo, useState } from "react";
import { springSpatial } from "../../design/motion";
import {
  STEPS,
  clearProgress,
  loadProgress,
  saveProgress,
  stepIndex,
  type SetupProgress,
  type StepId,
} from "./progress";
import { AddressStep } from "./steps/AddressStep";
import { AgentStep } from "./steps/AgentStep";
import { CamerasStep } from "./steps/CamerasStep";
import { DoneStep } from "./steps/DoneStep";
import { LayoutStep } from "./steps/LayoutStep";
import { ModesStep } from "./steps/ModesStep";
import { NameStep } from "./steps/NameStep";
import { PasscodeStep } from "./steps/PasscodeStep";
import { ScanStep } from "./steps/ScanStep";
import { SensingStep } from "./steps/SensingStep";
import { WelcomeStep } from "./steps/WelcomeStep";
import "./onboarding.css";

export interface OnboardingProps {
  /** Jump straight to one step, e.g. when resuming from the Settings checklist. */
  initialStep?: StepId;
  /** Called when the user leaves setup for the console. */
  onComplete?: () => void | Promise<void>;
  /** Alias for `onComplete`, so either name works from the app shell. */
  onFinish?: () => void | Promise<void>;
}

/** What every step is handed. */
export interface StepProps {
  progress: SetupProgress;
  /** Merge into the saved answers. Persists immediately. */
  update: (patch: Partial<SetupProgress>) => void;
  /** Mark this step done and move on. */
  next: () => void;
  /** Mark this step for the Settings checklist and move on. */
  skip: () => void;
  back: () => void;
}

export function Onboarding({ initialStep, onComplete, onFinish }: OnboardingProps) {
  const reduced = useReducedMotion();
  const [progress, setProgress] = useState<SetupProgress>(() => {
    const stored = loadProgress();
    return initialStep ? { ...stored, current: initialStep } : stored;
  });
  const [direction, setDirection] = useState<1 | -1>(1);
  /** The MCP token minted during the passcode step, if that happened here.
   *  Memory only — it is never written to storage. */
  const [bootstrapToken, setBootstrapToken] = useState<string | null>(null);

  const commit = useCallback((next: SetupProgress) => {
    setProgress(next);
    saveProgress(next);
  }, []);

  const update = useCallback(
    (patch: Partial<SetupProgress>) => {
      setProgress((prev) => {
        const next = { ...prev, ...patch };
        saveProgress(next);
        return next;
      });
    },
    [],
  );

  const goTo = useCallback(
    (id: StepId, dir: 1 | -1) => {
      setDirection(dir);
      setProgress((prev) => {
        const next = { ...prev, current: id };
        saveProgress(next);
        return next;
      });
    },
    [],
  );

  const advance = useCallback(
    (from: StepId, outcome: "done" | "skipped") => {
      setDirection(1);
      setProgress((prev) => {
        const completed = new Set(prev.completed);
        const skipped = new Set(prev.skipped);
        if (outcome === "done") {
          completed.add(from);
          skipped.delete(from);
        } else {
          skipped.add(from);
          completed.delete(from);
        }
        const i = stepIndex(from);
        const nextStep = STEPS[Math.min(i + 1, STEPS.length - 1)].id;
        const next: SetupProgress = {
          ...prev,
          current: nextStep,
          completed: [...completed],
          skipped: [...skipped],
        };
        saveProgress(next);
        return next;
      });
    },
    [],
  );

  const current = progress.current;

  const stepProps: StepProps = useMemo(
    () => ({
      progress,
      update,
      next: () => advance(current, "done"),
      skip: () => advance(current, "skipped"),
      back: () => {
        const i = stepIndex(current);
        goTo(STEPS[Math.max(i - 1, 0)].id, -1);
      },
    }),
    [progress, update, advance, goTo, current],
  );

  const finish = useCallback(async () => {
    commit({ ...progress, finished: true, current: "done" });
    // Record completion on the backend BEFORE handing back, so the refreshed
    // auth status already says setup is done. The local flag alone is not
    // enough: it is per-browser, so finishing here would leave a phone stuck
    // in setup. If the call fails the local flag still stands, and the user
    // can leave — being unable to reach your own console is the worse failure.
    try {
      await fetch("/api/auth/setup-complete", {
        method: "POST",
        credentials: "same-origin",
      });
    } catch {
      /* offline — the local `finished` flag carries this session */
    }
    void (onComplete ?? onFinish)?.();
  }, [commit, progress, onComplete, onFinish]);

  const restart = useCallback(() => {
    clearProgress();
    const fresh = loadProgress();
    setDirection(-1);
    commit(fresh);
  }, [commit]);

  const offset = reduced ? 0 : direction * 24;

  return (
    <div className="ob">
      <AnimatePresence mode="wait" initial={false}>
        <motion.div
          key={current}
          className="ob__stage"
          initial={reduced ? false : { opacity: 0, x: offset }}
          animate={{ opacity: 1, x: 0 }}
          exit={reduced ? { opacity: 1 } : { opacity: 0, x: -offset }}
          transition={reduced ? { duration: 0 } : springSpatial}
        >
          {current === "welcome" ? <WelcomeStep {...stepProps} /> : null}
          {current === "name" ? <NameStep {...stepProps} /> : null}
          {current === "passcode" ? (
            <PasscodeStep {...stepProps} onToken={setBootstrapToken} />
          ) : null}
          {current === "address" ? <AddressStep {...stepProps} /> : null}
          {current === "layout" ? <LayoutStep {...stepProps} /> : null}
          {current === "cameras" ? <CamerasStep {...stepProps} /> : null}
          {current === "sensing" ? <SensingStep {...stepProps} /> : null}
          {current === "scan" ? <ScanStep {...stepProps} /> : null}
          {current === "modes" ? <ModesStep {...stepProps} /> : null}
          {current === "agent" ? (
            <AgentStep {...stepProps} mintedToken={bootstrapToken} />
          ) : null}
          {current === "done" ? (
            <DoneStep {...stepProps} onFinish={finish} onRestart={restart} />
          ) : null}
        </motion.div>
      </AnimatePresence>
    </div>
  );
}

export default Onboarding;
