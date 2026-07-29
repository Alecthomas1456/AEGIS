import { fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { Shell } from "./Shell";
import { ROUTES, type RouteId } from "./routes";

function Harness() {
  const [active, setActive] = useState<RouteId>("dashboard");
  return (
    <Shell
      active={active}
      onNavigate={setActive}
      mode="Home"
      connection="online"
    >
      <p>Page body</p>
    </Shell>
  );
}

describe("Shell", () => {
  it("renders every route in the primary nav", () => {
    render(<Harness />);
    const [primaryNav] = screen.getAllByRole("navigation", { name: "Primary" });
    for (const route of ROUTES) {
      expect(
        within(primaryNav).getByRole("button", { name: route.label }),
      ).toBeInTheDocument();
    }
  });

  it("marks only the active route with aria-current", () => {
    render(<Harness />);
    const [primaryNav] = screen.getAllByRole("navigation", { name: "Primary" });
    const current = within(primaryNav)
      .getAllByRole("button")
      .filter((el) => el.getAttribute("aria-current") === "page");
    expect(current).toHaveLength(1);
    expect(current[0]).toHaveTextContent("Dashboard");
  });

  it("navigates when a nav item is clicked", () => {
    render(<Harness />);
    const [primaryNav] = screen.getAllByRole("navigation", { name: "Primary" });
    fireEvent.click(within(primaryNav).getByRole("button", { name: "People" }));
    expect(
      within(primaryNav).getByRole("button", { name: "People" }),
    ).toHaveAttribute("aria-current", "page");
  });

  it("does not repeat the route name as a page heading", () => {
    // The nav already says where you are. Echoing it as an <h1> under the
    // header was pure duplication and pushed the actual content down.
    render(<Harness />);
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
  });

  it("reports the connection state to assistive tech", () => {
    render(<Harness />);
    expect(
      screen.getByLabelText("Backend connection: Connected"),
    ).toBeInTheDocument();
  });
});
