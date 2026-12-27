import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { MemoryPanel } from "./MemoryPanel";

const M1 = {
  id: "m1",
  kind: "user_fact",
  text: "Prefers answers in German",
  confidence: 1,
  superseded: false,
  source: { thread_id: "th-1" },
  category: "preference",
  created_at: "2026-06-01T00:00:00Z",
  updated_at: "2026-06-01T00:00:00Z",
  metadata: { use_count: 2 },
};

function makeStub(items: unknown[] = [M1], opts: { lastError?: string | null } = {}) {
  const calls: Array<{ url: string; method: string; body?: string }> = [];
  let list = [...items];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";
      calls.push({ url, method, body: init?.body ? String(init.body) : undefined });

      if (url.includes("/memories/status")) {
        return new Response(
          JSON.stringify({
            engine: "mem0",
            last_error: opts.lastError ?? null,
            last_consolidation_at: null,
            total_saved: list.length,
            principal_scope: "user",
          }),
          { status: 200 },
        );
      }
      if (url.includes("/history") && method === "GET") {
        return new Response(
          JSON.stringify([
            { id: "h1", memory_id: "m1", event: "ADD", new_text: "Old text", created_at: "2026-06-01T00:00:00Z" },
            { id: "h2", memory_id: "m1", event: "UPDATE", old_text: "Old text", new_text: "Prefers answers in German", updated_at: "2026-06-02T00:00:00Z" },
          ]),
          { status: 200 },
        );
      }
      if (url.endsWith("/api/v1/chat/memories") && method === "POST") {
        const body = JSON.parse(String(init?.body));
        const created = { ...M1, id: "m-new", text: body.text, category: body.category };
        list = [created, ...list];
        return new Response(JSON.stringify(created), { status: 201 });
      }
      if (method === "PUT" && url.includes("/api/v1/chat/memories/")) {
        const id = url.split("/").pop() ?? "";
        const body = JSON.parse(String(init?.body));
        const found = { ...(list.find((x) => (x as { id: string }).id === id) as object ?? M1), text: body.text, category: "preference" };
        list = list.map((x) => ((x as { id: string }).id === id ? found : x));
        return new Response(JSON.stringify(found), { status: 200 });
      }
      if (method === "DELETE" && url.endsWith("/api/v1/chat/memories")) {
        list = [];
        return new Response(null, { status: 204 });
      }
      if (method === "DELETE" && url.includes("/api/v1/chat/memories/")) {
        const id = url.split("/").pop() ?? "";
        list = list.filter((x) => (x as { id: string }).id !== id);
        return new Response(null, { status: 204 });
      }
      return new Response(JSON.stringify(list), { status: 200 });
    }),
  );
  return calls;
}

beforeEach(() => {
  localStorage.clear();
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

test("lists memories with category badges, source link and usage count", async () => {
  makeStub([M1]);
  render(<MemoryPanel />);
  await waitFor(() => expect(screen.getByText("Prefers answers in German")).toBeInTheDocument());
  const card = document.querySelector("[data-memory-id=\"m1\"]") as HTMLElement;
  expect(within(card).getByText("Preference")).toBeInTheDocument();
  expect(screen.getByText(/Used in 2 answers/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Source chat/ })).toHaveAttribute("href", "#/chat?thread=th-1");
  // Global toggles default on.
  expect(screen.getByLabelText("Reference saved memories")).toBeChecked();
  expect(screen.getByLabelText("Save new memories")).toBeChecked();
});

test("empty state and global toggles persist in localStorage", async () => {
  makeStub([]);
  render(<MemoryPanel />);
  await waitFor(() => expect(screen.getByText(/Nothing remembered yet/)).toBeInTheDocument());

  await userEvent.click(screen.getByLabelText("Save new memories"));
  expect(localStorage.getItem("chat-memory-write")).toBe("false");
  expect(screen.getByLabelText("Save new memories")).not.toBeChecked();
});

test("adds a memory manually", async () => {
  makeStub([]);
  render(<MemoryPanel />);
  await waitFor(() => expect(screen.getByText(/Nothing remembered yet/)).toBeInTheDocument());

  await userEvent.click(screen.getByRole("button", { name: "+ Add memory" }));
  await userEvent.type(screen.getByLabelText("New memory text"), "Lives in Munich");
  await userEvent.click(screen.getByRole("button", { name: "Save memory" }));

  await waitFor(() => expect(screen.getByText("Lives in Munich")).toBeInTheDocument());
});

test("edits a memory inline and shows version history", async () => {
  makeStub([M1]);
  render(<MemoryPanel />);
  await waitFor(() => expect(screen.getByText("Prefers answers in German")).toBeInTheDocument());

  const card = document.querySelector('[data-memory-id="m1"]') as HTMLElement;
  expect(card).toBeTruthy();
  await userEvent.click(within(card).getByRole("button", { name: /Edit memory:/ }));
  const box = within(card).getByLabelText("Edit memory text");
  await userEvent.clear(box);
  await userEvent.type(box, "Prefers answers in English");
  await userEvent.click(within(card).getByRole("button", { name: "Save" }));

  await waitFor(() => expect(screen.getByText("Prefers answers in English")).toBeInTheDocument());

  await userEvent.click(within(card).getByRole("button", { name: /History for memory:/ }));
  await waitFor(() => expect(screen.getByRole("region", { name: "Memory version history" })).toBeInTheDocument());
  expect(screen.getByText("UPDATE")).toBeInTheDocument();
});

test("deletes one memory and forgets all with confirmation", async () => {
  makeStub([M1, { ...M1, id: "m2", text: "Second fact" }]);
  const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<MemoryPanel />);
  await waitFor(() => expect(screen.getByText("Prefers answers in German")).toBeInTheDocument());

  await userEvent.click(screen.getByRole("button", { name: /^Forget memory: Prefers/ }));
  await waitFor(() => expect(screen.queryByText("Prefers answers in German")).not.toBeInTheDocument());
  expect(screen.getByText("Second fact")).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Forget everything" }));
  await waitFor(() => expect(screen.getByText(/Nothing remembered yet/)).toBeInTheDocument());
  expect(confirmSpy).toHaveBeenCalled();
});

test("shows memory search/category filter and background status error banner", async () => {
  makeStub([M1, { ...M1, id: "m2", text: "Lives in Berlin", category: "profile" }], {
    lastError: "ollama timeout",
  });
  render(<MemoryPanel />);
  await waitFor(() => expect(screen.getByText("Prefers answers in German")).toBeInTheDocument());
  expect(screen.getByText(/Recent memory background issue: ollama timeout/)).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Profile" }));
  expect(screen.queryByText("Prefers answers in German")).not.toBeInTheDocument();
  expect(screen.getByText("Lives in Berlin")).toBeInTheDocument();
});

test("Pin persists, sorts pinned first into Pinned group; Simple hides confidence & History (#1036)", async () => {
  const M2 = { ...M1, id: "m2", text: "Lives in Munich", category: "profile", confidence: 0.87 };
  makeStub([M2, M1]);

  // Advanced mode first
  const { unmount } = render(<MemoryPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByText("Prefers answers in German")).toBeInTheDocument());
  const c1 = document.querySelector('[data-memory-id="m1"]') as HTMLElement;
  expect(within(c1).getByText("100% conf.")).toBeInTheDocument();
  expect(within(c1).getByRole("button", { name: /History for memory:/ })).toBeInTheDocument();

  // Pin m1 (second item initially) -> moves into Pinned group ahead of other cards
  await userEvent.click(screen.getByRole("button", { name: /^Pin memory: Prefers answers/ }));
  expect(localStorage.getItem("memory-pinned-ids")).toBe('["m1"]');
  expect(screen.getByRole("heading", { name: "Pinned (1)" })).toBeInTheDocument();
  const cards = Array.from(document.querySelectorAll("[data-memory-id]")).map((el) =>
    el.getAttribute("data-memory-id"),
  );
  expect(cards[0]).toBe("m1");

  // Remount in Simple -> pin persisted, confidence and History hidden, Forget label shown
  unmount();
  render(<MemoryPanel mode="simple" />);
  await waitFor(() => expect(screen.getByRole("heading", { name: "Pinned (1)" })).toBeInTheDocument());
  expect(screen.queryByText(/% conf\./)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /History for memory:/ })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: /^Forget memory: Prefers/ })).toBeInTheDocument();

  // Unpin restores category groups without Pinned section
  await userEvent.click(screen.getByRole("button", { name: /^Unpin memory: Prefers/ }));
  expect(screen.queryByRole("heading", { name: "Pinned (1)" })).not.toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Preference (1)" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Profile (1)" })).toBeInTheDocument();
});
