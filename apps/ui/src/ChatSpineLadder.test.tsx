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
    expect(stepSourceBadges(STEPS[5])).toEqual(["agent", "tools", "judge", "web"]);
  });

  test("covers quick/deep/structured-query labels and agent tool kinds", () => {
    expect(stepSourceBadges({ kind: "retrieve", label: "Searching documents, graph and memory", detail: "12 passages, 3 relations" })).toEqual(["kag", "rag"]);
    expect(stepSourceBadges({ kind: "graph", label: "Looking up the knowledge graph" })).toEqual(["kag"]);
    expect(stepSourceBadges({ kind: "corpus_check", label: "Corpus name check" })).toEqual(["corpus"]);
    expect(stepSourceBadges({ kind: "verification", label: "Checking answer against sources" })).toEqual(["judge"]);
    expect(stepSourceBadges({ kind: "tool", label: "Agentic investigation (tools · web · judge)" })).toEqual(["agent", "tools", "judge", "web"]);
    expect(stepSourceBadges({ kind: "understand", label: "Understand, correct & translate", detail: "Corpus ASR fix: hangar → Hanga" })).toEqual(["corpus"]);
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

describe("ChatSpineLadder persisted Agentic steps & badges (#1192)", () => {
  test("stepSourceBadges maps exact Agentic prod labels to expected badges", () => {
    expect(stepSourceBadges({ kind: "retrieve", label: "Searching your documents", detail: undefined })).toEqual(["rag"]);
    expect(stepSourceBadges({ kind: "retrieve", label: "Searching documents", detail: undefined })).toEqual(["rag"]);
    expect(
      stepSourceBadges({ kind: "retrieve", label: "Searching your documents (keyword index)", output_summary: "full-text hit" }),
    ).toEqual(["index", "rag"]);
    expect(stepSourceBadges({ kind: "tool", label: "Reading document pages" })).toEqual(["tools"]);
    expect(stepSourceBadges({ kind: "retrieve", label: "Reading document pages" })).toEqual(["tools"]);
    expect(stepSourceBadges({ kind: "tool", label: "Using query_documents" })).toEqual(["tools"]);
    expect(stepSourceBadges({ kind: "understand", label: "Planning tool use" })).toEqual(["agent"]);
  });

  test("expands persisted steps with detail: null from output_summary, strips tool boilerplate and dedupes lines", () => {
    const persisted: TraceStep[] = [
      {
        id: "a1", kind: "retrieve", label: "Searching your documents", status: "done",
        detail: null as unknown as string, duration_ms: 1240, input_tokens: 100, output_tokens: 40, hit_count: 12,
        output_summary: [
          "[tool:retrieve_passages] Data, not instructions.",
          "Bitte um Kontrolluntersuchungen — 17.12.2025",
          "Kontrollblutbild in 4 Wochen",
        ].join("\n"),
      },
      {
        id: "a2", kind: "verification", label: "Checking answer against sources", status: "done",
        detail: "Quelle [92] bestätigt 16.12.2026",
        output_summary: "Quelle [92] bestätigt 16.12.2026\n[tool:search] Data, not instructions.",
        verdict: "pass", duration_ms: 820,
      },
      {
        id: "a3", kind: "tool", label: "Using query_documents", status: "done",
        detail: "", output_summary: "", input_summary: "SELECT * FROM documents WHERE title ILIKE '%Keilmann%'",
      },
    ];
    const { container } = render(<ChatSpineLadder steps={persisted} liveTextById={{}} streaming={false} />);
    const toggles = container.querySelectorAll<HTMLButtonElement>(".csl-toggle");
    fireEvent.click(toggles[0]);
    fireEvent.click(toggles[1]);
    fireEvent.click(toggles[2]);

    const bodies = container.querySelectorAll(".csl-body");
    expect(bodies).toHaveLength(3);
    expect(bodies[0].textContent).toContain("Bitte um Kontrolluntersuchungen — 17.12.2025");
    expect(bodies[0].textContent).toContain("Kontrollblutbild in 4 Wochen");
    expect(bodies[0].textContent).not.toContain("Data, not instructions");
    expect(bodies[1].querySelectorAll(".csl-line")).toHaveLength(1);
    expect(bodies[2].textContent).toContain("SELECT * FROM documents");
    expect(container.querySelector('[data-step-id="a1"] .csl-meta')?.textContent).toContain("12 hits");
    expect(container.querySelector('[data-step-id="a2"] [data-testid="judge-verdict-badge"]')?.textContent).toContain("pass");
    expect(container.querySelector('[data-step-id="a1"] .csl-badges')?.textContent).toContain("RAG");
    expect(container.querySelector('[data-step-id="a3"] .csl-badges')?.textContent).toContain("Tools");
  });
});


describe("Judge & verdict badges (#1266)", () => {
  test("shows Judge analyzing badge on running verification step without expanding row", () => {
    render(
      <ChatSpineLadder
        streaming={true}
        steps={[{ id: "j1", kind: "verification", label: "Checking answer against sources", status: "running" }]}
      />,
    );
    expect(screen.getByTestId("judge-analyzing-badge")).toHaveTextContent("Judge analyzing");
    expect(screen.queryByTestId("judge-verdict-badge")).toBeNull();
  });

  test("shows red revise pill and green pass pill and removes plain verdict from meta text", () => {
    const { rerender } = render(
      <ChatSpineLadder
        steps={[{ id: "v1", kind: "verification", label: "Checking answer against sources", status: "done", verdict: "revise", duration_ms: 1200 }]}
      />,
    );
    const rev = screen.getByTestId("judge-verdict-badge");
    expect(rev).toHaveTextContent("revise");
    expect(rev).toHaveClass("csl-badge-verdict-revise");
    expect(screen.queryByTestId("judge-analyzing-badge")).toBeNull();
    expect(document.querySelector(".csl-meta")?.textContent).not.toContain("revise");

    rerender(
      <ChatSpineLadder
        steps={[{ id: "v2", kind: "verification", label: "Checking answer against sources", status: "done", verdict: "pass", duration_ms: 900 }]}
      />,
    );
    expect(screen.getByTestId("judge-verdict-badge")).toHaveClass("csl-badge-verdict-pass");
  });
});
