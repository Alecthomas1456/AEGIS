import { useCallback, useState } from "react";
import { PeopleGrid } from "./PeopleGrid";
import { PersonDossier } from "./PersonDossier";

/**
 * The People destination: a grid that pushes into one person's dossier.
 * A push (rather than a side sheet) keeps the dossier full width, which it
 * needs — and it still works at 390px.
 */
export function PeoplePage() {
  const [selected, setSelected] = useState<string | null>(null);
  const clear = useCallback(() => setSelected(null), []);

  if (selected) {
    return (
      <PersonDossier
        key={selected}
        personId={selected}
        onBack={clear}
        onOpenPerson={setSelected}
        onGone={clear}
      />
    );
  }
  return <PeopleGrid onSelect={setSelected} />;
}

export default PeoplePage;
