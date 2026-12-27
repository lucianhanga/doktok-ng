import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, test } from "vitest";
import { ChatSpineLadder, stepSourceBadges } from "./ChatSpineLadder";
import type { TraceStep } from "./api";

afterEach(cleanup);

const STEPS: TraceStep[] = [
  { id: "s1", kind: "understand", label: "Understand, correct & translate", detail: "Search terms: Einbürgerung", status: "done", duration_ms: 800 },
  { id: "s2", kind: "recall", label: "Check memory for a direct answer", detail: "Memory text: preferred exact dates", status: "done", duration_ms: 1100 },
  { id: "s3", kind: "retrieve", label: "Gather Fast sources (index + KAG)", detail: "Index terms: Einbürgerung\nKAG: Viviana —[CITIZEN_OF]→ DE\nIndex hit: doc.pdf", status: "done", duration_ms: 600 },
  { id: "s4", kind: "draft", label: "Try answer & self-check", detail: "Drafting from 8 Fast passages and 2 memories…", status: "done", duration_ms: 2400 },
  { id: "s5", kind: "draft", label: "Add Deep / RAG sources & try again", detail: "RAG pool: 48 candidates\nRAG doc: urkunde.pdf", status: "done", duration_ms: 3100 },
  { id: "s6", kind: "tool", label: "Agentic investigation (tools · web · judge)", detail: "Calling tools, internet cross-checks…", status: "done", duration_ms: 4500 },
];

describe("stepSourceBadges", () => {
  test("maps cascade steps to expected badge kinds without false positives on draft", () => {
    expect(stepSourceBadges(STEPS[0])).toEqual([]);
    expect(stepSourceBadges(STEPS[1])).toEqual(["memory"]);
    expect(stepSourceBadges(STEPS[2])).toEqual(["index", "kag"]);
    expect(stepSourceBadges(STEPS[3])).toEqual([]);
    expect(stepSourceBadges(STEPS[4])).toEqual(["rag"]);
    expect(stepSourceBadges(STEPS[5])).toEqual(["tools", "web"]);
  });

  test("covers quick/deep/structured-query labels and agent tool kinds", () => {
    expect(stepSourceBadges({ kind: "retrieve", label: "Searching documents, graph and memory", detail: "12 passages, 3 relations" })).toEqual(["kag", "rag"]);
    expect(stepSourceBadges({ kind: "graph", label: "Looking up the knowledge graph" })).toEqual(["kag"]);
    expect(stepSourceBadges({ kind: "step", label: "Exact document query (SQL)" })).toEqual(["tools"]);
    expect(stepSourceBadges({ kind: "count", label: "Counting matching documents" })).toEqual(["tools"]);
  });
});

describe("ChatSpineLadder", () => {
  test("steps are collapsed by default, stay collapsed during streaming, and expand on click", () => {
    const { rerender } = render(<ChatSpineLadder steps={STEPS} streaming={false} />);
    const ladder = screen.getByTestId("chat-spine-ladder");
    const toggles = within(ladder).getAllByRole("button", { expanded: false });
    expect(toggles).toHaveLength(STEPS.length);
    expect(within(ladder).queryByText(/Memory text:/)).toBeNull();
    expect(within(ladder).queryByText(/KAG: Viviana/)).toBeNull();

    // Badges visible on collapsed rows
    expect(within(ladder).getByText("Memory")).toBeInTheDocument();
    expect(within(ladder).getByText("Index")).toBeInTheDocument();
    expect(within(ladder).getByText("KAG")).toBeInTheDocument();
    expect(within(ladder).getByText("RAG")).toBeInTheDocument();
    expect(within(ladder).getByText("Tools")).toBeInTheDocument();
    expect(within(ladder).getByText("Web")).toBeInTheDocument();

    // Manual expand one row
    fireEvent.click(toggles[2]);
    expect(within(ladder).getByText(/KAG: Viviana/)).toBeInTheDocument();

    // Streaming=true re-render must NOT force collapsed rows open or close manually opened ones
    rerender(<ChatSpineLadder steps={STEPS} streaming={true} />);
    expect(toggles[2].getAttribute("aria-expanded")).toBe("true");
    expect(toggles[0].getAttribute("aria-expanded")).toBe("false");
  });
});
