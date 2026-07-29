/**
 * The sign-in wall. Shown whenever the console has no valid session: either
 * the store noticed a 401, or `/api/auth/status` says a passcode is set and we
 * are not authenticated.
 *
 * One field, one button, and the truth about what went wrong.
 */
import { ArrowRight, LockKey } from "@phosphor-icons/react";
import { motion, useReducedMotion } from "motion/react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Logo } from "../../design/Logo";
import { springFast } from "../../design/motion";
import { Button, Spinner, TextField } from "../../design/primitives";
import { restartAegisClients } from "../../ws/client";
import { ApiError, errorMessage } from "./api";
import { useAuth } from "./useAuth";
import "./auth.css";

export interface LockScreenProps {
  /** Called once a session exists and the live connection has been restarted. */
  onSignedIn?: () => void | Promise<void>;
  /** Alias for `onSignedIn`, so either name works from the app shell. */
  onUnlocked?: () => void | Promise<void>;
  /** Called when no passcode has ever been set, so setup should run instead. */
  onNeedsSetup?: () => void;
}

export function LockScreen({ onSignedIn, onUnlocked, onNeedsSetup }: LockScreenProps) {
  const reduced = useReducedMotion();
  const { status, loading, error: statusError, login, refresh } = useAuth();
  const [passcode, setPasscode] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const unconfigured = status !== null && !status.configured;

  useEffect(() => {
    if (!loading && !unconfigured) inputRef.current?.focus();
  }, [loading, unconfigured]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!passcode || submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      await login(passcode);
      setPasscode("");
      restartAegisClients();
      await (onSignedIn ?? onUnlocked)?.();
    } catch (err) {
      // The backend answers a bare "incorrect passcode"; say it as a sentence.
      setError(
        err instanceof ApiError && err.status === 401
          ? "That passcode is not right. Try again."
          : errorMessage(err),
      );
      setPasscode("");
      inputRef.current?.focus();
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="auth">
      <motion.div
        className="auth__panel"
        initial={reduced ? false : { opacity: 0, y: 8 }}
        animate={{ opacity: 1, y: 0 }}
        transition={reduced ? { duration: 0 } : springFast}
      >
        <div className="auth__brand">
          <Logo size={34} animate={!reduced} />
        </div>

        {loading ? (
          <div className="auth__state" role="status">
            <Spinner size={18} label="Checking whether this install is locked" />
            <p className="t-body auth__muted">Checking this install</p>
          </div>
        ) : unconfigured ? (
          <div className="auth__state">
            <h1 className="t-title-1">This install has no passcode yet</h1>
            <p className="t-body auth__muted">
              Set one during setup so nobody on your network can open AEGIS
              without it.
            </p>
            <Button
              variant="primary"
              size="lg"
              iconRight={<ArrowRight size={18} />}
              onClick={() => onNeedsSetup?.()}
            >
              Start setup
            </Button>
          </div>
        ) : (
          <form className="auth__form" onSubmit={submit} noValidate>
            <div className="auth__heading">
              <h1 className="t-title-1">Welcome back</h1>
              <p className="t-body auth__muted">
                Enter the household passcode to open the console.
              </p>
            </div>

            <TextField
              ref={inputRef}
              label="Passcode"
              type="password"
              value={passcode}
              autoComplete="current-password"
              inputMode="text"
              spellCheck={false}
              onChange={(e) => {
                setPasscode(e.target.value);
                if (error) setError(null);
              }}
              error={error ?? undefined}
              disabled={submitting}
            />

            <Button
              type="submit"
              variant="primary"
              size="lg"
              block
              loading={submitting}
              disabled={!passcode}
              icon={<LockKey size={18} />}
            >
              Unlock
            </Button>
          </form>
        )}

        {statusError ? (
          <div className="auth__offline" role="alert">
            <p className="t-caption">{statusError}</p>
            <Button size="sm" onClick={() => void refresh()}>
              Try again
            </Button>
          </div>
        ) : null}
      </motion.div>

      <p className="auth__footnote t-caption">
        AEGIS runs on this machine. Nothing you type here leaves your network.
      </p>
    </div>
  );
}

export default LockScreen;
