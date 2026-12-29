import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ConversationalSearchPanel } from "./ConversationalSearchPanel";
import type { SearchGroup } from "./searchAst";
import {
  postSearchQuery,
  postSearchRefine,
  type SearchQueryResponse,
} from "./searchQueryApi";
import { fetchMyHistory } from "./historyApi";
import type { SpeechResultEventLike, SpeechResultLike } from "./speechRecognition";

vi.mock("./searchQueryApi", () => ({
  postSearchQuery: vi.fn(),
  postSearchRefine: vi.fn(),
}));

vi.mock("./historyApi", async (importOriginal) => {
  const orig = await importOriginal<typeof import("./historyApi")>();
  return { ...orig, fetchMyHistory: vi.fn() };
});

const mockQuery = vi.mocked(postSearchQuery);
const mockRefine = vi.mocked(postSearchRefine);
const mockHistory = vi.mocked(fetchMyHistory);

const DOC1: SearchQueryResponse["items"][number] = {
  document_id: "doc-1",
  title: "KFZ-Versicherung Lucian 2026",
  original_filename: "0006901.pdf",
  document_date: "2026-04-18",
  ingested_at: "2026-04-20T10:00:00Z",
  summary: "Haftpflicht KFZ Police von Lucian",
  tags: ["Versicherung"],
  entities: ["Allianz"],
  matched_fields: ["title", "tag"],
};

function lucianAst(): SearchGroup {
  return {
    kind: "group",
    id: "root",
    combinator: "and",
    not: false,
    children: [
      { kind: "rule", id: "r1", field: "title", operator: "contains", value: "Lucian" },
      {
        kind: "group",
        id: "g1",
        combinator: "or",
        not: false,
        children: [
          { kind: "rule", id: "r2", field: "any", operator: "contains", value: "KFZ" },
          { kind: "rule", id: "r3", field: "any", operator: "contains", value: "PKW" },
        ],
      },
    ],
  };
}

function okQuery(items = [DOC1], total = items.length): SearchQueryResponse {
  return { items, total, elapsed_ms: 11 };
}

class FakeSpeechRecognition {
  static instances: FakeSpeechRecognition[] = [];
  lang = "";
  continuous = false;
  interimResults = false;
  maxAlternatives = 1;
  onstart: (() => void) | null = null;
  onend: (() => void) | null = null;
  onresult: ((e: SpeechResultEventLike) => void) | null = null;
  onerror: ((e: { error: string }) => void) | null = null;

  constructor() {
    FakeSpeechRecognition.instances.push(this);
  }
  start() {
    this.onstart?.();
  }
  stop() {
    this.onend?.();
  }
  abort() {
    this.onend?.();
  }
  emitTranscript(text: string, isFinal = false) {
    const results = [
      { isFinal, length: 1, 0: { transcript: text } },
    ] as unknown as SpeechResultLike[];
    this.onresult?.({ resultIndex: 0, results: results as ArrayLike<SpeechResultLike> });
  }
}

beforeEach(() => {
  mockQuery.mockReset();
  mockRefine.mockReset();
  mockHistory.mockReset();
  mockQuery.mockResolvedValue(okQuery());
  mockHistory.mockResolvedValue({ searches: [], recent_documents: [], recent_threads: [] });
  FakeSpeechRecognition.instances = [];
});

afterEach(() => {
  vi.useRealTimers();
  delete (window as unknown as Record<string, unknown>).SpeechRecognition;
  vi.unstubAllGlobals();
});

async function loadPreset(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: /Tag & date ranges/ }));
  await waitFor(() => expect(mockQuery).toHaveBeenCalled());
  await screen.findByText((_, el) => Boolean(el?.classList.contains("cs-doc-title") && el.textContent === "KFZ-Versicherung Lucian 2026"));
}

describe("ConversationalSearchPanel", () => {
  it("preset click runs query with record:true, renders V2 flow brackets/chips, and opens docs", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    const { container } = render(
      <ConversationalSearchPanel mode="simple" onOpenDocument={onOpen} />,
    );

    expect(screen.queryByText("JSON AST")).toBeNull();
    expect(screen.queryByRole("button", { name: /Regex in entities/ })).toBeNull();

    await user.click(screen.getByRole("button", { name: /Tag & date ranges/ }));
    await screen.findByText((_, el) => Boolean(el?.classList.contains("cs-doc-title") && el.textContent === "KFZ-Versicherung Lucian 2026"));

    expect(mockQuery).toHaveBeenCalledTimes(1);
    const [sentAst, sentOpts] = mockQuery.mock.calls[0];
    expect(sentOpts?.record).toBe(true);
    expect(sentAst.children.length).toBe(2);
    expect(container.querySelector(".cs-v2-flow")).not.toBeNull();
    expect(container.querySelector(".cs-leaf-chip")).not.toBeNull();
    expect(screen.getByText("has tag")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Versicherung" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /KFZ-Versicherung Lucian 2026/ }));
    expect(onOpen).toHaveBeenCalledWith("doc-1");
  });

  it("recent history chips restore boolean AST directly and plain queries as any-contains", async () => {
    mockHistory.mockResolvedValueOnce({
      searches: [
        {
          id: "h-bool",
          query: 'title:"Lucian"',
          filters: { kind: "boolean_query", ast: lucianAst() },
          result_count: 1,
          created_at: "2026-12-01T00:00:00Z",
        },
        {
          id: "h-plain",
          query: "Versicherung",
          filters: {},
          result_count: 2,
          created_at: "2026-12-02T00:00:00Z",
        },
      ],
      recent_documents: [],
      recent_threads: [],
    });
    const user = userEvent.setup();
    render(<ConversationalSearchPanel mode="simple" />);

    const boolChip = await screen.findByRole("button", { name: 'title:"Lucian"' });
    await user.click(boolChip);
    await waitFor(() => expect(mockQuery).toHaveBeenCalledTimes(1));
    expect(mockQuery.mock.calls[0][1]?.record).toBe(false);
    expect((mockQuery.mock.calls[0][0] as SearchGroup).children).toHaveLength(2);

    await user.click(screen.getByRole("button", { name: "Reset" }));
    const plainChip = await screen.findByRole("button", { name: "Versicherung" });
    await user.click(plainChip);
    await waitFor(() => expect(mockQuery).toHaveBeenCalledTimes(2));
    const secondAst = mockQuery.mock.calls[1][0] as SearchGroup;
    expect(secondAst.children[0]).toMatchObject({ field: "any", value: "Versicherung" });
    expect(mockRefine).not.toHaveBeenCalled();
  });

  it("local chip × removal refetches with record:false, 0 LLM calls, and Undo restores chip", async () => {
    const user = userEvent.setup();
    const { container } = render(<ConversationalSearchPanel mode="simple" />);
    await loadPreset(user);
    mockQuery.mockClear();

    await user.click(screen.getByRole("button", { name: /Remove condition Versicherung/ }));
    await waitFor(() => expect(mockQuery).toHaveBeenCalledTimes(1));
    expect(mockQuery.mock.calls[0][1]?.record).toBe(false);
    const afterRemove = mockQuery.mock.calls[0][0] as SearchGroup;
    expect(afterRemove.children.some((c) => c.id === "t1")).toBe(false);
    expect(mockRefine).not.toHaveBeenCalled();

    expect(await screen.findByText("Condition removed")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() => expect(mockQuery).toHaveBeenCalledTimes(2));
    const restored = mockQuery.mock.calls[1][0] as SearchGroup;
    expect(restored.children[0].id).toBe("t1"); // restored at original index 0
    expect(mockRefine).not.toHaveBeenCalled();
    expect(container.querySelectorAll(".cs-leaf-chip")).toHaveLength(2);
  });

  it("NOT pill, group combinator badge, and inline AND/OR connectors toggle locally without LLM", async () => {
    const user = userEvent.setup();
    render(<ConversationalSearchPanel mode="simple" />);
    await loadPreset(user);
    mockQuery.mockClear();

    // Root NOT pill (aria-pressed false initially)
    const rootNot = screen.getByRole("button", { name: "Toggle NOT on group (off)" });
    await user.click(rootNot);
    await waitFor(() => expect(mockQuery).toHaveBeenCalledTimes(1));
    expect((mockQuery.mock.calls[0][0] as SearchGroup).not).toBe(true);

    mockQuery.mockClear();
    const combBadge = screen.getByRole("button", { name: "Combinator AND, click to toggle" });
    await user.click(combBadge);
    await waitFor(() => expect(mockQuery).toHaveBeenCalledTimes(1));
    expect((mockQuery.mock.calls[0][0] as SearchGroup).combinator).toBe("or");

    mockQuery.mockClear();
    // Inline connector between the two root children says OR now -> toggles back to AND.
    const conn = screen.getByRole("button", { name: /Toggle connector OR/ });
    await user.click(conn);
    await waitFor(() => expect(mockQuery).toHaveBeenCalledTimes(1));
    expect((mockQuery.mock.calls[0][0] as SearchGroup).combinator).toBe("and");
    expect(mockRefine).not.toHaveBeenCalled();
  });

  it("inline value click → Enter commits locally, Escape cancels without refetch", async () => {
    const user = userEvent.setup();
    render(<ConversationalSearchPanel mode="simple" />);
    await loadPreset(user);
    mockQuery.mockClear();

    await user.click(screen.getByRole("button", { name: "Versicherung" }));
    const input = await screen.findByLabelText("Edit value");
    await waitFor(() => expect(input).toHaveFocus());
    fireEvent.change(input, { target: { value: "Mobilität" } });
    fireEvent.keyDown(input, { key: "Enter" });

    await waitFor(() => expect(mockQuery).toHaveBeenCalledTimes(1));
    const updated = mockQuery.mock.calls[0][0] as SearchGroup;
    expect(updated.children[0]).toMatchObject({ value: "Mobilität", id: "t1" });
    expect(mockQuery.mock.calls[0][1]?.record).toBe(false);
    expect(mockRefine).not.toHaveBeenCalled();

    await user.click(await screen.findByRole("button", { name: "Mobilität" }));
    const input2 = await screen.findByLabelText("Edit value");
    fireEvent.change(input2, { target: { value: "ShouldNotStick" } });
    fireEvent.keyDown(input2, { key: "Escape" });
    await waitFor(() => expect(screen.queryByLabelText("Edit value")).toBeNull());
    expect(mockQuery).toHaveBeenCalledTimes(1);
    expect(mockRefine).not.toHaveBeenCalled();
  });

  it("text + Enter calls refine once, queries returned AST with record:true, highlights new chip", async () => {
    const nextAst: SearchGroup = {
      ...lucianAst(),
      children: [
        ...lucianAst().children,
        { kind: "rule", id: "u9", field: "title", operator: "contains", value: "daniel" },
      ],
    };
    mockRefine.mockResolvedValueOnce({
      ast: nextAst,
      applied_summary: "Added NOT (daniel)",
      no_change: false,
    });
    const { container } = render(<ConversationalSearchPanel mode="simple" />);

    const input = screen.getByLabelText("Search refinement input");
    fireEvent.change(input, { target: { value: "but does not contain daniel" } });
    fireEvent.keyDown(input, { key: "Enter" });

    await screen.findByText("Added NOT (daniel)");
    expect(mockRefine).toHaveBeenCalledTimes(1);
    expect(mockRefine.mock.calls[0][0].utterance).toBe("but does not contain daniel");
    await waitFor(() => expect(mockQuery).toHaveBeenCalledTimes(1));
    expect(mockQuery.mock.calls[0][0]).toEqual(nextAst);
    expect(mockQuery.mock.calls[0][1]?.record).toBe(true);
    expect(container.querySelector('[data-node-id="u9"].just-changed')).not.toBeNull();
    expect(screen.getByText(/title:"daniel"/)).toBeInTheDocument();

    // no_change=true response: shows no-change status without refetching query or corrupting AST.
    mockRefine.mockResolvedValueOnce({
      ast: nextAst,
      applied_summary: "No change — nothing to add",
      no_change: true,
    });
    mockQuery.mockClear();
    fireEvent.change(screen.getByLabelText("Search refinement input"), { target: { value: "ok" } });
    fireEvent.keyDown(screen.getByLabelText("Search refinement input"), { key: "Enter" });

    await screen.findByText("No change — nothing to add");
    expect(screen.getByTestId("cs-status-strip").getAttribute("data-kind")).toBe("neutral");
    expect(mockQuery).not.toHaveBeenCalled();
    expect(screen.getByTestId("cs-formula-bar")).toHaveTextContent('title:"daniel"');
  });

  it("Undo last AI change reverts via local query with record:false and 0 LLM calls", async () => {
    const before = lucianAst();
    const after: SearchGroup = {
      ...before,
      children: [...before.children, { kind: "rule", id: "u1", field: "any", operator: "contains", value: "Steuer" }],
    };
    mockRefine.mockResolvedValueOnce({ ast: after, applied_summary: "Added Steuer", no_change: false });
    const user = userEvent.setup();
    render(<ConversationalSearchPanel mode="simple" />);
    await loadPreset(user);
    mockQuery.mockClear();

    fireEvent.change(screen.getByLabelText("Search refinement input"), { target: { value: "and Steuer" } });
    fireEvent.keyDown(screen.getByLabelText("Search refinement input"), { key: "Enter" });
    await screen.findByText("Added Steuer");
    await waitFor(() => expect(mockQuery).toHaveBeenCalledWith(after, expect.objectContaining({ record: true }), expect.anything()));

    mockQuery.mockClear();
    await user.click(screen.getByRole("button", { name: "Undo last AI change" }));
    await waitFor(() => expect(mockQuery).toHaveBeenCalledTimes(1));
    expect(mockQuery.mock.calls[0][1]?.record).toBe(false);
    expect(mockRefine).toHaveBeenCalledTimes(1); // unchanged
  });

  it("slow earlier LLM response arriving after a newer local edit is ignored", async () => {
    let resolveFirst!: (v: { ast: SearchGroup; applied_summary: string; no_change: boolean }) => void;
    const deferred = new Promise<{ ast: SearchGroup; applied_summary: string; no_change: boolean }>(
      (r) => {
        resolveFirst = r;
      },
    );
    mockRefine.mockReturnValueOnce(deferred);
    const user = userEvent.setup();
    render(<ConversationalSearchPanel mode="simple" />);
    await loadPreset(user);
    mockQuery.mockClear();

    fireEvent.change(screen.getByLabelText("Search refinement input"), { target: { value: "slow change" } });
    fireEvent.keyDown(screen.getByLabelText("Search refinement input"), { key: "Enter" });
    expect(mockRefine).toHaveBeenCalledTimes(1);

    // Local edit while LLM in flight invalidates it.
    await user.click(screen.getByRole("button", { name: /Remove condition Versicherung/ }));
    await waitFor(() => expect(mockQuery).toHaveBeenCalledTimes(1));

    const staleAst: SearchGroup = {
      kind: "group",
      id: "root",
      combinator: "and",
      not: false,
      children: [{ kind: "rule", id: "stale", field: "title", operator: "contains", value: "STALEONLY" }],
    };
    await act(async () => {
      resolveFirst({ ast: staleAst, applied_summary: "Stale LLM update", no_change: false });
      await deferred;
    });

    expect(screen.queryByText("Stale LLM update")).toBeNull();
    expect(screen.getByTestId("cs-formula-bar")).not.toHaveTextContent("STALEONLY");
    expect(mockQuery).toHaveBeenCalledTimes(1); // no refetch from stale refine
  });

  it("voice pause timer shows burndown and triggers refine once after 1.2s silence", async () => {
    vi.useFakeTimers();
    (window as unknown as Record<string, unknown>).SpeechRecognition = FakeSpeechRecognition;
    mockRefine.mockResolvedValue({
      ast: lucianAst(),
      applied_summary: "Added Lucian",
      no_change: false,
    });

    render(<ConversationalSearchPanel mode="simple" />);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Speak search refinement" }));
    });
    expect(FakeSpeechRecognition.instances).toHaveLength(1);
    const rec = FakeSpeechRecognition.instances[0];
    expect(rec.lang).toBe("de-DE");

    act(() => {
      rec.emitTranscript("Lucian KFZ", true);
    });
    expect(screen.getByTestId("cs-burndown-line").getAttribute("data-mode")).toBe("countdown");
    expect(screen.getByText("Listening… pause to apply")).toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(1100);
    });
    expect(mockRefine).not.toHaveBeenCalled();

    await act(async () => {
      vi.advanceTimersByTime(200);
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(mockRefine).toHaveBeenCalledTimes(1);
    expect(mockRefine.mock.calls[0][0].utterance).toBe("Lucian KFZ");
    expect(mockRefine.mock.calls[0][0].language).toBe("de");
    expect(mockQuery).toHaveBeenCalledTimes(1);

    // Clicking mic after the pause already fired starts fresh dictation, never double-submits.
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: /Speak search refinement|Stop voice dictation/ }));
      vi.advanceTimersByTime(3000);
      await Promise.resolve();
    });
    expect(mockRefine).toHaveBeenCalledTimes(1);
  });

  it("manual mic stop before timer fires submits once and cancels silence timer", async () => {
    vi.useFakeTimers();
    (window as unknown as Record<string, unknown>).SpeechRecognition = FakeSpeechRecognition;
    mockRefine.mockResolvedValue({
      ast: lucianAst(),
      applied_summary: "Added from voice",
      no_change: false,
    });

    render(<ConversationalSearchPanel mode="simple" />);
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Speak search refinement" }));
      FakeSpeechRecognition.instances[0].emitTranscript("PKW Versicherung", true);
      vi.advanceTimersByTime(300);
    });

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));
      await Promise.resolve();
      await Promise.resolve();
      vi.advanceTimersByTime(3000);
    });

    expect(mockRefine).toHaveBeenCalledTimes(1);
    expect(mockRefine.mock.calls[0][0].utterance).toBe("PKW Versicherung");
  });

  it("mic flag picker sets language and starts dictation; unsupported browser keeps text usable", async () => {
    vi.useFakeTimers();
    (window as unknown as Record<string, unknown>).SpeechRecognition = FakeSpeechRecognition;
    render(<ConversationalSearchPanel mode="simple" />);

    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Choose voice language" }));
    });
    expect(screen.getByRole("menu", { name: "Voice language" })).toBeInTheDocument();
    await act(async () => {
      fireEvent.click(screen.getByRole("menuitem", { name: "Speak in English" }));
    });
    expect(FakeSpeechRecognition.instances).toHaveLength(1);
    expect(FakeSpeechRecognition.instances[0].lang).toBe("en-US");
    expect(document.querySelector(".cs-lang-badge")?.textContent).toBe("EN");

    // Unsupported browser fallback
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Stop voice dictation" }));
    });
    delete (window as unknown as Record<string, unknown>).SpeechRecognition;
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Speak search refinement" }));
    });
    expect(screen.getByText(/Voice recognition is not available/)).toBeInTheDocument();
  });

  it("Advanced shows JSON AST and summary/matched badges; phone layout marks data-phone and wraps", () => {
    const matchMediaMock = vi.fn().mockImplementation((query: string) => ({
      matches: query === "(max-width: 640px)",
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }));
    vi.stubGlobal("matchMedia", matchMediaMock);

    const advAst = lucianAst();
    mockQuery.mockResolvedValueOnce(okQuery([DOC1], 1));
    const { container, unmount } = render(
      <ConversationalSearchPanel mode="advanced" initialAst={advAst} initialAstNonce={1} />,
    );
    expect(screen.getByText("JSON AST")).toBeInTheDocument();
    expect(container.querySelector(".cs-root")?.getAttribute("data-phone")).toBe("true");
    unmount();
  });

  it("Advanced renders summary and matched-field badges on results", async () => {
    mockQuery.mockResolvedValueOnce(okQuery([DOC1], 1));
    render(
      <ConversationalSearchPanel
        mode="advanced"
        initialAst={lucianAst()}
        initialAstNonce={1}
      />,
    );
    await screen.findByText((_, el) => Boolean(el?.classList.contains("cs-doc-summary") && el.textContent === "Haftpflicht KFZ Police von Lucian"));
    expect(screen.getByText("Title", { selector: ".cs-match-field-badge" })).toBeInTheDocument();
    expect(screen.getByText("Tag", { selector: ".cs-match-field-badge" })).toBeInTheDocument();
    expect(mockQuery.mock.calls[0][1]?.record).toBe(false);
  });

  it("empty results shows refinement nudge and Remove last condition runs local refetch", async () => {
    mockQuery.mockResolvedValue(okQuery([], 0));
    const user = userEvent.setup();
    render(<ConversationalSearchPanel mode="simple" initialAst={lucianAst()} initialAstNonce={1} />);
    expect(await screen.findByText("No documents matched this query")).toBeInTheDocument();
    expect(screen.getByText(/widening the date range/)).toBeInTheDocument();

    mockQuery.mockClear();
    await user.click(screen.getByRole("button", { name: "Remove last condition" }));
    await waitFor(() => expect(mockQuery).toHaveBeenCalledTimes(1));
    const sent = mockQuery.mock.calls[0][0] as SearchGroup;
    expect(JSON.stringify(sent)).not.toContain('"value":"PKW"');
    expect(JSON.stringify(sent)).toContain('"value":"KFZ"');
    expect(mockRefine).not.toHaveBeenCalled();
  });

  it("invalid regex 400 from /query right after refine reverts to previous AST and keeps results", async () => {
    const baseAst = lucianAst();
    const badAst: SearchGroup = {
      ...baseAst,
      children: [{ kind: "rule", id: "r1", field: "title", operator: "regex", value: "[bad" }],
    };
    mockQuery.mockResolvedValueOnce(okQuery([DOC1], 1));
    mockQuery.mockRejectedValueOnce(Object.assign(new Error("Invalid regular expression pattern"), { status: 400 }));
    mockRefine.mockResolvedValueOnce({ ast: badAst, applied_summary: "Set regex", no_change: false });

    render(<ConversationalSearchPanel mode="simple" initialAst={baseAst} initialAstNonce={1} />);
    await screen.findByText((_, el) => Boolean(el?.classList.contains("cs-doc-title") && el.textContent === "KFZ-Versicherung Lucian 2026"));

    const input = screen.getByLabelText("Search refinement input");
    fireEvent.change(input, { target: { value: "title regex [bad" } });
    fireEvent.keyDown(input, { key: "Enter" });

    await screen.findByText(/Invalid regex from last step — reverted/);
    expect(screen.getByText((_, el) => Boolean(el?.classList.contains("cs-doc-title") && el.textContent === "KFZ-Versicherung Lucian 2026"))).toBeInTheDocument();
    expect(screen.getByTestId("cs-formula-bar")).not.toHaveTextContent("/[bad/");
    expect(screen.queryByRole("button", { name: "/[bad/" })).toBeNull();
  });
});
