import { ArrowRight } from "@phosphor-icons/react";
import { useState } from "react";
import { Button } from "../../../design/primitives";
import { AddressPicker, type PickedLocation } from "../../map/AddressPicker";
import {
  BROWSER_STORAGE_NOTE,
  savePreferences,
  type PrefStorage,
} from "../../settings/preferences";
import type { StepProps } from "../Onboarding";
import { StepFrame } from "../StepFrame";

export function AddressStep({ progress, update, next, skip, back }: StepProps) {
  const [picked, setPicked] = useState<PickedLocation | null>(
    progress.lat !== null && progress.lon !== null
      ? { address: progress.address, lat: progress.lat, lon: progress.lon }
      : null,
  );
  const [saving, setSaving] = useState(false);
  const [storage, setStorage] = useState<PrefStorage | null>(null);

  async function save() {
    if (!picked) return;
    setSaving(true);
    try {
      const res = await savePreferences({
        address: picked.address,
        lat: picked.lat,
        lon: picked.lon,
      });
      setStorage(res.storage);
      update({
        address: res.prefs.address,
        lat: res.prefs.lat,
        lon: res.prefs.lon,
      });
      next();
    } finally {
      setSaving(false);
    }
  }

  return (
    <StepFrame
      id="address"
      title="Where is home?"
      lead="The address places your property on the map and tells AEGIS what counts as outside."
      onBack={back}
      onSkip={skip}
      wide
      footer={
        <Button
          variant="primary"
          size="lg"
          iconRight={<ArrowRight size={18} />}
          loading={saving}
          disabled={!picked}
          onClick={() => void save()}
        >
          Continue
        </Button>
      }
    >
      <AddressPicker value={picked} onChange={setPicked} height={340} />
      {storage === "browser" ? (
        <p className="t-caption ob-muted">{BROWSER_STORAGE_NOTE}</p>
      ) : null}
    </StepFrame>
  );
}

export default AddressStep;
