import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import App from "./App";
import { _resetResolutionScheduleForTests } from "./resolutionSchedule";
import type { HealthStatus } from "./api";

afterEach(() => {
  _resetResolutionScheduleForTests();
  sessionStorage.clear();
  vi.restoreAllMocks();
  window.location.hash = ""; // reset the routing hash so deep-link tests don't bleed
});

const HEALTH: HealthStatus = {
  status: "ok",
  service: "doktok-ng-backend",
  version: "0.0.0",
  environment: "test",
};

function mockRoutes() {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/resolution/status")) {
        return new Response(JSON.stringify({
          running: false, run_phase: null, run_progress: 0, run_started_at: null,
          next_run_at: new Date(Date.now() + 45000).toISOString(),
          server_time: new Date().toISOString(), interval_seconds: 60, guard_active: false,
          last_duration_ms: null, last_finished_at: null, last_scheduled_finished_at: null,
          last_merged_groups: 0, last_merged_aliases: 0, last_trigger: null, last_error: null, enabled: true,
        }), { status: 200 });
      }
      if (url.includes("/api/v1/stats")) {
        return new Response(JSON.stringify({ documents: 0, jobs: {}, entities: 0 }), {
          status: 200,
        });
      }
      if (url.includes("/api/v1/entities/stats")) {
        return new Response(JSON.stringify({ entity_count: 0, edge_count: 0, by_type: [] }), { status: 200 });
      }
      if (url.includes("/health")) {
        return new Response(JSON.stringify(HEALTH), { status: 200 });
      }
      if (url.includes("/api/v1/documents")) {
        return new Response(JSON.stringify({ items: [], total: 0, next_cursor: null }), {
          status: 200,
        });
      }
      if (url.includes("/api/v1/chat/memories")) {
        return new Response(JSON.stringify({ items: [], total: 0 }), { status: 200 });
      }
      const purpose = { provider: "ollama", model: "qwen3.6:27b", num_ctx: 8192, reasoning: "off" };
      if (url.endsWith("/settings/ai/catalog")) {
        return new Response(JSON.stringify({
          pipeline: [], rag: [], ner: [], keg: [], quick: [], rerank: [], reasoning_levels: ["off"],
        }), { status: 200 });
      }
      if (url.endsWith("/settings/ai/test-openai") || url.endsWith("/settings/ai/test-ollama")) {
        return new Response(JSON.stringify({ ok: true, detail: "ok", model_present: true }), { status: 200 });
      }
      if (url.endsWith("/settings/ai") && (init?.method ?? "GET") === "GET") {
        return new Response(JSON.stringify({
          pipeline: purpose, rag: purpose, quick: purpose, ner: purpose, keg: purpose, rerank: purpose,
          embedding: { ollama_base_url: null }, embedding_model: "qwen3-embedding:0.6b",
        }), { status: 200 });
      }
      if (url.endsWith("/settings/ocr/recommendation")) {
        return new Response(JSON.stringify({ engine: "rapidocr", concurrency: 2, reason: "CPU" }), { status: 200 });
      }
      if (url.endsWith("/settings/ocr")) {
        return new Response(JSON.stringify({ ocr_concurrency: 2 }), { status: 200 });
      }
      if (url.includes("/settings/drp/history")) {
        return new Response(JSON.stringify({ source_available: true, integrity_ok: true, truncated: false, total_returned: 0, events: [] }), { status: 200 });
      }
      if (url.includes("/settings/drp/restore-points")) {
        return new Response(JSON.stringify({ source_available: true, local: [], azure: [] }), { status: 200 });
      }
      if (url.endsWith("/settings/drp")) {
        return new Response(JSON.stringify({
          read_only: true,
          status: {
            files: { state: "ok" }, pg: { state: "ok" }, offsite: { state: "ok" }, drill: { state: "unknown" },
            status_source_available: true, maintenance: false,
          },
          config: { rpo_files_seconds: 14400, rpo_pg_seconds: 14400, rpo_offsite_seconds: 86400, rto_seconds: 14400 },
        }), { status: 200 });
      }
      // jobs / audit / search / entities
      return new Response(JSON.stringify([]), { status: 200 });
    }),
  );
}

test("renders the DokTok NG shell with the Overview landing", async () => {
  mockRoutes();
  render(<App />);
  expect(screen.getByRole("heading", { level: 1, name: "DokTok NG" })).toBeInTheDocument();
  await waitFor(() =>
    expect(screen.getByRole("heading", { name: "Overview" })).toBeInTheDocument(),
  );
});

test("main-menu sections are real links so the browser can open them in a new tab", async () => {
  mockRoutes();
  render(<App />);
  // Each tab is an <a href="#/section"> (not a button), which is what enables the browser's
  // "Open in new tab" context menu, cmd/middle-click, and deep-linking.
  for (const [name, hash] of [
    ["Overview", "#/overview"],
    ["Documents", "#/documents"],
    ["Knowledge Graph", "#/graph"],
    ["Memory", "#/memory"],
    ["Insights", "#/insights"],
    ["Chat", "#/chat"],
    ["Activity", "#/activity"],
    ["Admin", "#/admin"],
  ] as const) {
    const link = screen.getByRole("tab", { name });
    expect(link.tagName).toBe("A");
    expect(link).toHaveAttribute("href", hash);
  }
  expect(screen.queryByRole("tab", { name: "Settings" })).toBeNull();
});

test("legacy #/settings redirects to Admin Model Stack", async () => {
  mockRoutes();
  window.location.hash = "#/settings";
  render(<App />);
  await waitFor(() => expect(window.location.hash).toBe("#/admin/model-stack"));
  expect(await screen.findByText("System, keys & policy")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Model Stack/ })).toHaveAttribute("aria-current", "page");
});

test("legacy #/settings redirects to Model Stack when AdminShell is already mounted", async () => {
  mockRoutes();
  window.location.hash = "#/admin/drp";
  render(<App />);
  await screen.findByTestId("drp-panel");
  window.location.hash = "#/settings";
  await waitFor(() => expect(window.location.hash).toBe("#/admin/model-stack"));
  expect(await screen.findByText("System, keys & policy")).toBeInTheDocument();
});

test("opens directly on the section named in the URL hash (a fresh tab)", async () => {
  mockRoutes();
  window.location.hash = "#/documents"; // as if the tab was opened straight to this link
  render(<App />);
  await waitFor(() =>
    expect(screen.getByRole("tab", { name: "Documents" })).toHaveAttribute("aria-selected", "true"),
  );
  expect(screen.getByRole("tab", { name: "Overview" })).toHaveAttribute("aria-selected", "false");
});

test("Documents deep links resolve the tab and pass mode without remounting the panel", async () => {
  mockRoutes();
  localStorage.setItem("doktok-ui-mode", '"simple"');
  window.location.hash = "#/documents?view=thumbnails&status=failed";
  render(<App />);

  const panel = await screen.findByRole("region", { name: "Documents" });
  expect(screen.getByRole("tab", { name: "Documents" })).toHaveAttribute("aria-selected", "true");
  expect(panel).toHaveAttribute("data-mode", "simple");
  expect(screen.getByRole("button", { name: "Layout" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Filters (1)" }));
  expect(screen.getByRole("checkbox", { name: "Failed" })).toBeChecked();
  fireEvent.click(screen.getByRole("button", { name: /Show .* documents/ }));
  const search = screen.getByLabelText("Search documents");
  fireEvent.change(search, { target: { value: "keep this query" } });

  fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
  expect(panel).toHaveAttribute("data-mode", "advanced");
  expect(screen.getByLabelText("Search documents")).toBe(search);
  expect(search).toHaveValue("keep this query");

  fireEvent.click(screen.getByRole("button", { name: "Simple" }));
  expect(panel).toHaveAttribute("data-mode", "simple");
  expect(screen.getByLabelText("Search documents")).toBe(search);
  expect(search).toHaveValue("keep this query");
});

test("Back and Forward restore committed Documents ordering without URL write-back loops", async () => {
  localStorage.clear();
  mockRoutes();
  window.history.replaceState(null, "", "#/documents?order=title-asc");
  const replace = vi.spyOn(window.history, "replaceState");
  render(<App />);

  const openSortBand = async () => {
    const btn = await screen.findByRole("button", { name: "Sort" });
    if (btn.getAttribute("aria-expanded") !== "true") fireEvent.click(btn);
  };
  const openSortAndPick = async (labelRe: RegExp) => {
    await openSortBand();
    const group = await screen.findByRole("group", { name: "Sort options" });
    fireEvent.click(within(group).getByRole("button", { name: labelRe }));
  };
  const expectActiveSort = async (name: string) => {
    await openSortBand();
    const group = await screen.findByRole("group", { name: "Sort options" });
    expect(within(group).getByRole("button", { name })).toHaveAttribute("aria-pressed", "true");
  };
  await expectActiveSort("Title A–Z");

  await openSortAndPick(/Category Z–A/);
  await waitFor(() =>
    expect(new URLSearchParams(window.location.hash.split("?")[1]).get("order")).toBe("category-desc"),
  );
  const committedWrites = replace.mock.calls.length;
  fireEvent.click(screen.getByRole("tab", { name: "Chat" }));
  await waitFor(() => expect(screen.getByRole("tab", { name: "Chat" })).toHaveAttribute("aria-selected", "true"));
  window.location.hash = "#/documents?order=oldest";
  await expectActiveSort("Oldest");

  window.history.back();
  await waitFor(() => expect(screen.getByRole("tab", { name: "Chat" })).toHaveAttribute("aria-selected", "true"));
  window.history.back();
  await expectActiveSort("Category Z–A");
  expect(replace).toHaveBeenCalledTimes(committedWrites);

  window.history.forward();
  await waitFor(() => expect(screen.getByRole("tab", { name: "Chat" })).toHaveAttribute("aria-selected", "true"));
  window.history.forward();
  await expectActiveSort("Oldest");
  expect(replace).toHaveBeenCalledTimes(committedWrites);
});

test("the fixed status bar shows backend health (no Status tab)", async () => {
  mockRoutes();
  render(<App />);
  // The status bar is always visible at the bottom - no tab to click.
  expect(screen.queryByRole("button", { name: "Status" })).not.toBeInTheDocument();
  await waitFor(() => expect(screen.getByText(/doktok-ng-backend/)).toBeInTheDocument());
});

test("keeps the chat conversation when opening a cited document and going back", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/chat/stream")) {
        const frames = [
          `data: ${JSON.stringify({ type: "meta", rewritten_query: null })}\n\n`,
          `data: ${JSON.stringify({ type: "token", delta: "The total is 42 [1]." })}\n\n`,
          `data: ${JSON.stringify({
            type: "sources",
            citations: [
              { index: 1, document_id: "d1", chunk_id: "c1", original_filename: "inv.pdf", snippet: "total 42" },
            ],
          })}\n\n`,
          `data: ${JSON.stringify({ type: "done", grounded: true })}\n\n`,
        ];
        const stream = new ReadableStream({
          start(controller) {
            const enc = new TextEncoder();
            for (const f of frames) controller.enqueue(enc.encode(f));
            controller.close();
          },
        });
        return new Response(stream, {
          status: 200,
          headers: { "Content-Type": "text/event-stream" },
        });
      }
      if (url.includes("/api/v1/documents/d1/detail")) {
        return new Response(
          JSON.stringify({
            document: {
              id: "d1", original_filename: "inv.pdf", detected_mime: "text/plain",
              title: "inv", status: "active", created_at: "2026-06-10T00:00:00Z", metadata: {},
            },
            features: [], categories: [],
            entities: { total: 0, by_type: [], top: [] },
            content: { length: 0, excerpt: "" },
            recent_activity: [],
          }),
          { status: 200 },
        );
      }
      if (url.includes("/health")) return new Response(JSON.stringify(HEALTH), { status: 200 });
      if (url.includes("/api/v1/stats"))
        return new Response(JSON.stringify({ documents: 0, jobs: {}, entities: 0 }), { status: 200 });
      return new Response(JSON.stringify([]), { status: 200 });
    }),
  );

  render(<App />);
  await userEvent.click(screen.getByRole("tab", { name: "Chat" }));
  await userEvent.type(screen.getByLabelText("Question"), "what is the total?");
  await userEvent.click(screen.getByRole("button", { name: "Ask" }));
  await waitFor(() => expect(screen.getByText(/The total is 42/)).toBeInTheDocument());

  // Click the inline [1] citation to open the document in the in-chat right rail, then close it.
  await userEvent.click(screen.getByTitle("Open source [1]"));
  await waitFor(() => expect(screen.getByText(/Back to documents/)).toBeInTheDocument());
  await userEvent.click(screen.getByText(/Back to documents/));

  // The conversation survived opening the document (the rail is in-chat; chat never unmounts).
  expect(screen.getByText(/The total is 42/)).toBeInTheDocument();
});

test("opening and closing DocumentDetail preserves every loaded Documents page", async () => {
  localStorage.clear();
  localStorage.setItem("doktok-ui-mode", '"advanced"');
  window.history.replaceState(null, "", "#/documents");
  localStorage.setItem("doktok.docs.ui", JSON.stringify({ version: 2, view: "list" }));
  const docs = Array.from({ length: 60 }, (_, index) => ({
    id: `d${index}`,
    original_filename: `d${index}.pdf`,
    detected_mime: "application/pdf",
    title: null,
    status: "active",
    created_at: "2026-06-10T00:00:00Z",
    metadata: {},
  }));
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url === "/api/v1/documents/d0/detail") {
      return new Response(JSON.stringify({
        document: docs[0],
        features: [],
        categories: [],
        entities: { total: 0, by_type: [], top: [] },
        content: { length: 0, excerpt: "" },
        recent_activity: [],
      }), { status: 200 });
    }
    if (url === "/api/v1/documents/d0/relations") {
      return new Response(JSON.stringify({ entities: [], relations: [] }), { status: 200 });
    }
    if (url.startsWith("/api/v1/documents?")) {
      const cursor = Number(new URL(url, "http://x").searchParams.get("cursor") ?? "0");
      return new Response(JSON.stringify({
        items: docs.slice(cursor, cursor + 50),
        total: docs.length,
        next_cursor: cursor + 50 < docs.length ? String(cursor + 50) : null,
      }), { status: 200 });
    }
    if (url.includes("/health")) return new Response(JSON.stringify(HEALTH), { status: 200 });
    if (url.includes("/api/v1/stats")) {
      return new Response(JSON.stringify({ documents: 0, jobs: {}, entities: 0 }), { status: 200 });
    }
    return new Response("[]", { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<App />);

  await screen.findByText("Showing 50 of 60 documents");
  fireEvent.click(screen.getByRole("button", { name: "Load more" }));
  await screen.findByText("Showing 60 of 60 documents");
  const listCalls = fetchMock.mock.calls.filter(([input]) => String(input).startsWith("/api/v1/documents?")).length;

  // Document name click opens the document view directly (#1016).
  fireEvent.click(screen.getByRole("button", { name: "d0.pdf" }));
  await screen.findByRole("heading", { name: /d0\.pdf/ });
  fireEvent.click(await screen.findByRole("button", { name: /Back to documents/ }));

  await waitFor(() => expect(screen.getByText("Showing 60 of 60 documents")).toBeVisible());
  expect(screen.getByText("d59.pdf")).toBeVisible();
  expect(fetchMock.mock.calls.filter(([input]) => String(input).startsWith("/api/v1/documents?"))).toHaveLength(listCalls);
});

test("a resized Documents column survives navigating to Chat and back (#522)", async () => {
  localStorage.clear();
  localStorage.setItem("doktok-ui-mode", '"advanced"');
  localStorage.setItem("doktok.docs.ui", JSON.stringify({ version: 2, view: "list" }));
  const DOC = {
    id: "d1",
    original_filename: "report.pdf",
    detected_mime: "application/pdf",
    title: null,
    status: "active",
    created_at: "2026-06-10T00:00:00Z",
    metadata: {},
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/stats")) {
        return new Response(JSON.stringify({ documents: 0, jobs: {}, entities: 0 }), {
          status: 200,
        });
      }
      if (url.includes("/health")) return new Response(JSON.stringify(HEALTH), { status: 200 });
      if (url.includes("/api/v1/documents")) {
        return new Response(JSON.stringify({ items: [DOC], total: 1, next_cursor: null }), {
          status: 200,
        });
      }
      return new Response(JSON.stringify([]), { status: 200 });
    }),
  );
  render(<App />);
  window.location.hash = "#/documents";
  fireEvent.click(await screen.findByRole("button", { name: "Columns" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Processing" }));
  const procHeader = await screen.findByRole("columnheader", { name: /Processing/ });
  const before = procHeader.style.width;
  const resizer = within(procHeader).getByRole("separator");
  fireEvent.mouseDown(resizer, { clientX: 500 });
  fireEvent.mouseMove(document, { clientX: 620 });
  fireEvent.mouseUp(document);
  const widened = procHeader.style.width;
  expect(widened).not.toBe(before);

  window.location.hash = "#/chat";
  await waitFor(() =>
    expect(screen.getByRole("tab", { name: "Chat" })).toHaveAttribute("aria-selected", "true"),
  );
  window.location.hash = "#/documents";
  const remounted = await screen.findByRole("columnheader", { name: /Processing/ });
  expect(remounted.style.width).toBe(widened);
});

test("the header mode toggle switches Simple/Advanced and persists the choice (#848)", async () => {
  mockRoutes();
  localStorage.removeItem("doktok-ui-mode");
  const { container } = render(<App />);
  await waitFor(() =>
    expect(screen.getByRole("heading", { name: "Overview" })).toBeInTheDocument(),
  );
  const shell = container.querySelector(".app-shell")!;
  expect(shell.getAttribute("data-mode")).toBe("simple"); // default
  fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
  expect(shell.getAttribute("data-mode")).toBe("advanced");
  expect(localStorage.getItem("doktok-ui-mode")).toBe('"advanced"');
  fireEvent.click(screen.getByRole("button", { name: "Simple" }));
  expect(shell.getAttribute("data-mode")).toBe("simple");
  expect(localStorage.getItem("doktok-ui-mode")).toBe('"simple"');
});

test("the header mode toggle changes Chat controls without remounting the panel", async () => {
  mockRoutes();
  window.location.hash = "#/chat";
  localStorage.setItem("doktok-ui-mode", '"simple"');
  render(<App />);

  await waitFor(() => expect(screen.getByLabelText("Question")).toBeInTheDocument());
  expect(screen.queryByRole("group", { name: "Chat level" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Activity panel" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Advanced" }));
  expect(screen.getByRole("group", { name: "Chat level" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Activity panel" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Simple" }));
  expect(screen.queryByRole("group", { name: "Chat level" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Activity panel" })).not.toBeInTheDocument();
});


function mockPhoneViewport(phone: boolean) {
  vi.spyOn(window, "matchMedia").mockImplementation((query: string) => ({
    matches: phone && query === "(max-width: 640px)",
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  }) as MediaQueryList);
}

test("phone shell renders slim header + bottom tab bar instead of tablist and navigates via More sheet", async () => {
  mockPhoneViewport(true);
  mockRoutes();
  render(<App />);

  const bottomNav = await screen.findByRole("navigation", { name: "Mobile sections" });
  expect(within(bottomNav).getByRole("link", { name: "Documents" })).toHaveAttribute("href", "#/documents");
  expect(within(bottomNav).getByRole("link", { name: "Chat" })).toHaveAttribute("href", "#/chat");
  expect(within(bottomNav).queryByRole("link", { name: "Activity" })).toBeNull();
  expect(screen.queryByRole("tablist")).toBeNull();
  expect(screen.getByRole("button", { name: "Simple" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Advanced" })).toBeInTheDocument();
  expect(screen.getByRole("switch", { name: "Dark mode" })).toBeInTheDocument();

  // Open More sheet -> close via close button first (native modal background is inert).
  fireEvent.click(screen.getByRole("button", { name: "More sections" }));
  expect(document.querySelector("dialog.mobile-more-sheet")).not.toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Close sections menu" }));
  await waitFor(() => expect(document.querySelector("dialog.mobile-more-sheet")).toBeNull());

  // Reopen and navigate to Insights via the sheet link.
  fireEvent.click(screen.getByRole("button", { name: "More sections" }));
  fireEvent.click(document.querySelector('.mobile-more-sheet a[href="#/insights"]') as HTMLElement);
  await waitFor(() => expect(window.location.hash).toContain("insights"));
  await waitFor(() => expect(document.querySelector("dialog.mobile-more-sheet")).toBeNull());
  expect(screen.getByRole("button", { name: "More sections" }).className).toContain("active");
});

test("desktop shell keeps tablist and renders no bottom nav", async () => {
  mockPhoneViewport(false);
  mockRoutes();
  render(<App />);
  await screen.findByRole("tablist", { name: "Sections" });
  expect(document.querySelector(".app-bottom-nav")).toBeNull();
});

test("Overview Failed tile jumps to Documents with only status=failed (clears stale prefs)", async () => {
  localStorage.clear();
  localStorage.setItem("doktok-ui-mode", '"advanced"');
  localStorage.setItem(
    "doktok.docs.ui",
    JSON.stringify({ version: 2, view: "list", query: "stale", statuses: ["active"], categories: ["Finance"], needsAttention: false, tags: [], tagMatch: "all", sort: "acquired", dir: "desc" }),
  );
  mockRoutes();
  const fetchMock = vi.mocked(fetch);
  window.location.hash = "#/overview";
  render(<App />);

  fireEvent.click(await screen.findByRole("button", { name: /Failed: \d+/ }));
  await waitFor(() => expect(window.location.hash).toBe("#/documents"));
  await waitFor(() => {
    const urls = fetchMock.mock.calls.map((c) => String(c[0])).filter((u) => u.includes("/api/v1/documents?"));
    expect(urls.some((u) => {
      const p = new URL(u, "http://localhost").searchParams;
      return p.getAll("status").includes("failed") && !p.has("q") && p.getAll("category").length === 0 && p.get("needs_attention") !== "true";
    })).toBe(true);
  });
});

test("Overview Needs attention tile jumps to Documents with needs_attention=true", async () => {
  localStorage.clear();
  localStorage.setItem("doktok-ui-mode", '"advanced"');
  mockRoutes();
  const fetchMock = vi.mocked(fetch);
  window.location.hash = "#/overview";
  render(<App />);

  fireEvent.click(await screen.findByRole("button", { name: /Needs attention: \d+/ }));
  await waitFor(() => expect(window.location.hash).toBe("#/documents"));
  await waitFor(() => {
    const urls = fetchMock.mock.calls.map((c) => String(c[0])).filter((u) => u.includes("/api/v1/documents?"));
    expect(urls.some((u) => {
      const p = new URL(u, "http://localhost").searchParams;
      return p.get("needs_attention") === "true" && p.getAll("status").length === 0;
    })).toBe(true);
  });
});

test("Simple Overview P1 status line jumps to Documents with status=processing (#1033)", async () => {
  localStorage.clear();
  localStorage.setItem("doktok-ui-mode", '"simple"');
  mockRoutes();
  const fetchMock = vi.mocked(fetch);
  const base = fetchMock.getMockImplementation()!;
  fetchMock.mockImplementation(async (input, init) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.includes("/api/v1/stats")) {
      return new Response(
        JSON.stringify({
          documents: 50,
          jobs: {},
          entities: 10,
          pending_ingest: 0,
          documents_pending_features: 0,
          documents_processing_features: 3,
        }),
        { status: 200 },
      );
    }
    return base(input, init);
  });
  window.location.hash = "#/overview";
  render(<App />);

  // Processing status row is plain status info (not a button, no navigation, #1077).
  await screen.findByText("Processing 3 files");
  expect(screen.queryByRole("button", { name: /Processing 3 files/ })).toBeNull();
  fireEvent.click(screen.getByText("Processing 3 files"));
  expect(window.location.hash).toBe("#/overview");

  // Big document count still opens Documents.
  fireEvent.click(await screen.findByRole("button", { name: /All documents: 50/ }));
  await waitFor(() => expect(window.location.hash).toBe("#/documents"));
});

test("Overview stays mounted (hidden) across tab switches with values preserved (#1043)", async () => {
  localStorage.clear();
  sessionStorage.clear();
  localStorage.setItem("doktok-ui-mode", '"simple"');
  mockRoutes();
  const fetchMock = vi.mocked(fetch);
  const base = fetchMock.getMockImplementation()!;
  fetchMock.mockImplementation(async (input, init) => {
    const url = String(input);
    if (url.includes("/api/v1/stats")) {
      return new Response(
        JSON.stringify({
          documents: 42,
          jobs: {},
          entities: 9,
          pending_ingest: 0,
          documents_pending_features: 0,
          documents_processing_features: 0,
        }),
        { status: 200 },
      );
    }
    return base(input, init);
  });
  window.location.hash = "#/overview";
  const { container } = render(<App />);
  await waitFor(() => expect(container.querySelector(".ov-big-num")).toHaveTextContent("42"));

  fireEvent.click(screen.getByRole("tab", { name: "Documents" }));
  await waitFor(() => expect(window.location.hash).toBe("#/documents"));
  const mount = container.querySelector(".app-overview-mount")!;
  expect(mount).not.toBeNull();
  expect(mount).toHaveAttribute("hidden");
  expect(mount.querySelector(".ov-big-num")).toHaveTextContent("42"); // state kept while hidden

  fireEvent.click(screen.getByRole("tab", { name: "Overview" }));
  await waitFor(() => expect(mount).not.toHaveAttribute("hidden"));
  expect(mount.querySelector(".ov-big-num")).toHaveTextContent("42");
});

test("Knowledge Graph and Memory open as main-menu tabs and legacy insights hashes redirect (#1054)", async () => {
  mockRoutes();
  window.location.hash = "#/graph";
  render(<App />);
  expect(await screen.findByRole("tab", { name: "Knowledge Graph" })).toHaveAttribute("aria-selected", "true");
  expect(await screen.findByRole("tab", { name: "Graph view" })).toHaveAttribute("aria-selected", "true");

  window.location.hash = "#/memory";
  window.dispatchEvent(new HashChangeEvent("hashchange"));
  expect(await screen.findByRole("tab", { name: "Memory" })).toHaveAttribute("aria-selected", "true");
  expect(await screen.findByRole("region", { name: "Long-term memory" })).toBeInTheDocument();
});

test("legacy #/insights/* deep links redirect via replaceState to new top-level routes", () => {
  mockRoutes();
  for (const [legacy, target] of [
    ["#/insights/graph", "#/graph"],
    ["#/insights/memory", "#/memory"],
    ["#/insights/duplicates", "#/graph/duplicates"],
    ["#/insights/family", "#/graph/family"],
  ]) {
    window.location.hash = legacy;
    const view = render(<App />);
    expect(window.location.hash).toBe(target);
    view.unmount();
  }
});

test("phone Knowledge Graph replaces global bottom nav with Option E contextual bottom bar", async () => {
  mockPhoneViewport(true);
  mockRoutes();
  window.location.hash = "#/overview";
  render(<App />);
  await screen.findByRole("navigation", { name: "Mobile sections" });

  window.location.hash = "#/graph";
  window.dispatchEvent(new HashChangeEvent("hashchange"));
  const kgNav = await screen.findByRole("navigation", { name: "Knowledge graph navigation" });
  expect(screen.queryByRole("navigation", { name: "Mobile sections" })).toBeNull();

  const dupLink = within(kgNav).getByRole("link", { name: "Duplicates" });
  expect(dupLink).toHaveAttribute("href", "#/graph/duplicates");
  fireEvent.click(dupLink);
  await waitFor(() => expect(window.location.hash).toBe("#/graph/duplicates"));
  await waitFor(() => expect(within(kgNav).getByRole("link", { name: "Duplicates" })).toHaveAttribute("aria-current", "page"));
  // Default mode is Simple: Duplicates shows statistics only until user switches to Advanced.
  const statsRegion = await screen.findByRole("region", { name: "Duplicate statistics" });
  fireEvent.click(within(statsRegion).getByRole("button", { name: "Switch to Advanced mode" }));
  expect(await screen.findByRole("tablist", { name: "Duplicate review sections" })).toBeInTheDocument();
  expect(localStorage.getItem("doktok-ui-mode")).toBe('"advanced"');

  // Back returns to last non-KG view (Overview) and restores global bottom nav
  fireEvent.click(within(kgNav).getByRole("link", { name: "Back to previous section" }));
  await waitFor(() => expect(window.location.hash).toBe("#/overview"));
  expect(await screen.findByRole("navigation", { name: "Mobile sections" })).toBeInTheDocument();
});


test("Header hairline is contextual: Duplicates schedule only on Duplicates, refresh only on Overview (#1069)", async () => {
  mockRoutes();
  window.location.hash = "#/graph/duplicates";
  const { container } = render(<App />);
  const bar = await screen.findByTestId("app-header-progress");
  const header = container.querySelector(".app-header");
  expect(header).not.toBeNull();
  expect(header!.contains(bar)).toBe(true);
  expect(bar).toHaveTextContent("");
  expect(bar).toHaveClass("header-edge-right");
  await waitFor(() => expect(bar.getAttribute("aria-label")).toMatch(/Next auto-merge in/));

  // Switching to the KG main graph tab removes the auto-merge burndown line.
  await act(async () => {
    window.location.hash = "#/graph";
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
  expect(screen.queryByTestId("app-header-progress")).toBeNull();

  // Switching to Chat / Documents shows no header progress line either.
  await act(async () => {
    window.location.hash = "#/chat";
    window.dispatchEvent(new HashChangeEvent("hashchange"));
  });
  expect(screen.queryByTestId("app-header-progress")).toBeNull();
});


test("Overview header shows NO top progress bar (#1313)", async () => {
  mockRoutes();
  window.location.hash = "#/overview";
  const { container } = render(<App />);
  await screen.findByRole("group", { name: "Quick tiles" });
  expect(screen.queryByTestId("overview-header-burndown")).toBeNull();
  expect(screen.queryByTestId("app-header-progress")).toBeNull();
  expect(container.querySelector(".app-header .ph-track")).toBeNull();
});


test("Overview Advanced renders sticky bottom Upload/Scan bar outside main scroll, Simple does not (#1318)", async () => {
  mockRoutes();
  localStorage.setItem("doktok-ui-mode", '"simple"');
  window.location.hash = "#/overview";
  const { container } = render(<App />);
  await screen.findByRole("group", { name: "Quick tiles" });
  expect(container.querySelector(".ov-adv-sticky-slot")).toBeNull();
  fireEvent.click(screen.getAllByRole("button", { name: "Advanced" })[0]);
  await waitFor(() => {
    const slot = container.querySelector(".ov-adv-sticky-slot") as HTMLElement | null;
    expect(slot).not.toBeNull();
    expect(within(slot as HTMLElement).getByRole("button", { name: "Upload files" })).toBeInTheDocument();
    expect(within(slot as HTMLElement).getByRole("button", { name: "Scan pages" })).toBeInTheDocument();
    expect(container.querySelector("main")!.contains(slot)).toBe(false);
  });
});


test("Overview Simple Chat quick tile opens Chat in Simple mode (#1079)", async () => {
  localStorage.setItem("doktok-ui-mode", '"simple"');
  window.location.hash = "#/overview";
  mockRoutes();
  render(<App />);
  const group = await screen.findByRole("group", { name: "Quick tiles" });
  fireEvent.click(within(group).getByRole("button", { name: "Chat" }));
  await waitFor(() => expect(window.location.hash).toBe("#/chat"));
  expect(document.querySelector(".app-shell")).toHaveAttribute("data-mode", "simple");
});


test("Favorites star link in laptop header and hash route open Favorites view (#1099, #1101)", async () => {
  mockRoutes();
  window.location.hash = "#/favorites";
  render(<App />);
  const starLink = await screen.findByRole("link", { name: "Favorites" });
  expect(starLink).toHaveAttribute("href", "#/favorites");
  await waitFor(() =>
    expect(starLink).toHaveAttribute("aria-current", "page"),
  );
  await waitFor(() =>
    expect(screen.getByRole("region", { name: "Favorites" })).toBeInTheDocument(),
  );
});

test("Simple Overview Chat tile starts a new conversation even with Chat kept mounted (#1118)", async () => {
  localStorage.clear();
  window.location.hash = "#/chat";
  localStorage.setItem("doktok-ui-mode", '"simple"');
  mockRoutes();
  const baseFetch = vi.mocked(globalThis.fetch).getMockImplementation()!;
  const enc = new TextEncoder();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/chat/stream")) {
        const body = [
          'data: {"type":"meta"}\n\n',
          'data: {"type":"token","delta":"Answer from previous thread."}\n\n',
          'data: {"type":"sources","citations":[]}\n\n',
          'data: {"type":"done","grounded":true}\n\n',
        ].join("");
        return new Response(new ReadableStream<Uint8Array>({
          start(controller) {
            controller.enqueue(enc.encode(body));
            controller.close();
          },
        }), { status: 200, headers: { "Content-Type": "text/event-stream" } });
      }
      if (url.includes("/api/v1/chat/threads") && init?.method === "POST") {
        return new Response(JSON.stringify({
          id: "thr-1118", title: "", created_at: "2026-12-27T10:00:00Z",
          updated_at: "2026-12-27T10:00:00Z", message_count: 0,
        }), { status: 200 });
      }
      return baseFetch(input, init);
    }),
  );

  render(<App />);
  const qInput = await screen.findByLabelText("Question");
  fireEvent.change(qInput, { target: { value: "Old question" } });
  fireEvent.keyDown(qInput, { key: "Enter", code: "Enter", charCode: 13 });
  await screen.findByText("Answer from previous thread.");

  fireEvent.click(screen.getByRole("tab", { name: "Overview" }));
  const tiles = await screen.findByRole("group", { name: "Quick tiles" });
  fireEvent.click(within(tiles).getByRole("button", { name: "Chat" }));

  await waitFor(() => expect(screen.queryByText("Answer from previous thread.")).toBeNull());
  expect(screen.getByRole("tab", { name: "Chat" })).toHaveAttribute("aria-selected", "true");
  expect(screen.queryByRole("group", { name: "Chat level" })).toBeNull();
});

test("hardware Back closes an open DocumentDetail in-app without leaving its tab (#1120)", async () => {
  localStorage.clear();
  localStorage.setItem("doktok-ui-mode", '"simple"');
  window.history.replaceState(null, "", "#/documents");
  localStorage.setItem("doktok.docs.ui", JSON.stringify({ version: 2, view: "list" }));
  const docs = [0, 1, 2].map((index) => ({
    id: `d${index}`,
    original_filename: `d${index}.pdf`,
    detected_mime: "application/pdf",
    title: null,
    status: "active",
    created_at: "2026-06-10T00:00:00Z",
    metadata: {},
  }));
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/documents/d0/detail") {
        return new Response(JSON.stringify({
          document: docs[0],
          features: [],
          categories: [],
          entities: { total: 0, by_type: [], top: [] },
          content: { length: 0, excerpt: "" },
          recent_activity: [],
        }), { status: 200 });
      }
      if (url.startsWith("/api/v1/documents?")) {
        return new Response(JSON.stringify({ items: docs, total: docs.length, next_cursor: null }), { status: 200 });
      }
      if (url.includes("/health")) return new Response(JSON.stringify(HEALTH), { status: 200 });
      return new Response("[]", { status: 200 });
    }),
  );

  render(<App />);
  await screen.findByRole("button", { name: "d0.pdf" });
  fireEvent.click(screen.getByRole("button", { name: "d0.pdf" }));
  await screen.findByRole("heading", { name: /d0\.pdf/ });
  expect(window.history.state?.doktokLayer).toBeTruthy();

  await act(async () => {
    window.history.back();
  });
  await waitFor(() => expect(screen.queryByRole("heading", { name: /d0\.pdf/ })).toBeNull());
  expect(window.location.hash).toBe("#/documents");
  expect(screen.getByRole("tab", { name: "Documents" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByText("d2.pdf")).toBeVisible();
});

test("app-main resets scroll on preset drill-down, saves on open doc and restores on Back", async () => {
  localStorage.clear();
  localStorage.setItem("doktok-ui-mode", '"advanced"');
  localStorage.setItem("doktok.docs.ui", JSON.stringify({ version: 2, view: "list" }));
  window.history.replaceState(null, "", "#/documents");
  const docs = Array.from({ length: 20 }, (_, index) => ({
    id: `d${index}`,
    original_filename: `d${index}.pdf`,
    detected_mime: "application/pdf",
    title: null,
    status: "active",
    created_at: "2026-06-10T00:00:00Z",
    metadata: {},
  }));
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/documents/d0/detail") {
        return new Response(JSON.stringify({
          document: docs[0],
          features: [],
          categories: [],
          entities: { total: 0, by_type: [], top: [] },
          content: { length: 0, excerpt: "" },
          recent_activity: [],
        }), { status: 200 });
      }
      if (url.startsWith("/api/v1/documents?")) {
        return new Response(JSON.stringify({ items: docs, total: docs.length, next_cursor: null }), { status: 200 });
      }
      if (url.includes("/health")) return new Response(JSON.stringify(HEALTH), { status: 200 });
      if (url.includes("/api/v1/stats")) {
        return new Response(JSON.stringify({ documents: 0, jobs: {}, entities: 0 }), { status: 200 });
      }
      return new Response("[]", { status: 200 });
    }),
  );

  const { container } = render(<App />);
  await screen.findByRole("button", { name: "d0.pdf" });
  const main = container.querySelector("main.app-main") as HTMLElement;
  expect(main).not.toBeNull();

  main.scrollTop = 480;
  fireEvent.click(screen.getByRole("button", { name: "d0.pdf" }));
  await screen.findByRole("heading", { name: /d0\.pdf/ });
  await waitFor(() => expect(main.scrollTop).toBe(0));

  main.scrollTop = 150;
  fireEvent.click(await screen.findByRole("button", { name: /Back to documents/ }));
  await waitFor(() => expect(screen.queryByRole("heading", { name: /d0\.pdf/ })).toBeNull());
  await waitFor(() => expect(main.scrollTop).toBe(480));

  main.scrollTop = 720;
  fireEvent.click(screen.getByRole("tab", { name: "Overview" }));
  await waitFor(() => expect(window.location.hash).toBe("#/overview"));
  await waitFor(() => expect(main.scrollTop).toBe(0));

  main.scrollTop = 640;
  fireEvent.click(await screen.findByRole("button", { name: /Failed: \d+/ }));
  await waitFor(() => expect(window.location.hash).toBe("#/documents"));
  await waitFor(() => expect(main.scrollTop).toBe(0));
});

test("Tags promoted to main menu (#1104) and legacy #/insights/tags redirects to #/tags", async () => {
  mockRoutes();
  window.location.hash = "#/insights/tags";
  render(<App />);
  await waitFor(() => expect(window.location.hash).toBe("#/tags"));
  const tagsTab = screen.getByRole("tab", { name: "Tags" });
  expect(tagsTab).toHaveAttribute("href", "#/tags");
  expect(tagsTab).toHaveAttribute("aria-selected", "true");
  expect(screen.queryByRole("tab", { name: "map" })).toBeNull();
});

test("deep-link #/documents?doc=<id> opens DocumentDetail on load and reacts to hash changes", async () => {
  localStorage.clear();
  const doc0 = {
    id: "d0",
    original_filename: "d0.pdf",
    detected_mime: "application/pdf",
    title: null,
    status: "active",
    created_at: "2026-06-10T00:00:00Z",
    metadata: {},
  };
  window.history.replaceState(null, "", "#/documents?doc=d0");
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url === "/api/v1/documents/d0/detail") {
      return new Response(JSON.stringify({
        document: doc0,
        features: [],
        categories: [],
        entities: { total: 0, by_type: [], top: [] },
        content: { length: 0, excerpt: "" },
        recent_activity: [],
      }), { status: 200 });
    }
    if (url.includes("/api/v1/documents/d0/relations")) {
      return new Response(JSON.stringify({ entities: [], relations: [] }), { status: 200 });
    }
    if (url.includes("/health")) return new Response(JSON.stringify(HEALTH), { status: 200 });
    if (url.includes("/api/v1/stats")) return new Response(JSON.stringify({ documents: 1, jobs: {}, entities: 0 }), { status: 200 });
    if (url.includes("/api/v1/documents?")) return new Response(JSON.stringify({ items: [doc0], total: 1, next_cursor: null }), { status: 200 });
    return new Response("[]", { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);

  render(<App />);
  expect(await screen.findByRole("heading", { name: /d0\.pdf/ })).toBeInTheDocument();

  window.location.hash = "#/overview";
  await waitFor(() => expect(screen.queryByRole("button", { name: /Back to documents/ })).toBeNull());

  window.location.hash = "#/documents?doc=d0";
  await waitFor(() => expect(screen.getByRole("button", { name: /Back to documents/ })).toBeInTheDocument());
});
