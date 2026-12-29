import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import { search } from "./api";
import { HistoryPanel } from "./HistoryPanel";

const HISTORY = {
  searches: [
    {
      id: "s1",
      query: "quarterly invoice total",
      filters: { category: "invoice" },
      result_count: 5,
      created_at: new Date(Date.now() - 120_000).toISOString(),
    },
    {
      id: "s2",
      query: "lease renewal",
      filters: {},
      result_count: 2,
      created_at: new Date(Date.now() - 300_000).toISOString(),
    },
  ],
  recent_documents: [
    {
      id: "ev1",
      document_id: "doc-9",
      title: "March Invoice.pdf",
      doc_filename: "March Invoice.pdf",
      occurred_at: new Date(Date.now() - 60_000).toISOString(),
    },
  ],
  recent_threads: [
    {
      id: "th-7",
      title: "Insurance question",
      updated_at: new Date(Date.now() - 180_000).toISOString(),
      message_count: 4,
    },
  ],
};

afterEach(() => {
  vi.unstubAllGlobals();
  window.location.hash = "";
});

function stubHistory(handler?: (url: string, method: string) => Response | undefined) {
  const calls: Array<{ url: string; method: string }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      calls.push({ url, method });
      const custom = handler?.(url, method);
      if (custom) return custom;
      if (method === "GET" && url.startsWith("/api/v1/me/history")) {
        return new Response(JSON.stringify(HISTORY), { status: 200 });
      }
      if (method === "DELETE" && url === "/api/v1/me/history/searches") {
        return new Response(JSON.stringify({ deleted: 2 }), { status: 200 });
      }
      if (method === "DELETE" && url.startsWith("/api/v1/me/history/searches/")) {
        return new Response(JSON.stringify({ deleted: 1 }), { status: 200 });
      }
      return new Response("not found", { status: 404 });
    }),
  );
  return calls;
}

test("three tabs render; re-run search, open chat and open document callbacks fire", async () => {
  stubHistory();
  const onRerunSearch = vi.fn();
  const onOpenChat = vi.fn();
  const onOpenDocument = vi.fn();
  render(
    <HistoryPanel
      mode="simple"
      onRerunSearch={onRerunSearch}
      onOpenChat={onOpenChat}
      onOpenDocument={onOpenDocument}
    />,
  );

  expect(await screen.findByText("quarterly invoice total")).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Searches" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByRole("tab", { name: "Chats" })).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Viewed documents" })).toBeInTheDocument();

  // Simple mode has no per-row delete × and no filter box.
  expect(screen.queryByRole("button", { name: /Delete search/ })).toBeNull();
  expect(screen.queryByRole("searchbox", { name: "Filter searches" })).toBeNull();

  await userEvent.click(screen.getByText("quarterly invoice total"));
  expect(onRerunSearch).toHaveBeenCalledWith("quarterly invoice total", { category: "invoice" });

  await userEvent.click(screen.getByRole("tab", { name: "Chats" }));
  await userEvent.click(screen.getByText("Insurance question"));
  expect(onOpenChat).toHaveBeenCalledWith("th-7");

  await userEvent.click(screen.getByRole("tab", { name: "Viewed documents" }));
  await userEvent.click(screen.getByText("March Invoice.pdf"));
  expect(onOpenDocument).toHaveBeenCalledWith("doc-9");
});

test("advanced mode filters by text, deletes one row and clears all with confirm", async () => {
  const calls = stubHistory();
  render(<HistoryPanel mode="advanced" />);
  await screen.findByText("quarterly invoice total");

  const filterBox = screen.getByRole("searchbox", { name: "Filter searches" });
  await userEvent.type(filterBox, "lease");
  expect(screen.queryByText("quarterly invoice total")).toBeNull();
  expect(screen.getByText("lease renewal")).toBeInTheDocument();
  await userEvent.clear(filterBox);
  expect(screen.getByText("quarterly invoice total")).toBeInTheDocument();

  // Individual delete × issues DELETE only for that id and drops the row.
  await userEvent.click(screen.getByRole("button", { name: "Delete search lease renewal" }));
  await waitFor(() => expect(screen.queryByText("lease renewal")).toBeNull());
  expect(calls.some((c) => c.method === "DELETE" && c.url.endsWith("/me/history/searches/s2"))).toBe(true);

  // Clear all asks for confirmation; Cancel does not call DELETE.
  await userEvent.click(screen.getByRole("button", { name: "Clear searches" }));
  const dialog = await screen.findByRole("dialog", { name: "Clear search history" });
  await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("dialog", { name: "Clear search history" })).toBeNull();
  expect(screen.getByText("quarterly invoice total")).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Clear searches" }));
  const dialog2 = await screen.findByRole("dialog", { name: "Clear search history" });
  await userEvent.click(within(dialog2).getByRole("button", { name: "Clear all" }));
  await waitFor(() => expect(screen.queryByText("quarterly invoice total")).toBeNull());
  expect(calls.some((c) => c.method === "DELETE" && c.url === "/api/v1/me/history/searches")).toBe(true);
});

test("simple mode clear is behind confirm; error state offers retry", async () => {
  let failFirst = true;
  stubHistory((url, method) => {
    if (failFirst && method === "GET" && url.startsWith("/api/v1/me/history")) {
      failFirst = false;
      return new Response(JSON.stringify({ detail: "boom" }), { status: 500 });
    }
    return undefined;
  });
  render(<HistoryPanel mode="simple" />);
  expect(await screen.findByRole("alert")).toHaveTextContent(/server|problem|failed|boom/i);
  await userEvent.click(screen.getByRole("button", { name: "Retry" }));
  expect(await screen.findByText("lease renewal")).toBeInTheDocument();

  // Clear button in simple mode opens confirm first (no DELETE before confirm).
  await userEvent.click(screen.getByRole("button", { name: "Clear searches" }));
  expect(screen.getByRole("dialog", { name: "Clear search history" })).toBeInTheDocument();
});

test("default navigation targets documents hash with query and chat deep link", async () => {
  stubHistory();
  render(<HistoryPanel />);
  await screen.findByText("quarterly invoice total");
  await userEvent.click(screen.getByText("quarterly invoice total"));
  expect(window.location.hash).toContain("#/documents?");
  const hashParams = new URLSearchParams(window.location.hash.split("?")[1] ?? "");
  expect(hashParams.get("q")).toBe("quarterly invoice total");
  expect(hashParams.get("category")).toBe("invoice");

  await userEvent.click(screen.getByRole("tab", { name: "Chats" }));
  await userEvent.click(await screen.findByText("Insurance question"));
  expect(window.location.hash).toBe("#/chat?thread=th-7");
});

test("api search wrapper passes record/incognito params only when supplied", async () => {
  const urls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      urls.push(String(input));
      return new Response("[]", { status: 200 });
    }),
  );
  await search("hello world");
  expect(urls[0]).toBe("/api/v1/search?q=hello+world");

  await search("hello world", undefined, { record: false });
  expect(urls[1]).toBe("/api/v1/search?q=hello+world&record=false");

  await search("incognito q", undefined, { record: true, incognito: true });
  expect(urls[2]).toContain("record=true");
  expect(urls[2]).toContain("incognito=true");
});
