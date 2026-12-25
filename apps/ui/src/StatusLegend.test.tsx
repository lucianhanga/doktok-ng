import { fireEvent, render, screen } from "@testing-library/react";
import { expect, test } from "vitest";

import { StatusLegend } from "./StatusLegend";

test("the legend is collapsed until the (?) button is clicked", () => {
  render(<StatusLegend />);
  const toggle = screen.getByRole("button", { name: /explain status colors/i });
  expect(toggle).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByText("Queued / waiting")).not.toBeInTheDocument();
  fireEvent.click(toggle);
  expect(toggle).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByText("Processing")).toBeInTheDocument();
  expect(screen.getByText("Queued / waiting")).toBeInTheDocument();
  expect(screen.getByText("Failed")).toBeInTheDocument();
  expect(screen.getByText("Needs attention")).toBeInTheDocument();
  expect(screen.getByText("Done")).toBeInTheDocument();
  fireEvent.click(toggle);
  expect(screen.queryByText("Queued / waiting")).not.toBeInTheDocument();
});

test("the legend explains stage hues and stage bar states (no blue->green gradient)", () => {
  const { container } = render(<StatusLegend />);
  fireEvent.click(screen.getByRole("button", { name: /explain status colors/i }));
  expect(container.querySelectorAll(".status-legend-stage-chip").length).toBe(10);
  expect(screen.getByText("Done / running")).toBeInTheDocument();
  expect(screen.getByText("Not reached yet")).toBeInTheDocument();
  expect(screen.getByText("Failed stage")).toBeInTheDocument();
  expect(screen.queryByText(/blue → green/)).toBeNull();
  expect(screen.queryByText("Stage progress")).toBeNull();
});
