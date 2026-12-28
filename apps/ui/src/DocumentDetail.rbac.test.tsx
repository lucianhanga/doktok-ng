import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { DocumentDetail } from "./DocumentDetail";
import { clearSession, setSession } from "./session";

interface MockOpts {
  callerRole?: string;
  actorId?: string;
  notes?: { id: string; author_id: string; author_email: string }[];
}

function setup(opts: MockOpts = {}) {
  const doc: Record<string, unknown> = {
    id: "d1",
    original_filename: "invoice.pdf",
    detected_mime: "application/pdf",
    title: "Invoice",
    status: "active",
    created_at: "2026-06-10T00:00:00Z",
    summary: "Summary",
    location: "Augsburg",
    location_source: "manual",
    document_date: "2026-06-01",
    document_date_source: "manual",
    metadata: {},
  };
  const notes = (opts.notes ?? [
    { id: "n1", author_id: opts.actorId ?? "u1", author_email: "author@x.com" },
    { id: "n2", author_id: "someone-else", author_email: "other@x.com" },
  ]).map((n) => ({ ...n, tenant_id: "t1", document_id: "d1", body: `Note ${n.id}`, created_at: "2026-06-10T00:00:00Z" }));
  const detail = {
    document: doc,
    features: [],
    categories: [],
    entities: { total: 0, by_type: [], top: [] },
    content: { length: 10, excerpt: "excerpt" },
    recent_activity: [],
    records: { total: 0, by_currency: [], low_confidence_count: 0 },
    tags: [{ id: "tag-1", name: "InvoiceTag", color: "slate" }],
  };
  const activityCalls: string[] = [];
  let activityFetches = 0;
  let callerInfoCalls = 0;

  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";
      if (url.includes("/api/v1/caller/info")) {
        callerInfoCalls += 1;
        return new Response(
          JSON.stringify({
            user_id: null,
            actor_id: opts.actorId ?? "dev",
            role: opts.callerRole ?? "admin",
            no_egress: true,
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/detail")) {
        return new Response(JSON.stringify(detail), { status: 200 });
      }
      if (url.includes("/activity")) {
        activityCalls.push(url);
        activityFetches += 1;
        const nowIso = new Date().toISOString();
        const items = [
          {
            id: `act-${activityFetches}`,
            category: "edits",
            event_type: "document.metadata_updated",
            severity: "info",
            actor: "u1",
            actor_kind: "user",
            timestamp: nowIso,
            summary: "Metadata updated",
            phase: "user",
            details: {
              changes:
                activityFetches === 1
                  ? { location: { old: "Augsburg", new: "Munich" } }
                  : { location: { old: "Munich", new: "Berlin" } },
            },
            thread_id: null,
            thread_title: null,
            agent_mode: null,
            page_start: null,
          },
        ];
        return new Response(
          JSON.stringify({
            items,
            total: items.length,
            counts: { all: 1, processing: 0, access: 0, edits: 1, chat: 0 },
            limit: 50,
            offset: 0,
          }),
          { status: 200 },
        );
      }
      if (url.endsWith("/notes")) {
        if (method === "POST") {
          const body = JSON.parse(String(init?.body)) as { body: string };
          const created = {
            id: `n-new-${notes.length}`,
            tenant_id: "t1",
            document_id: "d1",
            author_id: opts.actorId ?? "u1",
            author_email: "me@x.com",
            body: body.body,
            created_at: "2026-06-10T00:00:00Z",
          };
          notes.unshift(created);
          return new Response(JSON.stringify(created), { status: 201 });
        }
        return new Response(JSON.stringify(notes), { status: 200 });
      }
      if (/\/notes\/[^/]+$/.test(url) && method === "DELETE") {
        return new Response(null, { status: 204 });
      }
      if (url === "/api/v1/tags") return new Response("[]", { status: 200 });
      if (/\/tags\/[^/]+$/.test(url)) return new Response(null, { status: 204 });
      if (url.endsWith("/metadata") && method === "PATCH") {
        const sent = JSON.parse(String(init?.body)) as { location?: string | null };
        if ("location" in sent) doc.location = sent.location;
        return new Response(JSON.stringify(doc), { status: 200 });
      }
      if (url.endsWith("/layout")) return new Response('{"document_id":"d1","pages":[]}', { status: 200 });
      if (url.endsWith("/similar")) return new Response("[]", { status: 200 });
      if (url.endsWith("/relations")) return new Response('{"entities":[],"relations":[]}', { status: 200 });
      if (url.endsWith("/kg-links")) return new Response("[]", { status: 200 });
      if (url.includes("/records")) return new Response('{"items":[],"total":0,"next_offset":null}', { status: 200 });
      return new Response("{}", { status: 200 });
    }),
  );

  return { activityCalls, callerInfoCalls: () => callerInfoCalls };
}

beforeEach(() => {
  clearSession();
});

afterEach(() => {
  clearSession();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

test("login-less static admin (user=null, role=admin) sees tag, composer and author note controls (#1223)", async () => {
  setup({ callerRole: "admin", actorId: "dev", notes: [{ id: "n1", author_id: "dev", author_email: "op@x.com" }] });
  render(<DocumentDetail id="d1" mode="advanced" onClose={() => {}} />);

  expect(await screen.findByRole("button", { name: "+ tag" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Remove tag InvoiceTag" })).toBeInTheDocument();

  fireEvent.click(await screen.findByRole("tab", { name: /^Notes/ }));
  expect(await screen.findByLabelText("New note")).toBeInTheDocument();
  expect(await screen.findByRole("button", { name: "Delete note by op@x.com" })).toBeInTheDocument();
});

test("viewer-scoped token with user=null (role=viewer from caller/info) hides all tag/note write controls (#1223)", async () => {
  const { callerInfoCalls } = setup({ callerRole: "viewer", actorId: "tenant-a" });
  render(<DocumentDetail id="d1" mode="advanced" onClose={() => {}} />);
  await screen.findByText("Summary");

  await waitFor(() => expect(callerInfoCalls()).toBeGreaterThan(0));
  await waitFor(() => {
    expect(screen.queryByRole("button", { name: "+ tag" })).not.toBeInTheDocument();
  });
  expect(screen.queryByRole("button", { name: "Remove tag InvoiceTag" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Rename document" })).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("tab", { name: /^Notes/ }));
  expect(screen.queryByLabelText("New note")).not.toBeInTheDocument();
  expect(await screen.findByText(/Note n1/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Delete note by/ })).not.toBeInTheDocument();
});

test("logged-in editor sees tag/composer and deletes own notes only (not other authors)", async () => {
  setSession("tok", { id: "u1", email: "e@x.com", role: "editor", tenant_id: "t1" });
  setup({
    notes: [
      { id: "n1", author_id: "u1", author_email: "me@x.com" },
      { id: "n2", author_id: "u2", author_email: "other@x.com" },
    ],
  });
  render(<DocumentDetail id="d1" mode="advanced" onClose={() => {}} />);

  expect(await screen.findByRole("button", { name: "+ tag" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: /^Notes/ }));
  expect(await screen.findByLabelText("New note")).toBeInTheDocument();
  expect(await screen.findByRole("button", { name: "Delete note by me@x.com" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Delete note by other@x.com" })).not.toBeInTheDocument();
});

test("logged-in viewer hides tag/note write controls (#1223)", async () => {
  setSession("tok", { id: "v1", email: "v@x.com", role: "viewer", tenant_id: "t1" });
  setup();
  render(<DocumentDetail id="d1" mode="advanced" onClose={() => {}} />);
  await screen.findByText("Summary");

  expect(screen.queryByRole("button", { name: "+ tag" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Remove tag InvoiceTag" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: /^Notes/ }));
  expect(await screen.findByText(/Note n1/)).toBeInTheDocument();
  expect(screen.queryByLabelText("New note")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Delete note by/ })).not.toBeInTheDocument();
});

