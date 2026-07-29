/**
 * The step the whole system exists for: pointing an agent at AEGIS and
 * watching the connection come alive.
 */
import { ArrowRight } from "@phosphor-icons/react";
import { Button } from "../../../design/primitives";
import { CopyBlock } from "../../settings/CopyBlock";
import { McpConnect } from "../../settings/McpConnect";
import type { StepProps } from "../Onboarding";
import { StepFrame } from "../StepFrame";

export interface AgentStepProps extends StepProps {
  /** The token minted when the passcode was set, if that happened this session. */
  mintedToken: string | null;
}

export function AgentStep({ next, skip, back, mintedToken }: AgentStepProps) {
  return (
    <StepFrame
      id="agent"
      title="Connect your agent"
      lead="AEGIS has no language model of its own. It hands everything it sees to an agent you control, over MCP."
      onBack={back}
      onSkip={skip}
      wide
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
    >
      <McpConnect variant="onboarding" />
      {mintedToken ? (
        <details className="ob-details">
          <summary className="t-label">The token from a moment ago</summary>
          <CopyBlock
            label="Bootstrap token"
            description="Minted when you set the passcode. It is the same one embedded in the config above."
            value={mintedToken}
            inline
          />
        </details>
      ) : null}
      <p className="t-caption ob-muted">
        Nothing here is required to keep watching — AEGIS records and raises
        incidents on its own. An agent is what turns an incident into an answer.
      </p>
    </StepFrame>
  );
}

export default AgentStep;
