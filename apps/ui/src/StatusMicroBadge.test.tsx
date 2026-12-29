import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { StatusMicroBadge, statusDotColor } from "./StatusMicroBadge";

afterEach(() => {
  vi.useRealTimers();
});

test("statusDotColor maps health tones and duplicate/neutral labels to mockup colors", () => {
  expect(statusDotColor("ready", "Ready")).toBe("#22c55e");
  expect(statusDotColor("processing", "Processing")).toBe("#3b82f6");
  expect(statusDotColor("failed", "Failed")).toBe("#ef4444");
  expect(statusDotColor("attention", "Needs attention")).toBe("#f97316");
  expect(statusDotColor("neutral", "Duplicate")).toBe("#f59e0b");
  expect(statusDotColor("neutral", "Quarantined")).toBe("#94a3b8");
  expect(statusDotColor("neutral", "Unidentifiable")).toBe("#94a3b8");
});

test("renders bottom-left micro pill with native title tooltip, dot color, and tap bubble without bubbling to card", () => {
  vi.useFakeTimers();
  const onCardClick = vi.fn();
  render(
    <div onClick={onCardClick}>
      <StatusMicroBadge label="Processing" tone="processing" />
    </div>,
  );

  const btn = screen.getByRole("button", { name: "Status: Processing" });
  expect(btn).toHaveAttribute("title", "Processing");
  expect(btn.className).toBe("status-micro");
  expect((btn.querySelector(".status-micro-dot") as HTMLElement).style.backgroundColor).toBeTruthy();
  expect(screen.queryByRole("status")).toBeNull();

  fireEvent.click(btn);
  expect(onCardClick).not.toHaveBeenCalled();
  expect(screen.getByRole("status")).toHaveTextContent("Processing");

  act(() => {
    vi.advanceTimersByTime(2500);
  });
  expect(screen.queryByRole("status")).toBeNull();
});

test("clicking again toggles bubble closed and Escape closes it", () => {
  render(<StatusMicroBadge label="Ready" tone="ready" />);
  const btn = screen.getByRole("button", { name: "Status: Ready" });
  fireEvent.click(btn);
  expect(screen.getByRole("status")).toBeInTheDocument();
  fireEvent.click(btn);
  expect(screen.queryByRole("status")).toBeNull();

  fireEvent.click(btn);
  fireEvent.keyDown(btn, { key: "Escape" });
  expect(screen.queryByRole("status")).toBeNull();
});
