import { ArrowRight } from "@phosphor-icons/react";
import { Logo } from "../../../design/Logo";
import { Button } from "../../../design/primitives";
import type { StepProps } from "../Onboarding";
import { StepFrame } from "../StepFrame";

export function WelcomeStep({ next }: StepProps) {
  return (
    <StepFrame
      id="welcome"
      title="Welcome to AEGIS"
      lead="AEGIS watches your home with the cameras and sensors you already have, keeps track of who it has seen, and wakes an agent to investigate anything that looks wrong."
      footer={
        <Button
          variant="primary"
          size="lg"
          iconRight={<ArrowRight size={18} />}
          onClick={next}
        >
          Get started
        </Button>
      }
    >
      <div className="ob-welcome">
        <Logo size={64} animate showWordmark={false} />
        <p className="t-caption ob-muted">
          Setup takes a few minutes. Every step can be left for later, and
          Settings keeps a list of what you skipped.
        </p>
      </div>
    </StepFrame>
  );
}

export default WelcomeStep;
