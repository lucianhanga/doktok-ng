import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { ActivityPanel } from "./ActivityPanel";
import type { AuditEvent } from "./api";
import { clearSession, setSession } from "./session";

const TENANT_USERS = [
  { id: "u-1", email: "alice@x.com", display_name: "Alice", role: "viewer", status: "active" },
  { id: "u-2", email: "bob@x.com", display_name: "Bob", role: "editor", status: "active" },
];

function ev(over: Partial<AuditEvent> & Pick<AuditEvent, "id">): AuditEvent {
  return {
    event_type: "document.activated",
    actor: "u-1",
    document_id: "doc-1",
    job_id: null,
    timestamp: "2026-06-10T00:00:00Z",
    metadata: {},
    ...over,
  };
}

function mockApi(dataset: AuditEvent[]) {
  const auditUrls: string[] = [];
  const adminUserCalls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/v1/admin/users")) {
        adminUserCalls.push(url);
        return new Response(JSON.stringify(TENANT_USERS), { status: 200 });
      }
      if (url.startsWith("/api/v1/caller/info")) {
        return new Response(JSON.stringify({ detail: "not used in tests" }), { status: 403 });
      }
      if (url.startsWith("/api/v1/audit")) {
        auditUrls.push(url);
        const u = new URL(url, "http://localhost");
        const actor = u.searchParams.get("actor");
        const limit = Number(u.searchParams.get("limit") ?? "100");
        const offset = Number(u.searchParams.get("offset") ?? "0");
        const filtered = actor ? dataset.filter((e) => e.actor === actor) : dataset;
        return new Response(JSON.stringify(filtered.slice(offset, offset + limit)), {
          status: 200,
        });
      }
      return new Response("[]", { status: 200 });
    }),
  );
  return { auditUrls, adminUserCalls };
}

beforeEach(() => {
  window.location.hash = "#/activity";
  clearSession();
});

afterEach(() => {
  window.location.hash = "";
  clearSession();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  localStorage.clear();
});

test("admin user dropdown lists tenant users, filters by actor and resets loaded window", async () => {
  setSession("tok-admin", { id: "admin-1", email: "a@x.com", role: "admin", tenant_id: "t1" });
  const dataset = [
    ...Array.from({ length: 300 }, (_, i) =>
      ev({ id: `a-${i}`, actor: "u-1", description: `Alice event ${i}` }),
    ),
    ev({ id: "b-1", actor: "u-2", description: "Bob unique event" }),
  ];
  const { auditUrls, adminUserCalls } = mockApi(dataset);

  render(<ActivityPanel />);
  const select = await screen.findByLabelText("User");
  await waitFor(() => expect(adminUserCalls).toHaveLength(1));
  expect(screen.getByRole("option", { name: "Alice" })).toHaveValue("u-1");
  expect(screen.getByRole("option", { name: "Bob" })).toHaveValue("u-2");
  expect(await screen.findByText("Alice event 0")).toBeInTheDocument();
  await screen.findByText("Showing 100");

  // Grow loaded window past the first page, then switch actor: must restart at offset 0.
  fireEvent.click(screen.getByRole("button", { name: "Load 100 more" }));
  await screen.findByText("Showing 200");
  const beforeSwitch = auditUrls.length;
  fireEvent.change(select, { target: { value: "u-2" } });

  expect(await screen.findByText("Bob unique event")).toBeInTheDocument();
  expect(screen.queryByText("Alice event 0")).toBeNull();
  const newReqs = auditUrls.slice(beforeSwitch).map((u) => new URL(u, "http://localhost"));
  expect(newReqs.every((u) => u.searchParams.get("actor") === "u-2")).toBe(true);
  expect(Number(newReqs[0].searchParams.get("offset") ?? "0")).toBe(0);
  expect(window.location.hash).toBe("#/activity?actor=u-2");

  // Reset clears the actor filter and URL hash param too.
  fireEvent.click(screen.getByRole("button", { name: "Reset" }));
  await screen.findByText("Alice event 0");
  expect(window.location.hash).toBe("#/activity");
});

test("deep-link #/activity?actor=<id> pre-filters on mount and follows hashchange", async () => {
  window.location.hash = "#/activity?actor=u-2";
  const { auditUrls } = mockApi([
    ev({ id: "e1", actor: "u-1", description: "Alice row" }),
    ev({ id: "e2", actor: "u-2", description: "Bob row" }),
  ]);
  render(<ActivityPanel />);

  expect(await screen.findByText("Bob row")).toBeInTheDocument();
  expect(screen.queryByText("Alice row")).toBeNull();
  expect(
    new URL(auditUrls[0], "http://localhost").searchParams.get("actor"),
  ).toBe("u-2");

  act(() => {
    window.location.hash = "#/activity?actor=u-1";
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
  await screen.findByText("Alice row");
  expect(screen.queryByText("Bob row")).toBeNull();
});

test("non-admin viewer never fetches /admin/users and shows no admin user dropdown", async () => {
  setSession("tok-view", { id: "u-1", email: "alice@x.com", role: "viewer", tenant_id: "t1" });
  const { adminUserCalls, auditUrls } = mockApi([ev({ id: "e1", description: "Visible row" })]);
  render(<ActivityPanel />);

  expect(await screen.findByText("Visible row")).toBeInTheDocument();
  expect(adminUserCalls).toHaveLength(0);
  expect(screen.queryByLabelText("User")).toBeNull();
  expect(auditUrls.length).toBeGreaterThan(0);
  expect(new URL(auditUrls[0], "http://localhost").searchParams.get("actor")).toBeNull();
});
