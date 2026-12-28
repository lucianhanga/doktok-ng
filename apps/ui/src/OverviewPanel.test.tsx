import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";

import { INGEST_FILES_EVENT } from "./GlobalDropOverlay";
import { OverviewPanel, sampleQueueTicks } from "./OverviewPanel";

vi.mock("./PhoneScanner", () => ({
  PhoneScanner: ({ onCancel, onUpload }: { onCancel: () => void; onUpload: (files: File[]) => void }) => (
    <div data-testid="phone-scanner">
      <button
        type="button"
        onClick={() => onUpload([new File(["%PDF-1.4"], "scan-pages.pdf", { type: "application/pdf" })])}
      >
        mock scanner submit
      </button>
      <button type="button" onClick={onCancel}>
        mock scanner cancel
      </button>
    </div>
  ),
}));
import { FakeXMLHttpRequest, stubFakeXhr } from "./test/fakeXhr";

afterEach(() => {
  sessionStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  FakeXMLHttpRequest.reset();
});

const EMPTY_STATS = {
  documents: 0,
  jobs: {},
  entities: 0,
  pending_ingest: 0,
  documents_pending_features: 0,
  documents_processing_features: 0,
};

function stubApi({
  stats = EMPTY_STATS,
  activity = [],
  categories = [],
  jobs = [],
  inflight = [],
  uploadResult = { accepted: ["a.pdf"], rejected: [] },
}: {
  stats?: object;
  activity?: object[];
  categories?: object[];
  jobs?: object[];
  inflight?: object[];
  uploadResult?: object;
} = {}) {
  const calls: string[] = [];
  stubFakeXhr();
  FakeXMLHttpRequest.onSend = (xhr) => {
    if (xhr.url.includes("/api/v1/ingestion/upload")) {
      calls.push(xhr.url);
      queueMicrotask(() => {
        if (!xhr.aborted) xhr.respond(200, uploadResult);
      });
    }
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      calls.push(url);
      if (url.includes("/api/v1/stats")) {
        return new Response(JSON.stringify(stats), { status: 200 });
      }
      if (url.includes("/api/v1/ingestion/jobs")) {
        return new Response(JSON.stringify(jobs), { status: 200 });
      }
      if (url.includes("/api/v1/features/inflight")) {
        return new Response(JSON.stringify(inflight), { status: 200 });
      }
      if (url.includes("/api/v1/ingestion/upload")) {
        return new Response(JSON.stringify(uploadResult), { status: 200 });
      }
      if (url.includes("/api/v1/audit")) {
        return new Response(JSON.stringify(activity), { status: 200 });
      }
      if (url.includes("/api/v1/categories")) {
        return new Response(JSON.stringify(categories), { status: 200 });
      }
      return new Response(JSON.stringify([]), { status: 200 });
    }),
  );
  return calls;
}

test("simple mode (default): spartan big count, P1 status line, hairline CTA - no advanced sections", async () => {
  stubApi({
    stats: { ...EMPTY_STATS, documents: 3, entities: 7 },
    activity: [
      {
        id: "e1",
        event_type: "document.activated",
        actor: "worker",
        document_id: "d1",
        job_id: "j1",
        timestamp: "2026-06-10T00:00:00Z",
        metadata: { summary: "Parsed plain text (1 page(s))" },
      },
    ],
    jobs: [
      {
        id: "j1",
        source_path: "/data/ingest/contract.pdf",
        status: "processing",
        document_id: null,
        started_at: "2026-06-10T00:00:00Z",
      },
    ],
  });
  render(<OverviewPanel onShowDocumentsFilter={() => {}} />);
  await waitFor(() => expect(screen.getByText(/Processing \d+ files?/)).toBeInTheDocument());
  expect(screen.queryByRole("button", { name: /Processing/ })).toBeNull();
  expect(screen.getByRole("heading", { name: "Overview", level: 2 })).toBeInTheDocument();
  expect(screen.getByText("3")).toBeInTheDocument();
  expect(screen.getByText(/7 entities · 0 categories/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "+ Upload documents" })).toBeInTheDocument();
  expect(screen.queryByText("Drag documents here to ingest")).not.toBeInTheDocument();
  expect(screen.queryByText("In flight")).not.toBeInTheDocument();
  expect(screen.queryByText("contract.pdf")).not.toBeInTheDocument();
  expect(screen.queryByText("Recent activity")).not.toBeInTheDocument();
  expect(screen.queryByText("Pipeline")).not.toBeInTheDocument();
  expect(screen.queryByText("Stage queues")).not.toBeInTheDocument();
  expect(screen.queryByText("Needs attention")).not.toBeInTheDocument();
});

test("in-flight rows are only jobs without a document; pre-intake failures stay pinned", async () => {
  stubApi({
    jobs: [
      { id: "j1", source_path: "/i/a.pdf", status: "processing", document_id: null, started_at: null },
      { id: "j2", source_path: "/i/b.pdf", status: "queued", document_id: null, started_at: null },
      // Already in Documents -> never shown in the overview, whatever the status.
      { id: "j3", source_path: "/i/c.pdf", status: "processing", document_id: "doc-1", started_at: null },
      // Failed BEFORE it became a document -> invisible in Documents, so it stays here.
      {
        id: "j4",
        source_path: "/i/d.tiff",
        status: "failed",
        document_id: null,
        error_code: "unsupported_type",
        error_message: "unsupported type",
        started_at: null,
      },
    ],
  });
  render(<OverviewPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByText("a.pdf")).toBeInTheDocument());
  expect(screen.getByText("b.pdf")).toBeInTheDocument();
  expect(screen.getByText("d.tiff")).toBeInTheDocument();
  expect(screen.getByText(/unsupported type/)).toBeInTheDocument();
  expect(screen.queryByText("c.pdf")).not.toBeInTheDocument();
});

test("advanced mode: KPI tiles, two-group Pipeline from real counts, activity, categories, dropzone", async () => {
  stubApi({
    stats: {
      documents: 3,
      jobs: { active: 3, failed: 1, duplicate: 4 },
      entities: 7,
      pending_ingest: 9,
      documents_pending_features: 5,
      documents_processing_features: 12,
      documents_failed: 2,
      documents_duplicate: 4,
      stage_queues: [
        { feature: "extract", queued: 7, running: 2, failed: 0, blocked: 4 },
        { feature: "entities", queued: 1, running: 0, failed: 1, blocked: 0 },
      ],
    },
    activity: [
      {
        id: "ev9",
        event_type: "document.activated",
        actor: "worker",
        document_id: "d9",
        job_id: null,
        timestamp: "2026-06-10T00:00:00Z",
        metadata: {},
        description: "Document activated and searchable",
        doc_filename: "report.pdf",
      },
    ],
    categories: [{ name: "Finance", document_count: 12 }],
  });
  const onOpenActivity = vi.fn();
  render(<OverviewPanel mode="advanced" onOpenActivity={onOpenActivity} />);
  await waitFor(() => expect(screen.getByText("report.pdf")).toBeInTheDocument());
  // KPI Failed tile agrees with Failed (docs) rather than stale ingestion_jobs counts.
  const kpiFailed = screen.getByText("Failed").closest(".stat-tile")!;
  expect(kpiFailed.querySelector(".stat-value")).toHaveTextContent("2");
  expect(screen.getByText("Pipeline")).toBeInTheDocument();
  expect(screen.getByText("Documents & files")).toBeInTheDocument();
  expect(screen.getByText("Feature tasks")).toBeInTheDocument();

  const row = (label: string) =>
    screen.getByText(label, { selector: ".pipeline-total-name" }).closest(".pipeline-total-row")!;
  expect(row("Processing")).toHaveTextContent("12");
  expect(row("Processing").querySelectorAll(".queue-seg.seg-processing")).toHaveLength(12);
  expect(row("Processing").querySelector(".queue-bar")).toHaveAttribute("tabindex", "0");
  expect(row("Processing").querySelector(".queue-bar")).toHaveAttribute("role", "region");
  expect(row("Processing").querySelector(".queue-bar")).toHaveAccessibleName("Processing: 12");
  expect(row("Files waiting intake").querySelectorAll(".queue-seg.seg-waiting")).toHaveLength(9);
  expect(row("Files waiting intake").querySelector(".queue-bar")).toHaveAccessibleName(
    "Files waiting intake: 9",
  );
  expect(row("Needs attention").querySelectorAll(".queue-seg.seg-attention")).toHaveLength(5);
  expect(row("Failed (docs)").querySelectorAll(".queue-seg.seg-failed")).toHaveLength(2);
  expect(row("Duplicates (docs)").querySelectorAll(".queue-seg")).toHaveLength(4);

  expect(row("Running tasks").querySelectorAll(".queue-seg.seg-processing")).toHaveLength(2);
  expect(row("Queued now").querySelectorAll(".queue-seg.seg-waiting")).toHaveLength(8);
  expect(row("Blocked upstream").querySelectorAll(".queue-seg.seg-blocked")).toHaveLength(4);
  expect(row("Failed tasks").querySelectorAll(".queue-seg.seg-failed")).toHaveLength(1);
  // Categories + recent activity (clickable into the Activity tab)
  expect(screen.getByText("Finance")).toBeInTheDocument();
  await screen.getByText("report.pdf").click();
  expect(onOpenActivity).toHaveBeenCalledWith("ev9");
  // Dropzone is present in advanced mode too (docked at the bottom).
  expect(screen.getByText("Drag documents here to ingest")).toBeInTheDocument();
});

test("recent-activity error/warning rows are tinted (same colors as the Activity tab)", async () => {
  stubApi({
    activity: [
      { id: "e-err", event_type: "feature.failed", actor: "worker", document_id: "d1", job_id: null, timestamp: "2026-06-10T00:00:00Z", severity: "error", metadata: { error: "entity_graph failed" } },
      { id: "e-warn", event_type: "feature.retried", actor: "user", document_id: "d2", job_id: null, timestamp: "2026-06-10T00:00:00Z", severity: "warning", metadata: {} },
    ],
  });
  render(<OverviewPanel mode="advanced" />);
  const errRow = (await screen.findByText("feature.failed")).closest("button");
  expect(errRow?.className).toContain("timeline-entry--error");
  const warnRow = screen.getByText("feature.retried").closest("button");
  expect(warnRow?.className).toContain("timeline-entry--warning");
});

test("Pipeline Processing counts documents_processing_features (#920 supersedes pre-intake-only)", async () => {
  // ingestion_jobs are all 'active' after intake handoff, which made Processing read 0 on prod
  // while 73 documents were moving through feature stages (#920 approved preview).
  stubApi({
    stats: {
      documents: 2,
      jobs: { active: 2, queued: 3 },
      entities: 1,
      pending_ingest: 0,
      documents_pending_features: 0,
      documents_processing_features: 6,
    },
  });
  render(<OverviewPanel mode="advanced" />);
  const processing = await screen.findByText("Processing", { selector: ".pipeline-total-name" });
  expect(processing.parentElement).toHaveTextContent("6");
});

test("the (?) legend button explains the status colors", async () => {
  stubApi();
  render(<OverviewPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByText("In flight")).toBeInTheDocument());
  const toggle = screen.getByRole("button", { name: /explain status colors/i });
  expect(screen.queryByText("Queued / waiting")).not.toBeInTheDocument();
  fireEvent.click(toggle);
  const note = screen.getByRole("note");
  expect(within(note).getByText("Queued / waiting")).toBeInTheDocument();
  expect(within(note).getByText("Processing")).toBeInTheDocument();
  expect(within(note).getByText("Failed")).toBeInTheDocument();
  expect(within(note).getByText("Needs attention")).toBeInTheDocument();
  expect(within(note).getByText("Done")).toBeInTheDocument();
});

test("dropping/selecting documents uploads them for ingestion and shows feedback", async () => {
  const calls = stubApi();
  const { container } = render(<OverviewPanel />);
  const input = container.querySelector('input[type="file"]') as HTMLInputElement;
  const file = new File(["hello"], "a.pdf", { type: "application/pdf" });
  fireEvent.change(input, { target: { files: [file] } });
  await waitFor(() => expect(screen.getByText(/queued for ingestion/i)).toBeInTheDocument());
  expect(calls.some((u) => u.includes("/api/v1/ingestion/upload"))).toBe(true);
});

test("refuses a batch over the file-count limit without uploading", async () => {
  const calls = stubApi();
  const { container } = render(<OverviewPanel />);
  const input = container.querySelector('input[type="file"]') as HTMLInputElement;
  const files = Array.from(
    { length: 102 },
    (_, i) => new File(["x"], `f${i}.txt`, { type: "text/plain" }),
  );
  fireEvent.change(input, { target: { files } });
  await waitFor(() => expect(screen.getByText(/At most 101 files per upload/i)).toBeInTheDocument());
  // The oversized drop never hit the upload endpoint.
  expect(calls.some((u) => u.includes("/api/v1/ingestion/upload"))).toBe(false);
});

test("files forwarded by the global overlay go through the same upload path", async () => {
  const calls = stubApi();
  render(<OverviewPanel />);
  const file = new File(["hello"], "b.pdf", { type: "application/pdf" });
  window.dispatchEvent(
    new CustomEvent(INGEST_FILES_EVENT, { detail: { files: [file] } }),
  );
  await waitFor(() => expect(screen.getByText(/queued for ingestion/i)).toBeInTheDocument());
  expect(calls.some((u) => u.includes("/api/v1/ingestion/upload"))).toBe(true);
});

test("the upload message is a toast and clears itself (no stale 'queued' label)", async () => {
  vi.useFakeTimers();
  try {
    stubApi();
    render(<OverviewPanel />);
    const file = new File(["hello"], "c.pdf", { type: "application/pdf" });
    window.dispatchEvent(new CustomEvent(INGEST_FILES_EVENT, { detail: { files: [file] } }));
    await vi.waitFor(() =>
      expect(screen.getByText(/queued for ingestion/i)).toBeInTheDocument(),
    );
    vi.advanceTimersByTime(10_500);
    await vi.waitFor(() =>
      expect(screen.queryByText(/queued for ingestion/i)).not.toBeInTheDocument(),
    );
  } finally {
    vi.useRealTimers();
  }
});

test("a failed pre-intake row offers Retry, which requeues the job and reloads", async () => {
  const calls = stubApi({
    jobs: [
      {
        id: "j4",
        source_path: "/data/processed/abc/source.pdf",
        status: "failed",
        document_id: null,
        error_code: "worker_crash_recovered",
        error_message: "worker crashed",
        started_at: null,
      },
    ],
  });
  render(<OverviewPanel />);
  const retry = await screen.findByRole("button", { name: "Retry" });
  fireEvent.click(retry);
  await waitFor(() =>
    expect(calls.some((u) => u.includes("/api/v1/ingestion/jobs/j4/retry"))).toBe(true),
  );
});

test("a retry failure is surfaced instead of silently swallowed", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/retry")) {
        return new Response(JSON.stringify({ detail: "the source file no longer exists" }), {
          status: 409,
        });
      }
      if (url.includes("/api/v1/ingestion/jobs")) {
        return new Response(
          JSON.stringify([
            {
              id: "j9",
              source_path: "/i/gone.pdf",
              status: "failed",
              document_id: null,
              error_code: "worker_crash_recovered",
              error_message: "worker crashed",
              started_at: null,
            },
          ]),
          { status: 200 },
        );
      }
      return new Response(JSON.stringify(url.includes("/stats") ? EMPTY_STATS : []), {
        status: 200,
      });
    }),
  );
  render(<OverviewPanel />);
  fireEvent.click(await screen.findByRole("button", { name: "Retry" }));
  await waitFor(() =>
    expect(screen.getByText(/source file no longer exists/)).toBeInTheDocument(),
  );
});

test("a failed pre-intake row can be dismissed when its file is gone", async () => {
  const calls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      calls.push(`${init?.method ?? "GET"} ${url}`);
      if (url.includes("/api/v1/stats")) {
        return new Response(JSON.stringify(EMPTY_STATS), { status: 200 });
      }
      if (url.includes("/api/v1/ingestion/jobs")) {
        const jobs =
          (init?.method ?? "GET") === "GET"
            ? [
                {
                  id: "j7",
                  source_path: "/data/processed/abc/source.pdf",
                  status: "failed",
                  document_id: null,
                  error_code: "worker_crash_recovered",
                  error_message: "worker crashed",
                  started_at: null,
                },
              ]
            : [];
        return new Response(JSON.stringify(jobs), { status: 200 });
      }
      return new Response(JSON.stringify([]), { status: 200 });
    }),
  );
  render(<OverviewPanel />);
  fireEvent.click(await screen.findByRole("button", { name: "Dismiss" }));
  await waitFor(() =>
    expect(calls.some((c) => c === "DELETE /api/v1/ingestion/jobs/j7")).toBe(true),
  );
});

test("in-flight rows show the ORIGINAL filename, not the workdir source.pdf", async () => {
  stubApi({
    jobs: [
      {
        id: "j1",
        source_path: "/data/files/dev/in.process/abc123/source.pdf",
        status: "extracting",
        document_id: null,
        started_at: null,
        metadata: { original_ingest_path: "/data/files/dev/ingest/contract-2024.pdf" },
      },
    ],
  });
  render(<OverviewPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByText("contract-2024.pdf")).toBeInTheDocument());
  expect(screen.queryByText("source.pdf")).not.toBeInTheDocument();
});

test("in-flight rows show the granular pipeline stage and a segmented stage bar", async () => {
  stubApi({
    jobs: [
      {
        id: "j1",
        source_path: "/i/report.pdf",
        status: "extracting",
        document_id: null,
        started_at: null,
        metadata: { original_ingest_path: "/i/report.pdf" },
      },
      {
        id: "j2",
        source_path: "/i/scan.pdf",
        status: "queued",
        document_id: null,
        started_at: null,
        metadata: {},
      },
    ],
  });
  const { container } = render(<OverviewPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByText("report.pdf")).toBeInTheDocument());
  // Human-readable stage labels, not a bare "processing".
  expect(screen.getByText("extracting text / OCR")).toBeInTheDocument();
  expect(screen.getByText("queued")).toBeInTheDocument();
  // The stage bar is segmented (one segment per pipeline stage).
  expect(container.querySelectorAll(".stage-seg").length).toBeGreaterThanOrEqual(9);
});

test("advanced mode shows the per-stage queues as per-item segmented bars", async () => {
  stubApi({
    stats: {
      ...EMPTY_STATS,
      stage_queues: [
        { feature: "extract", queued: 3, running: 1, failed: 0 },
        { feature: "relations", queued: 5, running: 2, failed: 1 },
      ],
    },
  });
  render(<OverviewPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByText("Stage queues")).toBeInTheDocument());
  const extract = screen.getByText("Extract / OCR").closest(".pipeline-total-row");
  expect(extract).toHaveTextContent("4"); // total only, no spelled-out counts
  expect(extract?.querySelectorAll(".queue-seg.seg-running.seg-f-extract")).toHaveLength(1);
  expect(extract?.querySelectorAll(".queue-seg.seg-queued.seg-f-extract")).toHaveLength(3);
  expect(extract?.querySelector(".queue-bar")).toHaveAttribute("tabindex", "0");
  expect(extract?.querySelector(".queue-bar")).toHaveAccessibleName("Extract / OCR: 1 running · 3 queued");
  const relations = screen.getByText("Relations").closest(".pipeline-total-row");
  expect(relations).toHaveTextContent("8");
  expect(relations?.querySelectorAll(".queue-seg.seg-running.seg-f-relations")).toHaveLength(2);
  expect(relations?.querySelectorAll(".queue-seg.seg-queued.seg-f-relations")).toHaveLength(5);
  expect(relations?.querySelectorAll(".queue-seg.seg-failed")).toHaveLength(1);
  // the spelled-out counts live in tooltips: per segment and the full summary on the total
  expect(relations?.querySelector('[title="Relations: failed"]')).not.toBeNull();
  expect(relations?.querySelector('strong')?.getAttribute("title")).toBe(
    "2 running · 5 queued · 1 failed",
  );
});

test("simple mode does not show the stage queues", async () => {
  stubApi({
    stats: {
      ...EMPTY_STATS,
      stage_queues: [{ feature: "extract", queued: 3, running: 1, failed: 0 }],
    },
  });
  render(<OverviewPanel />);
  await waitFor(() => expect(screen.getByRole("button", { name: "+ Upload documents" })).toBeInTheDocument());
  expect(screen.queryByText("Pipeline")).not.toBeInTheDocument();
  expect(screen.queryByText("Stage queues")).not.toBeInTheDocument();
});

test("processing documents show 10 stage-hue segments matching Stage queues and the current stage", async () => {
  stubApi({
    inflight: [
      {
        document_id: "d1",
        filename: "contract-2024.pdf",
        title: null,
        created_at: "2026-06-10T00:00:00Z",
        features: [
          { feature: "entities", status: "pending" },
          { feature: "extract", status: "done" },
          { feature: "chunk_embed", status: "running" },
        ],
      },
    ],
  });
  const { container } = render(<OverviewPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByText("contract-2024.pdf")).toBeInTheDocument());
  expect(screen.getByText(/chunk/i)).toBeInTheDocument();
  expect(container.querySelectorAll(".stage-seg").length).toBe(10); // fixed 10 stage slots
  const doneSeg = container.querySelector('[title="Extract / OCR: done"]')!;
  expect(doneSeg).toHaveClass("seg-f-extract");
  const runningSeg = container.querySelector('[title="Chunk & embed: running"]')!;
  expect(runningSeg).toHaveClass("seg-f-chunk_embed");
  expect(runningSeg).toHaveClass("stage-running-pulse");
  expect(runningSeg.classList.contains("seg-running")).toBe(false);
  expect(runningSeg.getAttribute("style")).toBeNull();
  const pendingSeg = container.querySelector('[title="Entities (patterns): pending"]')!;
  expect(pendingSeg.className).toBe("stage-seg");
  expect(container.querySelectorAll(".stage-grad").length).toBe(0);
  expect(screen.getByText(/colored by stage hue/)).toBeInTheDocument();
});

test("advanced heading is 'In flight' (processing documents ARE in Documents now)", async () => {
  stubApi();
  render(<OverviewPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByText("In flight")).toBeInTheDocument());
  expect(screen.queryByText(/not yet in Documents/)).not.toBeInTheDocument();
});

test("a not-yet-started document is 'scheduled for' its FIRST pipeline stage, whatever the row order", async () => {
  // The ledger rows arrive unordered; the label must follow pipeline order, not array order -
  // otherwise a fresh document reads "next: Chunk & embed" when it has not even had OCR.
  stubApi({
    inflight: [
      {
        document_id: "d1",
        filename: "fresh.pdf",
        title: null,
        created_at: "2026-06-10T00:00:00Z",
        features: [
          { feature: "chunk_embed", status: "pending" },
          { feature: "entities", status: "pending" },
          { feature: "extract", status: "pending" },
        ],
      },
    ],
  });
  render(<OverviewPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByText("fresh.pdf")).toBeInTheDocument());
  expect(screen.getByText("scheduled for Extract / OCR")).toBeInTheDocument();
});

test("stage queues count only claimable rows; upstream-blocked show as gray segments", async () => {
  stubApi({
    stats: {
      ...EMPTY_STATS,
      stage_queues: [
        { feature: "extract", queued: 4, running: 1, failed: 0, blocked: 0 },
        { feature: "relations", queued: 0, running: 0, failed: 0, blocked: 9 },
      ],
    },
  });
  render(<OverviewPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByText("Stage queues")).toBeInTheDocument());
  const relations = screen.getByText("Relations").closest(".pipeline-total-row");
  const blocked = relations?.querySelectorAll(".queue-seg.seg-blocked");
  expect(blocked).toHaveLength(9);
  expect(relations).toHaveTextContent("9");
});

test("a failed stage segment turns red while done segments keep their stage hue", async () => {
  stubApi({
    inflight: [
      {
        document_id: "d1",
        filename: "deep.pdf",
        title: null,
        created_at: "2026-06-10T00:00:00Z",
        features: [
          { feature: "extract", status: "done" },
          { feature: "chunk_embed", status: "done" },
          { feature: "ner", status: "failed" },
          { feature: "relations", status: "pending" },
        ],
      },
    ],
  });
  const { container } = render(<OverviewPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByText("deep.pdf")).toBeInTheDocument());
  expect(container.querySelectorAll(".stage-seg.seg-f-extract").length).toBe(1);
  expect(container.querySelectorAll(".stage-seg.seg-f-chunk_embed").length).toBe(1);
  expect(container.querySelectorAll(".stage-seg.seg-failed").length).toBe(1);
  expect(container.querySelectorAll(".stage-seg").length).toBe(10);
  expect(container.querySelectorAll(".stage-grad").length).toBe(0);
});

test("in-flight timers use individual processing_started_at and tick each second, not queue created_at", async () => {
  vi.useFakeTimers();
  try {
    vi.setSystemTime(new Date("2026-06-10T10:10:00Z"));
    stubApi({
      inflight: [
        {
          document_id: "d1",
          filename: "ten-sec.pdf",
          title: null,
          created_at: "2026-06-10T08:00:00Z",
          processing_started_at: "2026-06-10T10:09:50Z",
          features: [{ feature: "extract", status: "running" }],
        },
        {
          document_id: "d2",
          filename: "one-min.pdf",
          title: null,
          created_at: "2026-06-10T08:00:00Z",
          processing_started_at: "2026-06-10T10:09:00Z",
          features: [{ feature: "extract", status: "running" }],
        },
        {
          document_id: "d3",
          filename: "still-queued.pdf",
          title: null,
          created_at: "2026-06-10T08:00:00Z",
          processing_started_at: null,
          features: [{ feature: "extract", status: "pending" }],
        },
      ],
    });
    render(<OverviewPanel mode="advanced" />);
    await vi.waitFor(() => expect(screen.getByText("ten-sec.pdf")).toBeInTheDocument());
    const timerOf = (name: string) =>
      screen.getByText(name).closest("li")!.querySelector(".inflight-elapsed")!.textContent;

    expect(timerOf("ten-sec.pdf")).toBe("0:10");
    expect(timerOf("one-min.pdf")).toBe("1:00");
    expect(timerOf("still-queued.pdf")).toBe("—");

    act(() => {
      vi.advanceTimersByTime(2000);
    });
    expect(timerOf("ten-sec.pdf")).toBe("0:12");
    expect(timerOf("one-min.pdf")).toBe("1:02");
    expect(timerOf("still-queued.pdf")).toBe("—");
  } finally {
    vi.useRealTimers();
  }
});

test("a completed document lingers 30s with a full stage-hue bar, then leaves", async () => {
  vi.useFakeTimers();
  try {
    let inflight: object[] = [
      {
        document_id: "d1",
        filename: "almost-done.pdf",
        created_at: "2026-06-10T00:00:00Z",
        title: null,
        features: [
          { feature: "extract", status: "done" },
          { feature: "entities", status: "running" },
        ],
      },
    ];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url.includes("/api/v1/stats")) {
          return new Response(JSON.stringify(EMPTY_STATS), { status: 200 });
        }
        if (url.includes("/api/v1/features/inflight")) {
          return new Response(JSON.stringify(inflight), { status: 200 });
        }
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );
    render(<OverviewPanel mode="advanced" />);
    await vi.waitFor(() => expect(screen.getByText("almost-done.pdf")).toBeInTheDocument());

    inflight = []; // the ledger finished; the endpoint no longer returns the document
    await vi.advanceTimersByTimeAsync(5_500); // one poll later
    await vi.waitFor(() => expect(screen.getByText("done")).toBeInTheDocument());
    expect(screen.getByText("almost-done.pdf")).toBeInTheDocument(); // still visible
    const departedRow = screen.getByText("almost-done.pdf").closest("li")!;
    expect(departedRow.querySelectorAll(".stage-seg.seg-f-extract").length).toBe(1);
    expect(departedRow.querySelectorAll(".stage-seg.seg-done").length).toBe(0);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(31_000);
    });
    await vi.waitFor(() =>
      expect(screen.queryByText("almost-done.pdf")).not.toBeInTheDocument(),
    );
  } finally {
    vi.useRealTimers();
  }
});

test("refresh updates Pipeline values and their tick segments", async () => {
  const stats = { ...EMPTY_STATS, pending_ingest: 9 };
  stubApi({ stats });
  render(<OverviewPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByText("Files waiting intake")).toBeInTheDocument());
  const waitingRow = () =>
    screen.getByText("Files waiting intake").closest(".pipeline-total-row")!;
  expect(waitingRow().querySelectorAll(".queue-seg.seg-waiting")).toHaveLength(9);

  stats.pending_ingest = 2;
  fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
  await waitFor(() =>
    expect(waitingRow().querySelectorAll(".queue-seg.seg-waiting")).toHaveLength(2),
  );
  expect(waitingRow()).toHaveTextContent("2");
});

test.each(["simple", "advanced"] as const)("accepted uploads immediately show scheduling progress in %s mode", async (mode) => {
  stubApi();
  const { container } = render(<OverviewPanel mode={mode} />);
  const input = container.querySelector('input[type="file"]') as HTMLInputElement;
  fireEvent.change(input, { target: { files: [new File(["hello"], "a.pdf", { type: "application/pdf" })] } });

  await waitFor(() => expect(screen.getByText("1 file waiting to be scheduled")).toBeInTheDocument());
  expect(screen.getByText("a.pdf")).toBeInTheDocument();
  expect(screen.queryByText("Pipeline idle - every document is fully processed.")).not.toBeInTheDocument();
});

test("files already waiting in the ingest folder appear in Simple mode", async () => {
  stubApi({ stats: { ...EMPTY_STATS, pending_ingest: 2 } });
  render(<OverviewPanel mode="simple" />);
  await waitFor(() => expect(screen.getByText("2 files waiting to be scheduled")).toBeInTheDocument());
});

test("only a newly seen job replaces optimistic progress, not an older same-name job", async () => {
  const jobs: { id: string; source_path: string; status: string; document_id: string | null; started_at: string | null }[] = [
    { id: "old-terminal", source_path: "/data/ingest/a.pdf", status: "active", document_id: "doc-old", started_at: null },
  ];
  stubApi({ jobs });
  const { container } = render(<OverviewPanel mode="simple" />);
  const input = container.querySelector('input[type="file"]') as HTMLInputElement;
  fireEvent.change(input, { target: { files: [new File(["hello"], "a.pdf", { type: "application/pdf" })] } });
  await waitFor(() => expect(screen.getByText("1 file waiting to be scheduled")).toBeInTheDocument());

  jobs.push({ id: "new-processing", source_path: "/data/ingest/a.pdf", status: "processing", document_id: null, started_at: new Date(Date.now() - 1_000).toISOString() });
  fireEvent.keyDown(window, { key: "r" });
  await waitFor(() => expect(screen.queryByText("1 file waiting to be scheduled")).not.toBeInTheDocument());
});

test("repeated same-name uploads reconcile one job per upload", async () => {
  const jobs: { id: string; source_path: string; status: string; document_id: string | null; started_at: string }[] = [];
  const stats = { ...EMPTY_STATS, pending_ingest: 2 };
  stubApi({ jobs, stats });
  const { container } = render(<OverviewPanel mode="simple" />);
  const input = container.querySelector('input[type="file"]') as HTMLInputElement;
  const upload = () => fireEvent.change(input, { target: { files: [new File(["hello"], "a.pdf", { type: "application/pdf" })] } });
  upload();
  upload();

  await waitFor(() => expect(screen.getByText("2 files waiting to be scheduled")).toBeInTheDocument());
  jobs.push({ id: "first", source_path: "/data/ingest/a.pdf", status: "processing", document_id: null, started_at: new Date().toISOString() });
  stats.pending_ingest = 1;
  fireEvent.keyDown(window, { key: "r" });
  await waitFor(() => expect(screen.getByText("1 file waiting to be scheduled")).toBeInTheDocument());
  jobs.push({ id: "second", source_path: "/data/ingest/a.pdf", status: "processing", document_id: null, started_at: new Date().toISOString() });
  stats.pending_ingest = 0;
  fireEvent.keyDown(window, { key: "r" });
  await waitFor(() => expect(screen.queryByText("1 file waiting to be scheduled")).not.toBeInTheDocument());
});

test("a zero-pending refresh clears uploads beyond the 50-job response window", async () => {
  const accepted = Array.from({ length: 51 }, (_, i) => `f${i}.pdf`);
  const jobs: { id: string; source_path: string; status: string; document_id: null; started_at: string }[] = [];
  const stats = { ...EMPTY_STATS, pending_ingest: 51 };
  stubApi({ jobs, stats, uploadResult: { accepted, rejected: [] } });
  const { container } = render(<OverviewPanel mode="simple" />);
  const input = container.querySelector('input[type="file"]') as HTMLInputElement;
  const files = accepted.map((name) => new File(["x"], name, { type: "application/pdf" }));
  fireEvent.change(input, { target: { files } });
  await waitFor(() => expect(screen.getByText("51 files waiting to be scheduled")).toBeInTheDocument());

  for (let i = 0; i < 50; i++) {
    jobs.push({ id: `job-${i}`, source_path: `/data/ingest/f${i}.pdf`, status: "processing", document_id: null, started_at: new Date().toISOString() });
  }
  stats.pending_ingest = 0;
  fireEvent.keyDown(window, { key: "r" });
  await waitFor(() => expect(screen.queryByText("51 files waiting to be scheduled")).not.toBeInTheDocument());
  expect(screen.queryByText("1 file waiting to be scheduled")).not.toBeInTheDocument();
});

test("new uploads are added to the previous folder-pending count before refresh", async () => {
  stubApi({ stats: { ...EMPTY_STATS, pending_ingest: 2 } });
  const { container } = render(<OverviewPanel mode="simple" />);
  const input = container.querySelector('input[type="file"]') as HTMLInputElement;
  fireEvent.change(input, { target: { files: [new File(["hello"], "a.pdf", { type: "application/pdf" })] } });
  await waitFor(() => expect(screen.getByText("3 files waiting to be scheduled")).toBeInTheDocument());
});

test("a response started before upload cannot consume the new batch", async () => {
  let initialStats = true;
  let jobsCalls = 0;
  let resolveStats!: (value: Response) => void;
  let resolveJobs!: (value: Response) => void;
  stubFakeXhr();
  FakeXMLHttpRequest.onSend = (xhr) => {
    if (xhr.url.includes("/api/v1/ingestion/upload")) {
      queueMicrotask(() => {
        if (!xhr.aborted) xhr.respond(200, { accepted: ["a.pdf"], rejected: [] });
      });
    }
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/ingestion/upload")) {
        return new Response(JSON.stringify({ accepted: ["a.pdf"], rejected: [] }), { status: 200 });
      }
      if (url.includes("/api/v1/stats")) {
        if (initialStats) {
          initialStats = false;
          return new Promise<Response>((resolve) => { resolveStats = resolve; });
        }
        return new Response(JSON.stringify(EMPTY_STATS), { status: 200 });
      }
      if (url.includes("/api/v1/ingestion/jobs")) {
        jobsCalls += 1;
        if (jobsCalls === 1) {
          return new Promise<Response>((resolve) => { resolveJobs = resolve; });
        }
        if (jobsCalls === 2) {
          return new Response(JSON.stringify([{ id: "older-inflight", source_path: "/data/ingest/a.pdf", status: "processing", document_id: null, started_at: null }]), { status: 200 });
        }
        return new Response(JSON.stringify([{ id: "new-processing", source_path: "/data/ingest/a.pdf", status: "processing", document_id: null, started_at: new Date().toISOString() }]), { status: 200 });
      }
      return new Response(JSON.stringify([]), { status: 200 });
    }),
  );
  const { container } = render(<OverviewPanel mode="simple" />);
  const input = container.querySelector('input[type="file"]') as HTMLInputElement;
  fireEvent.change(input, { target: { files: [new File(["hello"], "a.pdf", { type: "application/pdf" })] } });
  await waitFor(() => expect(screen.getByText("1 file waiting to be scheduled")).toBeInTheDocument());

  resolveStats(new Response(JSON.stringify(EMPTY_STATS), { status: 200 }));
  resolveJobs(new Response(JSON.stringify([{ id: "older-inflight", source_path: "/data/ingest/a.pdf", status: "processing", document_id: null, started_at: null }]), { status: 200 }));
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(screen.getByText("1 file waiting to be scheduled")).toBeInTheDocument();

  fireEvent.keyDown(window, { key: "r" });
  await waitFor(() => expect(screen.queryByText("1 file waiting to be scheduled")).not.toBeInTheDocument());
});

test("stale optimistic names expire even when unrelated folder files remain pending", async () => {
  vi.useFakeTimers();
  try {
    stubApi({ stats: { ...EMPTY_STATS, pending_ingest: 1 } });
    const { container } = render(<OverviewPanel mode="simple" />);
    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [new File(["hello"], "a.pdf", { type: "application/pdf" })] } });
    await vi.waitFor(() => expect(screen.getByText("1 file waiting to be scheduled")).toBeInTheDocument());

    await act(async () => {
      await vi.advanceTimersByTimeAsync(31_000);
    });
    expect(screen.queryByText("a.pdf")).not.toBeInTheDocument();
    expect(screen.getByText("1 file waiting to be scheduled")).toBeInTheDocument();
  } finally {
    vi.useRealTimers();
  }
});

test("an upload lasting over 30 seconds still shows its accepted filenames", async () => {
  vi.useFakeTimers();
  try {
    let uploadXhr: FakeXMLHttpRequest | null = null;
    stubFakeXhr();
    FakeXMLHttpRequest.onSend = (xhr) => {
      if (xhr.url.includes("/api/v1/ingestion/upload")) uploadXhr = xhr;
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === "string" ? input : input.toString();
        if (url.includes("/api/v1/stats")) return new Response(JSON.stringify(EMPTY_STATS), { status: 200 });
        return new Response(JSON.stringify([]), { status: 200 });
      }),
    );
    const { container } = render(<OverviewPanel mode="simple" />);
    const input = container.querySelector('input[type="file"]') as HTMLInputElement;
    fireEvent.change(input, { target: { files: [new File(["hello"], "a.pdf", { type: "application/pdf" })] } });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(31_000);
    });
    act(() => {
      uploadXhr!.respond(200, { accepted: ["a.pdf"], rejected: [] });
    });
    await vi.waitFor(() => expect(screen.getByText("1 file waiting to be scheduled")).toBeInTheDocument());
    expect(screen.getByText("a.pdf")).toBeInTheDocument();
  } finally {
    vi.useRealTimers();
  }
});

test("sampleQueueTicks caps at max evenly-spaced items and handles small/empty inputs", () => {
  expect(sampleQueueTicks([], 32)).toEqual([]);
  expect(sampleQueueTicks([1, 2, 3], 0)).toEqual([]);
  expect(sampleQueueTicks([1, 2, 3], 32)).toEqual([1, 2, 3]);
  const big = Array.from({ length: 715 }, (_, i) => i);
  const sampled = sampleQueueTicks(big, 32);
  expect(sampled).toHaveLength(32);
  expect(sampled[0]).toBe(0);
  expect(sampled.every((n) => n >= 0 && n < 715)).toBe(true);
});

test("Stage queues and Pipeline cap ticks at 32 while keeping exact totals and labels", async () => {
  stubApi({
    stats: {
      ...EMPTY_STATS,
      documents_processing_features: 1200,
      stage_queues: [
        { feature: "extract", queued: 500, running: 10, failed: 5, blocked: 200 },
      ],
    },
  });
  render(<OverviewPanel mode="advanced" />);
  await waitFor(() => expect(screen.getByText("Stage queues")).toBeInTheDocument());

  const extract = screen.getByText("Extract / OCR").closest(".pipeline-total-row")!;
  expect(extract.querySelectorAll(".queue-seg")).toHaveLength(32);
  expect(extract.querySelector("strong")).toHaveTextContent("715");
  expect(extract.querySelector(".queue-bar")).toHaveAccessibleName(/10 running.*500 queued/);
  expect(extract.querySelectorAll(".queue-seg.seg-f-extract").length).toBeGreaterThan(0);
  expect(extract.querySelectorAll(".queue-seg.seg-failed").length).toBeGreaterThan(0);

  const proc = screen
    .getByText("Processing", { selector: ".pipeline-total-name" })
    .closest(".pipeline-total-row")!;
  expect(proc.querySelectorAll(".queue-seg")).toHaveLength(32);
  expect(proc.querySelector("strong")).toHaveTextContent("1200");
  expect(proc.querySelector(".queue-bar")).toHaveAccessibleName("Processing: 1200");
});

test("missing documents_failed/documents_duplicate in stats default to 0 ticks", async () => {
  stubApi({ stats: { ...EMPTY_STATS } });
  render(<OverviewPanel mode="advanced" />);
  const failed = await screen.findByText("Failed (docs)", { selector: ".pipeline-total-name" });
  const row = failed.closest(".pipeline-total-row")!;
  expect(row).toHaveTextContent("0");
  expect(row.querySelectorAll(".queue-seg")).toHaveLength(0);
  const dup = screen.getByText("Duplicates (docs)", { selector: ".pipeline-total-name" });
  expect(dup.closest(".pipeline-total-row")).toHaveTextContent("0");
});

test("sampleGroupedTicks keeps at least one tick for tiny non-empty groups like failed", async () => {
  const { sampleGroupedTicks } = await import("./OverviewPanel");
  const groups = [
    Array.from({ length: 500 }, (_, i) => `q${i}`),
    Array.from({ length: 400 }, (_, i) => `b${i}`),
    ["failed-only"],
    Array.from({ length: 300 }, (_, i) => `bl${i}`),
  ];
  const ticks = sampleGroupedTicks(groups, 32);
  expect(ticks.length).toBeLessThanOrEqual(32);
  expect(ticks).toContain("failed-only");
  expect(ticks.some((t) => String(t).startsWith("q"))).toBe(true);
});

test("shows live byte progress bar and per-chunk file counts while uploading in chunks", async () => {
  stubApi();
  FakeXMLHttpRequest.onSend = null;
  const { container } = render(<OverviewPanel mode="simple" />);
  const input = container.querySelector('input[type="file"]') as HTMLInputElement;
  const names = Array.from({ length: 10 }, (_, i) => `doc${i}.pdf`);
  const files = names.map((n) => new File([new Uint8Array(1024)], n));
  fireEvent.change(input, { target: { files } });

  const bar = await screen.findByRole("progressbar", { name: "Upload progress" });
  expect(bar).toHaveAttribute("aria-valuenow", "0");
  expect(screen.getByText(/Uploading 0%/)).toBeInTheDocument();

  // 10 files * 1024 B = 10240 B total; chunk 1 has 8 files = 8192 B. 2048 B = 20% overall.
  act(() => {
    FakeXMLHttpRequest.instances[0].progress(2048, 8192);
  });
  expect(bar).toHaveAttribute("aria-valuenow", "20");
  expect(screen.getByText(/Uploading 20%/)).toBeInTheDocument();
  expect(screen.getByText(/2\.0 KiB/)).toBeInTheDocument();
  expect(screen.getByText(/0\/10 files/)).toBeInTheDocument();

  const firstEight = names.slice(0, 8);
  act(() => {
    FakeXMLHttpRequest.instances[0].respond(200, { accepted: firstEight, rejected: [] });
  });
  await screen.findByText(/8\/10 files/);
  expect(FakeXMLHttpRequest.instances).toHaveLength(2);

  act(() => {
    FakeXMLHttpRequest.instances[1].respond(200, { accepted: names.slice(8), rejected: [] });
  });
  await waitFor(() =>
    expect(screen.getByText(/10 file\(s\) queued for ingestion/)).toBeInTheDocument(),
  );
  expect(screen.queryByRole("progressbar", { name: "Upload progress" })).toBeNull();
});

test("Cancel button aborts upload without opening the file picker and keeps accepted chunks", async () => {
  stubApi();
  FakeXMLHttpRequest.onSend = null;
  const inputClick = vi.spyOn(HTMLInputElement.prototype, "click");
  const { container } = render(<OverviewPanel mode="simple" />);
  const input = container.querySelector('input[type="file"]') as HTMLInputElement;
  const names = Array.from({ length: 9 }, (_, i) => `f${i}.pdf`);
  const files = names.map((n) => new File([new Uint8Array(100)], n));
  fireEvent.change(input, { target: { files } });

  // Chunk 1 (8 files) completes and gets queued; chunk 2 (1 file) is in flight when canceled.
  await screen.findByRole("progressbar", { name: "Upload progress" });
  act(() => {
    FakeXMLHttpRequest.instances[0].respond(200, { accepted: names.slice(0, 8), rejected: [] });
  });
  await waitFor(() => expect(FakeXMLHttpRequest.instances).toHaveLength(2));

  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

  expect(inputClick).not.toHaveBeenCalled();
  expect(FakeXMLHttpRequest.instances[1].aborted).toBe(true);
  await screen.findByText(/Upload canceled — 8 file\(s\) queued/);
  expect(screen.queryByRole("progressbar", { name: "Upload progress" })).toBeNull();
  expect(screen.getByRole("button", { name: "+ Upload documents" })).toBeEnabled();
  await waitFor(() =>
    expect(screen.getByText("8 files waiting to be scheduled")).toBeInTheDocument(),
  );});

test("Failed and Needs attention tiles and pipeline rows invoke onShowDocumentsFilter", async () => {
  stubApi({ stats: { ...EMPTY_STATS, documents_failed: 3, documents_pending_features: 4 } });
  const onShowDocumentsFilter = vi.fn();
  render(<OverviewPanel mode="advanced" onShowDocumentsFilter={onShowDocumentsFilter} />);

  const failedTile = await screen.findByRole("button", { name: /Failed: 3/ });
  fireEvent.click(failedTile);
  expect(onShowDocumentsFilter).toHaveBeenLastCalledWith({ statuses: ["failed"] });

  fireEvent.click(screen.getByRole("button", { name: /Needs attention: 4/ }));
  expect(onShowDocumentsFilter).toHaveBeenLastCalledWith({ needsAttention: true });

  fireEvent.click(screen.getByRole("button", { name: "Filter documents: Failed (docs)" }));
  expect(onShowDocumentsFilter).toHaveBeenLastCalledWith({ statuses: ["failed"] });

  fireEvent.click(screen.getByRole("button", { name: "Filter documents: Needs attention" }));
  expect(onShowDocumentsFilter).toHaveBeenLastCalledWith({ needsAttention: true });
});

test("Simple deep links: big count opens all, warning opens filtered; status row is non-interactive (#1077)", async () => {
  const onShowDocumentsFilter = vi.fn();
  stubApi({
    stats: { ...EMPTY_STATS, documents: 10, entities: 20, documents_failed: 0, documents_pending_features: 0, documents_processing_features: 4 },
  });
  render(<OverviewPanel mode="simple" onShowDocumentsFilter={onShowDocumentsFilter} />);
  await waitFor(() => expect(screen.getByText("10")).toBeInTheDocument());
  expect(screen.queryByRole("button", { name: /need attention/ })).not.toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: /All documents: 10/ }));
  expect(onShowDocumentsFilter).toHaveBeenLastCalledWith({});

  onShowDocumentsFilter.mockClear();
  const statusEl = document.querySelector(".ov-p1-status");
  expect(statusEl).not.toBeNull();
  expect(statusEl!.tagName).toBe("DIV");
  expect(statusEl!.querySelector(".ov-chev")).toBeNull();
  expect(screen.queryByRole("button", { name: /open processing documents/ })).toBeNull();
  fireEvent.click(statusEl!);
  expect(onShowDocumentsFilter).not.toHaveBeenCalled();

  stubApi({ stats: { ...EMPTY_STATS, documents: 10, documents_failed: 2, documents_pending_features: 5, documents_processing_features: 4 } });
  fireEvent.keyDown(window, { key: "r" });
  const warnBtn = await screen.findByRole("button", { name: /need attention — open filtered documents/ });
  fireEvent.click(warnBtn);
  expect(onShowDocumentsFilter).toHaveBeenLastCalledWith({ needsAttention: true });

  stubApi({ stats: { ...EMPTY_STATS, documents: 10, documents_failed: 2, documents_pending_features: 0, documents_processing_features: 0 } });
  fireEvent.keyDown(window, { key: "r" });
  await waitFor(() => expect(screen.getByRole("button", { name: /2 failed — open filtered documents/ })).toBeInTheDocument());
  fireEvent.click(screen.getByRole("button", { name: /2 failed — open filtered documents/ }));
  expect(onShowDocumentsFilter).toHaveBeenLastCalledWith({ statuses: ["failed"] });
});

test("Option B: cached snapshot shows immediately with top bar + dim and clears on /stats alone (#1043)", async () => {
  sessionStorage.setItem(
    "doktok.ov.stats.default",
    JSON.stringify({
      stats: { ...EMPTY_STATS, documents: 777, entities: 50 },
      updatedAt: Date.now() - 45_000,
    }),
  );
  let resolveStats!: (r: Response) => void;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/stats")) {
        return new Promise<Response>((res) => {
          resolveStats = res;
        });
      }
      if (url.includes("/api/v1/features/inflight")) {
        return new Promise<Response>(() => {}); // slow inflight never returns during test
      }
      return new Response(JSON.stringify([]), { status: 200 });
    }),
  );
  const busySpy = vi.fn();
  const { container } = render(<OverviewPanel mode="simple" onStatsRefreshChange={busySpy} />);

  // Cached numbers visible synchronously on first render:
  expect(container.querySelector(".ov-big-num")).toHaveTextContent("777");
  expect(container.querySelector(".ov-values-dim")).not.toBeNull();
  expect(busySpy).toHaveBeenLastCalledWith(true);
  expect(screen.queryByTestId("overview-update-progress")).toBeNull();
  expect(screen.queryByText(/Updating in background/)).toBeNull();

  await act(async () => {
    resolveStats(
      new Response(JSON.stringify({ ...EMPTY_STATS, documents: 888, entities: 60 }), { status: 200 }),
    );
    await Promise.resolve();
  });
  await waitFor(() => expect(container.querySelector(".ov-values-dim")).toBeNull());
  expect(busySpy).toHaveBeenLastCalledWith(false);
  expect(container.querySelector(".ov-big-num")).toHaveTextContent("888");
  expect(screen.queryByText(/Live · updated/)).toBeNull();
});

test("Non-overlapping stats polling skips refresh while /stats is still in flight (#1043)", async () => {
  let statsCalls = 0;
  stubFakeXhr();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/stats")) {
        statsCalls += 1;
        return new Promise<Response>(() => {});
      }
      return new Response(JSON.stringify([]), { status: 200 });
    }),
  );
  render(<OverviewPanel mode="simple" />);
  await waitFor(() => expect(statsCalls).toBe(1));
  fireEvent.keyDown(window, { key: "r" });
  fireEvent.keyDown(window, { key: "r" });
  expect(statsCalls).toBe(1);
});

test("Offline /stats failure keeps cached values and warning until next success (#1043)", async () => {
  sessionStorage.setItem(
    "doktok.ov.stats.default",
    JSON.stringify({
      stats: { ...EMPTY_STATS, documents: 555 },
      updatedAt: Date.now() - 60_000,
    }),
  );
  let failStats = true;
  stubFakeXhr();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/stats")) {
        if (failStats) return Promise.reject(new Error("network down"));
        return new Response(JSON.stringify({ ...EMPTY_STATS, documents: 999 }), { status: 200 });
      }
      return new Response(JSON.stringify([]), { status: 200 });
    }),
  );
  const { container } = render(<OverviewPanel mode="simple" />);
  expect(container.querySelector(".ov-big-num")).toHaveTextContent("555");
  await screen.findByText(/Offline — values from/);
  expect(container.querySelector(".ov-values-dim")).toBeNull();
  expect(container.querySelector(".ov-big-num")).toHaveTextContent("555");

  failStats = false;
  fireEvent.keyDown(window, { key: "r" });
  await waitFor(() => expect(container.querySelector(".ov-big-num")).toHaveTextContent("999"));
  expect(screen.queryByText(/Offline — values from/)).not.toBeInTheDocument();
  expect(screen.queryByTestId("overview-update-progress")).toBeNull();
  expect(container.querySelector(".ph-track")).toBeNull();
  expect(screen.queryByRole("button", { name: "Refresh" })).toBeNull();
});

test("Overview ignores keyboard shortcuts when inactive (#1043)", () => {
  stubApi();
  const clickSpy = vi.spyOn(HTMLInputElement.prototype, "click").mockImplementation(() => {});
  render(<OverviewPanel mode="simple" active={false} />);
  fireEvent.keyDown(window, { key: "u" });
  expect(clickSpy).not.toHaveBeenCalled();
});


test("Overview Simple Option A: Chat, Favorites, Search & History tiles call their handlers (#1077, #1079, #1101, #1203)", async () => {
  const onShowDocumentsFilter = vi.fn();
  const onOpenChat = vi.fn();
  const onOpenFavorites = vi.fn();
  const onOpenSearch = vi.fn();
  const onOpenHistory = vi.fn();
  stubApi();
  const { container } = render(
    <OverviewPanel
      mode="simple"
      onShowDocumentsFilter={onShowDocumentsFilter}
      onOpenChat={onOpenChat}
      onOpenFavorites={onOpenFavorites}
      onOpenSearch={onOpenSearch}
      onOpenHistory={onOpenHistory}
    />,
  );
  const group = await screen.findByRole("group", { name: "Quick tiles" });
  const btns = within(group).getAllByRole("button");
  expect(btns.map((b) => b.textContent)).toEqual(["Search", "Chat", "Favorites", "History"]);
  const beforeHash = window.location.hash;
  fireEvent.click(btns[0]);
  expect(onOpenSearch).toHaveBeenCalledTimes(1);
  expect(onOpenHistory).not.toHaveBeenCalled();
  fireEvent.click(btns[3]);
  expect(onOpenHistory).toHaveBeenCalledTimes(1);
  expect(onOpenChat).not.toHaveBeenCalled();
  fireEvent.click(btns[2]);
  expect(onOpenFavorites).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("dialog", { name: "Favorites" })).toBeNull();
  expect(onOpenChat).not.toHaveBeenCalled();
  fireEvent.click(btns[1]);
  expect(onOpenChat).toHaveBeenCalledTimes(1);
  expect(onShowDocumentsFilter).not.toHaveBeenCalled();
  expect(window.location.hash).toBe(beforeHash);
  expect(screen.queryByRole("button", { name: "Refresh" })).toBeNull();
  expect(container.querySelector(".ov-refresh-mini")).toBeNull();
  expect(container.querySelector(".ov-meta-row")).toBeNull();
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

test("overlapping loads apply only the latest response and keep partial results on leg failure", async () => {
  stubFakeXhr();
  type Leg = "audit" | "categories" | "jobs" | "inflight";
  const pending: Record<Leg, Array<ReturnType<typeof deferred<Response>>>> = {
    audit: [],
    categories: [],
    jobs: [],
    inflight: [],
  };
  const legFor = (url: string): Leg | null => {
    if (url.includes("/api/v1/audit")) return "audit";
    if (url.includes("/api/v1/categories")) return "categories";
    if (url.includes("/api/v1/ingestion/jobs")) return "jobs";
    if (url.includes("/api/v1/features/inflight")) return "inflight";
    return null;
  };
  vi.stubGlobal(
    "fetch",
    vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/stats")) {
        return Promise.resolve(new Response(JSON.stringify(EMPTY_STATS), { status: 200 }));
      }
      const leg = legFor(url);
      if (!leg) return Promise.resolve(new Response("[]", { status: 200 }));
      const d = deferred<Response>();
      pending[leg].push(d);
      return d.promise;
    }),
  );

  const job = (id: string, name: string) => ({
    id,
    source_path: `/i/${name}`,
    status: "processing",
    document_id: null,
    started_at: null,
  });
  const ev = (id: string, filename: string) => ({
    id,
    event_type: "document.activated",
    actor: "worker",
    document_id: `doc-${id}`,
    job_id: null,
    timestamp: "2026-06-10T00:00:00Z",
    metadata: {},
    doc_filename: filename,
  });

  render(<OverviewPanel mode="advanced" />);
  await waitFor(() => expect(pending.jobs).toHaveLength(1));

  fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
  await waitFor(() => expect(pending.jobs).toHaveLength(2));

  // Newer load (round index 1) resolves first.
  await act(async () => {
    pending.jobs[1].resolve(new Response(JSON.stringify([job("j2", "fresh.pdf")]), { status: 200 }));
    pending.audit[1].resolve(new Response(JSON.stringify([ev("e2", "fresh-event.pdf")]), { status: 200 }));
    pending.categories[1].resolve(new Response(JSON.stringify([{ name: "FreshCat", document_count: 2 }]), { status: 200 }));
    pending.inflight[1].resolve(new Response("[]", { status: 200 }));
  });
  await waitFor(() => expect(screen.getByText("fresh.pdf")).toBeInTheDocument());
  expect(screen.getByText("fresh-event.pdf")).toBeInTheDocument();

  // Older load (round index 0) resolves after -> must be ignored completely.
  await act(async () => {
    pending.jobs[0].resolve(new Response(JSON.stringify([job("j1", "stale.pdf")]), { status: 200 }));
    pending.audit[0].resolve(new Response(JSON.stringify([ev("e1", "stale-event.pdf")]), { status: 200 }));
    pending.categories[0].resolve(new Response(JSON.stringify([]), { status: 200 }));
    pending.inflight[0].resolve(new Response("[]", { status: 200 }));
  });
  expect(screen.queryByText("stale.pdf")).toBeNull();
  expect(screen.queryByText("stale-event.pdf")).toBeNull();
  expect(screen.getByText("fresh.pdf")).toBeInTheDocument();
  expect(screen.getByText("fresh-event.pdf")).toBeInTheDocument();

  // Round 3: jobs leg rejects -> prior jobs stay visible while other legs update.
  fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
  await waitFor(() => expect(pending.jobs).toHaveLength(3));
  await act(async () => {
    pending.jobs[2].reject(new Error("jobs boom"));
    pending.audit[2].resolve(new Response(JSON.stringify([ev("e3", "third-event.pdf")]), { status: 200 }));
    pending.categories[2].resolve(new Response(JSON.stringify([]), { status: 200 }));
    pending.inflight[2].resolve(new Response("[]", { status: 200 }));
  });
  await waitFor(() => expect(screen.getByText("third-event.pdf")).toBeInTheDocument());
  expect(screen.getByText("fresh.pdf")).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("jobs boom");
});
