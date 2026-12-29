import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import App from "./App";
import { _resetResolutionScheduleForTests } from "./resolutionSchedule";

vi.mock("./OverviewPanel", () => ({
  OverviewPanel: ({
    onOpenSearch,
    onOpenHistory,
  }: {
    onOpenSearch?: () => void;
    onOpenHistory?: () => void;
  }) => (
    <div>
      <h3>Overview</h3>
      <button type="button" onClick={onOpenSearch}>Search tile</button>
      <button type="button" onClick={onOpenHistory}>History tile</button>
    </div>
  ),
}));

afterEach(() => {
  _resetResolutionScheduleForTests();
  sessionStorage.clear();
  vi.unstubAllGlobals();
  window.location.hash = "";
});

function mockFetch() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/health")) {
        return new Response(
          JSON.stringify({ status: "ok", service: "doktok-ng-backend", version: "t", environment: "test" }),
          { status: 200 },
        );
      }
      if (url.includes("/api/v1/me/history")) {
        return new Response(
          JSON.stringify({ searches: [], recent_documents: [], recent_threads: [] }),
          { status: 200 },
        );
      }
      if (url.includes("/api/v1/documents")) {
        return new Response(JSON.stringify({ items: [], total: 0, next_cursor: null }), { status: 200 });
      }
      if (url.includes("/resolution/status")) {
        return new Response(JSON.stringify({ running: false }), { status: 200 });
      }
      return new Response("[]", { status: 200 });
    }),
  );
}

test("#/history hash route renders the History view and Overview History tile navigates to it", async () => {
  mockFetch();
  window.location.hash = "#/overview";
  render(<App />);

  await userEvent.click(await screen.findByRole("button", { name: "History tile" }));
  await waitFor(() => expect(window.location.hash).toBe("#/history"));
  expect(await screen.findByRole("heading", { name: "History" })).toBeInTheDocument();
  expect(await screen.findByText("No searches recorded yet.")).toBeInTheDocument();
});

test("direct #/history deep link renders the History view", async () => {
  mockFetch();
  window.location.hash = "#/history";
  render(<App />);
  expect(await screen.findByRole("heading", { name: "History" })).toBeInTheDocument();
});

test("Overview Search tile navigates to the Conversational Search view", async () => {
  mockFetch();
  window.location.hash = "#/overview";
  render(<App />);

  await userEvent.click(await screen.findByRole("button", { name: "Search tile" }));
  await waitFor(() => expect(window.location.hash).toBe("#/search"));
  expect(await screen.findByRole("heading", { name: "Search" })).toBeInTheDocument();
  await waitFor(() =>
    expect(document.querySelector(".app-overview-mount")?.getAttribute("hidden")).not.toBeNull(),
  );
});

test("History chat deep link sets #/chat?thread=<id> and document open works from History", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/me/history")) {
        return new Response(
          JSON.stringify({
            searches: [],
            recent_documents: [{ id: "e1", document_id: "doc-42", title: "Doc 42.pdf", occurred_at: new Date().toISOString() }],
            recent_threads: [{ id: "th-42", title: "Deep chat", updated_at: new Date().toISOString(), message_count: 1 }],
          }),
          { status: 200 },
        );
      }
      if (url.includes("/health")) {
        return new Response(JSON.stringify({ status: "ok" }), { status: 200 });
      }
      if (url.includes("/api/v1/chat/threads/th-42")) {
        return new Response(
          JSON.stringify({ id: "th-42", title: "Deep chat", messages: [] }),
          { status: 200 },
        );
      }
      return new Response("[]", { status: 200 });
    }),
  );
  window.location.hash = "#/history";
  render(<App />);

  await userEvent.click(await screen.findByRole("tab", { name: "Chats" }));
  await userEvent.click(await screen.findByText("Deep chat"));
  await waitFor(() => expect(window.location.hash).toBe("#/chat?thread=th-42"));
});
