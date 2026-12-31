import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import { AnswerBlock, ChatPanel } from "./ChatPanel";
import { chatDraftStorageKey } from "./userScope";

afterEach(() => {
  vi.restoreAllMocks();
  // ChatPanel persists the active thread id in localStorage (auto-restore on return); clear it so
  // it does not bleed across tests and auto-open a thread the next test did not intend.
  localStorage.clear();
  // Clear the composer draft (sessionStorage) so tests do not see each other's draft state.
  sessionStorage.clear();
});

/** Build one SSE frame: a `data:` line carrying the event JSON, the way the backend emits it. */
function frame(type: string, payload: Record<string, unknown> = {}): string {
  return `data: ${JSON.stringify({ type, ...payload })}\n\n`;
}

/** A streaming `Response` whose body emits each SSE frame as a separate chunk. */
function sseResponse(frames: string[]): Response {
  const enc = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const f of frames) controller.enqueue(enc.encode(f));
      controller.close();
    },
  });
  return new Response(stream, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}

function openOptionsMenu() {
  const btn = screen.getByRole("button", { name: "Composer options" });
  if (btn.getAttribute("aria-expanded") !== "true") fireEvent.click(btn);
}

function openL2Summaries() {
  for (const btn of screen.queryAllByTestId("l2-summary")) {
    if (btn.getAttribute("aria-expanded") === "false") fireEvent.click(btn);
  }
}

/** Route the chat-thread endpoints to JSON (so persistence works), delegating /chat/stream to
 * `streamFor`. ChatPanel creates a thread on the first turn, then streams with its id. */
function stubChat(streamFor: (init?: RequestInit) => Response) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.endsWith("/api/v1/chat/threads") && init?.method === "POST") {
      return new Response(
        JSON.stringify({
          id: "thr-1",
          title: "",
          created_at: "2026-06-14T00:00:00Z",
          updated_at: "2026-06-14T00:00:00Z",
          message_count: 0,
        }),
        { status: 200 },
      );
    }
    if (url.includes("/api/v1/chat/threads")) return new Response("[]", { status: 200 });
    return streamFor(init);
  });
}

test("streams a grounded answer with sources", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", { rewritten_query: null }),
        frame("token", { delta: "The total is 42 [1]." }),
        frame("sources", {
          citations: [
            { index: 1, document_id: "d1", chunk_id: "c1", original_filename: "invoice.txt", snippet: "total 42" },
          ],
        }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "what is the total?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));

  await waitFor(() => expect(screen.getByText(/The total is 42/)).toBeInTheDocument());
  // The inline [1] marker in the answer is a clickable citation reference (M8 #9).
  expect(screen.getByTitle("Open source [1]")).toBeInTheDocument();
  // S1: sources live in the per-turn inline Sources disclosure below the answer.
  const s1Toggle = screen.getByRole("button", { name: /Sources 1 document/ });
  expect(s1Toggle).toHaveAttribute("aria-expanded", "false");
  await userEvent.click(s1Toggle);
  const s1Region = screen.getByRole("region", { name: "Used sources" });
  expect(within(s1Region).getByText(/invoice\.txt/)).toBeInTheDocument();
});

test("chat sends agent_mode=deep by default on the stream request", async () => {
  let streamBody: Record<string, unknown> | null = null;
  vi.stubGlobal(
    "fetch",
    stubChat((init) => {
      streamBody = JSON.parse((init?.body as string) ?? "{}");
      return sseResponse([
        frame("meta", {}),
        frame("step", { delta: "Searching and ranking your documents" }),
        frame("token", { delta: "There are 57 documents [1]." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]);
    }),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "how many m-net invoices?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));

  await waitFor(() => expect(screen.getByText(/There are 57 documents/)).toBeInTheDocument());
  expect(streamBody).not.toBeNull();
  expect(streamBody!.agent_mode).toBe("deep");
  // the pipeline steps stream live and render (composition bar + timeline)
  openL2Summaries();
  expect(within(screen.getByTestId("chat-narration")).getAllByText("Searching and ranking your documents").length).toBeGreaterThan(0);
});

test("selecting Agentic mode sends agent_mode=agentic on the stream request", async () => {
  let streamBody: Record<string, unknown> | null = null;
  vi.stubGlobal(
    "fetch",
    stubChat((init) => {
      streamBody = JSON.parse((init?.body as string) ?? "{}");
      return sseResponse([
        frame("meta", {}),
        frame("token", { delta: "Tomorrow is Tuesday [1]." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]);
    }),
  );

  render(<ChatPanel />);
  await userEvent.click(within(screen.getByRole("group", { name: "Chat level" })).getByRole("button", { name: "Agentic" }));
  await userEvent.type(screen.getByLabelText("Question"), "what is tomorrow?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));

  await waitFor(() => expect(screen.getByText(/Tomorrow is Tuesday/)).toBeInTheDocument());
  expect(streamBody!.agent_mode).toBe("agentic");
});

test("shows inferred retrieval filters from the meta event", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", {
          rewritten_query: "late fees",
          filters: { category: "invoice", date_from: "2023-01-01", date_to: "2023-12-31" },
        }),
        frame("token", { delta: "Late fees are 2% [1]." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "what about late fees in 2023?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));

  await waitFor(() => expect(screen.getByText("Late fees are 2% [1].")).toBeInTheDocument());
  openL2Summaries();
  expect(screen.getByText(/filtered to: invoice . 2023-01-01/)).toBeInTheDocument();
});

test("concatenates multiple token chunks into one answer", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", { rewritten_query: null }),
        frame("token", { delta: "Hello " }),
        frame("token", { delta: "world." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "greet me");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));

  await waitFor(() => expect(screen.getByText("Hello world.")).toBeInTheDocument());
});

test("shows the refusal answer when not grounded", async () => {
  const refusal = "I could not find enough evidence in the indexed documents to answer that.";
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", { rewritten_query: null }),
        frame("token", { delta: refusal }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: false }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "unknown?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));

  await waitFor(() => expect(screen.getByText(refusal)).toBeInTheDocument());
  expect(screen.getByText(/isn't grounded in your documents/i)).toBeInTheDocument();
});

test("requests reasoning by default and renders it in a collapsible panel", async () => {
  let streamInit: RequestInit | undefined;
  vi.stubGlobal(
    "fetch",
    stubChat((init) => {
      streamInit = init;
      return sseResponse([
        frame("meta", { rewritten_query: null }),
        frame("reasoning", { delta: "Let me check the invoice totals." }),
        frame("token", { delta: "It is 42 [1]." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]);
    }),
  );

  render(<ChatPanel />);
  // "Show reasoning" is checked by default inside the + composer options menu.
  openOptionsMenu();
  expect(screen.getByLabelText("Show reasoning")).toBeChecked();
  await userEvent.type(screen.getByLabelText("Question"), "what is the total?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));

  await waitFor(() => expect(screen.getByText("It is 42 [1].")).toBeInTheDocument());
  // Reasoning is shown inside L2 Live Narration; after done the panel auto-collapses to a summary bar.
  expect(screen.queryByText(/Let me check the invoice totals\./)).not.toBeInTheDocument();
  const l2 = screen.getByTestId("l2-summary");
  expect(l2).toHaveAttribute("aria-expanded", "false");
  await userEvent.click(l2);
  expect(screen.getByText(/Let me check the invoice totals\./)).toBeInTheDocument();
  expect(l2).toHaveAttribute("aria-expanded", "true");
  // The stream request asked the model to think.
  expect(JSON.parse(String(streamInit?.body)).reasoning).toBe(true);
});

test("keeps a transcript and threads follow-ups via thread_id", async () => {
  let turn = 0;
  let lastStreamInit: RequestInit | undefined;
  vi.stubGlobal(
    "fetch",
    stubChat((init) => {
      lastStreamInit = init;
      turn += 1;
      return turn === 1
        ? sseResponse([
            frame("meta", { rewritten_query: null }),
            frame("token", { delta: "It is 42 [1]." }),
            frame("sources", { citations: [] }),
            frame("done", { grounded: true }),
          ])
        : sseResponse([
            frame("meta", { rewritten_query: "spend in March 2026" }),
            frame("token", { delta: "In March it was 10 [1]." }),
            frame("sources", { citations: [] }),
            frame("done", { grounded: true }),
          ]);
    }),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "what is the total?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText("It is 42 [1].")).toBeInTheDocument());

  await userEvent.type(screen.getByLabelText("Question"), "what about March?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText("In March it was 10 [1].")).toBeInTheDocument());

  expect(screen.getByText("what is the total?")).toBeInTheDocument();
  expect(screen.getByText("what about March?")).toBeInTheDocument();
  openL2Summaries();
  expect(screen.getByText(/searched for: spend in March 2026/)).toBeInTheDocument();
  // The follow-up is continued server-side via the thread; the client no longer resends history.
  const lastBody = JSON.parse(String(lastStreamInit?.body));
  expect(lastBody.thread_id).toBe("thr-1");
  expect(lastBody.history).toEqual([]);
});

test("shows the sources column with importance and opens a document", async () => {
  const onOpen = vi.fn();
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", { rewritten_query: null }),
        frame("token", { delta: "Total is 42 [1][2]." }),
        frame("sources", {
          citations: [
            { index: 1, document_id: "d1", chunk_id: "c1", original_filename: "low.pdf", snippet: "weak", relevance: 0.25 },
            { index: 2, document_id: "d2", chunk_id: "c2", original_filename: "top.pdf", snippet: "strong", relevance: 1.0 },
          ],
        }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel onOpenDocument={onOpen} />);
  await userEvent.type(screen.getByLabelText("Question"), "what is the total?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText(/Total is 42/)).toBeInTheDocument());

  // S1 inline toggle aggregates and lists sources; the right-pane Sources tab ranks them too.
  const s1Toggle = screen.getByRole("button", { name: /Sources 2 documents/ });
  await userEvent.click(s1Toggle);
  expect(s1Toggle).toHaveAttribute("aria-expanded", "true");
  await userEvent.click(screen.getByRole("button", { name: "Activity panel" }));
  await userEvent.click(screen.getByRole("tab", { name: "Sources" }));
  const rail = screen.getByRole("complementary", { name: "Sources" });
  expect(rail.querySelector(".chat-source-list")).not.toBeNull();
  expect(within(rail).getByText(/100% . #1/)).toBeInTheDocument();
  expect(within(rail).getByText(/25% . #2/)).toBeInTheDocument();
  const meters = within(rail).getAllByRole("meter");
  expect(meters[0].getAttribute("aria-valuenow")).toBe("100");

  // Clicking a source in the right pane opens DocumentDetail inside the pane (not the app handler).
  await userEvent.click(within(rail).getByRole("button", { name: /top\.pdf/ }));
  expect(screen.getByLabelText("Document preview")).toBeInTheDocument();
  // The inline [2] marker is clickable too.
  expect(screen.getByTitle("Open source [2]")).toBeInTheDocument();
});

test("flags unread when an answer finishes while the panel is inactive (off-tab)", async () => {
  const onBackgroundDone = vi.fn();
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", { rewritten_query: null }),
        frame("token", { delta: "answer while away." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel active={false} onBackgroundDone={onBackgroundDone} />);
  await userEvent.type(screen.getByLabelText("Question"), "a question");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));

  await waitFor(() => expect(screen.getByText("answer while away.")).toBeInTheDocument());
  expect(onBackgroundDone).toHaveBeenCalled(); // finished while inactive -> the tab goes unread
});

test("auto-restores the last active thread on mount (no click needed)", async () => {
  // Simulate returning to Chat: the previously-active thread id is in localStorage.
  localStorage.setItem("doktok.chat.lastThread", JSON.stringify("t-old"));
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/chat/threads/t-old/messages")) {
        return new Response(
          JSON.stringify([
            { id: "m1", role: "user", content: "prior question", created_at: "x" },
            { id: "m2", role: "assistant", content: "restored answer.", created_at: "y" },
          ]),
          { status: 200 },
        );
      }
      if (url.includes("/api/v1/chat/threads")) {
        return new Response(
          JSON.stringify([
            {
              id: "t-old",
              title: "prior question",
              created_at: "x",
              updated_at: "y",
              message_count: 2,
            },
          ]),
          { status: 200 },
        );
      }
      return new Response("[]", { status: 200 });
    }),
  );

  render(<ChatPanel />);
  // The transcript restores automatically once the thread list confirms the thread still exists.
  await waitFor(() => expect(screen.getByText(/restored answer\./)).toBeInTheDocument());
});

test("lists saved conversations and resumes one into the transcript", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/chat/threads/t-old/messages")) {
        return new Response(
          JSON.stringify([
            { id: "m1", role: "user", content: "prior question", created_at: "2026-06-14T00:00:00Z" },
            {
              id: "m2",
              role: "assistant",
              content: "prior answer [1].",
              created_at: "2026-06-14T00:00:01Z",
              reasoning: "I weighed the invoice rows.",
              citations: [
                { index: 1, document_id: "d1", chunk_id: "c1", original_filename: "inv.pdf", snippet: "row", relevance: 1.0 },
              ],
            },
          ]),
          { status: 200 },
        );
      }
      if (url.includes("/api/v1/chat/threads")) {
        return new Response(
          JSON.stringify([
            {
              id: "t-old",
              title: "prior question",
              created_at: "2026-06-14T00:00:00Z",
              updated_at: "2026-06-14T00:00:01Z",
              message_count: 2,
            },
          ]),
          { status: 200 },
        );
      }
      return new Response("[]", { status: 200 });
    }),
  );

  render(<ChatPanel />);
  // The saved thread shows in the sidebar; clicking it restores the conversation.
  // The auto-restored transcript may already render the same text as a user bubble.
  const threadBtn = await screen.findByTitle("prior question");
  await userEvent.click(threadBtn);
  await waitFor(() => expect(screen.getByText(/prior answer/)).toBeInTheDocument());
  await waitFor(() => expect(screen.getAllByText("prior question").length).toBeGreaterThanOrEqual(2));
  // Persisted reasoning is restored inside L2, collapsed to its summary bar for completed turns.
  expect(screen.getByTestId("l2-summary")).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByText(/I weighed the invoice rows\./)).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("l2-summary"));
  expect(screen.getByText(/I weighed the invoice rows\./)).toBeInTheDocument();
  // The restored turn's sources are reachable via its S1 inline Sources toggle.
  await userEvent.click(screen.getByRole("button", { name: /Sources 1 document/ }));
  const s1Region = screen.getByRole("region", { name: "Used sources" });
  expect(within(s1Region).getByRole("button", { name: /inv\.pdf/ })).toBeInTheDocument();
});

test("a conversation finishing while you are away shows an unread badge", async () => {
  const enc = new TextEncoder();
  let streamCtrl!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      streamCtrl = c;
    },
  });
  let threadList: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = input.toString();
      if (url.endsWith("/api/v1/chat/threads") && init?.method === "POST") {
        return new Response(
          JSON.stringify({ id: "thr-A", title: "", created_at: "x", updated_at: "x", message_count: 0 }),
          { status: 200 },
        );
      }
      if (url.includes("/chat/stream")) {
        return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
      }
      if (url.includes("/api/v1/chat/threads")) {
        return new Response(JSON.stringify(threadList), { status: 200 });
      }
      return new Response("[]", { status: 200 });
    }),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "slow question");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  // The stream is open; switching to a new conversation must NOT abort it.
  await waitFor(() => expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument());
  threadList = [{ id: "thr-A", title: "slow question", created_at: "x", updated_at: "x", message_count: 1 }];
  await userEvent.click(screen.getByRole("button", { name: "+ New conversation" }));

  // Finish the background stream; the conversation should land as unread in the sidebar.
  streamCtrl.enqueue(enc.encode(frame("token", { delta: "background answer [1]." })));
  streamCtrl.enqueue(enc.encode(frame("sources", { citations: [] })));
  streamCtrl.enqueue(enc.encode(frame("done", { grounded: true })));
  streamCtrl.close();

  await waitFor(() => expect(screen.getByLabelText("Unread reply")).toBeInTheDocument());
});

test("streams pipeline steps into the activity window", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("step", { delta: "Understanding your question" }),
        frame("meta", { rewritten_query: null }),
        frame("step", { delta: "Searching and ranking your documents" }),
        frame("token", { delta: "Answer [1]." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "find it");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText("Answer [1].")).toBeInTheDocument());
  // Steps render inline in L2 narration once reopened from the summary bar.
  openL2Summaries();
  expect(within(screen.getByTestId("chat-narration")).getAllByText("Understanding your question").length).toBeGreaterThan(0);
  openL2Summaries();
  expect(within(screen.getByTestId("chat-narration")).getAllByText("Searching and ranking your documents").length).toBeGreaterThan(0);
});

test("renames a conversation via the rename button", async () => {
  const patched: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/chat/threads/t-old") && init?.method === "PATCH") {
        patched.push(String(init?.body));
        return new Response(
          JSON.stringify({
            id: "t-old",
            title: "Tax 2024",
            title_source: "manual",
            created_at: "2026-06-14T00:00:00Z",
            updated_at: "2026-06-14T00:00:02Z",
            message_count: 2,
          }),
          { status: 200 },
        );
      }
      if (url.includes("/api/v1/chat/threads")) {
        return new Response(
          JSON.stringify([
            {
              id: "t-old",
              title: "prior question",
              created_at: "2026-06-14T00:00:00Z",
              updated_at: "2026-06-14T00:00:01Z",
              message_count: 2,
            },
          ]),
          { status: 200 },
        );
      }
      return new Response("[]", { status: 200 });
    }),
  );

  render(<ChatPanel />);
  await waitFor(() => expect(screen.getByText("prior question")).toBeInTheDocument());
  await userEvent.click(screen.getByRole("button", { name: /Rename conversation/ }));
  const input = screen.getByLabelText(/Rename conversation/);
  await userEvent.clear(input);
  await userEvent.type(input, "Tax 2024{Enter}");
  await waitFor(() => expect(patched.length).toBe(1));
  expect(patched[0]).toContain("Tax 2024");
});

test("collapses and expands the conversations sidebar", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("[]", { status: 200 })),
  );
  render(<ChatPanel />);
  await waitFor(() =>
    expect(screen.getByRole("button", { name: "Collapse conversations" })).toBeInTheDocument(),
  );
  await userEvent.click(screen.getByRole("button", { name: "Collapse conversations" }));
  // Collapsed: the "+ New conversation" full button is gone, an expand affordance appears.
  expect(screen.queryByText("+ New conversation")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Expand conversations" }));
  expect(screen.getByText("+ New conversation")).toBeInTheDocument();
});

test("clicking an inline [n] marker opens the document drawer", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", { rewritten_query: null }),
        frame("token", { delta: "The answer is 42 [1]." }),
        frame("sources", {
          citations: [
            { index: 1, document_id: "d9", chunk_id: "c9", original_filename: "src.pdf", snippet: "x" },
          ],
        }),
        frame("done", { grounded: true }),
      ]),
    ),
  );
  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "q");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByTitle("Open source [1]")).toBeInTheDocument());

  expect(screen.queryByLabelText("Document preview")).not.toBeInTheDocument();
  await userEvent.click(screen.getByTitle("Open source [1]"));
  expect(screen.getByLabelText("Document preview")).toBeInTheDocument();
});

test("reasoning panel shows a token/time summary and ranked chunks; ranked doc opens drawer", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", { rewritten_query: null }),
        frame("reasoning", { delta: "weighing the rows" }),
        frame("token", { delta: "Answer here." }),
        frame("ranking", {
          ranking: [
            {
              chunk_id: "c1", document_id: "dWin", original_filename: "win.pdf",
              retrieval_score: 0.812, relevance: 1.0, selected: true, cited: true,
            },
            {
              chunk_id: "c2", document_id: "dLose", original_filename: "lose.pdf",
              retrieval_score: 0.21, relevance: null, selected: false, cited: false,
            },
          ],
        }),
        frame("sources", { citations: [] }),
        frame("metrics", {
          metrics: {
            prompt_tokens: 100, answer_tokens: 20, reasoning_tokens: 1200, overhead_tokens: 30,
            reasoning_ms: 2500, answer_ms: 800, total_ms: 3300,
            reused_previous_results: false, estimated: true,
          },
        }),
        frame("done", { grounded: true }),
      ]),
    ),
  );
  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "q");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText("Answer here.")).toBeInTheDocument());

  // Reasoning is inside L2, auto-collapsed after done.
  expect(screen.queryByText(/weighing the rows/)).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("l2-summary"));
  expect(screen.getByText(/weighing the rows/)).toBeInTheDocument();
  // The selected source (win.pdf) appears in the on-demand Activity timeline in the right rail.
  await userEvent.click(screen.getByRole("button", { name: "Activity panel" }));
  const rail = screen.getByRole("complementary", { name: "Activity" });
  const winBtn = within(rail).getByRole("button", { name: /win\.pdf/ });
  await userEvent.click(winBtn);
  expect(screen.getByLabelText("Document preview")).toBeInTheDocument();
});

test("chat header shows per-chat token + time totals from the thread", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/chat/threads") && init?.method === "POST") {
        return new Response(
          JSON.stringify({
            id: "thr-1", title: "", created_at: "2026-06-14T00:00:00Z",
            updated_at: "2026-06-14T00:00:00Z", message_count: 0,
          }),
          { status: 200 },
        );
      }
      if (url.includes("/api/v1/chat/threads")) {
        return new Response(
          JSON.stringify([
            {
              id: "thr-1", title: "t", created_at: "2026-06-14T00:00:00Z",
              updated_at: "2026-06-14T00:00:01Z", message_count: 2,
              total_tokens: 5400, total_inference_ms: 7200,
            },
          ]),
          { status: 200 },
        );
      }
      return sseResponse([
        frame("token", { delta: "hi." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]);
    }),
  );
  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "q");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText(/5\.4k tokens/)).toBeInTheDocument());
  expect(screen.getByText(/7\.2s/)).toBeInTheDocument();
});

test("each resumed question shows its own sources, not just the last", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/chat/threads/t2/messages")) {
        return new Response(
          JSON.stringify([
            { id: "u1", role: "user", content: "first question", created_at: "2026-06-14T00:00:00Z" },
            {
              id: "a1", role: "assistant", content: "first answer [1].",
              created_at: "2026-06-14T00:00:01Z",
              citations: [
                { index: 1, document_id: "dA", chunk_id: "cA", original_filename: "alpha.pdf", snippet: "a", relevance: 1.0 },
              ],
            },
            { id: "u2", role: "user", content: "second question", created_at: "2026-06-14T00:00:02Z" },
            {
              id: "a2", role: "assistant", content: "second answer [1].",
              created_at: "2026-06-14T00:00:03Z",
              citations: [
                { index: 1, document_id: "dB", chunk_id: "cB", original_filename: "beta.pdf", snippet: "b", relevance: 1.0 },
              ],
            },
          ]),
          { status: 200 },
        );
      }
      if (url.includes("/api/v1/chat/threads")) {
        return new Response(
          JSON.stringify([
            {
              id: "t2", title: "prior", created_at: "2026-06-14T00:00:00Z",
              updated_at: "2026-06-14T00:00:03Z", message_count: 4,
            },
          ]),
          { status: 200 },
        );
      }
      return new Response("[]", { status: 200 });
    }),
  );

  render(<ChatPanel />);
  await waitFor(() => expect(screen.getByText("prior")).toBeInTheDocument());
  await userEvent.click(screen.getByText("prior"));
  // Each turn has its OWN S1 Sources toggle (per-question), not one shared set.
  const toggles = await screen.findAllByRole("button", { name: /Sources 1 document/ });
  expect(toggles).toHaveLength(2);
  await userEvent.click(toggles[0]);
  await userEvent.click(toggles[1]);
  const regions = screen.getAllByRole("region", { name: "Used sources" });
  expect(regions).toHaveLength(2);
  expect(within(regions[0]).getByText("alpha.pdf")).toBeInTheDocument();
  expect(within(regions[0]).queryByText("beta.pdf")).not.toBeInTheDocument();
  expect(within(regions[1]).getByText("beta.pdf")).toBeInTheDocument();
});

test("the right rail toggles sources and switches to preview and back", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("token", { delta: "Answer [1]." }),
        frame("sources", {
          citations: [
            { index: 1, document_id: "dz", chunk_id: "cz", original_filename: "z.pdf", snippet: "z" },
          ],
        }),
        frame("done", { grounded: true }),
      ]),
    ),
  );
  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "q");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText(/Answer/)).toBeInTheDocument());

  const s1Toggle = screen.getByRole("button", { name: /Sources 1 document/ });
  await userEvent.click(s1Toggle);
  expect(s1Toggle).toHaveAttribute("aria-expanded", "true");
  expect(within(screen.getByRole("region", { name: "Used sources" })).getByText("z.pdf")).toBeInTheDocument();
  await userEvent.click(s1Toggle);
  expect(s1Toggle).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("region", { name: "Used sources" })).not.toBeInTheDocument();

  // An inline [n] marker opens the document preview in the right rail; Back closes it.
  await userEvent.click(screen.getByTitle("Open source [1]"));
  expect(screen.getByLabelText("Document preview")).toBeInTheDocument();
  await userEvent.click(screen.getByText(/Back to documents/));
  expect(screen.queryByLabelText("Document preview")).not.toBeInTheDocument();
});

function stubResumeThread(onDelete: (url: string) => void) {
  const messages = [
    { id: "u1", role: "user", content: "first question", created_at: "2026-06-14T00:00:00Z" },
    { id: "a1", role: "assistant", content: "first answer.", created_at: "2026-06-14T00:00:01Z" },
    { id: "u2", role: "user", content: "second question", created_at: "2026-06-14T00:00:02Z" },
    { id: "a2", role: "assistant", content: "second answer.", created_at: "2026-06-14T00:00:03Z" },
  ];
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    if (init?.method === "DELETE" && url.includes("/messages/")) {
      onDelete(url);
      return new Response(null, { status: 204 });
    }
    if (url.includes("/threads/t/messages")) return new Response(JSON.stringify(messages), { status: 200 });
    if (url.includes("/api/v1/chat/threads")) {
      return new Response(
        JSON.stringify([
          { id: "t", title: "prior", created_at: "2026-06-14T00:00:00Z", updated_at: "2026-06-14T00:00:03Z", message_count: 4 },
        ]),
        { status: 200 },
      );
    }
    return new Response("[]", { status: 200 });
  });
}

test("delete a question truncates the thread from that turn", async () => {
  const deletes: string[] = [];
  vi.stubGlobal("fetch", stubResumeThread((u) => deletes.push(u)));
  render(<ChatPanel />);
  await waitFor(() => expect(screen.getByText("prior")).toBeInTheDocument());
  await userEvent.click(screen.getByText("prior"));
  await waitFor(() => expect(screen.getByText(/second question/)).toBeInTheDocument());

  // Delete the second turn: first click shows the inline confirm, then confirm to actually delete.
  await userEvent.click(screen.getAllByRole("button", { name: /Delete this question/ })[1]);
  // The inline confirm appears; "Delete 1 turn" is the confirm action button.
  expect(screen.getByRole("dialog", { name: "Confirm delete" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: /Delete 1 turn/ }));
  await waitFor(() => expect(deletes[0]).toContain("/messages/u2/after"));
  expect(screen.queryByText(/second question/)).not.toBeInTheDocument();
  expect(screen.getByText(/first question/)).toBeInTheDocument();
});

test("edit a question truncates and loads it back into the input", async () => {
  const deletes: string[] = [];
  vi.stubGlobal("fetch", stubResumeThread((u) => deletes.push(u)));
  render(<ChatPanel />);
  await waitFor(() => expect(screen.getByText("prior")).toBeInTheDocument());
  await userEvent.click(screen.getByText("prior"));
  await waitFor(() => expect(screen.getByText(/second question/)).toBeInTheDocument());

  // Edit the second turn: first click shows the inline confirm, then confirm to edit & resubmit.
  await userEvent.click(screen.getAllByRole("button", { name: /Edit this question/ })[1]);
  expect(screen.getByRole("dialog", { name: "Confirm edit" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: /Edit & resubmit/ }));
  await waitFor(() => expect(deletes[0]).toContain("/messages/u2/after"));
  // The edited question is loaded back into the ask box for editing + resubmission.
  expect(screen.getByLabelText("Question")).toHaveValue("second question");
  // ...and the second turn is gone from the transcript (only the question heading, not the answer).
  expect(screen.queryByText("second answer.")).not.toBeInTheDocument();
});

test("Enter in the composer sends the question (Shift+Enter does not)", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", {}),
        frame("token", { delta: "Answer [1]." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]),
    ),
  );
  render(<ChatPanel />);
  const box = screen.getByLabelText("Question");
  // Shift+Enter inserts a newline, does not send.
  await userEvent.type(box, "line one{Shift>}{Enter}{/Shift}line two");
  expect(screen.queryByText(/Answer \[1\]\./)).not.toBeInTheDocument();
  // Plain Enter sends.
  await userEvent.type(box, "{Enter}");
  await waitFor(() => expect(screen.getByText(/Answer \[1\]\./)).toBeInTheDocument());
});

test("shows the usage footer and context composition from metrics", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", {}),
        frame("token", { delta: "Answer [1]." }),
        frame("sources", { citations: [] }),
        frame("metrics", {
          metrics: {
            prompt_tokens: 300,
            answer_tokens: 50,
            reasoning_tokens: 0,
            overhead_tokens: 0,
            reasoning_ms: 0,
            answer_ms: 0,
            total_ms: 1200,
            reused_previous_results: false,
            estimated: false,
            context_limit: 32768,
            context: [
              { label: "Tool: retrieve_passages", chars: 1200, tokens: 300 },
              { label: "Instructions", chars: 200, tokens: 50 },
            ],
          },
        }),
        frame("done", { grounded: true }),
      ]),
    ),
  );
  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "what?{Enter}");
  await waitFor(() => expect(screen.getByText(/Answer \[1\]\./)).toBeInTheDocument());
  // usage footer (350 total tokens summed locally) + 1.2s
  expect(screen.getByText(/350 tok · 1\.2s/)).toBeInTheDocument();
  // context composition summary in the on-demand right-pane activity timeline
  await userEvent.click(screen.getByRole("button", { name: "Activity panel" }));
  expect(screen.getByText(/~350 tok · 1% of budget/)).toBeInTheDocument();
  expect(screen.getByText(/Tool: retrieve_passages/)).toBeInTheDocument();
});

test("Activity panel toggle opens and closes the on-demand right activity rail", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("[]", { status: 200 })),
  );
  render(<ChatPanel />);
  // L2 clean layout: no right rail by default.
  expect(screen.queryByRole("complementary", { name: "Activity" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Activity panel" }));
  expect(screen.getByRole("complementary", { name: "Activity" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Close activity panel" }));
  expect(screen.queryByRole("complementary", { name: "Activity" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Activity panel" }));
  expect(screen.getByRole("complementary", { name: "Activity" })).toBeInTheDocument();
});

test("right rail opens Activity via toggle and switches to DocumentDetail on source click", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", { rewritten_query: null }),
        frame("reasoning", { delta: "Thinking about it." }),
        frame("token", { delta: "See the document for details [1]." }),
        frame("sources", {
          citations: [
            { index: 1, document_id: "dX", chunk_id: "cX", original_filename: "ref.pdf", snippet: "ref" },
          ],
        }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "explain");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText(/See the document for details/)).toBeInTheDocument());

  // Right rail opens on demand via the Activity toggle.
  expect(screen.queryByRole("complementary", { name: "Activity" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Activity panel" }));
  expect(screen.getByRole("complementary", { name: "Activity" })).toBeInTheDocument();
  // Reasoning lives in the inline L2 narration (collapsed after done), not in the pane.
  await userEvent.click(screen.getByTestId("l2-summary"));
  expect(screen.getByText(/Thinking about it\./)).toBeInTheDocument();

  // Switching the right pane to the Sources tab shows ranked sources.
  await userEvent.click(screen.getByRole("tab", { name: "Sources" }));
  const rail = screen.getByRole("complementary", { name: "Sources" });
  expect(rail).toBeInTheDocument();

  // Clicking a source in the right pane opens DocumentDetail there (not a new page).
  await userEvent.click(within(rail).getByRole("button", { name: /ref\.pdf/ }));
  expect(screen.getByRole("complementary", { name: "Document preview" })).toBeInTheDocument();

  // The Activity tab returns the pane to Activity mode.
  await userEvent.click(screen.getByRole("tab", { name: "Activity" }));
  expect(screen.getByRole("complementary", { name: "Activity" })).toBeInTheDocument();
});

test("incognito mode disables Use memories and Learn memories (no persistence/recall)", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("token", { delta: "hi [1]" }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  openOptionsMenu();
  const incognito = screen.getByLabelText("Incognito");
  expect(incognito).not.toBeChecked();
  // Memory toggles are independent until incognito is on...
  expect(screen.getByLabelText("Use memories")).toBeEnabled();
  expect(screen.getByLabelText("Learn memories")).toBeEnabled();
  await userEvent.click(incognito);
  // ...then incognito forces memory off and locks both toggles.
  expect(screen.getByLabelText("Use memories")).toBeDisabled();
  expect(screen.getByLabelText("Learn memories")).toBeDisabled();
});

// --- Bucket A parity items (#485) ---

test("stopped turn shows 'Generation stopped.' marker", async () => {
  const enc = new TextEncoder();
  let ctrl!: ReadableStreamDefaultController<Uint8Array>;
  vi.stubGlobal(
    "fetch",
    // Wire the fetch AbortSignal to the ReadableStream so reader.read() throws when Stop is clicked.
    stubChat((init) => {
      const body = new ReadableStream<Uint8Array>({
        start(c) {
          ctrl = c;
          init?.signal?.addEventListener("abort", () => {
            c.error(new DOMException("The operation was aborted.", "AbortError"));
          });
        },
      });
      return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    }),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "a question to stop");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  // Wait for the Stop button to appear (streaming has begun).
  await waitFor(() => expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument());

  // Emit a partial token so there is something to persist, then click Stop.
  ctrl.enqueue(enc.encode(frame("token", { delta: "Partial answer." })));
  await waitFor(() => expect(screen.getByText(/Partial answer\./)).toBeInTheDocument());

  await userEvent.click(screen.getByRole("button", { name: "Stop" }));
  // The amber "Generation stopped." marker must appear under the partial answer.
  await waitFor(() => expect(screen.getByText("Generation stopped.")).toBeInTheDocument());
});

test("copy to composer populates the input with the turn's question", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("token", { delta: "Answer text." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "What is the answer?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText(/Answer text\./)).toBeInTheDocument());

  // The textarea should be empty after sending; clicking "Copy to composer" loads the question back.
  expect(screen.getByLabelText("Question")).toHaveValue("");
  await userEvent.click(screen.getByRole("button", { name: "Copy to composer" }));
  expect(screen.getByLabelText("Question")).toHaveValue("What is the answer?");
});

test("the local-first footer is shown at the bottom of the chat column", () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response("[]", { status: 200 })));
  render(<ChatPanel />);
  expect(screen.getByText(/Local-first\. Network egress is disabled by default\./)).toBeInTheDocument();
});

// --- Inline reasoning disclosure (issue #493, personalAI MessageDetails parity) ---

test("L2 narration is open while streaming so the user sees reasoning live and auto-collapses after done", async () => {
  const enc = new TextEncoder();
  let ctrl!: ReadableStreamDefaultController<Uint8Array>;
  vi.stubGlobal(
    "fetch",
    stubChat((init) => {
      const body = new ReadableStream<Uint8Array>({
        start(c) {
          ctrl = c;
          init?.signal?.addEventListener("abort", () =>
            c.error(new DOMException("aborted", "AbortError")),
          );
        },
      });
      return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    }),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "tell me something");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument());

  // Emit a reasoning chunk — L2 is expanded while streaming so reasoning is visible live.
  ctrl.enqueue(enc.encode(frame("reasoning", { delta: "Working through it now." })));
  await waitFor(() => expect(screen.getByText(/Working through it now\./)).toBeInTheDocument());
  expect(screen.getByTestId("l2-summary")).toHaveAttribute("aria-expanded", "true");

  ctrl.enqueue(enc.encode(frame("token", { delta: "Answer." })));
  ctrl.enqueue(enc.encode(frame("sources", { citations: [] })));
  ctrl.enqueue(enc.encode(frame("done", { grounded: true })));
  ctrl.close();
  await waitFor(() => expect(screen.getByText("Answer.")).toBeInTheDocument());

  // L2 auto-collapses to a summary bar when the turn finishes; clicking reopens it.
  await waitFor(() =>
    expect(screen.getByTestId("l2-summary")).toHaveAttribute("aria-expanded", "false"),
  );
  expect(screen.queryByText(/Working through it now\./)).not.toBeInTheDocument();
  await userEvent.click(screen.getByTestId("l2-summary"));
  expect(screen.getByTestId("l2-summary")).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByText(/Working through it now\./)).toBeInTheDocument();
});

test("L2 summary bar is collapsed after done and toggles reasoning on click", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", {}),
        frame("reasoning", { delta: "Hidden thinking." }),
        frame("token", { delta: "The answer." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "q");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText("The answer.")).toBeInTheDocument());

  // L2 auto-collapses to a summary bar after done; reasoning is hidden until reopened.
  const summary = screen.getByTestId("l2-summary");
  expect(summary).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByText(/Hidden thinking\./)).not.toBeInTheDocument();
  await userEvent.click(summary);
  expect(screen.getByTestId("l2-summary")).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByText(/Hidden thinking\./)).toBeInTheDocument();
  await userEvent.click(screen.getByTestId("l2-summary"));
  expect(screen.getByTestId("l2-summary")).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByText(/Hidden thinking\./)).not.toBeInTheDocument();
});

test("reasoning is not shown in the activity pane (it is inline in the transcript)", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", {}),
        frame("reasoning", { delta: "Some reasoning." }),
        frame("token", { delta: "The answer." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "q");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText("The answer.")).toBeInTheDocument());

  // The activity pane (Activity tab) shows the timeline — which no longer contains reasoning.
  // The reasoning "Reasoning" filter chip must be absent from the pane.
  expect(screen.queryByRole("button", { name: "Reasoning" })).not.toBeInTheDocument();
  // The reasoning text lives in L2 inside the transcript, not the activity pane.
  await userEvent.click(screen.getByTestId("l2-summary"));
  const log = screen.getByRole("log", { name: "Conversation" });
  await userEvent.click(screen.getByRole("button", { name: "Activity panel" }));
  const rail = screen.getByRole("complementary", { name: "Activity" });
  expect(within(log).getByText(/Some reasoning\./)).toBeInTheDocument();
  expect(within(rail).queryByText(/Some reasoning\./)).not.toBeInTheDocument();
});

// --- Issue #494: personalAI-parity quick wins ---

test("action buttons are always in the DOM for keyboard/SR access (hover-reveal is CSS-only)", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("token", { delta: "Answer." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "q");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText("Answer.")).toBeInTheDocument());

  // The Copy/Edit/Delete buttons must be in the DOM (always, for keyboard access).
  // CSS opacity hides them visually on hover-capable pointers; jsdom does not apply CSS.
  expect(screen.getByRole("button", { name: "Copy to composer" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Edit this question and resubmit" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Delete this question and everything after it" })).toBeInTheDocument();
  // Each button carries the css class used for the opacity transition.
  expect(screen.getByRole("button", { name: "Copy to composer" })).toHaveClass("chat-q-action");
  expect(screen.getByRole("button", { name: "Edit this question and resubmit" })).toHaveClass("chat-q-action");
  expect(screen.getByRole("button", { name: "Delete this question and everything after it" })).toHaveClass("chat-q-action");
});

test("delete shows inline confirm with turn count before truncating", async () => {
  const deletes: string[] = [];
  vi.stubGlobal("fetch", stubResumeThread((u) => deletes.push(u)));
  render(<ChatPanel />);
  await waitFor(() => expect(screen.getByText("prior")).toBeInTheDocument());
  await userEvent.click(screen.getByText("prior"));
  await waitFor(() => expect(screen.getByText(/first question/)).toBeInTheDocument());

  // Delete the FIRST turn (index 0) so turnsToRemove=2: confirms count includes all later turns.
  await userEvent.click(screen.getAllByRole("button", { name: /Delete this question/ })[0]);
  const dialog = screen.getByRole("dialog", { name: "Confirm delete" });
  // The confirm text mentions "1 later turn(s)" (the second turn).
  expect(dialog).toHaveTextContent(/1 later turn/);
  // The action button says "Delete 2 turns" (this + 1 later).
  expect(screen.getByRole("button", { name: /Delete 2 turns/ })).toBeInTheDocument();

  // Cancelling the confirm does NOT truncate.
  await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(deletes).toHaveLength(0);
  expect(screen.getByText(/first question/)).toBeInTheDocument();

  // Clicking delete on the last turn (index 1) gives turnsToRemove=1, button says "Delete 1 turn".
  await userEvent.click(screen.getAllByRole("button", { name: /Delete this question/ })[1]);
  expect(screen.getByRole("button", { name: /Delete 1 turn/ })).toBeInTheDocument();
  // Confirming triggers the actual truncation.
  await userEvent.click(screen.getByRole("button", { name: /Delete 1 turn/ }));
  await waitFor(() => expect(deletes[0]).toContain("/messages/u2/after"));
});

test("inline context disclosure renders and toggles when metrics have context", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("token", { delta: "Answer [1]." }),
        frame("sources", { citations: [] }),
        frame("metrics", {
          metrics: {
            prompt_tokens: 300,
            answer_tokens: 50,
            reasoning_tokens: 0,
            overhead_tokens: 0,
            reasoning_ms: 0,
            answer_ms: 0,
            total_ms: 900,
            reused_previous_results: false,
            estimated: false,
            context_limit: 32768,
            context: [
              { label: "Instructions", chars: 400, tokens: 100 },
              { label: "Tool: retrieve_passages", chars: 800, tokens: 200 },
            ],
          },
        }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "ctx?{Enter}");
  await waitFor(() => expect(screen.getByText("Answer [1].")).toBeInTheDocument());

  // The context disclosure toggle is present and starts collapsed.
  const toggle = screen.getByTestId("inline-context");
  expect(toggle).toBeInTheDocument();
  const expandBtn = screen.getByRole("button", { name: "Show context breakdown" });
  expect(expandBtn).toHaveAttribute("aria-expanded", "false");
  // Context segments are not visible yet.
  expect(screen.queryByText("Instructions")).not.toBeInTheDocument();

  // Expanding reveals the context segments.
  await userEvent.click(expandBtn);
  expect(screen.getByRole("button", { name: "Collapse context breakdown" })).toHaveAttribute(
    "aria-expanded",
    "true",
  );
  expect(screen.getByText("Instructions")).toBeInTheDocument();
  expect(screen.getByText("Tool: retrieve_passages")).toBeInTheDocument();

  // Collapsing hides the segments again.
  await userEvent.click(screen.getByRole("button", { name: "Collapse context breakdown" }));
  expect(screen.queryByText("Instructions")).not.toBeInTheDocument();
});

test("composer draft restores from sessionStorage on remount", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response("[]", { status: 200 })));
  // Seed the draft before mounting.
  sessionStorage.setItem(chatDraftStorageKey("default", "operator", null), "saved draft text");

  render(<ChatPanel />);
  // The textarea must be initialised with the persisted draft.
  expect(screen.getByLabelText("Question")).toHaveValue("saved draft text");
});

test("composer draft is cleared after a successful send", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("token", { delta: "Reply." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "draft question");
  // Draft is persisted to sessionStorage as the user types.
  expect(sessionStorage.getItem(chatDraftStorageKey("default", "operator", null))).toBe("draft question");

  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText("Reply.")).toBeInTheDocument());

  // After a successful send the textarea is cleared and the draft key is removed.
  expect(screen.getByLabelText("Question")).toHaveValue("");
  expect(sessionStorage.getItem(chatDraftStorageKey("default", "operator", null))).toBeNull();
  expect(sessionStorage.getItem(chatDraftStorageKey("default", "operator", "thr-1"))).toBeNull();
});

// --- Multi-agent trace enrichments (issue #495) ---

test("selecting Quick mode sends agent_mode=quick on the stream request", async () => {
  let streamBody: Record<string, unknown> | null = null;
  vi.stubGlobal(
    "fetch",
    stubChat((init) => {
      streamBody = JSON.parse((init?.body as string) ?? "{}");
      return sseResponse([
        frame("meta", {}),
        frame("token", { delta: "Multi answer." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]);
    }),
  );

  render(<ChatPanel />);
  await userEvent.click(within(screen.getByRole("group", { name: "Chat level" })).getByRole("button", { name: "Quick" }));
  await userEvent.type(screen.getByLabelText("Question"), "multi test?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));

  await waitFor(() => expect(screen.getByText("Multi answer.")).toBeInTheDocument());
  expect(streamBody!.agent_mode).toBe("quick");
});

test("step with role renders agent tag in inline details", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", {}),
        frame("step", { trace_step: { kind: "plan", label: "Planning answer", role: "planner" } }),
        frame("token", { delta: "Plan answer." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "multi question?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));

  await waitFor(() => expect(screen.getByText("Plan answer.")).toBeInTheDocument());
  // Reopen the collapsed L2 narration: role=planner renders a colored Planner role tag.
  openL2Summaries();
  expect(screen.getByTestId("step-role-tag")).toHaveTextContent("Planner");
  expect(screen.getByTestId("step-role-tag")).toHaveStyle({ color: "#1558b0" });
});

test("verification step with verdict=pass renders green badge in inline details", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", {}),
        frame("step", {
          trace_step: { kind: "verification", label: "Verifying", role: "verifier", verdict: "pass" },
        }),
        frame("token", { delta: "Verified answer." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "verify this?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));

  await waitFor(() => expect(screen.getByText("Verified answer.")).toBeInTheDocument());
  openL2Summaries();
  const badge = screen.getByTestId("verdict-badge");
  expect(badge).toHaveTextContent("pass");
  expect(badge).toHaveStyle({ color: "#1a7f37" });
});

test("verification step with verdict=fail renders red badge in inline details", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", {}),
        frame("step", {
          trace_step: { kind: "verification", label: "Verifying", role: "verifier", verdict: "fail" },
        }),
        frame("token", { delta: "Failed answer." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "fail verify?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));

  await waitFor(() => expect(screen.getByText("Failed answer.")).toBeInTheDocument());
  openL2Summaries();
  const badge = screen.getByTestId("verdict-badge");
  expect(badge).toHaveTextContent("fail");
  expect(badge).toHaveStyle({ color: "#b00020" });
});

test("draft step shows attempt N dimmed when superseded in inline details", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", {}),
        frame("step", {
          trace_step: { kind: "draft", label: "Draft answer", role: "researcher", attempt: 1 },
        }),
        frame("step", {
          trace_step: { kind: "draft", label: "Draft answer", role: "researcher", attempt: 2 },
        }),
        frame("token", { delta: "Final answer." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "draft test?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));

  await waitFor(() => expect(screen.getByText("Final answer.")).toBeInTheDocument());
  // Reopen collapsed L2: attempt 1 is superseded; attempt 2 is the current draft.
  openL2Summaries();
  const supersededEl = screen.getByTestId("draft-step-superseded");
  expect(supersededEl).toBeInTheDocument();
  expect(supersededEl).toHaveTextContent(/attempt 1/);
  const currentEl = screen.getByTestId("draft-step-current");
  expect(currentEl).toBeInTheDocument();
  expect(currentEl).toHaveTextContent(/attempt 2/);
});

test("simple mode hides advanced controls and per-turn diagnostics but keeps daily controls", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", { rewritten_query: "invoice total", filters: { category: "Finance" } }),
        frame("step", { trace_step: { kind: "retrieval", label: "Retrieve" } }),
        frame("reasoning", { delta: "Looking up the invoices." }),
        frame("token", { delta: "The total is 42 [1]." }),
        frame("sources", {
          citations: [
            { index: 1, document_id: "d1", chunk_id: "c1", original_filename: "invoice.txt", snippet: "total 42" },
          ],
        }),
        frame("metrics", {
          metrics: {
            prompt_tokens: 300,
            answer_tokens: 50,
            reasoning_tokens: 0,
            overhead_tokens: 0,
            reasoning_ms: 0,
            answer_ms: 0,
            total_ms: 1200,
            reused_previous_results: false,
            estimated: false,
            context_limit: 32768,
            context: [{ label: "Instructions", chars: 200, tokens: 50 }],
          },
        }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel mode="simple" />);
  expect(screen.queryByRole("button", { name: "Composer options" })).toBeNull();
  expect(screen.queryByRole("region", { name: "Composer options menu" })).toBeNull();
  expect(screen.queryByRole("group", { name: "Chat level" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Speak" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Write" })).toBeNull();
  expect(screen.queryByRole("checkbox", { name: "Show reasoning" })).not.toBeInTheDocument();

  await userEvent.type(screen.getByLabelText("Question"), "what is the total?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText(/The total is 42/)).toBeInTheDocument());

  expect(screen.getByRole("group", { name: /Document bucket:/ })).toBeInTheDocument();
  openL2Summaries();
  expect(screen.queryByText(/searched for: invoice total/)).not.toBeInTheDocument();
  expect(screen.queryByText(/filtered to: Finance/)).not.toBeInTheDocument();
  expect(screen.queryByTestId("inline-details")).not.toBeInTheDocument();
  expect(screen.queryByTestId("inline-context")).not.toBeInTheDocument();
  expect(screen.getByRole("log", { name: "Conversation" })).not.toHaveTextContent("350 tok");
});

test("Simple mode always sends agent_mode=auto (auto-cascade), ignoring stored level", async () => {
  localStorage.setItem("doktok.chat.mode", '"agent"');
  let streamBody: Record<string, unknown> | null = null;
  vi.stubGlobal(
    "fetch",
    stubChat((init) => {
      streamBody = JSON.parse((init?.body as string) ?? "{}");
      return sseResponse([
        frame("meta", {}),
        frame("token", { delta: "Auto answer." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]);
    }),
  );

  render(<ChatPanel mode="simple" />);
  expect(screen.queryByRole("group", { name: "Chat level" })).toBeNull();
  await userEvent.type(screen.getByLabelText("Question"), "auto mode question");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));

  await waitFor(() => expect(screen.getByText("Auto answer.")).toBeInTheDocument());
  expect(streamBody!.agent_mode).toBe("auto");
  expect(streamBody!).not.toHaveProperty("reasoning");
});

test("switching UI mode preserves the composer draft and changes the visible controls", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response("[]", { status: 200 })));
  const { rerender } = render(<ChatPanel mode="simple" />);
  await userEvent.type(screen.getByLabelText("Question"), "Draft worth keeping");
  expect(screen.queryByRole("button", { name: "Composer options" })).toBeNull();
  expect(screen.queryByRole("checkbox", { name: "Show reasoning" })).not.toBeInTheDocument();
  expect(screen.queryByRole("group", { name: "Chat level" })).toBeNull();

  rerender(<ChatPanel mode="advanced" />);
  openOptionsMenu();
  expect(screen.getByLabelText("Question")).toHaveValue("Draft worth keeping");
  expect(screen.getByRole("group", { name: "Chat level" })).toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: "Show reasoning" })).toBeInTheDocument();

  rerender(<ChatPanel mode="simple" />);
  expect(screen.getByLabelText("Question")).toHaveValue("Draft worth keeping");
  expect(screen.queryByRole("button", { name: "Composer options" })).toBeNull();
  expect(screen.queryByRole("group", { name: "Chat level" })).toBeNull();
  expect(screen.queryByRole("checkbox", { name: "Show reasoning" })).not.toBeInTheDocument();
});

test("switching UI mode preserves an active stream", async () => {
  let finish: () => void = () => undefined;
  vi.stubGlobal(
    "fetch",
    stubChat(() => {
      const enc = new TextEncoder();
      const stream = new ReadableStream<Uint8Array>({
        start(controller) {
          controller.enqueue(enc.encode(frame("meta", {})));
          controller.enqueue(enc.encode(frame("token", { delta: "Still streaming." })));
          finish = () => {
            controller.enqueue(enc.encode(frame("sources", { citations: [] })));
            controller.enqueue(enc.encode(frame("done", { grounded: true })));
            controller.close();
          };
        },
      });
      return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    }),
  );

  const { rerender } = render(<ChatPanel mode="simple" />);
  await userEvent.type(screen.getByLabelText("Question"), "keep streaming");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText(/Still streaming/)).toBeInTheDocument());

  rerender(<ChatPanel mode="advanced" />);
  expect(screen.getByText(/Still streaming/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument();
  finish();
  await waitFor(() => expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument());
});

test("ChatPanel defaults to advanced for existing callers", () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response("[]", { status: 200 })));
  render(<ChatPanel />);
  openOptionsMenu();
  expect(screen.getByRole("group", { name: "Chat level" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Activity panel" })).toBeInTheDocument();
  expect(screen.getByRole("checkbox", { name: "Show reasoning" })).toBeInTheDocument();
});

function stubOneSourceAnswer() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/chat/memories/turn-status")) {
        return new Response(
          JSON.stringify({
            message_id: "m-bucket-1",
            items: [],
            rating: null,
            suppressed: false,
            learning_status: "completed",
          }),
          { status: 200 },
        );
      }
      if (url.includes("/api/v1/chat/memories/turn-rating")) {
        const body = JSON.parse(String(init?.body ?? "{}")) as { rating?: string | null };
        return new Response(
          JSON.stringify({
            message_id: "m-bucket-1",
            items: [],
            rating: body.rating ?? null,
            suppressed: false,
            learning_status: "completed",
          }),
          { status: 200 },
        );
      }
      return stubChat(() =>
        sseResponse([
          frame("meta", {}),
          frame("token", { delta: "See the invoice [1]." }),
          frame("sources", {
            citations: [
              { index: 1, document_id: "d1", chunk_id: "c1", original_filename: "invoice.txt", snippet: "total 42" },
            ],
          }),
          frame("done", { grounded: true, message_id: "m-bucket-1", learning_status: "completed" }),
        ]),
      )(input, init);
    }),
  );
}

async function askForOneSourceAnswer() {
  await userEvent.type(screen.getByLabelText("Question"), "where is the invoice?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText(/See the invoice/)).toBeInTheDocument());
}

test("simple mode hides Activity and shows T1 bucket with thumbnails, list and lightbox (#1081)", async () => {
  stubOneSourceAnswer();
  render(<ChatPanel mode="simple" />);
  expect(screen.queryByRole("complementary", { name: "Activity" })).not.toBeInTheDocument();
  expect(screen.queryByRole("tab", { name: "Activity" })).not.toBeInTheDocument();

  await askForOneSourceAnswer();
  expect(screen.queryByRole("complementary", { name: "Sources" })).not.toBeInTheDocument();
  expect(screen.getByRole("group", { name: /Document bucket:/ })).toBeInTheDocument();
  const thumbBtn = screen.getByRole("button", { name: "Thumbnails" });
  expect(thumbBtn).toHaveAttribute("aria-pressed", "true");

  // Lightbox opens full-size preview on thumbnail click and closes cleanly.
  await userEvent.click(screen.getByRole("button", { name: "Inspect invoice.txt" }));
  expect(screen.getByRole("dialog", { name: /Preview invoice\.txt/ })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Close preview" }));
  expect(screen.queryByRole("dialog", { name: /Preview invoice/ })).toBeNull();

  // List toggle shows rows and opens right-pane Document preview.
  await userEvent.click(screen.getByRole("button", { name: "List" }));
  expect(screen.getByRole("button", { name: "List" })).toHaveAttribute("aria-pressed", "true");
  await userEvent.click(screen.getByRole("button", { name: /invoice\.txt/ }));
  expect(screen.getByRole("complementary", { name: "Document preview" })).toBeInTheDocument();
  expect(screen.queryByRole("complementary", { name: "Sources" })).not.toBeInTheDocument();
});

test("simple sources open preview from lightbox even when right pane was collapsed", async () => {
  localStorage.setItem("doktok.chat.rightPaneCollapsed", "true");
  stubOneSourceAnswer();
  render(<ChatPanel mode="simple" />);
  await askForOneSourceAnswer();

  await userEvent.click(screen.getByRole("button", { name: "Inspect invoice.txt" }));
  await userEvent.click(screen.getByRole("button", { name: "Open document" }));
  expect(screen.getByRole("complementary", { name: "Document preview" })).toBeInTheDocument();
  expect(localStorage.getItem("doktok.chat.rightPaneCollapsed")).toBe("true");
});

test("advanced on-demand rail closes cleanly and Simple opens its own preview", async () => {
  stubOneSourceAnswer();
  const { rerender } = render(<ChatPanel mode="advanced" />);
  await askForOneSourceAnswer();
  expect(screen.queryByRole("complementary", { name: "Sources" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Activity panel" }));
  await userEvent.click(screen.getByRole("tab", { name: "Sources" }));
  expect(screen.getByRole("complementary", { name: "Sources" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Close sources panel" }));
  expect(screen.queryByRole("complementary", { name: "Sources" })).not.toBeInTheDocument();

  rerender(<ChatPanel mode="simple" />);
  expect(screen.queryByRole("complementary", { name: "Sources" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "List" }));
  await userEvent.click(screen.getByRole("button", { name: /invoice\.txt/ }));
  expect(screen.getByRole("complementary", { name: "Document preview" })).toBeInTheDocument();
});

test("simple document preview closes to the transcript without exposing Activity", async () => {
  stubOneSourceAnswer();
  render(<ChatPanel mode="simple" />);
  await askForOneSourceAnswer();
  await userEvent.click(screen.getByRole("button", { name: "List" }));
  await userEvent.click(screen.getByRole("button", { name: /invoice\.txt/ }));
  expect(screen.getByRole("complementary", { name: "Document preview" })).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Close document preview" }));
  expect(screen.queryByRole("complementary", { name: "Document preview" })).not.toBeInTheDocument();
  expect(screen.queryByRole("complementary", { name: "Activity" })).not.toBeInTheDocument();
  expect(screen.queryByRole("tab", { name: "Activity" })).not.toBeInTheDocument();
  expect(screen.getByText(/See the invoice/)).toBeInTheDocument();
});

test("switching from simple to advanced keeps transcript and Activity opens on demand", async () => {
  stubOneSourceAnswer();
  const { rerender } = render(<ChatPanel mode="simple" />);
  await askForOneSourceAnswer();
  expect(screen.queryByRole("complementary", { name: "Activity" })).not.toBeInTheDocument();

  rerender(<ChatPanel mode="advanced" />);
  expect(screen.queryByRole("complementary", { name: "Activity" })).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Activity panel" }));
  expect(screen.getByRole("complementary", { name: "Activity" })).toBeInTheDocument();
  expect(screen.getByText(/See the invoice/)).toBeInTheDocument();
});

test("S1 counts unique documents and opens preview from an aggregated row", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", {}),
        frame("token", { delta: "Both passages agree [1][2]." }),
        frame("sources", {
          citations: [
            { index: 1, document_id: "dSame", chunk_id: "c1", original_filename: "report.pdf", snippet: "weak snippet", relevance: 0.5, page_start: 2 },
            { index: 2, document_id: "dSame", chunk_id: "c2", original_filename: "report.pdf", snippet: "best snippet", relevance: 0.9, page_start: 1 },
          ],
        }),
        frame("done", { grounded: true }),
      ]),
    ),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "what do the reports say?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText(/Both passages agree/)).toBeInTheDocument());

  await userEvent.click(screen.getByRole("button", { name: /Sources 1 document/ }));
  const s1Region = screen.getByRole("region", { name: "Used sources" });
  expect(within(s1Region).getByText(/2 passages/)).toBeInTheDocument();
  expect(within(s1Region).getByText(/p\.1/)).toBeInTheDocument();
  expect(within(s1Region).getByText("best snippet")).toBeInTheDocument();
  await userEvent.click(within(s1Region).getByRole("button", { name: /report\.pdf/ }));
  expect(screen.getByRole("complementary", { name: "Document preview" })).toBeInTheDocument();
});

test("L2 renders one card per live step id, streams draft text, then shows duration and tokens", async () => {
  const enc = new TextEncoder();
  let ctrl!: ReadableStreamDefaultController<Uint8Array>;
  vi.stubGlobal(
    "fetch",
    stubChat((init) => {
      const body = new ReadableStream<Uint8Array>({
        start(c) {
          ctrl = c;
          init?.signal?.addEventListener("abort", () =>
            c.error(new DOMException("aborted", "AbortError")),
          );
        },
      });
      return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    }),
  );

  const { container } = render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "stream a draft");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument());

  ctrl.enqueue(enc.encode(frame("step_start", { step_id: "x1", trace_step: { id: "x1", kind: "compose", label: "Composing the answer", status: "running" } })));
  ctrl.enqueue(enc.encode(frame("step_progress", { step_id: "x1", delta: "Drafting live text" })));
  await waitFor(() => expect(screen.getByText("Drafting live text")).toBeInTheDocument());
  expect(container.querySelectorAll('[data-step-key="x1"]')).toHaveLength(1);
  expect(screen.getByTestId("l2-summary")).toHaveAttribute("aria-expanded", "true");

  ctrl.enqueue(enc.encode(frame("step", { trace_step: { id: "x1", kind: "compose", label: "Composing the answer", status: "done", duration_ms: 1200, input_tokens: 100, output_tokens: 20 } })));
  ctrl.enqueue(enc.encode(frame("token", { delta: "Final answer." })));
  ctrl.enqueue(enc.encode(frame("sources", { citations: [] })));
  ctrl.enqueue(enc.encode(frame("done", { grounded: true })));
  ctrl.close();

  await waitFor(() => expect(screen.getByText("Final answer.")).toBeInTheDocument());
  await waitFor(() =>
    expect(screen.getByTestId("l2-summary")).toHaveAttribute("aria-expanded", "false"),
  );
  const summary = screen.getByTestId("l2-summary");
  expect(summary).toHaveTextContent("1 step");
  expect(summary).toHaveTextContent("↑ 100 ↓ 20");

  await userEvent.click(summary);
  expect(container.querySelectorAll('[data-step-key="x1"]')).toHaveLength(1);
  const card = container.querySelector('[data-step-key="x1"]') as HTMLElement;
  expect(within(card).getByText("1.2s")).toBeInTheDocument();
  expect(within(card).getByText("↑ 100 ↓ 20")).toBeInTheDocument();
});

test("Filter conversations narrows the sidebar thread list by title", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/chat/threads")) {
        return new Response(
          JSON.stringify([
            { id: "t-a", title: "Invoice totals", created_at: "2026-06-14T00:00:00Z", updated_at: "2026-06-14T00:00:00Z", message_count: 2 },
            { id: "t-b", title: "Holiday plan", created_at: "2026-06-14T00:00:00Z", updated_at: "2026-06-14T00:00:00Z", message_count: 2 },
          ]),
          { status: 200 },
        );
      }
      return new Response("[]", { status: 200 });
    }),
  );

  render(<ChatPanel />);
  await waitFor(() => expect(screen.getByText("Invoice totals")).toBeInTheDocument());
  expect(screen.getByText("Holiday plan")).toBeInTheDocument();

  await userEvent.type(screen.getByLabelText("Filter conversations"), "invoice");
  expect(screen.getByText("Invoice totals")).toBeInTheDocument();
  expect(screen.queryByText("Holiday plan")).not.toBeInTheDocument();

  await userEvent.clear(screen.getByLabelText("Filter conversations"));
  expect(screen.getByText("Holiday plan")).toBeInTheDocument();
});


test("stopping during draft keeps partial draft and ends running steps without ticking timers", async () => {
  const enc = new TextEncoder();
  let ctrl!: ReadableStreamDefaultController<Uint8Array>;
  vi.stubGlobal(
    "fetch",
    stubChat((init) => {
      const body = new ReadableStream<Uint8Array>({
        start(c) {
          ctrl = c;
          init?.signal?.addEventListener("abort", () =>
            c.error(new DOMException("aborted", "AbortError")),
          );
        },
      });
      return new Response(body, { status: 200, headers: { "Content-Type": "text/event-stream" } });
    }),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "draft then stop");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument());

  ctrl.enqueue(enc.encode(frame("step_start", { trace_step: { id: "d1", kind: "draft", label: "Drafting answer", status: "running" } })));
  ctrl.enqueue(enc.encode(frame("step_progress", { step_id: "d1", delta: "Partial draft before stop" })));
  await waitFor(() => expect(screen.getByText("Partial draft before stop")).toBeInTheDocument());
  await userEvent.click(screen.getByRole("button", { name: "Stop" }));

  await waitFor(() => expect(screen.getByText("Generation stopped.")).toBeInTheDocument());
  const summary = screen.getByTestId("l2-summary");
  expect(summary).toHaveTextContent("stopped");
  expect(summary).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByTestId("running-elapsed")).not.toBeInTheDocument();

  await userEvent.click(summary);
  expect(screen.queryByTestId("running-elapsed")).not.toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: /Drafting answer/ }));
  expect(screen.getAllByText("Partial draft before stop").length).toBeGreaterThan(0);
});

test("resuming another conversation resets expanded L2 and skips orphan trailing user message", async () => {
  const mk = (id: string, answer: string, reason: string) => ({
    id, role: "assistant", content: answer, created_at: "2026-06-14T00:00:01Z", reasoning: reason,
  });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = input.toString();
      if (url.includes("/threads/tA/messages")) {
        return new Response(JSON.stringify([
          { id: "a1", role: "user", content: "qA", created_at: "2026-06-14T00:00:00Z" },
          mk("a2", "answer A", "reasoning A"),
        ]), { status: 200 });
      }
      if (url.includes("/threads/tB/messages")) {
        return new Response(JSON.stringify([
          { id: "b1", role: "user", content: "qB", created_at: "2026-06-14T00:00:00Z" },
          mk("b2", "answer B", "reasoning B"),
          { id: "b3", role: "user", content: "orphan question without reply", created_at: "2026-06-14T00:00:02Z" },
        ]), { status: 200 });
      }
      if (url.includes("/api/v1/chat/threads")) {
        return new Response(JSON.stringify([
          { id: "tA", title: "Thread Alpha", created_at: "2026-06-14T00:00:00Z", updated_at: "2026-06-14T00:00:01Z", message_count: 2 },
          { id: "tB", title: "Thread Beta", created_at: "2026-06-14T00:00:00Z", updated_at: "2026-06-14T00:00:02Z", message_count: 3 },
        ]), { status: 200 });
      }
      return new Response("[]", { status: 200 });
    }),
  );

  render(<ChatPanel />);
  await waitFor(() => expect(screen.getByText("Thread Alpha")).toBeInTheDocument());
  await userEvent.click(screen.getByText("Thread Alpha"));
  await waitFor(() => expect(screen.getByText("answer A")).toBeInTheDocument());
  await userEvent.click(screen.getByTestId("l2-summary"));
  expect(screen.getByText(/reasoning A/)).toBeInTheDocument();

  await userEvent.click(screen.getByText("Thread Beta"));
  await waitFor(() => expect(screen.getByText("answer B")).toBeInTheDocument());
  expect(screen.getByTestId("l2-summary")).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByText(/reasoning B/)).not.toBeInTheDocument();
  expect(screen.queryByText("orphan question without reply")).not.toBeInTheDocument();
});

test("legacy localStorage chat modes migrate and persist on load", async () => {
  localStorage.setItem("doktok.chat.mode", '"classic"');
  const first = render(<ChatPanel mode="advanced" />);
  expect(within(screen.getByRole("group", { name: "Chat level" })).getByRole("button", { name: "Deep" })).toHaveAttribute("aria-pressed", "true");
  expect(localStorage.getItem("doktok.chat.mode")).toBe('"deep"');
  first.unmount();

  localStorage.setItem("doktok.chat.mode", '"agent"');
  render(<ChatPanel mode="advanced" />);
  expect(within(screen.getByRole("group", { name: "Chat level" })).getByRole("button", { name: "Agentic" })).toHaveAttribute("aria-pressed", "true");
  expect(localStorage.getItem("doktok.chat.mode")).toBe('"agentic"');
});

test("S1 shows cited sources first plus also-retrieved consulted sources with original indices", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", {}),
        frame("token", { delta: "Paid 751.68 [2]." }),
        frame("sources", {
          citations: [
            { index: 1, document_id: "d1", chunk_id: "c1", original_filename: "a.pdf", title: "A", snippet: "s1", relevance: 0.8, cited: false },
            { index: 2, document_id: "d2", chunk_id: "c2", original_filename: "b.pdf", title: "B", snippet: "s2", relevance: 0.9, cited: true },
            { index: 3, document_id: "d3", chunk_id: "c3", original_filename: "c.pdf", title: "C", snippet: "s3", relevance: 0.7, cited: false },
          ],
        }),
        frame("done", { grounded: true }),
      ]),
    ),
  );
  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "how much allianz?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  const toggle = await screen.findByRole("button", { name: /Sources 3 documents/ });
  await userEvent.click(toggle);
  const region = screen.getByRole("region", { name: "Used sources" });
  expect(within(region).getByText("a.pdf")).toBeInTheDocument();
  expect(within(region).getByText("b.pdf")).toBeInTheDocument();
  expect(within(region).getByText("c.pdf")).toBeInTheDocument();
  expect(within(region).getAllByText(/also retrieved/)).toHaveLength(2);
  // Cited document b.pdf must be listed first in the region text order.
  const text = region.textContent ?? "";
  expect(text.indexOf("b.pdf")).toBeLessThan(text.indexOf("a.pdf"));
});

test("web citations open external links in a new tab instead of internal preview", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", {}),
        frame("token", { delta: "Web fact [1]." }),
        frame("sources", {
          citations: [
            { index: 1, document_id: "web:abc", chunk_id: "web-abc", original_filename: "example.org", title: "Web Page", url: "https://example.org/a", snippet: "Web fact", source_kind: "web", cited: true },
          ],
        }),
        frame("done", { grounded: true }),
      ]),
    ),
  );
  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "external fact?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  const toggle = await screen.findByRole("button", { name: /Sources 1 document/ });
  await userEvent.click(toggle);
  const region = screen.getByRole("region", { name: "Used sources" });
  const link = within(region).getByRole("link");
  expect(link.getAttribute("href")).toBe("https://example.org/a");
  expect(link.getAttribute("target")).toBe("_blank");
  expect(link.getAttribute("rel")).toContain("noopener");
});

test("unchecking Show reasoning sends reasoning=false explicitly in advanced mode", async () => {
  let streamBody: Record<string, unknown> | null = null;
  vi.stubGlobal(
    "fetch",
    stubChat((init) => {
      streamBody = JSON.parse((init?.body as string) ?? "{}");
      return sseResponse([frame("token", { delta: "ok" }), frame("done", { grounded: true })]);
    }),
  );
  render(<ChatPanel mode="advanced" />);
  openOptionsMenu();
  await userEvent.click(screen.getByLabelText("Show reasoning"));
  await userEvent.type(screen.getByLabelText("Question"), "quick check");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(streamBody).not.toBeNull());
  expect(streamBody!.reasoning).toBe(false);
});


test("Simple spine ladder renders expanded numbered stages with rich detail (#1081)", async () => {
  vi.stubGlobal(
    "fetch",
    stubChat(() =>
      sseResponse([
        frame("meta", {}),
        frame("step_start", { trace_step: { id: "s1", kind: "understand", label: "Understand, correct & translate", status: "running", detail: "working", at: new Date().toISOString() } }),
        frame("step_progress", { step_id: "s1", delta: "Live draft" }),
        frame("step", { trace_step: { id: "s1", kind: "understand", label: "Understand, correct & translate", status: "done", detail: "Standalone: Viviana Cotirlea citizenship\nKAG: Viviana Cotirlea —[RESIDES_IN]→ Berlin", at: new Date().toISOString(), duration_ms: 820, input_tokens: 100, output_tokens: 30 } }),
        frame("step", { trace_step: { id: "s2", kind: "draft", label: "Try answer & self-check", status: "done", detail: "Self-check: complete", at: new Date().toISOString(), duration_ms: 1100 } }),
        frame("token", { delta: "Final answer text." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]),
    ),
  );
  render(<ChatPanel mode="simple" />);
  await userEvent.type(screen.getByLabelText("Question"), "tell me about viviana");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText("Final answer text.")).toBeInTheDocument());

  const ladder = screen.getByTestId("chat-spine-ladder");
  expect(within(ladder).getByText("1. Understand, correct & translate")).toBeInTheDocument();
  expect(within(ladder).getByText("2. Try answer & self-check")).toBeInTheDocument();
  // Collapsed by default (#1118); source badges on rows, detail only after manual expand.
  expect(within(ladder).queryByText(/KAG: Viviana Cotirlea/)).toBeNull();
  expect(within(ladder).getByText("KAG")).toBeInTheDocument();
  const head1 = within(ladder).getByRole("button", { name: /1\. Understand, correct & translate/ });
  expect(head1).toHaveAttribute("aria-expanded", "false");
  await userEvent.click(head1);
  expect(within(ladder).getByText(/KAG: Viviana Cotirlea/)).toBeInTheDocument();
  const head2 = within(ladder).getByRole("button", { name: /2\. Try answer & self-check/ });
  expect(head2).toHaveAttribute("aria-expanded", "false");
  await userEvent.click(head2);
  expect(within(ladder).getByText("Self-check: complete")).toBeInTheDocument();
});

test("Bucket Good and R2 bucket tabs save one named favorite with Update (#1118)", async () => {
  stubOneSourceAnswer();
  render(<ChatPanel mode="simple" />);
  await askForOneSourceAnswer();
  const bucket = screen.getByRole("group", { name: /Document bucket:/ });
  const goodBtn = within(bucket).getByRole("button", { name: "Good" });
  expect(goodBtn).toHaveAttribute("aria-pressed", "false");
  expect(within(bucket).queryByRole("button", { name: "Favorite" })).toBeNull();
  await userEvent.click(goodBtn);
  expect(within(bucket).getByRole("button", { name: "Good" })).toHaveAttribute("aria-pressed", "true");

  const nameIn = within(bucket).getByRole("textbox", { name: "Favorite name" });
  await userEvent.clear(nameIn);
  await userEvent.type(nameIn, "Invoice proof");
  await userEvent.click(within(bucket).getByRole("button", { name: "Save favorite (1)" }));

  const { getFavoriteBuckets, getMessageRating } = await import("./chatBucketPrefs");
  const favs = getFavoriteBuckets();
  expect(favs).toHaveLength(1);
  expect(getMessageRating("m-bucket-1")).toBe("good");
  expect(favs[0].good).toBe(false); // message rating is separate from favorite doc-set flag
  expect(favs[0].docIds).toEqual(["d1"]);
  expect(favs[0].title).toBe("Invoice proof");
  expect(favs[0].description).toBeTruthy();
  expect(within(bucket).getByRole("button", { name: "Update favorite (1)" })).toBeInTheDocument();
  expect(within(bucket).getAllByRole("button", { name: /^(Save|Update) favorite/ })).toHaveLength(1);
});

test("newConversationNonce resets the active conversation without remounting (#1118)", async () => {
  stubOneSourceAnswer();
  const { rerender } = render(<ChatPanel mode="simple" newConversationNonce={0} />);
  await askForOneSourceAnswer();
  expect(screen.getByText(/See the invoice/)).toBeInTheDocument();
  rerender(<ChatPanel mode="simple" newConversationNonce={1} />);
  await waitFor(() => expect(screen.queryByText(/See the invoice/)).toBeNull());
});

test("topbar Sources button opens the evidence dock in Advanced", async () => {
  stubOneSourceAnswer();
  render(<ChatPanel mode="advanced" />);
  await askForOneSourceAnswer();
  const topSources = screen.getByRole("button", { name: "Sources" });
  await userEvent.click(topSources);
  expect(screen.getByRole("complementary", { name: "Sources" })).toBeInTheDocument();
});

test("Speak language pills render full names in Advanced composer", async () => {
  vi.stubGlobal("fetch", vi.fn(async () => new Response("[]", { status: 200 })));
  render(<ChatPanel mode="advanced" />);
  await userEvent.click(screen.getByRole("button", { name: "Speak" }));
  expect(screen.getByRole("button", { name: "Voice language Deutsch" })).toHaveTextContent("Deutsch");
  expect(screen.getByRole("button", { name: "Voice language Română" })).toHaveTextContent("Română");
});

test("Simple mic button opens EN/DE/RO flag picker and starts dictation in chosen language (#1083)", async () => {
  class FakeRec {
    static instances: FakeRec[] = [];
    lang = "";
    continuous = false;
    interimResults = false;
    processLocally?: boolean;
    onstart: (() => void) | null = null;
    onend: (() => void) | null = null;
    onresult: ((e: unknown) => void) | null = null;
    onerror: ((e: unknown) => void) | null = null;
    constructor() { FakeRec.instances.push(this); }
    start() { this.onstart?.(); }
    stop() { this.onend?.(); }
    abort() { this.onend?.(); }
  }
  const prev = (window as unknown as Record<string, unknown>).SpeechRecognition;
  (window as unknown as Record<string, unknown>).SpeechRecognition = FakeRec;
  try {
    render(<ChatPanel mode="simple" />);
    const mic = screen.getByRole("button", { name: "Speak question (choose language)" });
    await userEvent.click(mic);
    expect(screen.getByRole("menu", { name: "Voice language" })).toBeInTheDocument();
    expect(FakeRec.instances).toHaveLength(0); // picker only — does not start until flag chosen

    // Escape dismisses without starting dictation.
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("menu", { name: "Voice language" })).toBeNull();

    await userEvent.click(screen.getByRole("button", { name: "Speak question (choose language)" }));
    await userEvent.click(screen.getByRole("menuitem", { name: "Speak in Română" }));
    expect(FakeRec.instances).toHaveLength(1);
    expect(FakeRec.instances[0].lang).toBe("ro-RO");
    expect(JSON.parse(localStorage.getItem("doktok.voice.lang") || "null")).toBe("ro");
    expect(screen.getByRole("button", { name: "Stop voice dictation" })).toBeInTheDocument();
  } finally {
    if (prev === undefined) delete (window as unknown as Record<string, unknown>).SpeechRecognition;
    else (window as unknown as Record<string, unknown>).SpeechRecognition = prev;
  }
});

// ---- Deep dive continuous flow & flattened history (#1192, supersedes #1152 pager) ----

function stubDeepDiveThread(
  initialMessages: Array<Record<string, unknown>>,
  opts?: { failStream?: boolean },
) {
  const serverMessages = initialMessages.map((m) => ({ ...m }));
  const streamBodies: Array<Record<string, unknown>> = [];
  const deleteUrls: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    if (init?.method === "DELETE" && url.includes("/messages/")) {
      deleteUrls.push(url);
      return new Response(null, { status: 204 });
    }
    if (url.endsWith("/api/v1/chat/stream")) {
      const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
      streamBodies.push(body);
      if (opts?.failStream) return new Response("boom", { status: 500 });
      return sseResponse([
        frame("meta", { agent_mode: "agentic" }),
        frame("step", { trace_step: { id: "j1", kind: "verification", label: "Checking answer against sources", role: "verifier", status: "done", duration_ms: 1200, verdict: "pass", output_summary: "Quelle geprueft: 17.12.2025" } }),
        frame("token", { delta: "deep dive verified answer" }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true, agent_mode: "agentic" }),
      ]);
    }
    if (url.includes("/threads/t1/messages")) {
      return new Response(JSON.stringify(serverMessages), { status: 200 });
    }
    if (url.includes("/api/v1/chat/threads")) {
      return new Response(JSON.stringify([
        { id: "t1", title: "prior", created_at: "2026-06-14T00:00:00Z", updated_at: "2026-06-14T00:00:03Z", message_count: serverMessages.length },
      ]), { status: 200 });
    }
    return new Response("[]", { status: 200 });
  });
  return { fetchMock, streamBodies, deleteUrls };
}

test("Deep dive appends a new Agentic turn at the bottom on the same thread without overwriting or a version pager", async () => {
  const { fetchMock, streamBodies, deleteUrls } = stubDeepDiveThread([
    { id: "u1", role: "user", content: "first question", created_at: "2026-06-14T00:00:00Z" },
    { id: "a1", role: "assistant", content: "original v1 answer", agent_mode: "auto", created_at: "2026-06-14T00:00:01Z" },
    { id: "u2", role: "user", content: "second question", created_at: "2026-06-14T00:00:02Z" },
    { id: "a2", role: "assistant", content: "second answer untouched", agent_mode: "auto", created_at: "2026-06-14T00:00:03Z" },
  ]);
  vi.stubGlobal("fetch", fetchMock);
  const { container } = render(<ChatPanel />);
  await waitFor(() => expect(screen.getByText("prior")).toBeInTheDocument());
  await userEvent.click(screen.getByText("prior"));
  await waitFor(() => expect(screen.getByText("second question")).toBeInTheDocument());

  const buttons = screen.getAllByRole("button", { name: "Deep dive" });
  expect(buttons).toHaveLength(2);
  await userEvent.click(buttons[0]);

  await waitFor(() => expect(screen.getByText("deep dive verified answer")).toBeInTheDocument());
  expect(streamBodies).toHaveLength(1);
  expect(streamBodies[0].target_user_message_id).toBeUndefined();
  expect(streamBodies[0].force_agentic).toBe(true);
  expect(streamBodies[0].agent_mode).toBe("agentic");
  expect(streamBodies[0].thread_id).toBe("t1");
  expect(streamBodies[0].history).toEqual([]);
  expect(deleteUrls).toEqual([]);

  // Continuous flow: original turn 0, turn 1 and the new deep dive turn all visible top-to-bottom.
  expect(screen.getByText("original v1 answer")).toBeInTheDocument();
  expect(screen.getByText("second answer untouched")).toBeInTheDocument();
  const items = Array.from(container.querySelectorAll("li.chat-exchange"));
  expect(items).toHaveLength(3);
  expect(items[0]).toHaveTextContent("original v1 answer");
  expect(items[1]).toHaveTextContent("second answer untouched");
  expect(items[2]).toHaveTextContent("deep dive verified answer");
  expect(container.querySelector(".chat-ver-pager")).toBeNull();
  expect(screen.queryByRole("group", { name: "Answer versions" })).toBeNull();
  // Only the new agentic turn lacks Deep dive; original non-agentic turns keep it.
  expect(screen.getAllByRole("button", { name: "Deep dive" })).toHaveLength(2);
});

test("Deep dive without a thread_id passes priorHistory of all previous turns and force_agentic", async () => {
  const streamBodies: Array<Record<string, unknown>> = [];
  let call = 0;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.endsWith("/api/v1/chat/threads") && init?.method === "POST") {
      return new Response("unavailable", { status: 503 }); // thread persistence unavailable -> stateless
    }
    if (url.endsWith("/api/v1/chat/stream")) {
      call += 1;
      streamBodies.push(JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>);
      return sseResponse([
        frame("meta", {}),
        frame("token", { delta: call === 1 ? "stateless first answer" : "stateless deep dive answer" }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true, agent_mode: call === 1 ? "auto" : "agentic" }),
      ]);
    }
    if (url.includes("/api/v1/chat/threads")) return new Response("[]", { status: 200 });
    return new Response("[]", { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<ChatPanel />);

  await userEvent.type(screen.getByLabelText("Question"), "stateless q1");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText("stateless first answer")).toBeInTheDocument());

  await userEvent.click(screen.getByRole("button", { name: "Deep dive" }));
  await waitFor(() => expect(screen.getByText("stateless deep dive answer")).toBeInTheDocument());
  expect(streamBodies[1].thread_id).toBeNull();
  expect(streamBodies[1].force_agentic).toBe(true);
  expect(streamBodies[1].agent_mode).toBe("agentic");
  expect(streamBodies[1].history).toEqual([
    { role: "user", content: "stateless q1" },
    { role: "assistant", content: "stateless first answer" },
  ]);
  expect(screen.getByText("stateless first answer")).toBeInTheDocument();
  expect(document.querySelector(".chat-ver-pager")).toBeNull();
});

test("Resume flattens previous_answers chronologically without pager and protects superseded rows from edit/delete", async () => {
  const { fetchMock, deleteUrls } = stubDeepDiveThread([
    { id: "u1", role: "user", content: "only question", created_at: "2026-06-14T00:00:00Z" },
    {
      id: "a1", role: "assistant", content: "agentic verified answer", agent_mode: "agentic",
      previous_answers: [
        {
          content: "old non-agentic answer",
          citations: [{ index: 92, document_id: "doc-92", chunk_id: "c92", original_filename: "a.pdf", snippet: "s", cited: true }],
          steps: [{ id: "p1", kind: "retrieve", label: "Searching your documents", status: "done", detail: null, output_summary: "12 Treffer" }],
          agent_mode: "auto",
          created_at: "2026-06-14T00:00:01Z",
        },
      ],
      created_at: "2026-06-14T00:05:00Z",
    },
    { id: "u2", role: "user", content: "follow-up question", created_at: "2026-06-14T00:06:00Z" },
    { id: "a2", role: "assistant", content: "follow-up answer", agent_mode: "auto", created_at: "2026-06-14T00:06:05Z" },
  ]);
  vi.stubGlobal("fetch", fetchMock);
  const { container } = render(<ChatPanel />);
  await waitFor(() => expect(screen.getByText("prior")).toBeInTheDocument());
  await userEvent.click(screen.getByText("prior"));

  await waitFor(() => expect(screen.getByText("agentic verified answer")).toBeInTheDocument());
  expect(screen.getByText("old non-agentic answer")).toBeInTheDocument();
  const items = Array.from(container.querySelectorAll("li.chat-exchange"));
  expect(items).toHaveLength(3);
  expect(items[0]).toHaveTextContent("old non-agentic answer");
  expect(items[1]).toHaveTextContent("agentic verified answer");
  expect(items[2]).toHaveTextContent("follow-up answer");
  expect(container.querySelector(".chat-ver-pager")).toBeNull();
  expect(screen.queryByRole("group", { name: "Answer versions" })).toBeNull();

  // Edit/Delete only on the two latest active versions (superseded row cannot delete wrong message).
  const editButtons = screen.getAllByRole("button", { name: "Edit this question and resubmit" });
  expect(editButtons).toHaveLength(2);
  await userEvent.click(editButtons[0]);
  await userEvent.click(screen.getByRole("button", { name: "Edit & resubmit" }));
  await waitFor(() => expect(deleteUrls.length).toBe(1));
  expect(deleteUrls[0]).toContain("/messages/u1/after");
});

test("Cmd/Ctrl+Shift+Enter sends composer text with force_agentic and clears composer", async () => {
  vi.stubGlobal("fetch", stubChat(() =>
    sseResponse([frame("meta", {}), frame("token", { delta: "Agentic answer" }), frame("done", { grounded: true, agent_mode: "agentic" })]),
  ));
  const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
  render(<ChatPanel />);
  const input = screen.getByLabelText("Question");
  await userEvent.type(input, "force this question");
  fireEvent.keyDown(window, { key: "Enter", ctrlKey: true, shiftKey: true });

  await waitFor(() => expect(screen.getByText(/Agentic answer/)).toBeInTheDocument());
  expect(input).toHaveValue("");
  const streamCalls = fetchMock.mock.calls.filter(([u]) => String(u).endsWith("/api/v1/chat/stream"));
  expect(streamCalls.length).toBe(1);
  const body = JSON.parse(String(streamCalls[0][1]?.body)) as Record<string, unknown>;
  expect(body.force_agentic).toBe(true);
  expect(body.agent_mode).toBe("agentic");
});

test("'!' prefix strips marker and forces Agentic with force_agentic", async () => {
  vi.stubGlobal("fetch", stubChat(() =>
    sseResponse([frame("meta", {}), frame("token", { delta: "Bang answer" }), frame("done", { grounded: true, agent_mode: "agentic" })]),
  ));
  const fetchMock = globalThis.fetch as unknown as ReturnType<typeof vi.fn>;
  render(<ChatPanel />);
  const input = screen.getByLabelText("Question");
  await userEvent.type(input, "!find passport");
  await userEvent.keyboard("{Enter}");

  await waitFor(() => expect(screen.getByText(/Bang answer/)).toBeInTheDocument());
  const streamCalls = fetchMock.mock.calls.filter(([u]) => String(u).endsWith("/api/v1/chat/stream"));
  const body = JSON.parse(String(streamCalls[0][1]?.body)) as Record<string, unknown>;
  expect(body.question).toBe("find passport");
  expect(body.force_agentic).toBe(true);
  expect(body.agent_mode).toBe("agentic");
  expect(screen.getByText("find passport")).toBeInTheDocument();
});

test("Failed Deep dive stream keeps the previous answer and appends no turn or version pager", async () => {
  const { fetchMock } = stubDeepDiveThread([
    { id: "u1", role: "user", content: "q1", created_at: "2026-06-14T00:00:00Z" },
    { id: "a1", role: "assistant", content: "original answer safe", agent_mode: "auto", created_at: "2026-06-14T00:00:01Z" },
  ], { failStream: true });
  vi.stubGlobal("fetch", fetchMock);
  const { container } = render(<ChatPanel />);
  await waitFor(() => expect(screen.getByText("prior")).toBeInTheDocument());
  await userEvent.click(screen.getByText("prior"));
  await waitFor(() => expect(screen.getByText("original answer safe")).toBeInTheDocument());

  await userEvent.click(screen.getByRole("button", { name: "Deep dive" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Deep dive" })).toBeEnabled());
  expect(screen.getByText("original answer safe")).toBeInTheDocument();
  expect(container.querySelectorAll("li.chat-exchange")).toHaveLength(1);
  expect(container.querySelector(".chat-ver-pager")).toBeNull();
  expect(screen.queryByRole("group", { name: "Answer versions" })).toBeNull();
});

test("inline [92] citation resolves non-contiguous citation index to its document", async () => {
  const opened: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.endsWith("/api/v1/chat/stream")) {
      return sseResponse([
        frame("meta", {}),
        frame("token", { delta: "Das jüngste Schreiben ist vom 16.12.2026 [92]." }),
        frame("sources", {
          citations: [
            { index: 92, document_id: "doc-6904", chunk_id: "c92", original_filename: "0006904.pdf", snippet: "Kontrolle", relevance: 0.9, cited: true },
            { index: 4, document_id: "doc-decoy", chunk_id: "c4", original_filename: "decoy.pdf", snippet: "other", relevance: 0.8, cited: false },
          ],
        }),
        frame("done", { grounded: true }),
      ]);
    }
    if (url.includes("/api/v1/documents/")) {
      return new Response("not found", { status: 404 });
    }
    if (init?.method === "POST" && url.endsWith("/api/v1/chat/threads")) {
      return new Response(JSON.stringify({ id: "thr-1", title: "", message_count: 0 }), { status: 200 });
    }
    return new Response("[]", { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<ChatPanel onOpenDocument={(id) => opened.push(id)} />);
  await userEvent.type(screen.getByLabelText("Question"), "letzter Brief");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));

  const citeBtn = await screen.findByTitle("Open source [92]");
  await userEvent.click(citeBtn);
  expect(await screen.findByLabelText("Document preview")).toBeInTheDocument();
  const detailUrls = fetchMock.mock.calls.map(([u]) => String(u)).filter((u) => u.includes("/api/v1/documents/"));
  expect(detailUrls.some((u) => u.includes("/api/v1/documents/doc-6904"))).toBe(true);
  expect(detailUrls.some((u) => u.includes("/api/v1/documents/doc-decoy"))).toBe(false);

  // Advanced InlineSourcesS1 shows [92] marker badge too.
  await userEvent.click(screen.getByRole("button", { name: /Sources 2 documents/ }));
  expect(screen.getByRole("region", { name: "Used sources" })).toHaveTextContent("[92]");
  expect(opened).toEqual([]);
});

test("AnswerBlock inline [92] calls onOpenDocument with the document mapped to citation index 92", async () => {
  const opened: string[] = [];
  render(
    <AnswerBlock
      mode="advanced"
      onOpenDocument={(id) => opened.push(id)}
      turn={{
        question: "letzter Brief",
        reasoning: "",
        steps: [],
        answer: "Der Brief vom 16.12.2026 [92] und ältere Briefe [93] [32].",
        citations: [
          { index: 32, document_id: "doc-5894", chunk_id: "c32", original_filename: "0005894.pdf", snippet: "s", cited: true },
          { index: 92, document_id: "doc-6904", chunk_id: "c92", original_filename: "0006904.pdf", snippet: "s", cited: true },
          { index: 93, document_id: "doc-6077", chunk_id: "c93", original_filename: "0006077.pdf", snippet: "s", cited: true },
        ],
        memories: [],
        savedMemories: [],
        rewrittenQuery: null,
        filters: null,
        grounded: true,
        streaming: false,
        ranking: [],
        metrics: null,
        stopped: false,
      }}
    />,
  );
  await userEvent.click(screen.getByTitle("Open source [92]"));
  expect(opened).toEqual(["doc-6904"]);
  await userEvent.click(screen.getByTitle("Open source [32]"));
  expect(opened).toEqual(["doc-6904", "doc-5894"]);
});

interface MemoryMockState {
  items: { id: string; text: string }[];
  rating: "good" | "bad" | null;
  suppressed: boolean;
}

function stubTurnMemoryEndpoints(opts?: { turnStatusCalls?: string[]; forgetCalls?: Record<string, unknown>[] }) {
  const states = new Map<string, MemoryMockState>();
  const getState = (mid: string): MemoryMockState => {
    let s = states.get(mid);
    if (!s) {
      s = { items: [], rating: null, suppressed: false, };
      states.set(mid, s);
    }
    return s;
  };
  return (input: RequestInfo | URL, init?: RequestInit): Response | null => {
    const url = typeof input === "string" ? input : input.toString();
    if (!url.includes("/api/v1/chat/memories/")) return null;
    const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
    if (url.endsWith("/memories/turn-status")) {
      opts?.turnStatusCalls?.push(String(body.message_id));
      const mid = String(body.message_id);
      const st = getState(mid);
      return new Response(
        JSON.stringify({
          message_id: mid,
          items: st.items,
          rating: st.rating,
          suppressed: st.suppressed,
          learning_status: "completed",
        }),
        { status: 200 },
      );
    }
    if (url.endsWith("/memories/turn-rating")) {
      const st = getState(String(body.message_id));
      st.rating = (body.rating as "good" | "bad" | null) ?? null;
      return new Response(
        JSON.stringify({ message_id: body.message_id, items: st.items, rating: st.rating, suppressed: st.suppressed, learning_status: "completed" }),
        { status: 200 },
      );
    }
    if (url.endsWith("/memories/forget-turn")) {
      opts?.forgetCalls?.push(body);
      const mid = String(body.message_id);
      const st = getState(mid);
      st.items = [];
      st.rating = "bad";
      st.suppressed = true;
      return new Response("[]", { status: 200 });
    }
    if (url.endsWith("/memories/restore-turn")) {
      const st = getState(String(body.message_id));
      st.suppressed = false;
      st.rating = (body.previous_rating as "good" | null) ?? null;
      return new Response("[]", { status: 200 });
    }
    return new Response("{}", { status: 200 });
  };
}

test("Not good is available once on zero-citation, memory-only and cited answers in both Simple and Advanced", async () => {
  for (const uiMode of ["simple", "advanced"] as const) {
    const memHandle = stubTurnMemoryEndpoints();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const handled = memHandle(input, init);
      if (handled) return handled;
      if (url.endsWith("/api/v1/chat/threads") && init?.method === "POST") {
        return new Response(
          JSON.stringify({ id: `thr-${uiMode}`, title: "", message_count: 0 }),
          { status: 200 },
        );
      }
      if (url.includes("/api/v1/chat/threads")) return new Response("[]", { status: 200 });
      const body = JSON.parse(String(init?.body ?? "{}")) as { question?: string };
      const q = body.question ?? "";
      if (q.includes("zero")) {
        return sseResponse([
          frame("token", { delta: "Zero citation answer" }),
          frame("sources", { citations: [] }),
          frame("done", { grounded: true, message_id: "m-zero", learning_status: "disabled" }),
        ]);
      }
      if (q.includes("memory")) {
        return sseResponse([
          frame("memory", { memories: [{ id: "mr-1", text: "Lives in Munich" }], saved_memories: [] }),
          frame("token", { delta: "Memory shortcut answer" }),
          frame("sources", { citations: [] }),
          frame("done", { grounded: true, message_id: "m-mem", learning_status: "skipped", answer_origin: "memory_only" }),
        ]);
      }
      return sseResponse([
        frame("token", { delta: "Cited document answer [1]." }),
        frame("sources", {
          citations: [{ index: 1, document_id: "d-cite", chunk_id: "c1", original_filename: "cite.pdf", snippet: "s", cited: true }],
        }),
        frame("done", { grounded: true, message_id: "m-cite", learning_status: "completed" }),
      ]);
    });
    vi.stubGlobal("fetch", fetchMock);

    const { unmount } = render(<ChatPanel mode={uiMode} />);
    for (const q of ["zero question", "memory question", "cited question"]) {
      await userEvent.type(screen.getByLabelText("Question"), q);
      await userEvent.click(screen.getByRole("button", { name: "Ask" }));
    }
    await waitFor(() => expect(screen.getByText(/Cited document answer/)).toBeInTheDocument());
    await waitFor(() => expect(screen.getAllByRole("button", { name: "Not good" })).toHaveLength(3));

    for (const text of [/Zero citation answer/, /Memory shortcut answer/, /Cited document answer/]) {
      const container = screen.getByText(text).closest(".chat-b-turn") as HTMLElement;
      expect(container).toBeTruthy();
      expect(within(container).getAllByRole("button", { name: "Good" })).toHaveLength(1);
      expect(within(container).getAllByRole("button", { name: "Not good" })).toHaveLength(1);
    }

    const memContainer = screen.getByText(/Memory shortcut answer/).closest(".chat-b-turn") as HTMLElement;
    const savedNote = within(memContainer).queryByText("Answered from memory");
    if (uiMode === "simple") {
      expect(savedNote).not.toBeNull();
      expect(savedNote!.classList.contains("cs-memory-note")).toBe(true);
    }
    unmount();
    vi.unstubAllGlobals();
    localStorage.clear();
    sessionStorage.clear();
  }
});

test("Shared-document turns rate independently by message_id and reload never re-fires forget-turn", async () => {
  const forgetBodies: Record<string, unknown>[] = [];
  const turnStatusIds: string[] = [];
  const memHandle = stubTurnMemoryEndpoints({ turnStatusCalls: turnStatusIds, forgetCalls: forgetBodies });
  const sharedCite = { index: 1, document_id: "doc-shared", chunk_id: "cs1", original_filename: "shared.pdf", snippet: "s", cited: true };

  const fetchImpl = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = typeof input === "string" ? input : input.toString();
    const handled = memHandle(input, init);
    if (handled) return handled;
    if (url.includes("/api/v1/chat/threads/thr-shared-docs/messages")) {
      return new Response(
        JSON.stringify([
          { id: "u-a", role: "user", content: "Question A", created_at: "2026-06-01T10:00:00Z" },
          { id: "a-msg-A", role: "assistant", content: "Answer A from shared doc [1].", citations: [sharedCite], grounded: true, learning_status: "completed", created_at: "2026-06-01T10:00:05Z" },
          { id: "u-b", role: "user", content: "Question B", created_at: "2026-06-01T11:00:00Z" },
          { id: "a-msg-B", role: "assistant", content: "Answer B from shared doc [1].", citations: [sharedCite], grounded: true, learning_status: "completed", created_at: "2026-06-01T11:00:05Z" },
        ]),
        { status: 200 },
      );
    }
    if (url.endsWith("/api/v1/chat/threads")) {
      return new Response(JSON.stringify([{ id: "thr-shared-docs", title: "Shared", message_count: 4 }]), { status: 200 });
    }
    return new Response("[]", { status: 200 });
  };

  vi.stubGlobal("fetch", vi.fn(fetchImpl));
  window.location.hash = "#/chat?thread=thr-shared-docs";
  try {
    const first = render(<ChatPanel mode="simple" />);
    await waitFor(() => expect(screen.getByText(/Answer A from shared doc/)).toBeInTheDocument());
    await waitFor(() => expect(screen.getByText(/Answer B from shared doc/)).toBeInTheDocument());

    const boxA = () => screen.getByText(/Answer A from shared doc/).closest(".chat-b-turn") as HTMLElement;
    const boxB = () => screen.getByText(/Answer B from shared doc/).closest(".chat-b-turn") as HTMLElement;

    fireEvent.click(within(boxA()).getByRole("button", { name: "Not good" }));
    await waitFor(() => expect(forgetBodies).toHaveLength(1));
    expect(forgetBodies[0]).toMatchObject({ message_id: "a-msg-A" });
    expect(within(boxA()).getByRole("button", { name: "Not good" })).toHaveAttribute("aria-pressed", "true");
    expect(within(boxB()).getByRole("button", { name: "Not good" })).toHaveAttribute("aria-pressed", "false");
    expect(turnStatusIds).toContain("a-msg-A");
    expect(turnStatusIds).toContain("a-msg-B");

    // Remount / reopen the thread later: no new forget-turn POST, A reflects server bad rating, B untouched.
    first.unmount();
    render(<ChatPanel mode="simple" />);
    await waitFor(() => expect(screen.getByText(/Answer B from shared doc/)).toBeInTheDocument());
    await waitFor(() =>
      expect(within(boxA()).getByRole("button", { name: "Not good" })).toHaveAttribute("aria-pressed", "true"),
    );
    expect(forgetBodies).toHaveLength(1);
    expect(within(boxB()).getByRole("button", { name: "Not good" })).toHaveAttribute("aria-pressed", "false");
    expect(screen.getAllByRole("button", { name: "Good" })).toHaveLength(2);
  } finally {
    window.location.hash = "";
    vi.unstubAllGlobals();
  }
});

test("Reloaded grounded=false renders ungrounded banner and previous_answers snapshots get no rating controls", async () => {
  const memHandle = stubTurnMemoryEndpoints();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const handled = memHandle(input, init);
      if (handled) return handled;
      if (url.includes("/api/v1/chat/threads/thr-grounded/messages")) {
        return new Response(
          JSON.stringify([
            { id: "u1", role: "user", content: "Q1", created_at: "2026-06-01T10:00:00Z" },
            {
              id: "a-ung",
              role: "assistant",
              content: "Ungrounded reload answer",
              citations: [],
              grounded: false,
              created_at: "2026-06-01T10:00:05Z",
              previous_answers: [
                { content: "Earlier archived snapshot answer", citations: [], created_at: "2026-06-01T09:59:00Z" },
              ],
            },
          ]),
          { status: 200 },
        );
      }
      if (url.endsWith("/api/v1/chat/threads")) {
        return new Response(JSON.stringify([{ id: "thr-grounded", title: "G", message_count: 2 }]), { status: 200 });
      }
      return new Response("[]", { status: 200 });
    }),
  );

  window.location.hash = "#/chat?thread=thr-grounded";
  try {
    render(<ChatPanel mode="simple" />);
    await waitFor(() => expect(screen.getByText(/Ungrounded reload answer/)).toBeInTheDocument());
    const currentBox = screen.getByText(/Ungrounded reload answer/).closest(".chat-b-turn") as HTMLElement;
    expect(within(currentBox).getByText(/isn't grounded in your documents/i)).toBeInTheDocument();
    const snapshotBox = screen.getByText(/Earlier archived snapshot answer/).closest(".chat-b-turn") as HTMLElement;
    expect(within(currentBox).getAllByRole("button", { name: "Not good" })).toHaveLength(1);
    expect(within(snapshotBox).queryByRole("button", { name: "Not good" })).toBeNull();
    expect(within(snapshotBox).queryByRole("button", { name: "Good" })).toBeNull();
  } finally {
    window.location.hash = "";
    vi.unstubAllGlobals();
  }
});
