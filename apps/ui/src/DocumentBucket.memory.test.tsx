import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { DocumentBucket } from "./DocumentBucket";
import type { Citation } from "./api";

const CS: Citation[] = [
  { index: 1, document_id: "d1", chunk_id: "c1", original_filename: "urkunde.pdf", title: "Urkunde", snippet: "s1", relevance: 0.94, cited: true },
  { index: 2, document_id: "d2", chunk_id: "c2", original_filename: "best.pdf", title: "Best", snippet: "s2", relevance: 0.89, cited: false },
];
const Q = "When did Viviana become a German citizen?";
const A = "Viviana became a German citizen on 14 March 2019 [1].";
const EXPLICIT = [{ id: "m-exp-1", text: "User cares about citizenship dates" }];

function mockMemoryServer() {
  const deletedIds: string[] = [];
  const calls: { url: string; method: string }[] = [];
  let turnSavesReturns: unknown = [];
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method || "GET";
    calls.push({ url, method });
    if (url.includes("/api/v1/chat/memories/turn-saves") && method === "POST") {
      return new Response(JSON.stringify(turnSavesReturns), { status: 200 });
    }
    if (url.includes("/api/v1/chat/memories/forget-turn") && method === "POST") {
      return new Response(JSON.stringify([{ id: "m-auto-1", text: "Auto learned fact", kind: "user_fact", confidence: 1, superseded: false, source: {}, category: "general" }]), { status: 200 });
    }
    if (url.includes("/api/v1/chat/memories/unsuppress-turn") && method === "POST") {
      return new Response(JSON.stringify({ ok: true }), { status: 200 });
    }
    if (url.match(/\/api\/v1\/chat\/memories\/[^/]+$/) && method === "DELETE") {
      deletedIds.push(url.split("/").pop()!);
      return new Response(null, { status: 204 });
    }
    if (url.endsWith("/api/v1/chat/memories") && method === "POST") {
      const body = JSON.parse(String(init?.body || "{}"));
      return new Response(JSON.stringify({ id: "m-new", text: body.text, kind: "user_fact", confidence: 1, superseded: false, source: {}, category: "explicit" }), { status: 201 });
    }
    return new Response("{}", { status: 200 });
  });
  vi.stubGlobal("fetch", mock);
  return { mock, calls, deletedIds, setTurnSaves: (v: unknown) => { turnSavesReturns = v; } };
}

beforeEach(() => {
  localStorage.clear();
  vi.stubGlobal("URL", { ...URL, createObjectURL: vi.fn(() => "blob:t"), revokeObjectURL: vi.fn() });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  localStorage.clear();
});

test("Explicit savedMemories show Saved to memory chip; Not good removes them and Undo restores", async () => {
  const srv = mockMemoryServer();
  render(
    <DocumentBucket
      citations={CS}
      title="Citizenship"
      question={Q}
      answer={A}
      savedMemories={EXPLICIT}
    />,
  );
  const bucket = screen.getByRole("group", { name: /Document bucket:/ });
  expect(within(bucket).getByRole("button", { name: /Saved to memory \(1\)/ })).toBeInTheDocument();

  const goodBtn = within(bucket).getByRole("button", { name: "Good" });
  fireEvent.click(goodBtn);
  expect(goodBtn).toHaveAttribute("aria-pressed", "true");

  // Not good -> mutually exclusive with Good, removes explicit memory and suppresses turn
  const notGoodBtn = within(bucket).getByRole("button", { name: "Not good" });
  fireEvent.click(notGoodBtn);
  expect(notGoodBtn).toHaveAttribute("aria-pressed", "true");
  expect(goodBtn).toHaveAttribute("aria-pressed", "false");
  expect(within(bucket).queryByRole("button", { name: /Saved to memory/ })).toBeNull();
  expect(screen.getByText(/Not good —/)).toBeInTheDocument();

  await waitFor(() => expect(srv.deletedIds).toContain("m-exp-1"));
  await waitFor(() => expect(srv.calls.some((c) => c.url.includes("/memories/forget-turn") && c.method === "POST")).toBe(true));

  // Undo restores deleted text via POST /memories, lifts suppression and resets rating
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  await waitFor(() => expect(srv.calls.some((c) => c.url.includes("/memories/unsuppress-turn") && c.method === "POST")).toBe(true));
  await waitFor(() => expect(srv.calls.some((c) => c.url.endsWith("/api/v1/chat/memories") && c.method === "POST")).toBe(true));
  expect(within(bucket).getByRole("button", { name: "Not good" })).toHaveAttribute("aria-pressed", "false");
  expect(within(bucket).getByRole("button", { name: "Good" })).toHaveAttribute("aria-pressed", "true");
});

test("Background auto-learn discovered after mount shows Saved to memory chip AND toast notification", async () => {
  vi.useFakeTimers();
  const srv = mockMemoryServer();
  srv.setTurnSaves([]);
  render(<DocumentBucket citations={CS} title="T" question={Q} answer={A} />);

  // First poll returns empty -> no chip yet
  await act(async () => { await Promise.resolve(); });
  expect(screen.queryByRole("button", { name: /Saved to memory/ })).toBeNull();

  // Background learning lands and next poll finds it
  srv.setTurnSaves([{ id: "m-auto-1", text: "Prefers exact dates" }]);
  await act(async () => { await vi.advanceTimersByTimeAsync(3700); });

  expect(screen.getByRole("button", { name: /Saved to memory \(1\)/ })).toBeInTheDocument();
  expect(screen.getByText("Saved to memory (1 item)")).toBeInTheDocument();
  expect(screen.getByText("Prefers exact dates")).toBeInTheDocument();

  // Clicking Undo on the auto-save toast removes the newly learned memory
  fireEvent.click(screen.getByRole("button", { name: "Undo" }));
  expect(screen.getByRole("button", { name: "Not good" })).toHaveAttribute("aria-pressed", "true");
  expect(screen.queryByRole("button", { name: /Saved to memory \(/ })).toBeNull();
});
