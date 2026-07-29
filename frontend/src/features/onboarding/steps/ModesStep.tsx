import { ArrowRight } from "@phosphor-icons/react";
import { useEffect, useState } from "react";
import { Button, Skeleton } from "../../../design/primitives";
import { apiGet, apiPost, errorMessage } from "../../auth/api";
import { TimeRange } from "../../settings/TimeRange";
import type { SettingsResponse } from "../../settings/types";
import type { StepProps } from "../Onboarding";
import { StepFrame } from "../StepFrame";

export function ModesStep({ next, skip, back }: StepProps) {
  const [hours, setHours] = useState<{ start: number; end: number } | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();

    void (async () => {
      try {
        const res = await apiGet<SettingsResponse>(
          "/api/settings",
          controller.signal,
        );
        if (cancelled) return;
        setHours({
          start: res.runtime.quiet_hours_start,
          end: res.runtime.quiet_hours_end,
        });
      } catch (err) {
        if (cancelled || (err instanceof DOMException && err.name === "AbortError")) {
          return;
        }
        setError(errorMessage(err));
      }
    })();

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, []);

  async function save() {
    if (!hours) return;
    setSaving(true);
    setError(null);
    try {
      await apiPost("/api/settings", {
        quiet_hours_start: hours.start,
        quiet_hours_end: hours.end,
      });
      next();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <StepFrame
      id="modes"
      title="When are you asleep?"
      lead="During these hours AEGIS holds everything back except a critical alert — and treats an unknown person indoors as exactly that."
      onBack={back}
      onSkip={skip}
      footer={
        <Button
          variant="primary"
          size="lg"
          iconRight={<ArrowRight size={18} />}
          loading={saving}
          disabled={!hours}
          onClick={() => void save()}
        >
          Continue
        </Button>
      }
    >
      {hours === null ? (
        <Skeleton height={140} radius="var(--r-md)" />
      ) : (
        <TimeRange
          start={hours.start}
          end={hours.end}
          startLabel="Asleep from"
          endLabel="Awake at"
          onChange={setHours}
        />
      )}
      {error ? (
        <p className="t-caption ob-error" role="alert">
          {error}
        </p>
      ) : null}
    </StepFrame>
  );
}

export default ModesStep;
