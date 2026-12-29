import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { ChatPanel } from "./ChatPanel";
import { clearSession, setSession } from "./session";
import { chatDraftStorageKey, lastThreadStorageKey } from "./userScope";

const ALICE = { id: "u-alice", email: "alice@a.test", role: "editor", tenant_id: "t-a" };
const BOB = { id: "u-bob", email: "bob@a.test", role: "viewer", tenant_id: "t-a" };

function threadRow(id: string) {
  return {
    id,
    title: id,
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
    message_count: 1,
  };
}

function stubFetch(opts: { threads?: string[]; notFoundThreadIds?: string[] } = {}) {
  const notFound = new Set(opts.notFoundThreadIds ?? []);
  const listIds = opts.threads ?? [];
  const calls: string[] = [];
  const fn = vi.fn(async (input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input.toString();
    calls.push(url);
    if (url.endsWith("/api/v1/chat/threads")) {
      return new Response(JSON.stringify(listIds.map(threadRow)), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    const match = url.match(/\/api\/v1\/chat\/threads\/([^/]+)\/messages$/);
    if (match) {
      const id = decodeURIComponent(match[1]);
      if (notFound.has(id)) {
        return new Response(JSON.stringify({ detail: "thread not found" }), {
          status: 404,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(
        JSON.stringify([{ id: `m-${id}`, role: "user", content: `hello in ${id}`, created_at: "x" }]),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    }
    return new Response("[]", { status: 200, headers: { "Content-Type": "application/json" } });
  });
  vi.stubGlobal("fetch", fn);
  return calls;
}

beforeEach(() => {
  clearSession();
  localStorage.clear();
  sessionStorage.clear();
  window.location.hash = "";
});

afterEach(() => {
  clearSession();
  vi.unstubAllGlobals();
  localStorage.clear();
  sessionStorage.clear();
});

test("unsent draft is scoped by (tenant, principal, thread) and never shown to user B", () => {
  // Alice's unsent draft already exists in tab sessionStorage under her principal key.
  sessionStorage.setItem(chatDraftStorageKey("t-a", ALICE.id, null), "Alice's private draft");

  setSession("jwt-a", ALICE);
  const first = render(<ChatPanel />);
  expect(screen.getByLabelText("Question")).toHaveValue("Alice's private draft");
  first.unmount();

  // Even without relying on logout cleanup, user B's principal key is different -> empty draft.
  setSession("jwt-b", BOB);
  render(<ChatPanel />);
  expect(screen.getByLabelText("Question")).toHaveValue("");
});

test("lastThread is namespaced per user: user B never tries to open user A's last thread", async () => {
  localStorage.setItem(lastThreadStorageKey("t-a", ALICE.id), JSON.stringify("t-alice-only"));
  setSession("jwt-b", BOB);
  const calls = stubFetch({ threads: [] });

  render(<ChatPanel />);
  await waitFor(() =>
    expect(calls.some((u) => u.endsWith("/api/v1/chat/threads"))).toBe(true),
  );
  expect(calls.some((u) => u.includes("t-alice-only"))).toBe(false);
  // Alice's own lastThread entry is untouched for Alice.
  expect(localStorage.getItem(lastThreadStorageKey("t-a", ALICE.id))).toBe('"t-alice-only"');
});

test("stale cross-user lastThread missing from thread list is cleared quietly without banner", async () => {
  localStorage.setItem(lastThreadStorageKey("t-a", BOB.id), JSON.stringify("t-foreign-stale"));
  setSession("jwt-b", BOB);
  const calls = stubFetch({ threads: ["t-bob-other"] });

  render(<ChatPanel />);
  await waitFor(() =>
    expect(localStorage.getItem(lastThreadStorageKey("t-a", BOB.id))).toBeNull(),
  );
  expect(calls.some((u) => u.includes("/threads/t-foreign-stale/messages"))).toBe(false);
  expect(screen.queryByText(/Chat failed:/)).not.toBeInTheDocument();
});

test("lastThread 404 during mount auto-resume resets silently and removes stale key", async () => {
  localStorage.setItem(lastThreadStorageKey("t-a", BOB.id), JSON.stringify("t-stale-race"));
  setSession("jwt-b", BOB);
  stubFetch({ threads: ["t-stale-race"], notFoundThreadIds: ["t-stale-race"] });

  render(<ChatPanel />);
  await waitFor(() => {
    expect(localStorage.getItem(lastThreadStorageKey("t-a", BOB.id))).toBeNull();
    expect(screen.getByLabelText("Question")).toHaveValue("");
  });
  // Give any stray rejection a tick to surface; no error banner should appear.
  await new Promise((r) => setTimeout(r, 20));
  expect(screen.queryByText(/Chat failed:/)).not.toBeInTheDocument();
});
