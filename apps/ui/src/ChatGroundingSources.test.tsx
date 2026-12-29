import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";

import { AnswerBlock } from "./ChatPanel";
import type { Citation } from "./api";

const cite: Citation = {
  index: 12,
  document_id: "doc-train",
  chunk_id: "doc-train-c1",
  original_filename: "ticket.pdf",
  title: "BahnTicket",
  snippet: "München Hbf ab 14:20 · Heidelberg an 17:16",
  page_start: 1,
  page_end: 1,
  cited: true,
};

function baseTurn(overrides: Record<string, unknown> = {}) {
  return {
    question: "Daniellas Abfahrtszeit in Heidelberg",
    reasoning: "",
    steps: [],
    answer: "Abfahrt um 14:20 Uhr [12].",
    citations: [cite],
    memories: [],
    savedMemories: [],
    rewrittenQuery: null,
    filters: null,
    grounded: false,
    streaming: false,
    ranking: [],
    metrics: null,
    stopped: false,
    ...overrides,
  };
}

test("answer with citations never shows 'not grounded / no supporting sources' banner even when judge grounded=false (#1266)", () => {
  render(<AnswerBlock turn={baseTurn()} mode="simple" />);
  expect(screen.queryByText(/isn't grounded in your documents/i)).toBeNull();
});

test("genuinely source-less ungrounded refusal still shows the ungrounded notice", () => {
  render(<AnswerBlock turn={baseTurn({ citations: [], answer: "Ich konnte keine Belege finden." })} mode="simple" />);
  expect(screen.getByText(/isn't grounded in your documents/i)).toBeInTheDocument();
});
