import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { DocumentDetail } from "./DocumentDetail";
import { clearSession } from "./session";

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

test("metadata save bumps refreshNonce and returning to Activity tab refetches timeline (#1224)", async () => {
  const { activityCalls } = setup({ callerRole: "admin", actorId: "dev" });
  render(<DocumentDetail id="d1" mode="advanced" onClose={() => {}} />);
  await screen.findByText("Summary");

  fireEvent.click(screen.getByRole("tab", { name: "Activity" }));
  expect(await screen.findByText(/Augsburg → Munich/)).toBeInTheDocument();
  expect(activityCalls.length).toBe(1);

  fireEvent.click(screen.getByRole("tab", { name: "Info" }));
  await waitFor(() => expect(document.querySelector('[data-field="location"]')).not.toBeNull());
  const locRow = document.querySelector('[data-field="location"]') as HTMLElement;
  fireEvent.click(within(locRow).getByRole("button", { name: "Edit location" }));
  fireEvent.change(within(locRow).getByLabelText("Location"), { target: { value: "Munich" } });
  fireEvent.click(within(locRow).getByRole("button", { name: "Save" }));

  // refreshNonce triggers reload even while Activity panel is hidden.
  await waitFor(() => expect(activityCalls.length).toBeGreaterThanOrEqual(2));
  const afterSaveCount = activityCalls.length;

  fireEvent.click(screen.getByRole("tab", { name: "Activity" }));
  await waitFor(() => expect(activityCalls.length).toBe(afterSaveCount + 1));
  expect(await screen.findByText(/Munich → Berlin/)).toBeInTheDocument();
});
