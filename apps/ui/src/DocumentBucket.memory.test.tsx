import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { DocumentBucket } from "./DocumentBucket";
import { TurnRatingControls } from "./TurnRatingControls";
import {
  fetchTurnStatus,
  forgetTurnMemories,
  restoreTurnMemories,
  setTurnRating,
  unsuppressTurnMemories,
  type Citation,
  type Memory,
  type MemorySource,
  type TurnStatus,
} from "./api";
import { bucketPrefsStorageKey, messageRatingKey } from "./chatBucketPrefs";
import {
  TurnMemoryPollerRegistry,
  TurnMemoryPollingContext,
  TURN_POLL_MAX_CHECKS,
} from "./turnMemoryPolling";

const CS: Citation[] = [
  { index: 1, document_id: "d1", chunk_id: "c1", original_filename: "urkunde.pdf", title: "Urkunde", snippet: "s1", relevance: 0.94, cited: true },
  { index: 2, document_id: "d2", chunk_id: "c2", original_filename: "best.pdf", title: "Best", snippet: "s2", relevance: 0.89, cited: false },
];
const Q = "When did Viviana become a German citizen?";
const A = "Viviana became a German citizen on 14 March 2019 [1].";
const EXPLICIT: MemorySource[] = [{ id: "m-exp-1", text: "User cares about citizenship dates" }];

function makeMemory(id: string, text: string, category = "general", metadata: Record<string, unknown> = {}): Memory {
  return {
    id,
    kind: "user_fact",
    text,
    confidence: 1,
    superseded: false,
    source: {},
    category,
    metadata: { origin: "auto", ...metadata },
  };
}

function toMemorySource(m: Memory): MemorySource {
  return { id: m.id, text: m.text };
}

interface TurnState {
  items: MemorySource[];
  rating: "good" | "bad" | null;
  suppressed: boolean;
  learning_status: string | null;
  answer_origin: string | null;
}

function statusJson(state: TurnState, messageId: string): TurnStatus {
  return {
    message_id: messageId,
    items: state.items.map((i) => ({ ...i })),
    rating: state.rating,
    suppressed: state.suppressed,
    learning_status: state.learning_status,
    answer_origin: state.answer_origin,
  };
}

function mockMemoryServer(opts?: { status404Ids?: string[] }) {
  const deletedIds: string[] = [];
  const createCalls: string[] = [];
  const calls: { url: string; method: string; body: Record<string, unknown> | null }[] = [];
  const states = new Map<string, TurnState>();
  const pool = new Map<string, Memory>();
  const journals = new Map<string, Memory[]>();
  let restoreSeq = 0;
  const status404 = new Set(opts?.status404Ids ?? []);

  function seedTurn(
    messageId: string,
    seed: Partial<TurnState> & { memories?: Memory[] } = {},
  ) {
    const items = seed.items ?? (seed.memories ? seed.memories.map(toMemorySource) : []);
    for (const m of seed.memories ?? []) pool.set(m.id, m);
    states.set(messageId, {
      items: items.map((i) => ({ ...i })),
      rating: seed.rating ?? null,
      suppressed: seed.suppressed ?? false,
      learning_status: seed.learning_status ?? "pending",
      answer_origin: seed.answer_origin ?? null,
    });
  }

  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method || "GET";
    let parsedBody: Record<string, unknown> | null = null;
    if (init?.body) {
      try {
        parsedBody = JSON.parse(String(init.body)) as Record<string, unknown>;
      } catch {
        parsedBody = null;
      }
    }
    if (url.includes("/thumbnail")) {
      return new Response("not found", { status: 404 });
    }
    calls.push({ url, method, body: parsedBody });

    if (url.endsWith("/api/v1/chat/memories/turn-status") && method === "POST") {
      const mid = String(parsedBody?.message_id ?? "");
      const state = states.get(mid);
      if (status404.has(mid) || !state) {
        return new Response(JSON.stringify({ detail: "message not found" }), { status: 404 });
      }
      return new Response(JSON.stringify(statusJson(state, mid)), { status: 200 });
    }

    if (url.endsWith("/api/v1/chat/memories/turn-rating") && method === "POST") {
      const mid = String(parsedBody?.message_id ?? "");
      const state = states.get(mid);
      if (!state) return new Response(JSON.stringify({ detail: "not found" }), { status: 404 });
      state.rating = (parsedBody?.rating as "good" | "bad" | null) ?? null;
      return new Response(JSON.stringify(statusJson(state, mid)), { status: 200 });
    }

    if (url.endsWith("/api/v1/chat/memories/forget-turn") && method === "POST") {
      const mid = String(parsedBody?.message_id ?? "");
      const state = states.get(mid);
      if (mid && !state) return new Response(JSON.stringify({ detail: "not found" }), { status: 404 });
      const explicitIds = Array.isArray(parsedBody?.explicit_memory_ids)
        ? (parsedBody!.explicit_memory_ids as string[])
        : [];
      const deletedMemories: Memory[] = [];
      if (state) {
        const idSet = new Set(state.items.map((i) => i.id));
        for (const eid of explicitIds) idSet.add(eid);
        for (const id of idSet) {
          const m = pool.get(id) ?? makeMemory(id, state.items.find((it) => it.id === id)?.text ?? id);
          deletedMemories.push({ ...m });
          pool.delete(id);
        }
        state.items = state.items.filter((it) => !idSet.has(it.id));
        state.rating = "bad";
        state.suppressed = true;
        journals.set(mid, deletedMemories);
      }
      return new Response(JSON.stringify(deletedMemories), { status: 200 });
    }

    if (url.endsWith("/api/v1/chat/memories/restore-turn") && method === "POST") {
      const mid = String(parsedBody?.message_id ?? "");
      const prevRating = (parsedBody?.previous_rating as "good" | null | undefined) ?? null;
      const snaps = journals.get(mid) ?? [];
      const restored: Memory[] = [];
      const state = states.get(mid);
      for (const snap of snaps) {
        const fresh = { ...snap, id: `m-restored-${++restoreSeq}`, metadata: { ...(snap.metadata ?? {}) } };
        restored.push(fresh);
        pool.set(fresh.id, fresh);
        state?.items.push(toMemorySource(fresh));
      }
      if (state && (restored.length > 0 || snaps.length === 0)) {
        state.suppressed = false;
        state.rating = prevRating;
      }
      return new Response(JSON.stringify(restored), { status: 200 });
    }

    if (url.includes("/api/v1/chat/memories/unsuppress-turn") && method === "POST") {
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    }

    if (url.match(/\/api\/v1\/chat\/memories\/[^/]+$/) && method === "DELETE") {
      const id = decodeURIComponent(url.split("/").pop()!);
      if (!pool.has(id)) return new Response(JSON.stringify({ detail: "missing" }), { status: 404 });
      deletedIds.push(id);
      pool.delete(id);
      return new Response(null, { status: 204 });
    }

    if (url.endsWith("/api/v1/chat/memories") && method === "POST") {
      const body = parsedBody ?? {};
      createCalls.push(String(body.text ?? ""));
      return new Response(
        JSON.stringify(makeMemory("m-created", String(body.text ?? ""), "explicit")),
        { status: 201 },
      );
    }

    return new Response("{}", { status: 200 });
  });
  vi.stubGlobal("fetch", mock);

  return {
    mock,
    calls,
    deletedIds,
    createCalls,
    states,
    pool,
    seedTurn,
    turnStatusCalls: () => calls.filter((c) => c.url.endsWith("/api/v1/chat/memories/turn-status")),
    forgetCalls: () => calls.filter((c) => c.url.endsWith("/api/v1/chat/memories/forget-turn")),
    restoreCalls: () => calls.filter((c) => c.url.endsWith("/api/v1/chat/memories/restore-turn")),
    ratingCalls: () => calls.filter((c) => c.url.endsWith("/api/v1/chat/memories/turn-rating")),
  };
}

let activeRegistries: TurnMemoryPollerRegistry[] = [];
let hiddenOverride: boolean | null = null;

function trackRegistry(reg: TurnMemoryPollerRegistry): TurnMemoryPollerRegistry {
  activeRegistries.push(reg);
  return reg;
}

function setDocumentHidden(value: boolean | null) {
  hiddenOverride = value;
  if (value === null) {
    Reflect.deleteProperty(document, "hidden");
  } else {
    Object.defineProperty(document, "hidden", { configurable: true, get: () => hiddenOverride });
  }
  document.dispatchEvent(new Event("visibilitychange"));
}

async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

beforeEach(() => {
  localStorage.clear();
  activeRegistries = [];
  hiddenOverride = null;
  vi.stubGlobal("URL", { ...URL, createObjectURL: vi.fn(() => "blob:t"), revokeObjectURL: vi.fn() });
});

afterEach(() => {
  for (const r of activeRegistries) r.dispose();
  activeRegistries = [];
  cleanup();
  vi.useRealTimers();
  setDocumentHidden(null);
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe("api memory client functions (#1390 task 8.2)", () => {
  test("turn-status, turn-rating, restore-turn, forget-turn and unsuppress-turn send expected payloads and signals", async () => {
    const seen: { url: string; body: Record<string, unknown>; signal: AbortSignal | null | undefined }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        seen.push({
          url,
          body: init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {},
          signal: init?.signal,
        });
        if (url.endsWith("turn-status") || url.endsWith("turn-rating")) {
          return new Response(
            JSON.stringify({
              message_id: "m-api",
              items: [{ id: "i1", text: "Item one" }],
              rating: url.endsWith("turn-rating") ? "good" : null,
              suppressed: false,
              learning_status: "completed",
            }),
            { status: 200 },
          );
        }
        if (url.endsWith("restore-turn")) {
          return new Response(JSON.stringify([makeMemory("new-id-1", "Restored text", "preference")]), { status: 200 });
        }
        if (url.endsWith("forget-turn")) {
          return new Response(JSON.stringify([makeMemory("old-id-1", "Old text")]), { status: 200 });
        }
        if (url.endsWith("unsuppress-turn")) return new Response(JSON.stringify({ ok: true }), { status: 200 });
        return new Response("{}", { status: 404 });
      }),
    );

    const ctrl = new AbortController();
    const st = await fetchTurnStatus({ message_id: "m-api" }, ctrl.signal);
    expect(st.items[0]).toMatchObject({ id: "i1", text: "Item one" });
    expect(st.learning_status).toBe("completed");

    const rated = await setTurnRating({ message_id: "m-api", thread_id: "t-api", rating: "good" }, ctrl.signal);
    expect(rated.rating).toBe("good");

    const restored = await restoreTurnMemories({ message_id: "m-api", previous_rating: "good" }, ctrl.signal);
    expect(restored.map((m) => m.id)).toEqual(["new-id-1"]);

    const forgotten = await forgetTurnMemories(
      {
        message_id: "m-api",
        question: "q",
        answer: "a",
        thread_id: "t-api",
        explicit_memory_ids: ["e1"],
      },
      ctrl.signal,
    );
    expect(forgotten[0].id).toBe("old-id-1");

    await unsuppressTurnMemories({ message_id: "m-api", question: "q", answer: "a" }, ctrl.signal);

    expect(seen.map((s) => s.url)).toEqual([
      "/api/v1/chat/memories/turn-status",
      "/api/v1/chat/memories/turn-rating",
      "/api/v1/chat/memories/restore-turn",
      "/api/v1/chat/memories/forget-turn",
      "/api/v1/chat/memories/unsuppress-turn",
    ]);
    expect(seen[0].signal).toBe(ctrl.signal);
    expect(seen[1].body).toEqual({ message_id: "m-api", thread_id: "t-api", rating: "good" });
    expect(seen[2].body).toEqual({ message_id: "m-api", previous_rating: "good" });
    expect(seen[3].body).toMatchObject({ message_id: "m-api", explicit_memory_ids: ["e1"], thread_id: "t-api" });
    expect(seen[4].body).toMatchObject({ message_id: "m-api" });
  });

  test("fetchTurnStatus surfaces 404 status on error", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 404 })));
    await expect(fetchTurnStatus({ message_id: "missing" })).rejects.toMatchObject({ status: 404 });
  });
});

describe("TurnMemoryPollerRegistry bounded shared poller (#1390 task 8.4)", () => {
  function pendingStatus(messageId: string, items: MemorySource[] = []): TurnStatus {
    return { message_id: messageId, items, rating: null, suppressed: false, learning_status: "pending" };
  }

  test("0 learned items for 120s fake time issues at most 8 checks at offsets and 0 after 60s", async () => {
    vi.useFakeTimers();
    const fetchStatus = vi.fn(async ({ message_id: messageId }: { message_id: string }) => pendingStatus(messageId));
    const reg = trackRegistry(new TurnMemoryPollerRegistry({ fetchStatus }));
    const cb = vi.fn();
    reg.subscribe("m-cap", cb);

    await advance(0);
    expect(fetchStatus).toHaveBeenCalledTimes(1);
    for (const delta of [2_000, 4_000, 6_000, 8_000, 10_000, 10_000, 10_000]) {
      await advance(delta);
    }
    expect(fetchStatus).toHaveBeenCalledTimes(TURN_POLL_MAX_CHECKS);
    expect(fetchStatus).toHaveBeenCalledTimes(8);

    await advance(70_000);
    expect(fetchStatus).toHaveBeenCalledTimes(8);
    expect(cb).toHaveBeenCalledTimes(8);
    expect(vi.getTimerCount()).toBe(0);
  });

  test("terminal learning_status completed on check 2 stops immediately with exactly 2 calls", async () => {
    vi.useFakeTimers();
    let n = 0;
    const fetchStatus = vi.fn(async ({ message_id: messageId }: { message_id: string }) => ({
      ...pendingStatus(messageId),
      learning_status: ++n === 1 ? "pending" : "completed",
    }));
    const reg = trackRegistry(new TurnMemoryPollerRegistry({ fetchStatus }));
    const cb = vi.fn();
    reg.subscribe("m-term", cb);

    await advance(0);
    await advance(2_000);
    expect(fetchStatus).toHaveBeenCalledTimes(2);
    await advance(120_000);
    expect(fetchStatus).toHaveBeenCalledTimes(2);
    expect(cb).toHaveBeenCalledTimes(2);
    expect(vi.getTimerCount()).toBe(0);
  });

  test("terminal on suppressed=true or rating='bad' or learning disabled stops immediately", async () => {
    vi.useFakeTimers();
    const noop = () => {};
    const cases: Array<{ key: string; patch: Partial<TurnStatus> }> = [
      { key: "suppressed-flag", patch: { suppressed: true } },
      { key: "bad-rating", patch: { rating: "bad" } },
      { key: "disabled-status", patch: { learning_status: "disabled" } },
      { key: "skipped-status", patch: { learning_status: "skipped" } },
      { key: "suppressed-status", patch: { learning_status: "suppressed" } },
    ];
    for (const { key, patch } of cases) {
      const fetchStatus = vi.fn(async ({ message_id: messageId }: { message_id: string }) => ({
        ...pendingStatus(messageId),
        ...patch,
      }));
      const reg = trackRegistry(new TurnMemoryPollerRegistry({ fetchStatus }));
      reg.subscribe(`m-${key}`, noop);
      await advance(0);
      await advance(120_000);
      expect(fetchStatus).toHaveBeenCalledTimes(1);
      reg.dispose();
    }

    // UI learning toggle disabled from the start -> immediate stop after initial status load.
    const disabledFetch = vi.fn(async ({ message_id: messageId }: { message_id: string }) => pendingStatus(messageId));
    const reg = trackRegistry(new TurnMemoryPollerRegistry({ fetchStatus: disabledFetch, learningEnabled: false }));
    reg.subscribe("m-learn-off", noop);
    await advance(0);
    await advance(120_000);
    expect(disabledFetch.mock.calls.length).toBeLessThanOrEqual(1);
    expect(vi.getTimerCount()).toBe(0);
  });

  test("two subscribers to the same messageId share ONE check per tick and ref-count unsubscribe", async () => {
    vi.useFakeTimers();
    const fetchStatus = vi.fn(async ({ message_id: messageId }: { message_id: string }) => pendingStatus(messageId));
    const reg = trackRegistry(new TurnMemoryPollerRegistry({ fetchStatus }));
    const cb1 = vi.fn();
    const cb2 = vi.fn();
    const unsub1 = reg.subscribe("m-shared", cb1);
    const unsub2 = reg.subscribe("m-shared", cb2);

    await advance(0);
    expect(fetchStatus).toHaveBeenCalledTimes(1);
    expect(cb1).toHaveBeenCalledTimes(1);
    expect(cb2).toHaveBeenCalledTimes(1);

    await advance(2_000);
    expect(fetchStatus).toHaveBeenCalledTimes(2);
    expect(cb1).toHaveBeenCalledTimes(2);
    expect(cb2).toHaveBeenCalledTimes(2);

    unsub1();
    await advance(4_000);
    expect(fetchStatus).toHaveBeenCalledTimes(3); // still polling for cb2 (cumulative offset 6s)
    unsub2();
    await advance(120_000);
    expect(fetchStatus).toHaveBeenCalledTimes(3);
    expect(vi.getTimerCount()).toBe(0);
  });

  test("multiple messages in one thread share a single registry timer loop", async () => {
    vi.useFakeTimers();
    const fetchStatus = vi.fn(async ({ message_id: messageId }: { message_id: string }) => pendingStatus(messageId));
    const reg = trackRegistry(new TurnMemoryPollerRegistry({ fetchStatus }));
    reg.subscribe("m-a", () => undefined);
    reg.subscribe("m-b", () => undefined);
    reg.subscribe("m-c", () => undefined);

    await advance(0);
    expect(fetchStatus).toHaveBeenCalledTimes(3);
    expect(vi.getTimerCount()).toBe(1);

    await advance(2_000);
    expect(fetchStatus).toHaveBeenCalledTimes(6);
    expect(fetchStatus.mock.calls.map((c) => c[0].message_id)).toEqual([
      "m-a", "m-b", "m-c",
      "m-a", "m-b", "m-c",
    ]);
  });

  test("document.hidden pauses polling and resumes within bounds, but not after 60s elapsed", async () => {
    vi.useFakeTimers();
    const fetchStatus = vi.fn(async ({ message_id: messageId }: { message_id: string }) => pendingStatus(messageId));
    const reg = trackRegistry(new TurnMemoryPollerRegistry({ fetchStatus }));
    reg.subscribe("m-vis", () => undefined);

    await advance(0);
    expect(fetchStatus).toHaveBeenCalledTimes(1);

    await advance(1_000);
    setDocumentHidden(true);
    expect(vi.getTimerCount()).toBe(0);
    await advance(10_000); // t = 11s while hidden
    expect(fetchStatus).toHaveBeenCalledTimes(1);

    setDocumentHidden(false); // elapsed 11s < 60s and attempts 1 < 8 -> resume immediately
    await advance(0);
    expect(fetchStatus).toHaveBeenCalledTimes(2);

    // Now hide again past the 60s wall window: firstAt must not reset.
    setDocumentHidden(true);
    await advance(65_000);
    expect(fetchStatus).toHaveBeenCalledTimes(2);
    setDocumentHidden(false);
    await advance(120_000);
    expect(fetchStatus).toHaveBeenCalledTimes(2);
    expect(vi.getTimerCount()).toBe(0);
  });

  test("dispose and last-unsubscribe cancel timers and abort in-flight fetch signals", async () => {
    vi.useFakeTimers();
    const signals: AbortSignal[] = [];
    const fetchStatus = vi.fn(
      (...args: [{ message_id: string }, AbortSignal?]) =>
        new Promise<TurnStatus>(() => {
          const signal = args[1];
          if (signal) signals.push(signal);
        }),
    );
    const reg = new TurnMemoryPollerRegistry({ fetchStatus });
    reg.subscribe("m-abort", () => undefined);
    await advance(0);
    expect(fetchStatus).toHaveBeenCalledTimes(1);
    expect(signals[0].aborted).toBe(false);

    reg.dispose();
    expect(signals[0].aborted).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
    await advance(600_000);
    expect(fetchStatus).toHaveBeenCalledTimes(1);

    // Last unsubscribe aborts too.
    const reg2 = trackRegistry(new TurnMemoryPollerRegistry({ fetchStatus }));
    const unsub = reg2.subscribe("m-unsub-abort", () => undefined);
    await advance(0);
    expect(fetchStatus).toHaveBeenCalledTimes(2);
    unsub();
    expect(signals[1].aborted).toBe(true);
    await advance(600_000);
    expect(fetchStatus).toHaveBeenCalledTimes(2);
    expect(vi.getTimerCount()).toBe(0);
  });

  test("404 from turn-status marks message terminal, notifies null once, and stops polling", async () => {
    vi.useFakeTimers();
    const { ApiError } = await import("./api");
    const fetchStatus = vi.fn(async () => {
      throw new ApiError(404, "message not found");
    });
    const reg = trackRegistry(new TurnMemoryPollerRegistry({ fetchStatus }));
    const cb = vi.fn();
    reg.subscribe("m-404", cb);

    await advance(0);
    expect(fetchStatus).toHaveBeenCalledTimes(1);
    expect(cb).toHaveBeenCalledTimes(1);
    expect(cb).toHaveBeenCalledWith(null);
    await advance(120_000);
    expect(fetchStatus).toHaveBeenCalledTimes(1);
    expect(cb).toHaveBeenCalledTimes(1);
  });

  test("two DocumentBuckets subscribing to the same messageId issue ONE turn-status call per tick", async () => {
    vi.useFakeTimers();
    const srv = mockMemoryServer();
    srv.seedTurn("m-dup", { learning_status: "pending" });
    const reg = trackRegistry(new TurnMemoryPollerRegistry());
    render(
      <TurnMemoryPollingContext.Provider value={reg}>
        <DocumentBucket citations={CS} title="B1" question={Q} answer={A} messageId="m-dup" />
        <DocumentBucket citations={CS} title="B2" question={Q} answer={A} messageId="m-dup" />
      </TurnMemoryPollingContext.Provider>,
    );
    await advance(0);
    expect(srv.turnStatusCalls()).toHaveLength(1);
    await advance(2_000);
    expect(srv.turnStatusCalls()).toHaveLength(2);
    expect(screen.getAllByRole("button", { name: "Good" })).toHaveLength(2);
  });
});

describe("DocumentBucket / TurnRatingControls message-bound rating & memory flows (#1390 tasks 8.5-8.6)", () => {
  test("Explicit savedMemories chip + Good/Not good atomic forget-turn + Undo restores NEW IDs with original category and tags, no createMemory", async () => {
    const srv = mockMemoryServer();
    const auto1 = makeMemory("m-auto-1", "Auto learned fact", "fact", { turn_key: "tk-m1", origin: "auto" });
    const auto2 = makeMemory("m-auto-2", "Second learned fact", "preference", { turn_key: "tk-m1", origin: "auto" });
    const exp = makeMemory("m-exp-1", EXPLICIT[0].text, "preference", { turn_key: "tk-m1", origin: "explicit", source_message_id: "m1" });
    srv.seedTurn("m1", {
      memories: [exp, auto1, auto2],
      learning_status: "completed",
    });

    render(
      <DocumentBucket
        citations={CS}
        title="Citizenship"
        question={Q}
        answer={A}
        savedMemories={EXPLICIT}
        messageId="m1"
      />,
    );
    const bucket = screen.getByRole("group", { name: /Document bucket:/ });

    // Relevant / All sources tabs and List/Thumbnails toggle remain intact next to controls.
    expect(within(bucket).getByRole("tab", { name: "Relevant (1)" })).toBeInTheDocument();
    expect(within(bucket).getByRole("button", { name: "Thumbnails" })).toBeInTheDocument();
    expect(within(bucket).getAllByRole("button", { name: "Good" })).toHaveLength(1);
    expect(within(bucket).getAllByRole("button", { name: "Not good" })).toHaveLength(1);

    await waitFor(() =>
      expect(within(bucket).getByRole("button", { name: /Saved to memory \(3\)/ })).toBeInTheDocument(),
    );
    fireEvent.click(within(bucket).getByRole("button", { name: /Saved to memory \(3\)/ }));
    expect(within(bucket).getByText("Auto learned fact")).toBeInTheDocument();
    fireEvent.click(within(bucket).getByRole("button", { name: /Saved to memory \(3\)/ }));

    // Good toggle on and off via turn-rating (mutually exclusive).
    const goodBtn = within(bucket).getByRole("button", { name: "Good" });
    fireEvent.click(goodBtn);
    expect(goodBtn).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(srv.ratingCalls()).toHaveLength(1));
    expect(srv.ratingCalls()[0].body).toMatchObject({ message_id: "m1", rating: "good" });

    // Not good -> one atomic forget-turn (no per-item DELETE loop), chip cleared, 5s Undo toast.
    const notGoodBtn = within(bucket).getByRole("button", { name: "Not good" });
    fireEvent.click(notGoodBtn);
    expect(notGoodBtn).toHaveAttribute("aria-pressed", "true");
    expect(goodBtn).toHaveAttribute("aria-pressed", "false");
    expect(within(bucket).queryByRole("button", { name: /Saved to memory/ })).toBeNull();
    expect(screen.getByText(/Not good — removing 3 memory items/)).toBeInTheDocument();

    await waitFor(() => expect(srv.forgetCalls()).toHaveLength(1));
    expect(srv.forgetCalls()[0].body).toMatchObject({
      message_id: "m1",
      question: Q,
      answer: A,
      explicit_memory_ids: expect.arrayContaining(["m-exp-1"]),
    });
    expect(srv.deletedIds).toEqual([]); // server forgot atomically; client did no per-item DELETE
    expect(srv.states.get("m1")?.suppressed).toBe(true);
    expect(srv.states.get("m1")?.items).toHaveLength(0);

    // Undo -> restore-turn with previous_rating "good"; returns NEW ids, keeps category/origin/tags.
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() => expect(srv.restoreCalls()).toHaveLength(1));
    expect(srv.restoreCalls()[0].body).toMatchObject({ message_id: "m1", previous_rating: "good" });
    expect(srv.createCalls).toEqual([]); // never createMemory(text)
    expect(srv.deletedIds).toEqual([]);

    await waitFor(() =>
      expect(within(bucket).getByRole("button", { name: /Saved to memory \(3\)/ })).toBeInTheDocument(),
    );
    expect(notGoodBtn).toHaveAttribute("aria-pressed", "false");
    expect(goodBtn).toHaveAttribute("aria-pressed", "true");
    expect(srv.states.get("m1")?.suppressed).toBe(false);

    const restoredIds = srv.states.get("m1")!.items.map((i) => i.id);
    for (const oldId of ["m-exp-1", "m-auto-1", "m-auto-2"]) {
      expect(restoredIds).not.toContain(oldId);
    }
    const restoredExp = Array.from(srv.pool.values()).find((m) => m.text === exp.text)!;
    expect(restoredExp.category).toBe("preference");
    expect(restoredExp.metadata).toMatchObject({ origin: "explicit", turn_key: "tk-m1", source_message_id: "m1" });
  });

  test("Clicking Not good again (toggle-off) and clicking Good while Not good both restore via restore-turn", async () => {
    const srv = mockMemoryServer();
    srv.seedTurn("m-toggle", {
      memories: [makeMemory("m-tog-1", "Toggle fact", "general")],
      learning_status: "completed",
    });
    render(<DocumentBucket citations={CS} title="T" question={Q} answer={A} messageId="m-toggle" />);
    const bucket = screen.getByRole("group", { name: /Document bucket:/ });

    await waitFor(() => expect(srv.turnStatusCalls().length).toBeGreaterThanOrEqual(1));

    // Toggle Not good -> click Not good again restores (previous_rating null) with new IDs.
    fireEvent.click(within(bucket).getByRole("button", { name: "Not good" }));
    expect(within(bucket).getByRole("button", { name: "Not good" })).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(srv.forgetCalls()).toHaveLength(1));
    fireEvent.click(within(bucket).getByRole("button", { name: "Not good" }));
    await waitFor(() => expect(srv.restoreCalls()).toHaveLength(1));
    expect(srv.restoreCalls()[0].body).toMatchObject({ message_id: "m-toggle", previous_rating: null });
    await waitFor(() => expect(srv.states.get("m-toggle")?.items[0]?.id).not.toBe("m-tog-1"));
    await waitFor(() =>
      expect(within(bucket).getByRole("button", { name: "Not good" })).toHaveAttribute("aria-pressed", "false"),
    );

    // Mark Not good again then click Good -> restore with previous_rating "good".
    fireEvent.click(within(bucket).getByRole("button", { name: "Not good" }));
    await waitFor(() => expect(srv.forgetCalls()).toHaveLength(2));
    fireEvent.click(within(bucket).getByRole("button", { name: "Good" }));
    await waitFor(() => expect(srv.restoreCalls()).toHaveLength(2));
    expect(srv.restoreCalls()[1].body).toMatchObject({ message_id: "m-toggle", previous_rating: "good" });
    await waitFor(() =>
      expect(within(bucket).getByRole("button", { name: "Good" })).toHaveAttribute("aria-pressed", "true"),
    );
    expect(within(bucket).getByRole("button", { name: "Not good" })).toHaveAttribute("aria-pressed", "false");
    expect(srv.createCalls).toEqual([]);
  });

  test("Mount with legacy localStorage bad rating or server rating='bad' never fires forget-turn; 404 turn-status renders default controls cleanly", async () => {
    const key = bucketPrefsStorageKey();
    localStorage.setItem(`${key}.migrated`, "1");
    localStorage.setItem(
      key,
      JSON.stringify({ good: {}, notGood: { [messageRatingKey("m-local-bad")]: true }, favorites: [] }),
    );
    const srv = mockMemoryServer({ status404Ids: ["m-404-turn"] });
    srv.seedTurn("m-local-bad", { learning_status: "completed" });
    srv.seedTurn("m-server-bad", { rating: "bad", suppressed: true, learning_status: "suppressed" });

    const first = render(<DocumentBucket citations={CS} title="T" question={Q} answer={A} messageId="m-local-bad" />);
    await waitFor(() => expect(srv.turnStatusCalls().length).toBeGreaterThanOrEqual(1));
    expect(srv.forgetCalls()).toHaveLength(0);
    first.unmount();

    render(
      <>
        <DocumentBucket citations={CS} title="ServerBad" question={Q} answer={A} messageId="m-server-bad" />
        <DocumentBucket citations={CS} title="Missing" question={Q} answer={A} messageId="m-404-turn" />
      </>,
    );
    await waitFor(() =>
      expect(screen.getAllByRole("button", { name: "Not good" })[0]).toHaveAttribute("aria-pressed", "true"),
    );
    // 404 message resets to default unrated controls without breaking rendering.
    const notGoods = screen.getAllByRole("button", { name: "Not good" });
    await waitFor(() => expect(notGoods[1]).toHaveAttribute("aria-pressed", "false"));
    expect(srv.forgetCalls()).toHaveLength(0);
    expect(srv.deletedIds).toEqual([]);
  });

  test("Late background saves surfaced with Saved chip and Undo toast; late-save toast Undo forgets message-bound then restores", async () => {
    vi.useFakeTimers();
    const srv = mockMemoryServer();
    srv.seedTurn("m-late", { items: [], learning_status: "pending" });
    const reg = trackRegistry(new TurnMemoryPollerRegistry());
    render(
      <TurnMemoryPollingContext.Provider value={reg}>
        <DocumentBucket citations={CS} title="T" question={Q} answer={A} messageId="m-late" />
      </TurnMemoryPollingContext.Provider>,
    );

    await advance(0);
    expect(srv.turnStatusCalls()).toHaveLength(1);
    expect(screen.queryByRole("button", { name: /Saved to memory/ })).toBeNull();
    expect(screen.queryByText(/Saved to memory \(\d+ item/)).toBeNull();

    // Background learning lands before the 2s check.
    srv.states.get("m-late")!.items = [{ id: "m-auto-late", text: "Prefers exact dates" }];
    srv.states.get("m-late")!.learning_status = "completed";
    await advance(2_000);

    const chip = screen.getByRole("button", { name: /Saved to memory \(1\)/ });
    expect(chip).toBeInTheDocument();
    expect(screen.getByText("Saved to memory (1 item)")).toBeInTheDocument();
    fireEvent.click(chip);
    expect(screen.getAllByText("Prefers exact dates").length).toBeGreaterThanOrEqual(2);

    // Undo on the late-save toast triggers message-bound forget-turn and a fresh Not-good Undo toast.
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    await advance(0);
    expect(srv.forgetCalls()).toHaveLength(1);
    expect(srv.forgetCalls()[0].body).toMatchObject({ message_id: "m-late" });
    expect(screen.queryByRole("button", { name: /Saved to memory \(/ })).toBeNull();
    expect(screen.getByRole("button", { name: "Not good" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Undo" })).toBeInTheDocument();

    // Second Undo restores from server journal with new IDs.
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    await advance(0);
    expect(srv.restoreCalls()).toHaveLength(1);
    expect(screen.getByRole("button", { name: /Saved to memory \(1\)/ })).toBeInTheDocument();
    expect(srv.states.get("m-late")!.items[0].id).not.toBe("m-auto-late");
    expect(srv.createCalls).toEqual([]);
  });

  test("Memory-only Not good lists recalled sources unchecked, deletes nothing until selected + two-step confirm, deletes ONLY chosen id", async () => {
    const srv = mockMemoryServer();
    srv.seedTurn("m-mem-rev", { items: [], learning_status: "skipped", answer_origin: "memory_only" });
    const r1 = makeMemory("r1", "Recalled favorite coffee", "preference", { origin: "explicit" });
    const r2 = makeMemory("r2", "Recalled sister's name", "personal", { origin: "explicit" });
    srv.pool.set(r1.id, r1);
    srv.pool.set(r2.id, r2);

    render(
      <TurnRatingControls
        messageId="m-mem-rev"
        question="How do I like my coffee?"
        answer="You like espresso."
        answerOrigin="memory_only"
        citationsCount={0}
        recalledMemories={[
          { id: "r1", text: "Recalled favorite coffee" },
          { id: "r2", text: "Recalled sister's name" },
        ]}
        layout="row"
      />,
    );
    await waitFor(() => expect(srv.turnStatusCalls().length).toBeGreaterThanOrEqual(1));

    fireEvent.click(screen.getByRole("button", { name: "Not good" }));
    await waitFor(() => expect(srv.forgetCalls()).toHaveLength(1));

    // Review list shown with both recalled texts; unchecked by default; nothing deleted.
    expect(screen.getByText("Review recalled memories — choose which to forget")).toBeInTheDocument();
    const boxes = screen.getAllByRole("checkbox") as HTMLInputElement[];
    expect(boxes).toHaveLength(2);
    expect(boxes[0].checked).toBe(false);
    expect(boxes[1].checked).toBe(false);
    expect(screen.getByRole("button", { name: "Forget selected" })).toBeDisabled();
    expect(srv.deletedIds).toEqual([]);
    expect(srv.pool.has("r1")).toBe(true);
    expect(srv.pool.has("r2")).toBe(true);

    // Select only r1 -> first click is inline confirm -> nothing deleted yet -> confirm deletes only r1.
    fireEvent.click(screen.getByRole("checkbox", { name: "Recalled favorite coffee" }));
    fireEvent.click(screen.getByRole("button", { name: "Forget selected" }));
    expect(screen.getByRole("button", { name: "Confirm forget (1)" })).toBeInTheDocument();
    expect(srv.deletedIds).toEqual([]);

    fireEvent.click(screen.getByRole("button", { name: "Confirm forget (1)" }));
    await waitFor(() => expect(srv.deletedIds).toEqual(["r1"]));
    expect(srv.pool.has("r2")).toBe(true);
    expect(screen.queryByRole("checkbox", { name: "Recalled favorite coffee" })).toBeNull();
    expect(screen.getByRole("checkbox", { name: "Recalled sister's name" })).toBeInTheDocument();

    // Plain toast WITHOUT fake createMemory Undo.
    expect(screen.getByText("Forgot 1 recalled memory")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
    expect(srv.createCalls).toEqual([]);

    // Keep all dismisses review leaving remaining recalled memory untouched.
    fireEvent.click(screen.getByRole("button", { name: "Keep all" }));
    expect(screen.queryByText("Review recalled memories — choose which to forget")).toBeNull();
    expect(srv.deletedIds).toEqual(["r1"]);
  });
});
