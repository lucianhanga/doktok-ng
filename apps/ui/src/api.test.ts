import { afterEach, expect, test, vi } from "vitest";

import {
  chatStream,
  eventToTraceStep,
  fetchDocumentIds,
  fetchDocuments,
  formatDuration,
  formatTokens,
  parseSse,
  processingRollup,
  type ProcessingSummary,
} from "./api";

afterEach(() => {
  vi.unstubAllGlobals();
});

test("eventToTraceStep prefers the structured payload and coerces delta-only frames", () => {
  // Newer backend: a structured TraceStep travels on the event.
  expect(
    eventToTraceStep({ type: "step", trace_step: { kind: "count", label: "Counting" } }),
  ).toEqual({ kind: "count", label: "Counting" });
  // Older backend: only a delta -> coerced to a generic step so the composition bar still renders.
  expect(eventToTraceStep({ type: "step", delta: "Using count_documents" })).toEqual({
    kind: "step",
    label: "Using count_documents",
  });
  // Nothing to show -> null (skipped by the handler).
  expect(eventToTraceStep({ type: "step" })).toBeNull();
});

test("parseSse extracts complete frames and carries the trailing partial", () => {
  const buffer =
    `event: meta\ndata: ${JSON.stringify({ type: "meta", rewritten_query: "q" })}\n\n` +
    `event: token\ndata: ${JSON.stringify({ type: "token", delta: "hi" })}\n\n` +
    'event: token\ndata: {"type": "token", "delta": "par'; // partial frame, no terminator

  const { events, rest } = parseSse(buffer);

  expect(events.map((e) => e.type)).toEqual(["meta", "token"]);
  expect(events[0].rewritten_query).toBe("q");
  expect(events[1].delta).toBe("hi");
  expect(rest).toContain('"delta": "par'); // the unterminated frame is carried forward
});

test("parseSse ignores malformed frames without throwing", () => {
  const buffer = "data: not-json\n\n" + `data: ${JSON.stringify({ type: "done", grounded: true })}\n\n`;
  const { events } = parseSse(buffer);
  expect(events).toHaveLength(1);
  expect(events[0].type).toBe("done");
});

test("formatDuration scales by magnitude and renders nothing for absent/zero", () => {
  expect(formatDuration(420)).toBe("420ms");
  expect(formatDuration(1500)).toBe("1.5s");
  expect(formatDuration(90_000)).toBe("1m 30s");
  // absent / non-positive / non-finite -> null so callers render nothing (no "0s"/"NaN")
  expect(formatDuration(0)).toBeNull();
  expect(formatDuration(null)).toBeNull();
  expect(formatDuration(undefined)).toBeNull();
  expect(formatDuration(Number.NaN)).toBeNull();
});

test("formatTokens scales to k and renders nothing for absent/zero", () => {
  expect(formatTokens(512)).toBe("512 tok");
  expect(formatTokens(1500)).toBe("1.5k tok");
  expect(formatTokens(0)).toBeNull();
  expect(formatTokens(null)).toBeNull();
  expect(formatTokens(undefined)).toBeNull();
});

test("processingRollup builds a concise line and omits absent fields", () => {
  const full: ProcessingSummary = {
    extraction_method: "ocr",
    ocr_outcome: "done",
    page_count: 12,
    normalized_from_mime: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    status: "active",
    features_done: 5,
    features_failed: 0,
  };
  expect(processingRollup(full)).toBe("OCR: done · 12 pages · from .docx · 5 done / 0 failed");

  // singular page, no normalization, no feature tally -> only the known parts appear
  const minimal: ProcessingSummary = {
    extraction_method: "pdf_text",
    ocr_outcome: "not_needed",
    page_count: 1,
    normalized_from_mime: "",
    status: "active",
    features_done: 0,
    features_failed: 0,
  };
  expect(processingRollup(minimal)).toBe("OCR: not_needed · 1 page");

  // failures surface in the tally
  expect(processingRollup({ ...minimal, features_done: 3, features_failed: 2 })).toBe(
    "OCR: not_needed · 1 page · 3 done / 2 failed",
  );

  // unknown document -> nothing to append
  expect(processingRollup(undefined)).toBeNull();
});

test("document filters serialize q and repeated status/category values for list and ids", async () => {
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(
      new Response(JSON.stringify({ items: [], total: 0, next_cursor: null }), { status: 200 }),
    )
    .mockResolvedValueOnce(
      new Response(JSON.stringify({ ids: [], total: 0, truncated: false }), { status: 200 }),
    );
  vi.stubGlobal("fetch", fetchMock);
  const filters = {
    query: "  northstar 2026  ",
    statuses: ["active", "failed"],
    categories: ["Invoices", "Contracts"],
    title: " legacy ",
    tokens: ["Acme", "Bob"],
    tokenMatch: "any" as const,
  };
  const query =
    "q=northstar+2026&category=Invoices&category=Contracts" +
    "&status=active&status=failed&title=legacy&token_match=any&token=Acme&token=Bob";

  await fetchDocuments(filters);
  await fetchDocumentIds(filters);

  expect(fetchMock).toHaveBeenNthCalledWith(1, `/api/v1/documents?${query}`, {
    signal: undefined,
  });
  expect(fetchMock).toHaveBeenNthCalledWith(2, `/api/v1/documents/ids?${query}`, {
    signal: undefined,
  });
});

test("document filters retain singular legacy status and category serialization", async () => {
  const fetchMock = vi.fn().mockResolvedValue(
    new Response(JSON.stringify({ ids: [], total: 0, truncated: false }), { status: 200 }),
  );
  vi.stubGlobal("fetch", fetchMock);

  await fetchDocumentIds({ status: "active", category: "Invoices" });

  expect(fetchMock).toHaveBeenCalledWith(
    "/api/v1/documents/ids?category=Invoices&status=active",
    { signal: undefined },
  );
});

test("fetchDocuments returns optional per-document stats sidecars", async () => {
  const stats = {
    d1: { entity_count: 2, chunk_count: 3, category: "Invoices" },
  };
  const fetchMock = vi
    .fn()
    .mockResolvedValueOnce(
      new Response(JSON.stringify({ items: [], total: 0, next_cursor: null, stats }), {
        status: 200,
      }),
    )
    .mockResolvedValueOnce(
      new Response(JSON.stringify({ items: [], total: 0, next_cursor: null }), { status: 200 }),
    );
  vi.stubGlobal("fetch", fetchMock);

  const withStats = await fetchDocuments();
  expect(withStats.stats).toEqual(stats);
  expect(withStats.stats?.d1.category).toBe("Invoices");

  const withoutStats = await fetchDocuments();
  expect(withoutStats.stats).toBeUndefined();
});


test("chatStream dispatches step_start, step completion, and step_progress handlers from SSE", async () => {
  const enc = new TextEncoder();
  const frames = [
    "event: step_start\ndata: " + JSON.stringify({ type: "step_start", trace_step: { id: "x1", kind: "draft", label: "Drafting", status: "running" } }) + "\n\n",
    "event: reasoning\ndata: " + JSON.stringify({ type: "reasoning", delta: "thinking" }) + "\n\n",
    "event: step_progress\ndata: " + JSON.stringify({ type: "step_progress", step_id: "x1", delta: "draft text" }) + "\n\n",
    "event: step\ndata: " + JSON.stringify({ type: "step", trace_step: { id: "x1", kind: "draft", label: "Draft 1", status: "done", duration_ms: 42, input_tokens: 100, output_tokens: 20 } }) + "\n\n",
    "event: done\ndata: " + JSON.stringify({ type: "done", grounded: true }) + "\n\n",
  ];
  const raw = frames.join("");
  // Split in the middle of a JSON payload to exercise incremental SSE buffering.
  const mid = Math.floor(raw.length / 2) + 7;
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(enc.encode(raw.slice(0, mid)));
      controller.enqueue(enc.encode(raw.slice(mid)));
      controller.close();
    },
  });
  vi.stubGlobal("fetch", vi.fn(async () => new Response(stream, { status: 200 })));

  const starts: string[] = [];
  const doneSteps: (string | undefined)[] = [];
  const progress: string[] = [];
  let reasoning = "";
  const res = await chatStream(
    "q",
    [],
    undefined,
    {
      onStepStart: (s) => starts.push(s.id ?? ""),
      onStepProgress: (id, d) => progress.push(`${id}:${d}`),
      onStep: (s) => doneSteps.push(`${s.id}:${s.duration_ms}:${s.input_tokens}:${s.output_tokens}`),
      onReasoning: (d) => (reasoning += d),
    },
  );
  expect(res.grounded).toBe(true);
  expect(starts).toEqual(["x1"]);
  expect(progress).toEqual(["x1:draft text"]);
  expect(doneSteps).toEqual(["x1:42:100:20"]);
  expect(reasoning).toBe("thinking");
});

test("chatStream sends heavy options and returns agent_mode from done event", async () => {
  const enc = new TextEncoder();
  const frames = [
    "data: " + JSON.stringify({ type: "meta", agent_mode: "auto" }) + "\n\n",
    "data: " + JSON.stringify({ type: "token", delta: "ok" }) + "\n\n",
    "data: " + JSON.stringify({ type: "done", grounded: true, agent_mode: "agentic" }) + "\n\n",
  ];
  const mockFetch = vi.fn(async () => new Response(new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(enc.encode(frames.join("")));
      controller.close();
    },
  }), { status: 200 }));
  vi.stubGlobal("fetch", mockFetch);

  const res = await chatStream(
    "q",
    [],
    undefined,
    {},
    undefined,
    "t1",
    "agentic",
    undefined,
    undefined,
    { forceAgentic: true, targetUserMessageId: "u-123" },
  );
  expect(res).toEqual({ grounded: true, agentMode: "agentic" });
  const init = (mockFetch.mock.calls as unknown as Array<[RequestInfo | URL, RequestInit]>)[0][1];
  const body = JSON.parse(String(init.body)) as Record<string, unknown>;
  expect(body.force_agentic).toBe(true);
  expect(body.target_user_message_id).toBe("u-123");
  expect(body.agent_mode).toBe("agentic");
});

test("chatStream without heavy options omits force_agentic and target_user_message_id", async () => {
  const enc = new TextEncoder();
  const mockFetch = vi.fn(async () => new Response(new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(enc.encode("data: {\"type\":\"done\",\"grounded\":true}\n\n"));
      controller.close();
    },
  }), { status: 200 }));
  vi.stubGlobal("fetch", mockFetch);
  const res = await chatStream("q", [], undefined, {});
  expect(res.agentMode).toBeNull();
  const body = JSON.parse(String((mockFetch.mock.calls as unknown as Array<[RequestInfo | URL, RequestInit]>)[0][1].body)) as Record<string, unknown>;
  expect("force_agentic" in body).toBe(false);
  expect("target_user_message_id" in body).toBe(false);
});
