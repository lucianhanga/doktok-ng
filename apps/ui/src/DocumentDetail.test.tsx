import { formatBytes } from "./api";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import { DocumentDetail } from "./DocumentDetail";
import { clearSession, setSession } from "./session";

afterEach(() => {
  vi.restoreAllMocks();
  clearSession();
});

function defaultActivityItems() {
  const nowIso = new Date().toISOString();
  return [
    {
      id: "a-view",
      category: "access",
      event_type: "document.viewed",
      severity: "info",
      actor: "lucian",
      actor_kind: "user",
      timestamp: nowIso,
      summary: "Viewed document",
      phase: "view",
      details: { view: "Document detail" },
      thread_id: null,
      thread_title: null,
      agent_mode: null,
      page_start: null,
    },
    {
      id: "a-ocr",
      category: "processing",
      event_type: "feature.completed",
      severity: "info",
      actor: "worker",
      actor_kind: "worker",
      timestamp: nowIso,
      summary: "OCR completed",
      phase: "ocr",
      details: { feature: "ocr", pages: 4 },
      thread_id: null,
      thread_title: null,
      agent_mode: null,
      page_start: null,
    },
  ];
}

// Build a full DocumentRecordSummary with sane defaults so tests only spell out what they exercise.
function summary(partial: Record<string, unknown> = {}) {
  return {
    total: 0,
    by_currency: [],
    by_type: [],
    date_from: null,
    date_to: null,
    top_merchants: [],
    confidence: { high: 0, medium: 0, low: 0, unscored: 0 },
    low_confidence_count: 0,
    ...partial,
  };
}

// Build a full ExtractedRecord with defaults (confidence defaults to null = UNSCORED).
function rec(partial: Record<string, unknown> = {}) {
  return {
    id: "r1",
    tenant_id: "t1",
    document_id: "d1",
    record_type: "card_transaction",
    source_page: 1,
    raw_text: "",
    occurred_on: "2026-01-01",
    amount_minor: 1000,
    currency: "EUR",
    direction: "debit",
    merchant_raw: null,
    merchant_normalized: null,
    description: null,
    account_label: null,
    confidence: null,
    ...partial,
  };
}

function mockDetail(
  features: unknown[] = [],
  docOverride: Record<string, unknown> = {},
  detailOverride: Record<string, unknown> = {},
  recordsPage: Record<string, unknown> = { items: [], total: 0, next_offset: null },
  similar: unknown[] = [],
  relations: Record<string, unknown> = { entities: [], relations: [] },
  notes: Record<string, unknown>[] = [],
  tags: Record<string, unknown>[] = [],
  catalog: Record<string, unknown>[] = [],
  layoutPages: Record<string, unknown>[] | null = null,
) {
  const calls: { url: string; method: string; body?: string }[] = [];
  const notesList = [...notes];
  const currentDoc: Record<string, unknown> = {
    id: "d1",
    original_filename: "note.txt",
    detected_mime: "text/plain",
    title: "note",
    status: "active",
    created_at: "2026-06-10T00:00:00Z",
    summary: "A short summary.",
    metadata: { page_count: 1 },
    ...docOverride,
  };
  const detail = {
    document: currentDoc,
    features,
    categories: [{ id: "c1", name: "Invoices" }],
    entities: {
      total: 9,
      by_type: [{ entity_type: "EMAIL", count: 9 }],
      top: [{ entity_type: "EMAIL", normalized_value: "a@b.com", frequency: 1 }],
    },
    content: { length: 5000, excerpt: "the excerpt text" },
    recent_activity: [
      {
        id: "e1",
        event_type: "document.activated",
        actor: "worker",
        document_id: "d1",
        job_id: "j1",
        timestamp: "2026-06-10T00:00:00Z",
        metadata: { summary: "Parsed plain text" },
      },
    ],
    // Spread last so a test's detailOverride wins over the defaults (e.g. a custom `entities`).
    tags,
    ...detailOverride,
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = init?.method ?? "GET";
      calls.push({ url, method, body: init?.body as string | undefined });
      if (url.endsWith("/title")) {
        // Rename (#537): PATCH sets title + 'manual'; DELETE resets to 'auto' (title text stays).
        const sent = init?.body ? (JSON.parse(init.body as string) as { title?: string }) : {};
        currentDoc.title = method === "PATCH" ? sent.title : detail.document.title;
        currentDoc.title_source = method === "PATCH" ? "manual" : "auto";
        return new Response(JSON.stringify(currentDoc), { status: 200 });
      }
      if (url.endsWith("/metadata") && method === "PATCH") {
        const sent = JSON.parse((init?.body as string) ?? "{}") as Record<string, unknown>;
        if (sent.reset_location === true) {
          currentDoc.location_source = "auto";
          currentDoc.location = currentDoc.auto_location ?? currentDoc.location ?? null;
        } else if ("location" in sent) {
          const v = typeof sent.location === "string" ? sent.location.trim() : "";
          currentDoc.location = v || null;
          currentDoc.location_source = "manual";
        }
        if (sent.reset_document_date === true) {
          currentDoc.document_date_source = "auto";
          currentDoc.document_date = currentDoc.auto_document_date ?? currentDoc.document_date ?? null;
        } else if ("document_date" in sent) {
          currentDoc.document_date = (sent.document_date as string | null) || null;
          currentDoc.document_date_source = "manual";
        }
        return new Response(JSON.stringify(currentDoc), { status: 200 });
      }
      if (url.includes("/activity")) {
        const qs = url.includes("?") ? url.slice(url.indexOf("?") + 1) : "";
        const params = new URLSearchParams(qs);
        const cat = params.get("category") ?? "all";
        const limit = Number(params.get("limit") ?? "50");
        const offset = Number(params.get("offset") ?? "0");
        const all = defaultActivityItems() as Record<string, unknown>[];
        const counts = {
          all: all.length,
          processing: all.filter((i) => i.category === "processing").length,
          access: all.filter((i) => i.category === "access").length,
          edits: all.filter((i) => i.category === "edits").length,
          chat: all.filter((i) => i.category === "chat").length,
        };
        const filtered = cat === "all" ? all : all.filter((i) => i.category === cat);
        return new Response(
          JSON.stringify({
            items: filtered.slice(offset, offset + limit),
            total: filtered.length,
            counts,
            limit,
            offset,
          }),
          { status: 200 },
        );
      }
      if (/\/tags\/[^/]+$/.test(url) && (method === "PUT" || method === "DELETE")) {
        // Tag assignment (#548): PUT/DELETE /documents/{id}/tags/{tag_id} -> 204.
        return new Response(null, { status: 204 });
      }
      if (url === "/api/v1/tags") {
        if (method === "POST") {
          const sent = JSON.parse((init?.body as string) ?? "{}") as { name: string; color: string };
          const created = {
            ...TAG_B,
            id: `new-${sent.name.toLowerCase().replace(/\s+/g, "-")}`,
            name: sent.name,
            color: sent.color,
          };
          return new Response(JSON.stringify(created), { status: 201 });
        }
        return new Response(JSON.stringify(catalog), { status: 200 });
      }
      if (/\/notes\/[^/]+$/.test(url) && method === "DELETE") {
        const nid = decodeURIComponent(url.split("/").pop() ?? "");
        const idx = notesList.findIndex((n) => (n as { id: string }).id === nid);
        if (idx >= 0) notesList.splice(idx, 1);
        return new Response(null, { status: 204 });
      }
      if (url.endsWith("/notes")) {
        if (method === "POST") {
          const sent = JSON.parse((init?.body as string) ?? "{}") as { body: string };
          const note = {
            id: `n${notesList.length + 1}`,
            tenant_id: "t1",
            document_id: "d1",
            author_id: "u1",
            author_email: "e@x.com",
            body: sent.body,
            created_at: "2026-07-21T10:00:00Z",
          };
          notesList.unshift(note);
          return new Response(JSON.stringify(note), { status: 201 });
        }
        return new Response(JSON.stringify(notesList), { status: 200 });
      }
      if (url.endsWith("/layout"))
        return new Response(JSON.stringify({ document_id: "d1", pages: layoutPages ?? [] }), {
          status: 200,
        });
      if (url.endsWith("/similar"))
        return new Response(JSON.stringify(similar), { status: 200 });
      if (url.endsWith("/relations"))
        return new Response(JSON.stringify(relations), { status: 200 });
      if (url.endsWith("/detail")) return new Response(JSON.stringify(detail), { status: 200 });
      if (url.includes("/records"))
        return new Response(JSON.stringify(recordsPage), { status: 200 });
      if (url.endsWith("/retry"))
        return new Response(JSON.stringify({ status: "queued" }), { status: 200 });
      if (url.endsWith("/content"))
        return new Response(JSON.stringify({ document_id: "d1", content: "the full text body" }), {
          status: 200,
        });
      if (url.endsWith("/entities"))
        return new Response(
          JSON.stringify(
            Array.from({ length: 9 }, (_, i) => ({
              entity_type: "EMAIL",
              normalized_value: `e${i}@x.com`,
              frequency: 1,
            })),
          ),
          { status: 200 },
        );
      return new Response("{}", { status: 200 });
    }),
  );
  return calls;
}

test("shows identity, summary, metadata and the content excerpt by default", async () => {
  mockDetail();
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  expect(screen.getByText("note.txt")).toBeInTheDocument(); // metadata aside
  expect(screen.getByText("A short summary.")).toBeInTheDocument();
  expect(screen.getByText("Invoices")).toBeInTheDocument(); // category chip
});

test("content excerpt expands to full text on demand", async () => {
  const calls = mockDetail();
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  await openTextTab();
  await userEvent.click(screen.getByRole("button", { name: /Show full text/ }));
  await waitFor(() => expect(screen.getByText("the full text body")).toBeInTheDocument());
  expect(calls.some((c) => c.url.endsWith("/content"))).toBe(true);
});

async function openTextTab() {
  fireEvent.click(await screen.findByRole("tab", { name: "Text" }));
}

async function openPipelineAccordion() {
  const tab = await screen.findByRole("tab", { name: "Info" });
  fireEvent.click(tab);
  const btn = await screen.findByRole("button", { name: /Pipeline stages/ });
  if (btn.getAttribute("aria-expanded") !== "true") fireEvent.click(btn);
  await screen.findByText("Processing");
}

async function openEntitiesTab(name: RegExp) {
  fireEvent.click(screen.getByRole("tab", { name }));
  await screen.findByRole("heading", { name: "Named entities" });
}

test("entities tab shows a summary and loads the full list on demand", async () => {
  mockDetail();
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());

  await openEntitiesTab(/Entities \(9\)/);
  expect(screen.getByText("a@b.com")).toBeInTheDocument(); // top entity
  await userEvent.click(screen.getByRole("button", { name: /Show all 9 entities/ }));
  await waitFor(() => expect(screen.getByText("e8@x.com")).toBeInTheDocument());
});

test("a duplicate document shows a banner that opens the original", async () => {
  mockDetail([], { status: "duplicate", duplicate_of: "orig-1" });
  const onOpen = vi.fn();
  render(<DocumentDetail id="d1" onClose={() => {}} onOpenDocument={onOpen} />);
  await waitFor(() => expect(screen.getByText(/duplicate of/i)).toBeInTheDocument());
  await userEvent.click(screen.getByRole("button", { name: /Open original/ }));
  expect(onOpen).toHaveBeenCalledWith("orig-1");
});

test("rotate right re-ingests the rotated document (PDF/image only)", async () => {
  const calls = mockDetail([], { detected_mime: "application/pdf" });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  const onClose = vi.fn();
  render(<DocumentDetail id="d1" onClose={onClose} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());

  await userEvent.click(screen.getByRole("button", { name: /Rotate right/ }));
  await waitFor(() =>
    expect(
      calls.some((c) => c.url.includes("/rotate?degrees=90") && c.method === "POST"),
    ).toBe(true),
  );
  expect(onClose).toHaveBeenCalled();
});

test("rotate/re-OCR buttons are hidden for non-OCR documents", async () => {
  mockDetail(); // default mime is text/plain
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  expect(screen.queryByRole("button", { name: /Rotate right/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Re-OCR/ })).not.toBeInTheDocument();
});

test("offers open and download links", async () => {
  mockDetail();
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  const open = screen.getByRole("link", { name: /Open/ });
  expect(open).toHaveAttribute("href", "/api/v1/documents/d1/file");
  expect(open).toHaveAttribute("rel", "noopener noreferrer");
});

test("scanned PDF Open and Download links request the normalized searchable PDF variant", async () => {
  mockDetail(
    [],
    {
      original_filename: "0006918.pdf",
      detected_mime: "application/pdf",
      metadata: { page_count: 5, system_document: "normalized/searchable.pdf" },
    },
  );
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  expect(screen.getByRole("link", { name: /Open/ })).toHaveAttribute(
    "href",
    "/api/v1/documents/d1/file?variant=normalized",
  );
  expect(screen.getByRole("link", { name: /Download/ })).toHaveAttribute(
    "href",
    "/api/v1/documents/d1/file?variant=normalized&disposition=attachment",
  );
});

test("processing telemetry shows the summary strip, OCR outcome and per-step metrics", async () => {
  mockDetail(
    [],
    {},
    {
      processing: {
        received_at: "2026-06-10T00:00:00Z",
        activated_at: "2026-06-10T00:01:00Z",
        extraction_method: "ocr",
        page_count: 3,
        ocr_outcome: "done",
        ocr_confidence: 0.97,
        normalized_from_mime:
          "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        language: "en",
        total_duration_ms: 4200,
        total_tokens: 1500,
        steps: [
          {
            feature: "doc_metadata",
            label: "Metadata",
            status: "done",
            started_at: null,
            completed_at: null,
            duration_ms: 1200,
            prompt_tokens: 900,
            answer_tokens: 600,
            total_tokens: 1500,
            model: "test-openai-model",
            estimated: false,
            attempts: 1,
            last_error: null,
          },
        ],
      },
    },
  );
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await openPipelineAccordion();

  // Summary strip
  expect(screen.getByText("Total time")).toBeInTheDocument();
  expect(screen.getByText("4.2s")).toBeInTheDocument();
  // "1.5k tok" appears twice here: the summary total and the single step's own tokens.
  expect(screen.getAllByText("1.5k tok").length).toBeGreaterThan(0);
  // "Total tokens" labels both the summary strip and the per-step expanded detail.
  expect(screen.getAllByText("Total tokens").length).toBeGreaterThan(0);
  // The per-step <details> surfaces the full breakdown (prompt/answer tokens + exact counts + model).
  expect(screen.getByText("Prompt tokens")).toBeInTheDocument();
  expect(screen.getByText("Answer tokens")).toBeInTheDocument();
  expect(screen.getByText("900")).toBeInTheDocument(); // exact prompt token count in the detail
  expect(screen.getByText("test-openai-model")).toBeInTheDocument(); // model in the detail
  // Normalization (office source) + OCR rows
  expect(screen.getByText("Normalization")).toBeInTheDocument();
  expect(screen.getByText("OCR")).toBeInTheDocument();
  expect(screen.getByText("97%")).toBeInTheDocument();
  // A per-step row with its duration (1.2s) shown
  expect(screen.getByText("Metadata")).toBeInTheDocument();
  expect(screen.getByText("1.2s")).toBeInTheDocument();
});

test("processing timeline shows each step once and retries a non-done feature step", async () => {
  // `features` is also populated, but with `processing` present only the timeline renders (no legacy
  // duplicate list), so each step/feature appears exactly once.
  const calls = mockDetail(
    [
      { feature: "extract", status: "done", feature_version: 1, attempts: 1, max_attempts: 3 },
      { feature: "entities", status: "failed", feature_version: 1, attempts: 3, max_attempts: 3 },
    ],
    {},
    {
      processing: {
        received_at: "2026-06-10T00:00:00Z",
        activated_at: "2026-06-10T00:01:00Z",
        extraction_method: "text",
        page_count: 1,
        ocr_outcome: "not_needed",
        ocr_confidence: null,
        normalized_from_mime: "",
        language: "en",
        total_duration_ms: 2000,
        total_tokens: 0,
        steps: [
          {
            feature: "extract",
            label: "Text",
            status: "done",
            started_at: null,
            completed_at: null,
            duration_ms: 800,
            prompt_tokens: null,
            answer_tokens: null,
            total_tokens: null,
            model: null,
            estimated: false,
            attempts: 1,
            last_error: null,
          },
          {
            feature: "entities",
            label: "Entities",
            status: "failed",
            started_at: null,
            completed_at: null,
            duration_ms: null,
            prompt_tokens: null,
            answer_tokens: null,
            total_tokens: null,
            model: null,
            estimated: false,
            attempts: 3,
            last_error: "boom",
          },
        ],
      },
    },
  );
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await openPipelineAccordion();

  // Each step label appears exactly once in the pipeline (no duplicate legacy list).
  const pipe = screen.getByLabelText("Pipeline diagnostics");
  expect(within(pipe).getAllByText("Text")).toHaveLength(1);
  expect(within(pipe).getAllByText("Entities")).toHaveLength(1);
  // The done step exposes no Retry; only the failed feature step does.
  expect(screen.getAllByRole("button", { name: "Retry" })).toHaveLength(1);
  // last_error stays accessible behind the step's <details>.
  expect(screen.getByText("boom")).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() =>
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/entities/retry"))).toBe(true),
  );
});

test("processing telemetry degrades to nothing when absent", async () => {
  mockDetail(); // no `processing` key on the detail payload
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await openPipelineAccordion();
  // None of the telemetry-only labels render
  expect(screen.queryByText("Total time")).not.toBeInTheDocument();
  expect(screen.queryByText("OCR")).not.toBeInTheDocument();
});

test("processing aside lists features and retries a failed one", async () => {
  const calls = mockDetail([
    { feature: "chunk_embed", status: "done", feature_version: 1, attempts: 1, max_attempts: 3 },
    { feature: "entities", status: "failed", feature_version: 1, attempts: 3, max_attempts: 3 },
  ]);
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await openPipelineAccordion();
  expect(screen.getByText("RAG index")).toBeInTheDocument();

  await userEvent.click(screen.getByRole("button", { name: "Retry" }));
  await waitFor(() =>
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith("/entities/retry"))).toBe(true),
  );
});

// --- Records tab (document-understanding v1) ------------------------------------------------

test("Records tab is absent when there are no records and present when records.total > 0", async () => {
  mockDetail(); // no `records` key -> no tab
  const { unmount } = render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  expect(screen.queryByRole("tab", { name: /Records/ })).not.toBeInTheDocument();
  unmount();

  mockDetail([], {}, { records: summary({ total: 3 }) });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  expect(screen.getByRole("tab", { name: /Records \(3\)/ })).toBeInTheDocument();
});

test("totals card shows per-currency net + count and never sums across currencies", async () => {
  mockDetail(
    [],
    {},
    {
      records: summary({
        total: 16,
        by_currency: [
          { currency: "EUR", debit_minor: 15000, credit_minor: 3000, count: 12 },
          { currency: "USD", debit_minor: 5000, credit_minor: 0, count: 4 },
        ],
      }),
    },
  );
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  await userEvent.click(screen.getByRole("tab", { name: /Records \(16\)/ }));

  // EUR net = 3000 - 15000 = -12000 -> -120.00 across 12 transactions.
  await waitFor(() => expect(screen.getByText(/across 12 transactions/)).toBeInTheDocument());
  expect(screen.getByText(/across 4 transactions/)).toBeInTheDocument();
  // Both per-currency nets appear; a summed-across value (e.g. 170.00) must never appear.
  expect(screen.getAllByText(/120\.00/).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/50\.00/).length).toBeGreaterThan(0);
  expect(screen.queryByText(/170\.00/)).not.toBeInTheDocument();
});

test("confidence chip shows only for scored rows; low rows are flagged and the filter narrows to them", async () => {
  mockDetail(
    [],
    {},
    { records: summary({ total: 3, low_confidence_count: 1 }) },
    {
      items: [
        rec({ id: "hi", merchant_normalized: "HighCo", confidence: 0.92 }),
        rec({ id: "lo", merchant_normalized: "LowCo", confidence: 0.3 }),
        rec({ id: "un", merchant_normalized: "UnscoredCo", confidence: null }),
      ],
      total: 3,
      next_offset: null,
    },
  );
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  await userEvent.click(screen.getByRole("tab", { name: /Records \(3\)/ }));

  // The scored rows get word-led chips; the unscored row gets NO chip.
  await waitFor(() => expect(screen.getByText("HighCo")).toBeInTheDocument());
  expect(screen.getByText("High")).toBeInTheDocument();
  expect(screen.getByText("Low · needs review")).toBeInTheDocument();
  // The unscored row is present but carries no confidence chip (only High/Low chips exist).
  expect(screen.getByText("UnscoredCo")).toBeInTheDocument();
  expect(screen.queryByText("Medium")).not.toBeInTheDocument();

  // The review filter narrows the loaded rows to just the low-confidence one.
  await userEvent.click(screen.getByRole("button", { name: /Show low-confidence only/ }));
  expect(screen.getByText("LowCo")).toBeInTheDocument();
  expect(screen.queryByText("HighCo")).not.toBeInTheDocument();
  expect(screen.queryByText("UnscoredCo")).not.toBeInTheDocument();
});

test("named entities and keywords render in distinct sections", async () => {
  mockDetail(
    [],
    {},
    {
      entities: {
        total: 2,
        by_type: [
          { entity_type: "PERSON", count: 1 },
          { entity_type: "CUSTOM_TOKEN", count: 1 },
        ],
        top: [
          { entity_type: "PERSON", normalized_value: "Ada Lovelace", frequency: 1 },
          { entity_type: "CUSTOM_TOKEN", normalized_value: "invoice", frequency: 4 },
        ],
      },
    },
  );
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  await openEntitiesTab(/Entities \(2\)/);

  expect(screen.getByRole("heading", { name: "Named entities" })).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Keywords" })).toBeInTheDocument();
  expect(screen.getByText("Salient terms extracted from the text.")).toBeInTheDocument();
  expect(screen.getByText("Ada Lovelace")).toBeInTheDocument(); // named entity
  expect(screen.getByText("invoice")).toBeInTheDocument(); // keyword tag (plain language)
  // The raw CUSTOM_TOKEN type label is not shown as a chip in the keywords section.
  expect(screen.queryByText("CUSTOM_TOKEN")).not.toBeInTheDocument();
});

test("trust strip warns (amber) for an unidentifiable document", async () => {
  mockDetail([], { unidentifiable: true });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  const strip = await screen.findByText(/could not confidently identify/i);
  expect(strip).toHaveClass("trust-strip-warning"); // amber, not red
});

test("trust strip advises review when some transactions are low-confidence", async () => {
  mockDetail([], {}, { records: summary({ total: 5, low_confidence_count: 2 }) });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  const strip = await screen.findByText(/2 transactions are low-confidence/i);
  // Low-confidence-only is a calm advisory, not the amber unidentifiable treatment.
  expect(strip).not.toHaveClass("trust-strip-warning");
});

// ---- Inline title rename (#537) ----

test("rename: pencil opens the editor, Save PATCHes and updates the heading (#537)", async () => {
  const calls = mockDetail();
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("A short summary.")).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Rename document" }));
  const input = screen.getByLabelText("Document title");
  fireEvent.change(input, { target: { value: "  My own name  " } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() =>
    expect(screen.getByRole("heading", { name: /My own name/ })).toBeInTheDocument(),
  );
  const patch = calls.find((c) => c.method === "PATCH" && c.url.endsWith("/title"));
  expect(patch).toBeDefined();
  // The component trims before sending (and the server trims again).
  expect(JSON.parse(patch!.body!)).toEqual({ title: "My own name" });
  // A manual title shows the renamed marker with a reset action.
  expect(screen.getByText("renamed")).toBeInTheDocument();
});

test("rename: Escape cancels without a request (#537)", async () => {
  const calls = mockDetail();
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("A short summary.")).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Rename document" }));
  fireEvent.keyDown(screen.getByLabelText("Document title"), { key: "Escape" });
  expect(screen.queryByLabelText("Document title")).not.toBeInTheDocument();
  expect(calls.some((c) => c.method === "PATCH")).toBe(false);
});

test("rename: empty input cannot be saved (#537)", async () => {
  const calls = mockDetail();
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("A short summary.")).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Rename document" }));
  const input = screen.getByLabelText("Document title");
  fireEvent.change(input, { target: { value: "   " } });
  expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  expect(calls.some((c) => c.method === "PATCH")).toBe(false);
});

test("reset to auto: DELETEs the manual title and drops the marker (#537)", async () => {
  const calls = mockDetail([], { title: "My own name", title_source: "manual" });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("renamed")).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "reset to auto" }));
  await waitFor(() => expect(screen.queryByText("renamed")).not.toBeInTheDocument());
  expect(calls.some((c) => c.method === "DELETE" && c.url.endsWith("/title"))).toBe(true);
});

// ---- Entities subtab grouping (#538) ----

test("named entities render grouped by type with friendly labels, counts and frequency badges (#538)", async () => {
  mockDetail([], {}, {
    entities: {
      total: 3,
      by_type: [
        { entity_type: "PERSON", count: 2 },
        { entity_type: "IBAN", count: 1 },
      ],
      top: [
        { entity_type: "PERSON", normalized_value: "Ada Lovelace", frequency: 3 },
        { entity_type: "PERSON", normalized_value: "Grace Hopper", frequency: 1 },
        { entity_type: "IBAN", normalized_value: "DE89370400440532013000", frequency: 1 },
      ],
    },
  });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  await openEntitiesTab(/Entities \(3\)/);
  // Friendly labels with counts - never the raw type strings.
  expect(screen.getByText("Person")).toBeInTheDocument();
  expect(screen.getByText("(2)")).toBeInTheDocument();
  expect(screen.getByText("IBAN")).toBeInTheDocument();
  expect(screen.queryByText("PERSON")).not.toBeInTheDocument();
  // Frequency badge on the frequent entity only.
  expect(screen.getByText("×3")).toBeInTheDocument();
});

test("the entity filter narrows every group live (#538)", async () => {
  const top = [
    { entity_type: "PERSON", normalized_value: "Ada Lovelace", frequency: 3 },
    { entity_type: "PERSON", normalized_value: "Grace Hopper", frequency: 1 },
    { entity_type: "PERSON", normalized_value: "Alan Turing", frequency: 1 },
    { entity_type: "PERSON", normalized_value: "Edsger Dijkstra", frequency: 1 },
    { entity_type: "ORG", normalized_value: "Acme GmbH", frequency: 2 },
    { entity_type: "ORG", normalized_value: "Globex", frequency: 1 },
    { entity_type: "ORG", normalized_value: "Initech", frequency: 1 },
  ];
  mockDetail([], {}, {
    entities: {
      total: top.length,
      by_type: [
        { entity_type: "PERSON", count: 4 },
        { entity_type: "ORG", count: 3 },
      ],
      top,
    },
  });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  await openEntitiesTab(/Entities \(7\)/);
  fireEvent.change(screen.getByLabelText("Filter entities"), { target: { value: "ada" } });
  expect(screen.getByText("Ada Lovelace")).toBeInTheDocument();
  expect(screen.queryByText("Grace Hopper")).not.toBeInTheDocument();
  expect(screen.queryByText("Acme GmbH")).not.toBeInTheDocument();
});

test("an unknown entity type falls back to its raw label (#538)", async () => {
  mockDetail([], {}, {
    entities: {
      total: 1,
      by_type: [{ entity_type: "WEIRD_NEW_TYPE", count: 1 }],
      top: [{ entity_type: "WEIRD_NEW_TYPE", normalized_value: "xy-42", frequency: 1 }],
    },
  });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  await openEntitiesTab(/Entities \(1\)/);
  expect(screen.getByText("WEIRD_NEW_TYPE")).toBeInTheDocument();
  expect(screen.getByText("xy-42")).toBeInTheDocument();
});

// ---- Activity subtab (#1096) ----

function openActivityTab() {
  fireEvent.click(screen.getByRole("tab", { name: "Activity" }));
}

test("the Activity tab renders the filterable timeline from /activity (#1096)", async () => {
  const calls = mockDetail();
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  // Activity is fetched lazily, not on initial mount.
  expect(calls.some((c) => c.url.includes("/activity"))).toBe(false);
  openActivityTab();
  expect(await screen.findByText("Viewed document")).toBeInTheDocument();
  expect(screen.getByText("OCR completed")).toBeInTheDocument();
  expect(screen.getAllByText(/lucian/).length).toBeGreaterThan(0);
  expect(screen.getByRole("button", { name: /All \(/ })).toHaveAttribute("aria-pressed", "true");
  expect(calls.some((c) => c.url.includes("/activity") && c.url.includes("category=all"))).toBe(true);
});

test("an activity row expands to show details and collapses again (#1096)", async () => {
  mockDetail();
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  openActivityTab();
  const row = await screen.findByRole("button", { name: /Viewed document/ });
  expect(row).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(row);
  expect(screen.getByRole("button", { name: /Viewed document/ })).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByText("view", { selector: "dt" })).toBeInTheDocument();
  expect(screen.getByText("Document detail")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /Viewed document/ }));
  expect(screen.queryByText("Document detail")).not.toBeInTheDocument();
});

test("an error-severity activity item gets the error tint and shows error details (#1096)", async () => {
  mockDetail();
  const baseFetch = globalThis.fetch;
  const errItem = {
    id: "err1",
    category: "processing",
    event_type: "feature.failed",
    actor: "worker",
    actor_kind: "worker",
    severity: "error",
    timestamp: new Date().toISOString(),
    summary: "OCR failed",
    phase: "ocr",
    details: { error_message: "boom" },
    thread_id: null,
    thread_title: null,
    agent_mode: null,
    page_start: null,
  };
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/activity")) {
      return new Response(JSON.stringify({
        items: [errItem],
        total: 1,
        counts: { all: 1, processing: 1, access: 0, edits: 0, chat: 0 },
        limit: 50,
        offset: 0,
      }), { status: 200 });
    }
    return baseFetch(input, init);
  }));
  const { container } = render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  openActivityTab();
  fireEvent.click(await screen.findByRole("button", { name: /Feature failed/ }));
  expect(await screen.findByText("boom")).toBeInTheDocument();
  const itemEl = container.querySelector('[data-severity="error"]');
  expect(itemEl).not.toBeNull();
  expect(itemEl!.className).toContain("dv-act-item--error");
});

// ---- Detail facts (#732) ----

test("the first (rank 0) category chip is marked primary, the rest are not (#732)", async () => {
  mockDetail([], {}, {
    categories: [
      { id: "c1", name: "Zeta" },
      { id: "c2", name: "Alpha" },
    ],
  });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("Zeta")).toBeInTheDocument());
  expect(screen.getByText("· primary")).toBeInTheDocument();
  // Only one primary mark, on the first chip.
  expect(screen.getAllByText("· primary")).toHaveLength(1);
  expect(screen.getByText("Zeta").closest("li")!.className).toContain("chip-primary");
  expect(screen.getByText("Alpha").closest("li")!.className).not.toContain("chip-primary");
});

test("the Processing summary shows chunk count + extraction method (#732)", async () => {
  mockDetail([], {}, {
    processing: { steps: [], page_count: 1 },
    chunk_count: 3,
    extraction: { method: "ocr", ocr_confidence: 0.91 },
  });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await openPipelineAccordion();
  const pipe = screen.getByLabelText("Pipeline diagnostics");
  await waitFor(() => expect(within(pipe).getByText("Indexed")).toBeInTheDocument());
  expect(within(pipe).getByText("3 chunks")).toBeInTheDocument();
  expect(within(pipe).getByText("Extraction")).toBeInTheDocument();
  expect(within(pipe).getByText("ocr")).toBeInTheDocument();
});

// ---- Similar documents (#730) ----

test("similar documents render with links and scores, and open on click (#730)", async () => {
  mockDetail([], {}, {}, { items: [], total: 0, next_offset: null }, [
    { document_id: "d2", title: "Twin document", original_filename: "twin.pdf", score: 0.94 },
  ]);
  const onOpen = vi.fn();
  render(<DocumentDetail id="d1" onClose={() => {}} onOpenDocument={onOpen} />);
  fireEvent.click(await screen.findByRole("button", { name: /Similar documents/ }));
  expect(screen.getByText("94%")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Twin document" }));
  expect(onOpen).toHaveBeenCalledWith("d2");
});

test("the similar documents section stays hidden when there are no neighbors (#730)", async () => {
  const calls = mockDetail();
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  await waitFor(() => expect(calls.some((c) => c.url.endsWith("/similar"))).toBe(true));
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: /Similar documents/ })).not.toBeInTheDocument(),
  );
});

// ---- Relations section (#731) ----

test("the Relations section renders triples and canonical-name hints (#731)", async () => {
  mockDetail([], {}, {}, { items: [], total: 0, next_offset: null }, [], {
    entities: [
      {
        mention_value: "A. Lovelace",
        entity_type: "PERSON",
        node_id: "n1",
        node_label: "Ada Lovelace",
      },
    ],
    relations: [
      {
        subject: "Ada Lovelace",
        predicate: "WORKS_FOR",
        object: "Analytical Engine Co",
        evidence_count: 2,
      },
    ],
  });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  await openEntitiesTab(/Entities \(9\)/);
  await waitFor(() =>
    expect(screen.getByRole("heading", { name: "Relations" })).toBeInTheDocument(),
  );
  expect(screen.getByText(/A\. Lovelace → Ada Lovelace/)).toBeInTheDocument();
  expect(screen.getByText("works for")).toBeInTheDocument();
  expect(screen.getByText("Ada Lovelace")).toBeInTheDocument();
  expect(screen.getByText("Analytical Engine Co")).toBeInTheDocument();
  expect(screen.getByText("×2")).toBeInTheDocument();
});

test("the Relations section stays hidden without a KG footprint (#731)", async () => {
  mockDetail();
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  await openEntitiesTab(/Entities \(9\)/);
  await waitFor(() => expect(screen.getByText("a@b.com")).toBeInTheDocument());
  expect(screen.queryByRole("heading", { name: "Relations" })).not.toBeInTheDocument();
});

// ---- Notes tab (#736) ----

const NOTE1 = {
  id: "n1",
  tenant_id: "t1",
  document_id: "d1",
  author_id: "u1",
  author_email: "e@x.com",
  body: "second note",
  created_at: "2026-07-21T10:00:00Z",
};
const NOTE2 = {
  id: "n2",
  tenant_id: "t1",
  document_id: "d1",
  author_id: "u2",
  author_email: "e2@x.com",
  body: "first note",
  created_at: "2026-07-20T10:00:00Z",
};

function openNotesTab() {
  fireEvent.click(screen.getByRole("tab", { name: /Notes \(/ }));
}

test("the Notes tab lists entries newest-first with author and timestamp (#736)", async () => {
  mockDetail([], {}, {}, { items: [], total: 0, next_offset: null }, [], undefined, [NOTE1, NOTE2]);
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  openNotesTab();
  await waitFor(() => expect(screen.getByText("second note")).toBeInTheDocument());
  const bodies = screen.getAllByText(/^(second|first) note$/).map((el) => el.textContent);
  expect(bodies).toEqual(["second note", "first note"]);
  expect(screen.getByText("e@x.com")).toBeInTheDocument();
  expect(screen.getByText("e2@x.com")).toBeInTheDocument();
});

test("an editor sees the composer; adding a note posts and prepends it (#736)", async () => {
  const calls = mockDetail();
  setSession("tok", { id: "u1", email: "e@x.com", role: "editor", tenant_id: "t1" });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  openNotesTab();
  fireEvent.change(await screen.findByLabelText("New note"), {
    target: { value: "a fresh note" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Add note" }));
  await waitFor(() => expect(screen.getByText("a fresh note")).toBeInTheDocument());
  const post = calls.find((c) => c.method === "POST" && c.url.endsWith("/notes"));
  expect(JSON.parse(post!.body!)).toEqual({ body: "a fresh note" });
  expect((screen.getByLabelText("New note") as HTMLTextAreaElement).value).toBe("");
});

test("note deletion is offered to the author and to admins, not to other editors (#736)", async () => {
  // The author (u1) sees Delete on their own note; it DELETEs and removes it.
  const calls = mockDetail([], {}, {}, { items: [], total: 0, next_offset: null }, [], undefined, [
    NOTE1,
  ]);
  setSession("tok", { id: "u1", email: "e@x.com", role: "editor", tenant_id: "t1" });
  const first = render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  openNotesTab();
  const del = await screen.findByRole("button", { name: "Delete note by e@x.com" });
  fireEvent.click(del);
  await waitFor(() => expect(screen.queryByText("second note")).not.toBeInTheDocument());
  expect(calls.some((c) => c.method === "DELETE" && c.url.endsWith("/notes/n1"))).toBe(true);
  first.unmount();

  // Another editor (u2, not the author, not admin) does NOT get a Delete button.
  mockDetail([], {}, {}, { items: [], total: 0, next_offset: null }, [], undefined, [NOTE1]);
  setSession("tok", { id: "u2", email: "e2@x.com", role: "editor", tenant_id: "t1" });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  openNotesTab();
  await waitFor(() => expect(screen.getByText("second note")).toBeInTheDocument());
  expect(screen.queryByRole("button", { name: /Delete note by/ })).not.toBeInTheDocument();
});

test("a viewer reads notes but gets no composer (#736)", async () => {
  mockDetail([], {}, {}, { items: [], total: 0, next_offset: null }, [], undefined, [NOTE1]);
  setSession("tok", { id: "u3", email: "v@x.com", role: "viewer", tenant_id: "t1" });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  openNotesTab();
  await waitFor(() => expect(screen.getByText("second note")).toBeInTheDocument());
  expect(screen.queryByLabelText("New note")).not.toBeInTheDocument();
});

test("Notes tab shows indexed hint (#1155)", async () => {
  mockDetail();
  setSession("tok", { id: "u1", email: "e@x.com", role: "editor", tenant_id: "t1" });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());

  openNotesTab();
  expect(
    screen.getByText(
      "Notes are indexed — add plate numbers, correct spellings or keywords to make this document easier to find in Search and Chat.",
    ),
  ).toBeInTheDocument();
});

// ---- Document tag assignment (#548) ----

const TAG_A = {
  id: "t1",
  tenant_id: "t1",
  name: "Rome Trip",
  normalized: "rome trip",
  description: "",
  color: "teal",
  status: "active",
  merged_into: null,
  scope: "tenant",
  owner_user_id: null,
  created_at: "2026-07-21T00:00:00Z",
  updated_at: null,
  document_count: 0,
};
const TAG_B = { ...TAG_A, id: "t2", name: "Receipts", color: "amber" };

test("the document's tags render with a remove button (editor) that unassigns (#548)", async () => {
  const calls = mockDetail([], {}, {}, { items: [], total: 0, next_offset: null }, [], undefined, [], [
    TAG_A,
  ]);
  setSession("tok", { id: "u1", email: "e@x.com", role: "editor", tenant_id: "t1" });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("Rome Trip")).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "Remove tag Rome Trip" }));
  await waitFor(() => expect(screen.queryByText("Rome Trip")).not.toBeInTheDocument());
  expect(calls.some((c) => c.method === "DELETE" && c.url.endsWith("/documents/d1/tags/t1"))).toBe(
    true,
  );
});

test("the add type-ahead assigns an existing tag (#548)", async () => {
  const calls = mockDetail([], {}, {}, { items: [], total: 0, next_offset: null }, [], undefined, [], [
    TAG_A,
  ], [TAG_A, TAG_B]);
  setSession("tok", { id: "u1", email: "e@x.com", role: "editor", tenant_id: "t1" });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("Rome Trip")).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "+ tag" }));
  fireEvent.change(await screen.findByLabelText("Add tag"), { target: { value: "recei" } });
  fireEvent.click(await screen.findByRole("button", { name: "Receipts" }));
  await waitFor(() => expect(screen.getByText("Receipts")).toBeInTheDocument());
  expect(calls.some((c) => c.method === "PUT" && c.url.endsWith("/documents/d1/tags/t2"))).toBe(
    true,
  );
});

test("create-new-inline creates the tag then assigns it (#548)", async () => {
  const calls = mockDetail([], {}, {}, { items: [], total: 0, next_offset: null }, [], undefined, [], [
    TAG_A,
  ], [TAG_A]);
  setSession("tok", { id: "u1", email: "e@x.com", role: "editor", tenant_id: "t1" });
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("Rome Trip")).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: "+ tag" }));
  fireEvent.change(await screen.findByLabelText("Add tag"), { target: { value: "Audit 2026" } });
  fireEvent.click(await screen.findByRole("button", { name: /Create “Audit 2026”/ }));
  await waitFor(() => expect(screen.getByText("Audit 2026")).toBeInTheDocument());
  const post = calls.find((c) => c.method === "POST" && c.url === "/api/v1/tags");
  expect(JSON.parse(post!.body!)).toEqual({ name: "Audit 2026", color: "slate" });
  expect(
    calls.some((c) => c.method === "PUT" && c.url.includes("/documents/d1/tags/")),
  ).toBe(true);
});

// ---- #900 Option A split desk, ARIA tabs, Simple/Advanced & RBAC ----

test("ARIA tabs use roving tabindex, arrow keys and lazy visited panel mounting", async () => {
  const calls = mockDetail([], {}, { records: summary({ total: 3 }) });
  render(<DocumentDetail id="d1" mode="advanced" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());

  const infoTab = screen.getByRole("tab", { name: "Info" });
  const textTab = screen.getByRole("tab", { name: "Text" });
  const entitiesTab = screen.getByRole("tab", { name: "Entities (9)" });
  expect(infoTab).toHaveAttribute("aria-selected", "true");
  expect(infoTab).toHaveAttribute("tabindex", "0");
  expect(entitiesTab).toHaveAttribute("tabindex", "-1");
  expect(infoTab.getAttribute("aria-controls")).toBe("doc-panel-info");
  expect(document.getElementById("doc-panel-entities")).toHaveAttribute("hidden");
  expect(document.querySelectorAll('[role="tabpanel"]').length).toBe(
    screen.getAllByRole("tab").length,
  );
  // Records content is not mounted (and not fetched) before its tab is visited.
  expect(calls.filter((c) => c.url.includes("/records"))).toHaveLength(0);

  fireEvent.keyDown(infoTab, { key: "ArrowRight" });
  expect(textTab).toHaveAttribute("aria-selected", "true");
  expect(document.activeElement).toBe(textTab);
  expect(document.getElementById("doc-panel-text")).not.toHaveAttribute("hidden");

  fireEvent.click(screen.getByRole("tab", { name: "Records (3)" }));
  await waitFor(() => expect(calls.some((c) => c.url.includes("/records"))).toBe(true));
  // Switch back to Info: visited Records panel stays mounted but hidden.
  fireEvent.click(infoTab);
  expect(document.getElementById("doc-panel-records")).not.toBeNull();
  expect(document.getElementById("doc-panel-records")).toHaveAttribute("hidden");
});

test("Simple mode keeps Activity, hides pipeline stages and groups write actions in a keyboard-safe menu", async () => {
  mockDetail([], { detected_mime: "application/pdf" });
  render(<DocumentDetail id="d1" mode="simple" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());

  expect(screen.getByRole("tab", { name: "Activity" })).toBeInTheDocument();
  expect(screen.queryByRole("tab", { name: "Details & pipeline" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Pipeline stages/ })).not.toBeInTheDocument();
  expect(screen.getByRole("tab", { name: "Entities (9)" })).toBeInTheDocument();

  // Write actions are NOT inline in Simple; they live under More actions.
  expect(screen.queryByRole("button", { name: /Rotate right/ })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Preview" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Download" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Open/ })).toBeInTheDocument();

  const moreBtn = screen.getByRole("button", { name: "More actions" });
  fireEvent.click(moreBtn);
  const group = screen.getByRole("group", { name: "More actions" });
  expect(within(group).getByRole("button", { name: /Rotate right/ })).toBeInTheDocument();
  expect(within(group).getByRole("button", { name: "Re-OCR" })).toBeInTheDocument();
  expect(within(group).getByRole("button", { name: "Re-OCR enhanced" })).toBeInTheDocument();

  fireEvent.keyDown(group, { key: "Escape" });
  expect(screen.queryByRole("group", { name: "More actions" })).not.toBeInTheDocument();
  expect(document.activeElement).toBe(moreBtn);

  // Outside mousedown closes the reopened menu.
  fireEvent.click(moreBtn);
  expect(screen.getByRole("group", { name: "More actions" })).toBeInTheDocument();
  fireEvent.mouseDown(document.body);
  expect(screen.queryByRole("group", { name: "More actions" })).not.toBeInTheDocument();
});

test("switching from advanced to simple keeps Activity selected and hides pipeline stages", async () => {
  mockDetail();
  const { rerender } = render(<DocumentDetail id="d1" mode="advanced" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  fireEvent.click(screen.getByRole("tab", { name: "Activity" }));
  expect(screen.getByRole("tab", { name: "Activity" })).toHaveAttribute("aria-selected", "true");
  fireEvent.click(screen.getByRole("tab", { name: "Info" }));
  expect(screen.getByRole("button", { name: /Pipeline stages/ })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("tab", { name: "Activity" }));

  rerender(<DocumentDetail id="d1" mode="simple" onClose={() => {}} />);
  await waitFor(() =>
    expect(screen.getByRole("tab", { name: "Activity" })).toHaveAttribute("aria-selected", "true"),
  );
  fireEvent.click(screen.getByRole("tab", { name: "Info" }));
  expect(screen.queryByRole("button", { name: /Pipeline stages/ })).not.toBeInTheDocument();
});

test("viewer role hides write controls across header, banners and pipeline but keeps read links", async () => {
  setSession("tok", { id: "u3", email: "v@x.com", role: "viewer", tenant_id: "t1" });
  mockDetail(
    [],
    { detected_mime: "application/pdf", status: "failed", title_source: "manual" },
    {
      processing: {
        steps: [
          {
            feature: "entities",
            label: "Entities",
            status: "failed",
            started_at: null,
            completed_at: null,
            duration_ms: null,
            prompt_tokens: null,
            answer_tokens: null,
            total_tokens: null,
            model: null,
            estimated: false,
            attempts: 3,
            last_error: "boom",
          },
        ],
      },
    },
  );
  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());

  expect(screen.queryByRole("button", { name: "Rename document" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Rotate right/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Re-OCR/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "reset to auto" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Re-ingest" })).not.toBeInTheDocument();
  expect(screen.getByText(/read-only/i)).toBeInTheDocument();

  expect(screen.getByRole("button", { name: "Preview" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Download" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Open/ })).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /Pipeline stages/ }));
  await screen.findByText("Processing");
  expect(screen.queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
});

test("left preview pane shows current page image with Text regions off by default and Expand opens modal", async () => {
  mockDetail(
    [],
    { detected_mime: "application/pdf", metadata: { page_count: 1 } },
    {},
    { items: [], total: 0, next_offset: null },
    [],
    undefined,
    [],
    [],
    [],
    [
      {
        page_number: 1,
        width_px: 1000,
        height_px: 1400,
        dpi: 150,
        lines: [{ text: "ACME total", x0: 100, y0: 100, x1: 500, y1: 140 }],
      },
    ] as unknown as Record<string, unknown>[],
  );
  const { container } = render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());
  expect(container.querySelector(".dv-c-laptop")).not.toBeNull();
  const pane = container.querySelector(".dv-c-stage") as HTMLElement;
  expect(pane).not.toBeNull();

  expect(await within(pane).findByAltText("Page 1")).toBeInTheDocument();
  expect(screen.getByText("1 / 1")).toBeInTheDocument();
  const inlineToggle = within(pane).getByRole("button", { name: "Text regions" });
  expect(inlineToggle).toHaveAttribute("aria-pressed", "false");
  expect(within(pane).queryByTitle("ACME total")).not.toBeInTheDocument();
  fireEvent.click(inlineToggle);
  expect(inlineToggle).toHaveAttribute("aria-pressed", "true");
  expect(within(pane).getByTitle("ACME total")).toBeInTheDocument();

  // Metadata <dt>Pages</dt> stays immediately adjacent to its <dd> outside hidden tabpanels.
  const pagesDt = [...document.querySelectorAll("dt")].find((d) => d.textContent === "Pages");
  expect(pagesDt?.nextElementSibling?.textContent).toBe("1");

  fireEvent.click(within(pane).getByRole("button", { name: /Expand/ }));
  expect(await screen.findByLabelText("Close preview")).toBeInTheDocument();
  fireEvent.click(screen.getByLabelText("Close preview"));
  expect(screen.getByRole("heading", { name: /note/ })).toBeInTheDocument();
});

test("Open and Download use authenticated blob fetch instead of navigating raw API URL", async () => {
  mockDetail();
  const openWindow = { location: { href: "" }, close: vi.fn() };
  const openSpy = vi.spyOn(window, "open").mockReturnValue(openWindow as unknown as Window);
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:auth-file");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});

  render(<DocumentDetail id="d1" onClose={() => {}} />);
  await waitFor(() => expect(screen.getByText("the excerpt text")).toBeInTheDocument());

  openWindow.location.href = "";
  await userEvent.click(screen.getByRole("link", { name: /Open ↗/ }));
  await waitFor(() => expect(openWindow.location.href).toBe("blob:auth-file"));
  expect(openSpy).toHaveBeenCalledWith("", "_blank");

  const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  await userEvent.click(screen.getByRole("link", { name: "Download" }));
  await waitFor(() => expect(clickSpy).toHaveBeenCalled());
});

test("file size renders in subline and failed banner without losing partial metadata (#1042)", async () => {
  mockDetail(
    [],
    { status: "failed", title: null, original_filename: "0003194.pdf", detected_mime: "application/pdf", metadata: { page_count: 2, size_bytes: 866304 } },
  );
  render(<DocumentDetail id="d1" mode="simple" onClose={() => {}} />);
  await screen.findByText("the excerpt text");
  const sub = document.querySelector(".doc-detail-sub")!;
  expect(sub.textContent).toContain("PDF");
  expect(sub.textContent).toContain("2 pages");
  expect(sub.textContent).toContain(formatBytes(866304));
  const failedBanner = document.querySelector(".doc-failed-banner")!;
  expect(failedBanner.textContent).toContain(formatBytes(866304));
  expect(failedBanner.textContent).toContain("partial OCR / metadata preserved");
  // Single set of action controls (CSS order places them bottom on phone; no duplicate bars).
  expect(screen.getAllByRole("button", { name: "Preview" })).toHaveLength(1);
  expect(screen.getAllByRole("link", { name: "Download" })).toHaveLength(1);
  expect(screen.getAllByRole("button", { name: "More actions" })).toHaveLength(1);
});

test("size omitted cleanly in subline when size_bytes metadata absent (#1042)", async () => {
  mockDetail([], { metadata: { page_count: 3 } });
  render(<DocumentDetail id="d1" mode="simple" onClose={() => {}} />);
  await screen.findByText("the excerpt text");
  const sub = document.querySelector(".doc-detail-sub")!;
  expect(sub.textContent).toContain("3 pages");
  expect(sub.textContent).not.toContain("NaN");
});

test.each([false, true])(
  "failed feature Retry surfaces a visible error banner (phone=%s)",
  async (phone) => {
    vi.spyOn(window, "matchMedia").mockImplementation((query: string) => ({
      matches: phone && query === "(max-width: 640px)",
      media: query,
      onchange: null,
      addEventListener: () => {},
      removeEventListener: () => {},
      addListener: () => {},
      removeListener: () => {},
      dispatchEvent: () => false,
    }) as unknown as MediaQueryList);
    mockDetail([
      { feature: "entities", status: "failed", feature_version: 1, attempts: 3, max_attempts: 3 },
    ]);
    const baseFetch = globalThis.fetch as unknown as (
      input: RequestInfo | URL,
      init?: RequestInit,
    ) => Promise<Response>;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url.endsWith("/features/entities/retry") && (init?.method ?? "GET") === "POST") {
          return new Response(JSON.stringify({ detail: "conflict" }), { status: 409 });
        }
        return baseFetch(input, init);
      }),
    );
    try {
      render(<DocumentDetail id="d1" onClose={() => {}} />);
      if (phone) {
        fireEvent.click(await screen.findByRole("tab", { name: /more/i }));
        await screen.findByRole("button", { name: "Retry" });
      } else {
        await openPipelineAccordion();
      }
      await userEvent.click(screen.getByRole("button", { name: "Retry" }));
      await waitFor(() =>
        expect(
          screen.getAllByRole("alert").some(
            (el) =>
              el.textContent?.includes("Could not retry entities") &&
              el.textContent?.includes("409"),
          ),
        ).toBe(true),
      );
    } finally {
      vi.unstubAllGlobals();
    }
  },
);


test("Document view star uses user_document_favorites store (#1371)", async () => {
  mockDetail();
  const baseFetch = globalThis.fetch as unknown as (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
  const favSet = new Set<string>(["d1"]);
  const posts: unknown[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/v1/documents/favorites/ids")) {
        return new Response(JSON.stringify({ document_ids: [...favSet] }), { status: 200 });
      }
      if (url.includes("/api/v1/documents/favorites:bulk")) {
        const body = JSON.parse(String(init?.body)) as { document_ids: string[]; favorite: boolean };
        posts.push(body);
        for (const id of body.document_ids) {
          if (body.favorite) favSet.add(id);
          else favSet.delete(id);
        }
        return new Response(JSON.stringify({ updated: body.document_ids.length }), { status: 200 });
      }
      return baseFetch(input, init);
    }),
  );

  render(<DocumentDetail id="d1" onClose={() => {}} />);
  const removeBtn = await screen.findByRole("button", { name: "Remove from Favorites" });
  await waitFor(() => expect(removeBtn).toHaveAttribute("aria-pressed", "true"));
  fireEvent.click(removeBtn);
  await screen.findByRole("button", { name: "Add to Favorites" });
  expect(posts[0]).toEqual({ document_ids: ["d1"], favorite: false });

  fireEvent.click(screen.getByRole("button", { name: "Add to Favorites" }));
  await screen.findByRole("button", { name: "Remove from Favorites" });
  expect(posts[1]).toEqual({ document_ids: ["d1"], favorite: true });
});

test("Document view star rolls back and notifies when save fails (#1371)", async () => {
  mockDetail();
  const baseFetch = globalThis.fetch as unknown as (input: RequestInfo | URL, init?: RequestInit) => Promise<Response>;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/api/v1/documents/favorites/ids")) {
        return new Response(JSON.stringify({ document_ids: [] }), { status: 200 });
      }
      if (url.includes("/api/v1/documents/favorites:bulk")) {
        return new Response(JSON.stringify({ detail: "boom" }), { status: 500 });
      }
      return baseFetch(input, init);
    }),
  );

  render(<DocumentDetail id="d1" onClose={() => {}} />);
  const btn = await screen.findByRole("button", { name: "Add to Favorites" });
  fireEvent.click(btn);
  await screen.findByText(/Favorite update failed/i);
  expect(screen.getByRole("button", { name: "Add to Favorites" })).toHaveAttribute("aria-pressed", "false");
});
