import { ArrowRight } from "@phosphor-icons/react";
import { useState } from "react";
import { Button, TextField } from "../../../design/primitives";
import {
  BROWSER_STORAGE_NOTE,
  savePreferences,
  type PrefStorage,
} from "../../settings/preferences";
import type { StepProps } from "../Onboarding";
import { StepFrame } from "../StepFrame";

export function NameStep({ progress, update, next, skip, back }: StepProps) {
  const [name, setName] = useState(progress.name);
  const [saving, setSaving] = useState(false);
  const [storage, setStorage] = useState<PrefStorage | null>(null);

  async function save() {
    setSaving(true);
    try {
      const res = await savePreferences({ name: name.trim() });
      setStorage(res.storage);
      update({ name: res.prefs.name });
      next();
    } finally {
      setSaving(false);
    }
  }

  return (
    <StepFrame
      id="name"
      title="What should AEGIS call you?"
      lead="Used in notifications and when your agent reports back."
      onBack={back}
      onSkip={skip}
      footer={
        <Button
          variant="primary"
          size="lg"
          iconRight={<ArrowRight size={18} />}
          loading={saving}
          disabled={!name.trim()}
          onClick={() => void save()}
        >
          Continue
        </Button>
      }
    >
      {/* No placeholder: the label already says what this is, and a sample
          name in grey reads as a filled-in value at a glance. */}
      <TextField
        label="Your name"
        value={name}
        autoComplete="given-name"
        autoFocus
        onChange={(e) => setName(e.target.value)}
      />
      {storage === "browser" ? (
        <p className="t-caption ob-muted">{BROWSER_STORAGE_NOTE}</p>
      ) : null}
    </StepFrame>
  );
}

export default NameStep;
