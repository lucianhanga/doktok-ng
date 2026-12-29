import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";

import { HistoryPanel, parseHistoryHash } from "./HistoryPanel";
import type { SearchHistoryItem } from "./historyApi";

const SEARCHES = [
  {
    id: "s1",
    query: "Cotirlea contract",
    filters: { category: "contract" },
    result_count: 4,
    created_at: "2026-12-20T10:00:00Z",
  },
  {
    id: "s2",
    query: "lease renewal",
    filters: {},
    result_count: 2,
    created_at: "2026-12-19T10:00:00Z",
  },
];

function stubServer(options?: { failRestore?: boolean }) {
  let rows: SearchHistoryItem[] = SEARCHES.map((s) => ({ ...s }));
  const calls: Array<{ url: string; method: string; body?: unknown }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      calls.push({ url, method, body });
      if (method === "GET" && url.startsWith("/api/v1/me/history")) {
        return new Response(
          JSON.stringify({
            searches: rows,
            recent_documents: [
              {
                id: "d1",
                document_id: "doc-1",
                title: "Viewed file.pdf",
                occurred_at: "2026-12-21T10:00:00Z",
              },
            ],
            recent_threads: [
              {
                id: "t1",
                title: "Chat thread",
                updated_at: "2026-12-21T10:00:00Z",
                message_count: 2,
              },
            ],
          }),
          { status: 200 },
        );
      }
      if (method === "DELETE" && url === "/api/v1/me/history/searches") {
        const deleted = rows.length;
        rows = [];
        return new Response(JSON.stringify({ deleted }), { status: 200 });
      }
      if (method === "DELETE" && url.startsWith("/api/v1/me/history/searches/")) {
        const id = url.split("/").pop();
        const before = rows.length;
        rows = rows.filter((r) => r.id !== id);
        return new Response(JSON.stringify({ deleted: before - rows.length }), { status: 200 });
      }
      if (method === "POST" && url === "/api/v1/me/history/searches/restore") {
        if (options?.failRestore) {
          return new Response(JSON.stringify({ detail: "restore failed" }), { status: 500 });
        }
        const items = body.items as Array<Record<string, unknown>>;
        rows = items.map((item, i) => ({
          id: `restored-${i}`,
          query: String(item.query),
          filters: (item.filters as Record<string, unknown>) ?? {},
          result_count: (item.result_count as number | null) ?? null,
          created_at: String(item.created_at ?? new Date().toISOString()),
        }));
        return new Response(JSON.stringify({ restored: items.length }), { status: 200 });
      }
      return new Response("not found", { status: 404 });
    }),
  );
  return calls;
}

afterEach(() => {
  vi.unstubAllGlobals();
  window.location.hash = "";
});

describe("parseHistoryHash", () => {
  test("parses default, valid, alias and invalid tab values plus q", () => {
    expect(parseHistoryHash("#/history")).toEqual({ tab: "searches", filter: "" });
    expect(parseHistoryHash("#/history?tab=searches").tab).toBe("searches");
    expect(parseHistoryHash("#/history?tab=chats").tab).toBe("chats");
    expect(parseHistoryHash("#/history?tab=documents").tab).toBe("documents");
    expect(parseHistoryHash("#/history?tab=viewed").tab).toBe("documents");
    expect(parseHistoryHash("#/history?tab=docs").tab).toBe("documents");
    expect(parseHistoryHash("#/history?tab=bogus").tab).toBe("searches");
    expect(parseHistoryHash("#/history?tab=chats&q=Cotirlea%20x")).toEqual({
      tab: "chats",
      filter: "Cotirlea x",
    });
  });
});

test("cold #/history?tab=chats selects Chats and tab clicks replace hash without reload", async () => {
  stubServer();
  window.location.hash = "#/history?tab=chats";
  render(<HistoryPanel mode="simple" />);

  await screen.findByText("Chat thread");
  expect(screen.getByRole("tab", { name: "Chats" })).toHaveAttribute("aria-selected", "true");

  await userEvent.click(screen.getByRole("tab", { name: "Searches" }));
  expect(screen.getByRole("tab", { name: "Searches" })).toHaveAttribute("aria-selected", "true");
  expect(window.location.hash).toBe("#/history?tab=searches");
  await screen.findByText("Cotirlea contract");
});

test("documents and invalid tab hashes select expected tabs; hashchange syncs tab", async () => {
  stubServer();
  window.location.hash = "#/history?tab=documents";
  render(<HistoryPanel />);
  expect(await screen.findByText("Viewed file.pdf")).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Viewed documents" })).toHaveAttribute(
    "aria-selected",
    "true",
  );

  window.location.hash = "#/history?tab=bogus";
  await waitFor(() =>
    expect(screen.getByRole("tab", { name: "Searches" })).toHaveAttribute("aria-selected", "true"),
  );
  window.location.hash = "#/history?tab=chats";
  await waitFor(() =>
    expect(screen.getByRole("tab", { name: "Chats" })).toHaveAttribute("aria-selected", "true"),
  );
});

test("?q= narrows displayed searches even when Advanced filter input is hidden", async () => {
  stubServer();
  window.location.hash = "#/history?q=Cotirlea";
  render(<HistoryPanel mode="simple" />);
  expect(await screen.findByText("Cotirlea contract")).toBeInTheDocument();
  expect(screen.queryByText("lease renewal")).toBeNull();
  expect(screen.getByText(/Filtered by “Cotirlea”/)).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Clear filter" }));
  expect(await screen.findByText("lease renewal")).toBeInTheDocument();
});

test("delete one then Undo posts exact item and restores the row after refetch", async () => {
  const calls = stubServer();
  render(<HistoryPanel mode="advanced" />);
  await screen.findByText("Cotirlea contract");

  await userEvent.click(screen.getByRole("button", { name: "Delete search Cotirlea contract" }));
  await waitFor(() => expect(screen.queryByText("Cotirlea contract")).toBeNull());

  await userEvent.click(await screen.findByRole("button", { name: "Undo" }));
  await screen.findByText("Cotirlea contract");
  const restoreCall = calls.find((c) => c.method === "POST");
  expect(restoreCall?.url).toBe("/api/v1/me/history/searches/restore");
  expect(restoreCall?.body).toEqual({
    items: [
      {
        query: "Cotirlea contract",
        filters: { category: "contract" },
        result_count: 4,
        created_at: "2026-12-20T10:00:00Z",
      },
    ],
  });
});

test("clear all then Undo restores all captured rows", async () => {
  stubServer();
  render(<HistoryPanel mode="simple" />);
  await screen.findByText("Cotirlea contract");

  await userEvent.click(screen.getByRole("button", { name: "Clear searches" }));
  const dialog = screen.getByRole("dialog", { name: "Clear search history" });
  expect(dialog).not.toHaveTextContent("This cannot be undone");
  await userEvent.click(within(dialog).getByRole("button", { name: "Clear all" }));
  await waitFor(() => expect(screen.queryByText("lease renewal")).toBeNull());

  await userEvent.click(await screen.findByRole("button", { name: "Undo" }));
  await screen.findByText("Cotirlea contract");
  expect(await screen.findByText("lease renewal")).toBeInTheDocument();
});

test("failed Undo shows an error and does not claim success", async () => {
  stubServer({ failRestore: true });
  render(<HistoryPanel mode="advanced" />);
  await screen.findByText("Cotirlea contract");

  await userEvent.click(screen.getByRole("button", { name: "Delete search Cotirlea contract" }));
  await waitFor(() => expect(screen.queryByText("Cotirlea contract")).toBeNull());
  await userEvent.click(await screen.findByRole("button", { name: "Undo" }));

  expect(await screen.findByRole("alert")).toHaveTextContent("Could not undo deletion");
  expect(screen.queryByText("Cotirlea contract")).toBeNull();
});
