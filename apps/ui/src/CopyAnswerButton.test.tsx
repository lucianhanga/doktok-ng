import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AnswerBlock } from "./ChatPanel";
import { CopyAnswerButton, copyTextToClipboard } from "./CopyAnswerButton";

const ORIG_EXEC = (document as unknown as { execCommand?: unknown }).execCommand;

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
  Object.defineProperty(document, "execCommand", { value: ORIG_EXEC, configurable: true, writable: true });
});

function mockExec(result: boolean) {
  const fn = vi.fn().mockReturnValue(result);
  Object.defineProperty(document, "execCommand", { value: fn, configurable: true, writable: true });
  return fn;
}

describe("copyTextToClipboard", () => {
  it("uses navigator.clipboard.writeText when available", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    expect(await copyTextToClipboard("hello")).toBe(true);
    expect(writeText).toHaveBeenCalledWith("hello");
  });

  it("falls back to execCommand('copy') when clipboard API is missing (plain HTTP)", async () => {
    Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
    const exec = mockExec(true);
    expect(await copyTextToClipboard("plain http answer")).toBe(true);
    expect(exec).toHaveBeenCalledWith("copy");
    expect(document.querySelector("textarea")).toBeNull();
  });

  it("falls back to execCommand when writeText rejects", async () => {
    const writeText = vi.fn().mockRejectedValue(new Error("denied"));
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const exec = mockExec(true);
    expect(await copyTextToClipboard("fallback")).toBe(true);
    expect(exec).toHaveBeenCalledWith("copy");
  });
});

describe("CopyAnswerButton & AnswerBlock", () => {
  function makeTurn(overrides: Record<string, unknown> = {}) {
    return {
      question: "Q",
      reasoning: "",
      steps: [],
      answer: "Abfahrt um **14:20** Uhr.",
      citations: [],
      memories: [],
      savedMemories: [],
      rewrittenQuery: null,
      filters: null,
      grounded: true,
      streaming: false,
      ranking: [],
      metrics: null,
      stopped: false,
      ...overrides,
    };
  }

  it("shows Copy under a completed answer and flips to Copied after click in both modes", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    const { rerender } = render(<AnswerBlock turn={makeTurn()} mode="simple" />);

    const btn = screen.getByRole("button", { name: "Copy answer" });
    expect(btn.textContent).toContain("Copy");
    fireEvent.click(btn);
    await waitFor(() => expect(screen.getByRole("button", { name: "Copy answer" }).textContent).toContain("Copied"));
    expect(writeText).toHaveBeenCalledWith("Abfahrt um **14:20** Uhr.");

    rerender(<AnswerBlock turn={makeTurn()} mode="advanced" />);
    expect(screen.getByRole("button", { name: "Copy answer" })).toBeInTheDocument();
  });

  it("hides Copy button while streaming or on failed turn", () => {
    render(<AnswerBlock turn={makeTurn({ streaming: true })} mode="simple" />);
    expect(screen.queryByRole("button", { name: "Copy answer" })).toBeNull();
  });

  it("shows Copy failed feedback when both methods fail", async () => {
    Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
    mockExec(false);
    render(<CopyAnswerButton text="x" />);
    fireEvent.click(screen.getByRole("button", { name: "Copy answer" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Copy answer" }).textContent).toContain("Copy failed"));
  });
});
