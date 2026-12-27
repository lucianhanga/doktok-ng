import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { useState } from "react";
import { ActionToast } from "./ActionToast";

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

function Host({ initialMsg = "United 3 variants.", durationMs = 5000, pauseOnHover = true, showClose = true, showDrain = true, onAction }: {
  initialMsg?: string;
  durationMs?: number;
  pauseOnHover?: boolean;
  showClose?: boolean;
  showDrain?: boolean;
  onAction?: () => Promise<void>;
}) {
  const [open, setOpen] = useState(true);
  const [msg, setMsg] = useState(initialMsg);
  return (
    <>
      <button type="button" onClick={() => setMsg("New merge done.")}>Replace message</button>
      <ActionToast
        open={open}
        message={msg}
        actionLabel={onAction ? "Undo" : null}
        onAction={onAction}
        onClose={() => setOpen(false)}
        durationMs={durationMs}
        pauseOnHover={pauseOnHover}
        showClose={showClose}
        showDrain={showDrain}
        ariaLabel="Merge result"
        closeLabel="Dismiss merge result"
      />
    </>
  );
}

test("auto-dismisses exactly after 5 seconds by default and shows pure drain line", () => {
  render(<Host />);
  const status = screen.getByRole("status", { name: "Merge result" });
  expect(status).toHaveTextContent("United 3 variants.");
  const drain = screen.getByTestId("action-toast-drain");
  expect(drain).toHaveTextContent("");

  act(() => { vi.advanceTimersByTime(4999); });
  expect(screen.queryByRole("status")).not.toBeNull();

  act(() => { vi.advanceTimersByTime(100); });
  expect(screen.queryByRole("status")).toBeNull();
});

test("drain width shrinks over time and timer pauses on hover then resumes on leave", () => {
  render(<Host />);
  const drain = screen.getByTestId("action-toast-drain");
  const box = screen.getByRole("status");

  act(() => { vi.advanceTimersByTime(2000); });
  expect(parseFloat(drain.style.width)).toBeLessThanOrEqual(61);
  expect(parseFloat(drain.style.width)).toBeGreaterThan(55);

  fireEvent.mouseEnter(box);
  act(() => { vi.advanceTimersByTime(4000); });
  expect(screen.queryByRole("status")).not.toBeNull(); // paused at ~3s left
  expect(parseFloat(drain.style.width)).toBeGreaterThan(55);

  fireEvent.mouseLeave(box);
  act(() => { vi.advanceTimersByTime(3200); });
  expect(screen.queryByRole("status")).toBeNull();
});

test("pauseOnHover=false ignores hover for timer", () => {
  render(<Host pauseOnHover={false} />);
  fireEvent.mouseEnter(screen.getByRole("status"));
  act(() => { vi.advanceTimersByTime(5200); });
  expect(screen.queryByRole("status")).toBeNull();
});

test("focus inside keeps paused while moving between inner buttons does not unpause", () => {
  const onAction = vi.fn().mockResolvedValue(undefined);
  render(<Host onAction={onAction} />);
  const undoBtn = screen.getByRole("button", { name: "Undo" });
  const closeBtn = screen.getByRole("button", { name: "Dismiss merge result" });

  fireEvent.focus(undoBtn);
  act(() => { vi.advanceTimersByTime(4000); });
  fireEvent.focusIn(undoBtn);
  fireEvent.blur(undoBtn, { relatedTarget: closeBtn });
  act(() => { vi.advanceTimersByTime(3000); });
  expect(screen.getByRole("status")).toBeInTheDocument();

  // Timer was still paused (full 5s remaining). Moving focus outside resumes it.
  fireEvent.blur(closeBtn, { relatedTarget: document.body });
  act(() => { vi.advanceTimersByTime(4950); });
  expect(screen.getByRole("status")).toBeInTheDocument();
  act(() => { vi.advanceTimersByTime(100); });
  expect(screen.queryByRole("status")).toBeNull();
});

test("changing message resets lifetime back to full 5 seconds", () => {
  render(<Host />);
  act(() => { vi.advanceTimersByTime(4500); });
  fireEvent.click(screen.getByRole("button", { name: "Replace message" }));
  expect(screen.getByRole("status")).toHaveTextContent("New merge done.");
  act(() => { vi.advanceTimersByTime(4900); });
  expect(screen.queryByRole("status")).not.toBeNull();
  act(() => { vi.advanceTimersByTime(200); });
  expect(screen.queryByRole("status")).toBeNull();
});

test("async action shows busy label, pauses timer and closes on success; close button hides immediately", async () => {
  let resolveAction!: () => void;
  const onAction = vi.fn(() => new Promise<void>((r) => { resolveAction = r; }));
  render(<Host onAction={onAction} />);

  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect(screen.getByRole("button", { name: "Undoing…" })).toBeDisabled();
  act(() => { vi.advanceTimersByTime(8000); });
  expect(screen.getByRole("status")).toBeInTheDocument(); // busy holds toast open past 5s

  await act(async () => { resolveAction(); await Promise.resolve(); });
  expect(screen.queryByRole("status")).toBeNull();

  render(<Host />);
  fireEvent.click(screen.getByRole("button", { name: "Dismiss merge result" }));
  expect(screen.queryByRole("status")).toBeNull();
});

test("keeps toast open when action rejects so user can retry", async () => {
  const onAction = vi.fn().mockRejectedValue(new Error("boom"));
  render(<Host onAction={onAction} />);
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  await act(async () => { await Promise.resolve(); });
  expect(screen.getByRole("status")).toBeInTheDocument();
});

test("supports no action button and hidden close/drain options", () => {
  render(<Host showClose={false} showDrain={false} />);
  expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Dismiss merge result" })).toBeNull();
  expect(screen.queryByTestId("action-toast-drain")).toBeNull();
  expect(screen.getByRole("status")).toHaveTextContent("United 3 variants.");
});
