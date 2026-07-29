/**
 * Setting the household passcode — the one unauthenticated write in the whole
 * API, and the only chance to mint the first MCP token.
 */
import { ArrowRight, ShieldCheck } from "@phosphor-icons/react";
import { useState, type FormEvent } from "react";
import { Button, TextField } from "../../../design/primitives";
import { ApiError, apiPost, errorMessage } from "../../auth/api";
import type { StepProps } from "../Onboarding";
import { StepFrame } from "../StepFrame";

const MIN_LENGTH = 4;

export interface PasscodeStepProps extends StepProps {
  /** Receives the bootstrap MCP token so the agent step can fall back to it. */
  onToken: (token: string) => void;
}

export function PasscodeStep({ next, skip, back, onToken }: PasscodeStepProps) {
  const [passcode, setPasscode] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmError, setConfirmError] = useState<string | null>(null);
  const [already, setAlready] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setConfirmError(null);

    if (passcode.length < MIN_LENGTH) {
      setError(`Use at least ${MIN_LENGTH} characters.`);
      return;
    }
    if (passcode !== confirm) {
      setConfirmError("The two passcodes do not match.");
      return;
    }

    setBusy(true);
    try {
      const res = await apiPost<{ ok: boolean; token: string }>(
        "/api/auth/bootstrap",
        { passcode },
      );
      if (res.token) onToken(res.token);
      setPasscode("");
      setConfirm("");
      next();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        // Someone already ran setup on this install. Say so and let them past
        // rather than looping them on a step that can never succeed.
        setAlready(true);
        setError(null);
      } else {
        setError(errorMessage(err));
      }
    } finally {
      setBusy(false);
    }
  }

  if (already) {
    return (
      <StepFrame
        id="passcode"
        title="This install already has a passcode"
        lead="A passcode was set before, so it cannot be replaced here. Change it under Settings, Security."
        onBack={back}
        footer={
          <Button
            variant="primary"
            size="lg"
            iconRight={<ArrowRight size={18} />}
            onClick={next}
          >
            Continue
          </Button>
        }
      />
    );
  }

  return (
    <StepFrame
      id="passcode"
      title="Set a household passcode"
      lead="It unlocks this console. Without one, anyone on your network can open AEGIS and watch your cameras."
      onBack={back}
      onSkip={skip}
      footer={
        <Button
          type="submit"
          form="ob-passcode"
          variant="primary"
          size="lg"
          icon={<ShieldCheck size={18} />}
          loading={busy}
          disabled={!passcode || !confirm}
        >
          Set passcode
        </Button>
      }
    >
      <form id="ob-passcode" className="ob-form" onSubmit={submit} noValidate>
        <TextField
          label="Passcode"
          type="password"
          value={passcode}
          autoComplete="new-password"
          autoFocus
          error={error ?? undefined}
          onChange={(e) => {
            setPasscode(e.target.value);
            setError(null);
          }}
        />
        <TextField
          label="Repeat the passcode"
          type="password"
          value={confirm}
          autoComplete="new-password"
          error={confirmError ?? undefined}
          onChange={(e) => {
            setConfirm(e.target.value);
            setConfirmError(null);
          }}
        />
        <p className="t-caption ob-muted">
          At least {MIN_LENGTH} characters. Stored as a scrypt hash on this
          machine — AEGIS cannot recover it for you.
        </p>
      </form>
    </StepFrame>
  );
}

export default PasscodeStep;
