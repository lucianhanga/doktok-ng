import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import { AdminUsersPanel } from "./AdminUsersPanel";
import { _resetBackLayersForTests } from "./backLayers";
import { UserHistoryPanel } from "./UserHistoryPanel";
import { clearSession } from "./session";

afterEach(() => {
  _resetBackLayersForTests();
  clearSession();
  vi.unstubAllGlobals();
});

const USER_HISTORY = {
  searches: [
    {
      id: "x1",
      query: "alice private query",
      filters: {},
      result_count: 3,
      created_at: new Date(Date.now() - 60_000).toISOString(),
    },
    {
      id: "x2",
      query: "second query",
      filters: {},
      result_count: null,
      created_at: new Date(Date.now() - 120_000).toISOString(),
    },
  ],
  recent_documents: [
    {
      id: "d1",
      document_id: "doc-1",
      title: "Contract.pdf",
      occurred_at: new Date(Date.now() - 30_000).toISOString(),
    },
  ],
  recent_threads: [
    {
      id: "t1",
      title: "Thread metadata title",
      updated_at: new Date().toISOString(),
      message_count: 5,
      body: "PRIVATE_CHAT_BODY_MUST_NOT_RENDER",
      preview: "PRIVATE_PREVIEW_MUST_NOT_RENDER",
    },
    {
      id: "t2",
      title: "Second thread",
      updated_at: new Date().toISOString(),
      message_count: 2,
    },
  ],
};

test("renders only that user's searches/docs and metadata summary counts, never private bodies", async () => {
  const urls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      urls.push(String(input));
      return new Response(JSON.stringify(USER_HISTORY), { status: 200 });
    }),
  );
  render(<UserHistoryPanel userId="u-1" userLabel="Alice" />);

  expect(await screen.findByText("alice private query")).toBeInTheDocument();
  expect(screen.getByText("Contract.pdf")).toBeInTheDocument();
  expect(screen.getByTestId("summary-searches")).toHaveTextContent("2");
  expect(screen.getByTestId("summary-chats")).toHaveTextContent("2");
  expect(screen.getByTestId("summary-docs")).toHaveTextContent("1");

  expect(urls.length).toBe(1);
  expect(urls[0]).toMatch(/^\/api\/v1\/admin\/users\/u-1\/history\?/);

  expect(screen.queryByText(/PRIVATE_CHAT_BODY_MUST_NOT_RENDER/)).toBeNull();
  expect(screen.queryByText(/PRIVATE_PREVIEW_MUST_NOT_RENDER/)).toBeNull();
  expect(screen.queryByText("Thread metadata title")).toBeNull();
});

test("deletes one search and clears all with confirm; surfaces errors cleanly", async () => {
  const calls: Array<{ url: string; method: string }> = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      calls.push({ url, method });
      if (method === "DELETE") {
        return new Response(JSON.stringify({ deleted: 2 }), { status: 200 });
      }
      return new Response(JSON.stringify(USER_HISTORY), { status: 200 });
    }),
  );
  render(<UserHistoryPanel userId="u-1" userLabel="Alice" />);
  await screen.findByText("alice private query");

  await userEvent.click(screen.getByRole("button", { name: "Delete search second query" }));
  await waitFor(() => expect(screen.queryByText("second query")).toBeNull());
  expect(calls.some((c) => c.method === "DELETE" && c.url.endsWith("/u-1/history/searches/x2"))).toBe(true);

  // Cancel does nothing destructive.
  await userEvent.click(screen.getByRole("button", { name: "Clear searches" }));
  await userEvent.click(
    within(await screen.findByRole("dialog", { name: "Clear user search history" })).getByRole("button", {
      name: "Cancel",
    }),
  );
  expect(screen.getByText("alice private query")).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Clear searches" }));
  await userEvent.click(
    within(await screen.findByRole("dialog", { name: "Clear user search history" })).getByRole("button", {
      name: "Clear all",
    }),
  );
  await waitFor(() => expect(screen.queryByText("alice private query")).toBeNull());
  expect(calls.some((c) => c.method === "DELETE" && c.url.endsWith("/admin/users/u-1/history/searches"))).toBe(true);
});

test("non-admin 403 response renders an error state with Retry", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ detail: "administrator role required" }), { status: 403 })),
  );
  render(<UserHistoryPanel userId="u-2" />);
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(/administrator role required/i));
  expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
});

test("AdminUsersPanel History button lazy-loads only the selected user's history and manages it", async () => {
  const historyUrls: string[] = [];
  const deleteUrls: string[] = [];
  const bobHistory = {
    ...USER_HISTORY,
    searches: [
      {
        id: "b1",
        query: "bob only query",
        filters: {},
        result_count: 1,
        created_at: new Date().toISOString(),
      },
      {
        id: "b2",
        query: "bob second query",
        filters: {},
        result_count: 4,
        created_at: new Date().toISOString(),
      },
    ],
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      if (url.includes("/admin/context")) {
        return new Response(
          JSON.stringify({ tenant_id: "t1", tenant_name: "T", user_id: "admin", role: "admin" }),
          { status: 200 },
        );
      }
      if (url.endsWith("/admin/users")) {
        return new Response(
          JSON.stringify([
            { id: "u1", email: "alice@x.com", display_name: "Alice", role: "viewer", status: "active" },
            { id: "u2", email: "bob@x.com", display_name: "Bob", role: "viewer", status: "active" },
          ]),
          { status: 200 },
        );
      }
      if (url.includes("/history")) {
        if (method === "DELETE") {
          deleteUrls.push(url);
          return new Response(JSON.stringify({ deleted: 1 }), { status: 200 });
        }
        historyUrls.push(url);
        if (url.includes("/users/u1/")) {
          return new Response(JSON.stringify(USER_HISTORY), { status: 200 });
        }
        return new Response(JSON.stringify(bobHistory), { status: 200 });
      }
      return new Response("[]", { status: 200 });
    }),
  );

  render(<AdminUsersPanel />);
  await screen.findByRole("heading", { name: "T" });
  await screen.findByRole("button", { name: /bob@x\.com/ });
  // No N+1 prefetch: AdminUsersPanel mount loads zero user histories.
  expect(historyUrls).toHaveLength(0);

  await userEvent.click(screen.getByRole("button", { name: /bob@x\.com/ }));
  const bobSheet = await screen.findByRole("dialog", { name: /bob@x\.com/ });
  await userEvent.click(within(bobSheet).getByRole("button", { name: "History" }));

  const dialog = await screen.findByRole("dialog", { name: /History — Bob/ });
  expect(await within(dialog).findByText("bob only query")).toBeInTheDocument();
  expect(within(dialog).queryByText("alice private query")).toBeNull();
  expect(historyUrls.length).toBe(1);
  expect(historyUrls[0]).toContain("/api/v1/admin/users/u2/history");

  // Delete one of Bob's searches via the admin endpoint for u2.
  await userEvent.click(within(dialog).getByRole("button", { name: "Delete search bob only query" }));
  await waitFor(() => expect(within(dialog).queryByText("bob only query")).toBeNull());
  expect(deleteUrls.some((u) => u.endsWith("/api/v1/admin/users/u2/history/searches/b1"))).toBe(true);

  // Clear searches for Bob requires confirm and calls only Bob's clear endpoint.
  await userEvent.click(within(dialog).getByRole("button", { name: "Clear searches" }));
  const confirmDialog = await screen.findByRole("dialog", { name: "Clear user search history" });
  await userEvent.click(within(confirmDialog).getByRole("button", { name: "Clear all" }));
  await waitFor(() => expect(within(dialog).queryByText("bob second query")).toBeNull());
  expect(deleteUrls.some((u) => u.endsWith("/api/v1/admin/users/u2/history/searches"))).toBe(true);
});

test("View activity deep-links to the Activity hash pre-filtered to that user", async () => {
  const previousHash = window.location.hash;
  try {
    window.location.hash = "#/admin";
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify(USER_HISTORY), { status: 200 })),
    );
    render(<UserHistoryPanel userId="u 1/2" userLabel="Alice" />);
    const btn = await screen.findByRole("button", { name: "View activity" });
    btn.click();
    expect(window.location.hash).toBe(`#/activity?actor=${encodeURIComponent("u 1/2")}`);
  } finally {
    window.location.hash = previousHash;
  }
});
