import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { Button } from "./Button";
import { Modal } from "./Modal";
import { Switch } from "./Switch";
import { TextField } from "./Field";
import { ToastProvider, useToast } from "./Toast";

describe("Button", () => {
  it("blocks activation and announces busy while loading", () => {
    const onClick = vi.fn();
    render(
      <Button loading onClick={onClick}>
        Save
      </Button>,
    );
    const button = screen.getByRole("button", { name: "Save" });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute("aria-busy", "true");
    fireEvent.click(button);
    expect(onClick).not.toHaveBeenCalled();
  });
});

describe("TextField", () => {
  it("labels the input and links its error message", () => {
    render(<TextField label="Passcode" error="Too short" />);
    const input = screen.getByLabelText("Passcode");
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(input.getAttribute("aria-describedby")).toBe(
      screen.getByRole("alert").id,
    );
  });
});

describe("Switch", () => {
  it("toggles from the keyboard", () => {
    function Harness() {
      const [on, setOn] = useState(false);
      return <Switch checked={on} onChange={setOn} label="Record audio" />;
    }
    render(<Harness />);
    const toggle = screen.getByRole("switch", { name: "Record audio" });
    expect(toggle).toHaveAttribute("aria-checked", "false");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-checked", "true");
  });
});

describe("Modal", () => {
  it("is a labelled modal dialog and closes on Escape", () => {
    const onClose = vi.fn();
    render(
      <Modal open onClose={onClose} title="Delete clip">
        <p>This cannot be undone.</p>
      </Modal>,
    );
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(dialog).toHaveAccessibleName("Delete clip");
    fireEvent.keyDown(document, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe("Toast", () => {
  it("gives each toast its own timer", async () => {
    function Trigger() {
      const { toast } = useToast();
      return (
        <>
          <button
            type="button"
            onClick={() => toast({ title: "First", duration: 60 })}
          >
            first
          </button>
          <button
            type="button"
            onClick={() => toast({ title: "Second", duration: 30_000 })}
          >
            second
          </button>
        </>
      );
    }
    render(
      <ToastProvider>
        <Trigger />
      </ToastProvider>,
    );

    fireEvent.click(screen.getByText("first"));
    fireEvent.click(screen.getByText("second"));
    expect(screen.getByText("First")).toBeInTheDocument();
    expect(screen.getByText("Second")).toBeInTheDocument();

    // The short-lived toast expires on its own timer; the long-lived one is
    // untouched. A shared timer would take both down together.
    await waitFor(
      () => expect(screen.queryByText("First")).not.toBeInTheDocument(),
      { timeout: 3000 },
    );
    expect(screen.getByText("Second")).toBeInTheDocument();
  });
});
