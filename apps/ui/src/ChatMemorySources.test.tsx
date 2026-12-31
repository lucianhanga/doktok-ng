import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { ChatPanel } from "./ChatPanel";

function frame(type: string, payload: Record<string, unknown> = {}): string {
  return `data: ${JSON.stringify({ type, ...payload })}\n\n`;
}

function sseResponse(frames: string[]): Response {
  const enc = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const f of frames) controller.enqueue(enc.encode(f));
      controller.close();
    },
  });
  return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  window.location.hash = "#/chat";
});

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  sessionStorage.clear();
  window.location.hash = "";
});

test("streams memory sources and saved memory chips and shows texts when expanded", async () => {
  const bodies: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/chat/threads") && init?.method === "POST") {
        return new Response(JSON.stringify({ id: "thr-m", title: "", message_count: 0 }), { status: 200 });
      }
      if (url.includes("/api/v1/chat/threads")) return new Response("[]", { status: 200 });
      bodies.push(String(init?.body ?? ""));
      return sseResponse([
        frame("memory", {
          memories: [{ id: "m1", text: "Prefers answers in German", score: 0.9 }],
          saved_memories: [{ id: "m2", text: "Lives in Munich" }],
        }),
        frame("token", { delta: "Gern geschehen." }),
        frame("sources", { citations: [] }),
        frame("done", { grounded: true }),
      ]);
    }),
  );

  render(<ChatPanel />);
  await userEvent.type(screen.getByLabelText("Question"), "Answer in my preferred language");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));

  await waitFor(() => expect(screen.getByText("Gern geschehen.")).toBeInTheDocument());
  const usedBtn = screen.getByRole("button", { name: "Memory used (1)" });
  expect(usedBtn).toHaveAttribute("aria-expanded", "false");
  expect(screen.getByRole("button", { name: "Saved to memory (1)" })).toBeInTheDocument();

  fireEvent.click(usedBtn);
  const region = screen.getByRole("region", { name: "Memory sources" });
  expect(region.textContent).toContain("Prefers answers in German");
  expect(region.textContent).toContain("Lives in Munich");
  expect(region.textContent).toContain("Recalled personal context (not cited document evidence)");
  expect(screen.getByRole("link", { name: "Manage memories" })).toHaveAttribute("href", "#/memory");

  // Request carried fine-grained memory flags and not legacy reset-on-reload behavior.
  expect(bodies[0]).toContain('"memory_read":true');
  expect(bodies[0]).toContain('"memory_write":true');
});

test("loads persisted memory sources when resuming a thread via #/chat?thread=", async () => {
  window.location.hash = "#/chat?thread=thr-old";
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/chat/threads")) {
        return new Response(JSON.stringify([{ id: "thr-old", title: "Old chat", message_count: 2 }]), { status: 200 });
      }
      if (url.includes("/api/v1/chat/threads/thr-old/messages")) {
        return new Response(
          JSON.stringify([
            { id: "u1", role: "user", content: "hello", created_at: "2026-06-01T10:00:00Z" },
            {
              id: "a1",
              role: "assistant",
              content: "Hi from memory",
              created_at: "2026-06-01T10:00:05Z",
              memories: [{ id: "mem-p", text: "Lives in Berlin" }],
            },
          ]),
          { status: 200 },
        );
      }
      return new Response("[]", { status: 200 });
    }),
  );

  render(<ChatPanel />);
  await waitFor(() => expect(screen.getByText("Hi from memory")).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Memory used (1)" }));
  expect(screen.getByRole("region", { name: "Memory sources" }).textContent).toContain("Lives in Berlin");
});

test("Memory used (2) expands exact recalled set with personal-context label while Saved to memory (1) stays separate", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/chat/memories/turn-status")) {
        const body = JSON.parse(String(init?.body ?? "{}")) as { message_id?: string };
        return new Response(
          JSON.stringify({
            message_id: body.message_id ?? "a2",
            items: [],
            rating: null,
            suppressed: false,
            learning_status: "skipped",
          }),
          { status: 200 },
        );
      }
      if (url.includes("/api/v1/chat/threads/thr-m2/messages")) {
        return new Response(
          JSON.stringify([
            { id: "u1", role: "user", content: "remember?", created_at: "2026-06-01T10:00:00Z" },
            {
              id: "a2",
              role: "assistant",
              content: "Yes, remembered.",
              created_at: "2026-06-01T10:00:05Z",
              grounded: true,
              learning_status: "skipped",
              memories: [
                { id: "m-a", text: "First recalled context" },
                { id: "m-b", text: "Second recalled context" },
              ],
              // saved explicit item reported on message turn extras when present:
              saved_memories: [{ id: "s-a", text: "Explicit saved item" }],
            },
          ]),
          { status: 200 },
        );
      }
      if (url.endsWith("/api/v1/chat/threads")) {
        return new Response(JSON.stringify([{ id: "thr-m2", title: "Mem", message_count: 2 }]), { status: 200 });
      }
      return new Response("[]", { status: 200 });
    }),
  );

  window.location.hash = "#/chat?thread=thr-m2";
  render(<ChatPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByText("Yes, remembered.")).toBeInTheDocument());

  const used = screen.getByRole("button", { name: "Memory used (2)" });
  expect(screen.getAllByRole("button", { name: "Not good" })).toHaveLength(1);
  expect(screen.getAllByRole("button", { name: "Good" })).toHaveLength(1);
  fireEvent.click(used);
  const region = screen.getByRole("region", { name: "Memory sources" });
  expect(region.textContent).toContain("First recalled context");
  expect(region.textContent).toContain("Second recalled context");
  expect(region.textContent).not.toContain("Explicit saved item");
  expect(region.textContent).toContain("Recalled personal context (not cited document evidence)");
  expect(screen.getByRole("link", { name: "Manage memories" })).toBeInTheDocument();
});

test("Simple memory-only answer keeps Answered from memory note above Not good and opens review without blind delete", async () => {
  const deleteUrls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method || "GET";
      if (url.endsWith("/api/v1/chat/threads") && method === "POST") {
        return new Response(JSON.stringify({ id: "thr-ms", title: "", message_count: 0 }), { status: 200 });
      }
      if (url.endsWith("/api/v1/chat/memories/turn-status")) {
        return new Response(
          JSON.stringify({
            message_id: "m-simp-mem",
            items: [],
            rating: null,
            suppressed: false,
            learning_status: "skipped",
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/api/v1/chat/memories/forget-turn")) {
        return new Response("[]", { status: 200 });
      }
      if (method === "DELETE") {
        deleteUrls.push(url);
        return new Response(null, { status: 204 });
      }
      if (url.includes("/api/v1/chat/threads")) return new Response("[]", { status: 200 });
      return sseResponse([
        frame("memory", {
          memories: [
            { id: "rm-1", text: "Likes jazz music" },
            { id: "rm-2", text: "Allergic to peanuts" },
          ],
          saved_memories: [],
        }),
        frame("token", { delta: "From your memory, jazz it is." }),
        frame("sources", { citations: [] }),
        frame("done", {
          grounded: true,
          message_id: "m-simp-mem",
          learning_status: "skipped",
          answer_origin: "memory_only",
        }),
      ]);
    }),
  );

  render(<ChatPanel mode="simple" />);
  await userEvent.type(screen.getByLabelText("Question"), "music?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText(/From your memory, jazz it is/)).toBeInTheDocument());

  const note = screen.getByText("Answered from memory");
  expect(note).toHaveClass("cs-memory-note");
  expect(screen.getAllByRole("button", { name: "Good" })).toHaveLength(1);
  const notGood = screen.getByRole("button", { name: "Not good" });
  expect(note.compareDocumentPosition(notGood) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

  fireEvent.click(notGood);
  expect(await screen.findByText("Review recalled memories — choose which to forget")).toBeInTheDocument();
  expect(screen.getByText("Likes jazz music")).toBeInTheDocument();
  expect(screen.getByText("Allergic to peanuts")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Forget selected" })).toBeDisabled();
  expect(deleteUrls).toEqual([]);
});
