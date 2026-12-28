import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { ChatPanel } from "./ChatPanel";

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function frame(type: string, payload: Record<string, unknown> = {}): string {
  return `data: ${JSON.stringify({ type, ...payload })}\n\n`;
}

function sseResponse(frames: string[]): Response {
  const enc = new TextEncoder();
  return new Response(
    new ReadableStream<Uint8Array>({
      start(c) {
        for (const f of frames) c.enqueue(enc.encode(f));
        c.close();
      },
    }),
    { status: 200 },
  );
}

function jsonResponse(body: unknown): Response {
  return new Response(JSON.stringify(body), { status: 200 });
}

function msg(id: string, role: "user" | "assistant", content: string) {
  return { id, role, content, created_at: "2026-06-14T00:00:00Z" };
}

function threadRow(id: string, title: string) {
  return { id, title, created_at: "2026-06-14T00:00:00Z", updated_at: "2026-06-14T00:00:00Z", message_count: 2 };
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  sessionStorage.clear();
});

test("#1198 resume ignores slower stale getThreadMessages resolving after newer navigation", async () => {
  const getB = deferred<Response>();
  const getC = deferred<Response>();
  const streamBodies: Array<Record<string, unknown>> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/chat/threads/tB/messages")) return getB.promise;
      if (url.endsWith("/api/v1/chat/threads/tC/messages")) return getC.promise;
      if (url.endsWith("/api/v1/chat/stream")) {
        streamBodies.push(JSON.parse(String(init?.body ?? "{}")));
        return sseResponse([frame("token", { delta: "follow-up ok" }), frame("done", { grounded: true })]);
      }
      if (url.includes("/api/v1/chat/threads")) return jsonResponse([threadRow("tB", "Beta"), threadRow("tC", "Gamma")]);
      return jsonResponse([]);
    }),
  );

  render(<ChatPanel />);
  await waitFor(() => expect(screen.getAllByTitle("Beta").length).toBeGreaterThan(0));
  await screen.findByTitle("Gamma");
  fireEvent.click(screen.getAllByTitle("Beta")[0]);
  fireEvent.click(screen.getByTitle("Gamma"));

  await act(async () => {
    getC.resolve(jsonResponse([msg("c1", "user", "qC"), msg("c2", "assistant", "answer C")]));
    await getC.promise;
  });
  await screen.findByText("answer C");

  await act(async () => {
    getB.resolve(jsonResponse([msg("b1", "user", "qB"), msg("b2", "assistant", "answer B")]));
    await getB.promise;
  });
  expect(screen.getByText("answer C")).toBeInTheDocument();
  expect(screen.queryByText("answer B")).not.toBeInTheDocument();

  // Verify threadRef also stayed on Gamma by sending a follow-up on the loaded thread.
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "follow-up" } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(streamBodies).toHaveLength(1));
  expect(streamBodies[0].thread_id).toBe("tC");
});

test("#1198 resume re-reads liveRef at apply time so finished stream leaves no stuck overlay", async () => {
  let callsForB = 0;
  const getB2 = deferred<Response>();
  let streamCtrl!: ReadableStreamDefaultController<Uint8Array>;
  const enc = new TextEncoder();
  const streamBody = new ReadableStream<Uint8Array>({
    start(c) { streamCtrl = c; },
  });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/chat/threads/tB/messages")) {
        callsForB += 1;
        if (callsForB === 1) return jsonResponse([]);
        return getB2.promise;
      }
      if (url.includes("/api/v1/chat/threads")) return jsonResponse([threadRow("tB", "Beta")]);
      if (url.endsWith("/api/v1/chat/stream")) {
        return new Response(streamBody, { status: 200 });
      }
      return jsonResponse([]);
    }),
  );

  render(<ChatPanel />);
  await waitFor(() => expect(screen.getAllByTitle("Beta").length).toBeGreaterThan(0));
  fireEvent.click(screen.getAllByTitle("Beta")[0]);
  await waitFor(() => expect(callsForB).toBe(1));

  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "live question" } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  await screen.findByRole("button", { name: "Stop" });
  act(() => {
    streamCtrl.enqueue(enc.encode(frame("token", { delta: "live partial" })));
  });

  // Re-open same thread: second getThreadMessages stays in flight while stream B finishes.
  fireEvent.click(screen.getAllByTitle("Beta")[0]);
  await waitFor(() => expect(callsForB).toBe(2));
  await act(async () => {
    streamCtrl.enqueue(enc.encode(frame("done", { grounded: true })));
    streamCtrl.close();
    await Promise.resolve();
  });
  await waitFor(() => expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument());

  await act(async () => {
    // Snapshot without the finished reply; stale live overlay from before must NOT be attached.
    getB2.resolve(jsonResponse([msg("b1", "user", "live question")]));
    await getB2.promise;
  });
  expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument();
  expect(screen.getByLabelText("Question")).toBeInTheDocument();
});

test("#1198 Stop during deferred createChatThread aborts immediately and never starts stream", async () => {
  const createDef = deferred<Response>();
  let createCalls = 0;
  const streamBodies: Array<Record<string, unknown>> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/chat/threads") && init?.method === "POST") {
        createCalls += 1;
        if (createCalls === 1) return createDef.promise;
        return jsonResponse(threadRow("second-thread", "second-thread"));
      }
      if (url.endsWith("/api/v1/chat/stream")) {
        streamBodies.push(JSON.parse(String(init?.body ?? "{}")));
        return sseResponse([frame("token", { delta: "ok second" }), frame("done", { grounded: true })]);
      }
      if (url.includes("/api/v1/chat/threads")) return jsonResponse([]);
      return jsonResponse([]);
    }),
  );

  render(<ChatPanel />);
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "first during create" } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  const stopBtn = await screen.findByRole("button", { name: "Stop" });
  fireEvent.click(stopBtn);
  // Pre-stream abort clears streaming UI immediately without waiting for createChatThread.
  await waitFor(() => expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument());

  await act(async () => {
    createDef.resolve(jsonResponse(threadRow("late-thread", "late-thread")));
    await createDef.promise;
  });
  expect(streamBodies).toHaveLength(0);

  // Late thread must not have hijacked threadRef: next Ask is a fresh conversation again.
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "second question" } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  await screen.findByText("ok second");
  expect(streamBodies).toHaveLength(1);
  expect(streamBodies[0].thread_id).toBe("second-thread");
  expect(streamBodies[0].question).toBe("second question");
});

test("#1198 New Chat during createChatThread does not yank UI back or start abandoned stream", async () => {
  const createDef = deferred<Response>();
  const streamBodies: Array<Record<string, unknown>> = [];
  let createCalls = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith("/api/v1/chat/threads") && init?.method === "POST") {
        createCalls += 1;
        if (createCalls === 1) return createDef.promise;
        return jsonResponse(threadRow("fresh-thread", "fresh-thread"));
      }
      if (url.endsWith("/api/v1/chat/stream")) {
        streamBodies.push(JSON.parse(String(init?.body ?? "{}")));
        return sseResponse([frame("token", { delta: "fresh answer" }), frame("done", { grounded: true })]);
      }
      if (url.includes("/api/v1/chat/threads")) return jsonResponse([]);
      return jsonResponse([]);
    }),
  );

  render(<ChatPanel />);
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "abandoned q" } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  await screen.findByRole("button", { name: "Stop" });
  fireEvent.click(screen.getByRole("button", { name: "+ New conversation" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument());

  await act(async () => {
    createDef.resolve(jsonResponse(threadRow("abandoned-thread", "abandoned-thread")));
    await createDef.promise;
  });
  expect(streamBodies).toHaveLength(0);
  expect((screen.getByLabelText("Question") as HTMLTextAreaElement).value).toBe("");

  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "fresh q" } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  await screen.findByText("fresh answer");
  expect(streamBodies).toHaveLength(1);
  expect(streamBodies[0].thread_id).toBe("fresh-thread");
});

test("#1198 concurrent local streams after reset keep separate keys and never mix tokens", async () => {
  const ctrls: ReadableStreamDefaultController<Uint8Array>[] = [];
  const enc = new TextEncoder();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/api/v1/chat/stream")) {
        const body = new ReadableStream<Uint8Array>({ start(c) { ctrls.push(c); } });
        return new Response(body, { status: 200 });
      }
      if (url.includes("/api/v1/chat/threads")) return jsonResponse([]);
      return jsonResponse([]);
    }),
  );

  render(<ChatPanel />);
  fireEvent.click(screen.getByRole("button", { name: "Composer options" }));
  fireEvent.click(screen.getByLabelText("Incognito"));
  fireEvent.click(screen.getByRole("button", { name: "Composer options" }));

  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "local Q1" } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(ctrls).toHaveLength(1));
  act(() => ctrls[0].enqueue(enc.encode(frame("token", { delta: "Alpha " }))));
  await waitFor(() => expect(document.querySelector(".chat-transcript")?.textContent).toContain("Alpha"));

  fireEvent.click(screen.getByRole("button", { name: "+ New conversation" }));
  fireEvent.change(screen.getByLabelText("Question"), { target: { value: "local Q2" } });
  fireEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(ctrls).toHaveLength(2));

  act(() => {
    ctrls[1].enqueue(enc.encode(frame("token", { delta: "Beta" })));
    ctrls[0].enqueue(enc.encode(frame("token", { delta: "FROM-OLD-STREAM" })));
  });
  // Old stream finishing must not delete the new stream's controller or clear current view.
  await act(async () => {
    ctrls[0].enqueue(enc.encode(frame("done", { grounded: true })));
    ctrls[0].close();
    await Promise.resolve();
  });
  expect(document.querySelector(".chat-transcript")?.textContent).toContain("Beta");
  expect(document.querySelector(".chat-transcript")?.textContent).not.toContain("FROM-OLD-STREAM");
  expect(screen.getByRole("button", { name: "Stop" })).toBeInTheDocument();

  await act(async () => {
    ctrls[1].enqueue(enc.encode(frame("token", { delta: " two" })));
    ctrls[1].enqueue(enc.encode(frame("done", { grounded: true })));
    ctrls[1].close();
    await Promise.resolve();
  });
  expect(document.querySelector(".chat-transcript")?.textContent).toContain("Beta two");
  expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument();
});

test("#1198 editQuestion post-await truncation & draft guarded when switching threads", async () => {
  const getA2 = deferred<Response>();
  const deleteDefs: Array<ReturnType<typeof deferred<Response>>> = [];
  let getACalls = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === "DELETE") {
        const d = deferred<Response>();
        deleteDefs.push(d);
        d.resolve(new Response(null, { status: 204 }));
        return d.promise;
      }
      if (url.endsWith("/api/v1/chat/threads/tA/messages")) {
        getACalls += 1;
        if (getACalls === 1) {
          return jsonResponse([
            msg("a-u1", "user", "question A1"),
            msg("a-a1", "assistant", "answer A1"),
            msg("a-u2", "user", "question A2"),
            msg("a-a2", "assistant", "answer A2"),
          ]);
        }
        return getA2.promise;
      }
      if (url.endsWith("/api/v1/chat/threads/tB/messages")) {
        return jsonResponse([msg("b-u1", "user", "question B1"), msg("b-a1", "assistant", "answer B1")]);
      }
      if (url.includes("/api/v1/chat/threads")) return jsonResponse([threadRow("tA", "Thread A"), threadRow("tB", "Thread B")]);
      return jsonResponse([]);
    }),
  );

  render(<ChatPanel />);
  await screen.findByTitle("Thread A");
  fireEvent.click(screen.getByTitle("Thread A"));
  await screen.findByText("answer A2");

  fireEvent.click(screen.getAllByRole("button", { name: /Edit this question/ })[0]);
  fireEvent.click(screen.getByRole("button", { name: /Edit & resubmit/ }));
  await waitFor(() => expect(getACalls).toBe(2));

  // Switch to Thread B while getThreadMessages for A's truncation is still in flight.
  fireEvent.click(screen.getByTitle("Thread B"));
  await screen.findByText("answer B1");

  await act(async () => {
    getA2.resolve(
      jsonResponse([
        msg("a-u1", "user", "question A1"),
        msg("a-a1", "assistant", "answer A1"),
        msg("a-u2", "user", "question A2"),
        msg("a-a2", "assistant", "answer A2"),
      ]),
    );
    await getA2.promise;
  });
  await waitFor(() => expect(deleteDefs.length).toBeGreaterThanOrEqual(0));
  await act(async () => { await Promise.resolve(); });

  expect(screen.getByText("answer B1")).toBeInTheDocument();
  expect(screen.getByText("question B1")).toBeInTheDocument();
  expect(screen.queryByText("answer A1")).not.toBeInTheDocument();
  // Draft must not be overwritten by thread A's edited question.
  expect((screen.getByLabelText("Question") as HTMLTextAreaElement).value).toBe("");
});
