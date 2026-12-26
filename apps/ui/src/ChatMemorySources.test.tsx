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
  expect(screen.getByRole("link", { name: "Manage memories" })).toHaveAttribute("href", "#/insights/memory");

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
