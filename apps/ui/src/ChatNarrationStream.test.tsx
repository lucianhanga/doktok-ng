import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import type { TraceStep } from "./api";
import { ChatNarrationStream, formatStepMs } from "./ChatNarrationStream";
import { narrationFromStored } from "./chatNarration";

afterEach(() => {
  vi.useRealTimers();
});

const liveSteps: TraceStep[] = [
  { id: "s1", kind: "plan", label: "Planning sources", status: "done", duration_ms: 800, input_tokens: 2000, output_tokens: 300, input_summary: "question context", output_summary: "chose hybrid search", role: "planner" },
  { id: "s2", kind: "retrieve", label: "Searching your documents", status: "done", duration_ms: 600, hit_count: 24, input_summary: "q = rent" },
  { id: "s3", kind: "draft", label: "Drafting answer", status: "running", at: new Date(Date.now() - 1200).toISOString(), input_summary: "6 passages", role: "researcher" },
];

test("formatStepMs formats sub-10s with one decimal and >=10s as whole seconds", () => {
  expect(formatStepMs(800)).toBe("0.8s");
  expect(formatStepMs(12300)).toBe("12s");
});

test("while streaming shows running step live text, ticking timer, and Advanced tokens only", () => {
  vi.useFakeTimers();
  const startAt = new Date(Date.now() - 1200).toISOString();
  const steps = liveSteps.map((s) => (s.id === "s3" ? { ...s, at: startAt } : s));
  const segs = narrationFromStored(steps, "");
  const { rerender } = render(
    <ChatNarrationStream
      steps={steps}
      segments={segs}
      streaming
      mode="advanced"
      liveTextById={{ s3: "Partial draft text" }}
      reasoningFallback="thinking text"
      showReasoning
    />,
  );

  expect(screen.getByText("Partial draft text")).toBeInTheDocument();
  expect(screen.getByText("0.6s")).toBeInTheDocument(); // retrieve duration
  expect(screen.getByText(/24 hits/)).toBeInTheDocument();
  expect(within(screen.getByTestId("chat-narration")).getByText(/↑\s*2\.0k/)).toBeInTheDocument();
  expect(screen.getByText(/Planning sources/)).toBeInTheDocument();

  // Advance fake clock by 2s: running timer ticks up.
  const before = screen.getByTestId("running-elapsed").textContent;
  act(() => {
    vi.advanceTimersByTime(2000);
  });
  const after = screen.getByTestId("running-elapsed").textContent;
  expect(after).not.toBe(before);

  rerender(
    <ChatNarrationStream
      steps={steps}
      segments={segs}
      streaming
      mode="simple"
      liveTextById={{ s3: "Partial draft text" }}
    />,
  );
  expect(screen.queryByText(/↑\s*2\.0k/)).toBeNull();
});

test("auto-collapses on completion to summary bar, reopens on click, and expands step I/O details", () => {
  const steps: TraceStep[] = [
    { ...liveSteps[0], tokens_estimated: true },
    { ...liveSteps[1] },
  ];
  const segs = narrationFromStored(steps, "some reasoning text");
  render(
    <ChatNarrationStream
      steps={steps}
      segments={segs}
      streaming={false}
      mode="advanced"
      reasoningFallback="some reasoning text"
      rewrittenQuery="office rent"
    />,
  );

  const summary = screen.getByTestId("l2-summary");
  expect(summary).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByText("Planning sources")).toBeNull();
  expect(screen.queryByText("some reasoning text")).toBeNull();
  expect(summary.textContent).toMatch(/↑/);

  fireEvent.click(summary);
  expect(summary).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByText("Planning sources")).toBeInTheDocument();
  expect(screen.getByText("some reasoning text")).toBeInTheDocument();
  expect(within(screen.getByTestId("chat-narration")).getByText(/~.*↑/)).toBeInTheDocument(); // estimated marker present
  expect(screen.getByText("searched for: office rent")).toBeInTheDocument();

  const rowBtn = screen.getByRole("button", { name: /Planning sources/ });
  expect(rowBtn).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(rowBtn);
  expect(rowBtn).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByText(/question context/)).toBeInTheDocument();
  expect(screen.getByText(/chose hybrid search/)).toBeInTheDocument();
});

test("legacy steps without duration/tokens never render NaN and show duration dash", () => {
  const legacy: TraceStep[] = [
    { kind: "compose", label: "Old step", detail: "legacy detail" },
  ];
  const { container } = render(<ChatNarrationStream steps={legacy} streaming={false} mode="simple" />);
  fireEvent.click(screen.getByTestId("l2-summary"));
  expect(screen.getByText("Old step")).toBeInTheDocument();
  expect(container.textContent).not.toContain("NaN");
});
