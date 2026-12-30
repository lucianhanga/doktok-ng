import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { BULK_CONCURRENCY, DocumentsPanel } from "./DocumentsPanel";
import type { DocumentPage, DokDocument } from "./api";
import { clearSession, setSession } from "./session";

vi.mock("./DocumentPreviewModal", () => ({
  DocumentPreviewModal: ({ doc, onClose }: { doc: { id: string }; onClose: () => void }) => (
    <div role="dialog" aria-label="Mock document preview modal" data-doc-id={doc.id}>
      <button type="button" onClick={onClose}>Close preview modal</button>
    </div>
  ),
}));

// Legacy tests in this file exercise List view explicitly; fresh-state Tiles default has its own test.
beforeEach(() => {
  localStorage.setItem("doktok.docs.ui", JSON.stringify({ version: 2, view: "list" }));
});

function openSimpleThumbnails() {
  fireEvent.click(screen.getByRole("button", { name: "Layout" }));
  fireEvent.click(screen.getByRole("button", { name: "2 per row" }));
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
  window.location.hash = "";
});

/** A fetch mock for the select-all-matching flow: the documents list reports a `total` larger than
 * the loaded page (so the cross-page affordance is offered), and `/documents/ids` returns the
 * snapshot. Captures DELETE calls so a test can assert which ids a bulk action targeted. */
function mockSelectAll(opts: {
  pageDocs: DokDocument[];
  total: number;
  ids: string[];
  truncated?: boolean;
  idsTotal?: number;
}) {
  const deleted: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.includes("/api/v1/features/catalog")) return new Response("[]", { status: 200 });
    if (url.includes("/api/v1/features/groups")) return new Response("[]", { status: 200 });
    if (url.includes("/api/v1/documents/ids")) {
      return new Response(
        JSON.stringify({
          ids: opts.ids,
          total: opts.idsTotal ?? opts.total,
          truncated: opts.truncated ?? false,
        }),
        { status: 200 },
      );
    }
    if (url.includes("/api/v1/features")) return new Response("[]", { status: 200 });
    if (url.includes("/api/v1/documents/favorites:bulk")) {
      return new Response(JSON.stringify({ updated: 1 }), { status: 200 });
    }
    if (url.includes("/api/v1/categories") || url.includes("/api/v1/tags")) {
      return new Response("[]", { status: 200 });
    }
    if (init?.method === "DELETE") {
      const id = decodeURIComponent(url.replace("/api/v1/documents/", ""));
      deleted.push(id);
      return new Response(null, { status: 204 });
    }
    return new Response(
      JSON.stringify({ items: opts.pageDocs, total: opts.total, next_cursor: null }),
      { status: 200 },
    );
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, deleted };
}

function mockDocs(
  docs: DokDocument[],
  features: unknown[] = [],
  catalog: unknown[] = [],
  groups: unknown[] = [],
  tagsMap: Record<string, unknown[]> = {},
  page: Pick<DocumentPage, "processing" | "stats" | "favorites"> = {},
) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.includes("/api/v1/features/catalog")) {
      return new Response(JSON.stringify(catalog), { status: 200 });
    }
    // /features/groups must be checked before the general /features guard.
    if (url.includes("/api/v1/features/groups")) {
      return new Response(JSON.stringify(groups), { status: 200 });
    }
    if (url.includes("/api/v1/features")) {
      return new Response(JSON.stringify(features), { status: 200 });
    }
    if (url.includes("/api/v1/categories") || url.includes("/api/v1/tags")) {
      return new Response(JSON.stringify([]), { status: 200 });
    }
    // The documents list is a keyset-paginated envelope (single page in tests).
    return new Response(
      JSON.stringify({
        items: docs,
        total: docs.length,
        next_cursor: null,
        tags: tagsMap,
        processing: page.processing,
        stats: page.stats,
        favorites: page.favorites,
      }),
      { status: 200 },
    );
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

async function showColumn(name: string) {
  fireEvent.click(await screen.findByRole("button", { name: "Columns" }));
  fireEvent.click(screen.getByRole("checkbox", { name }));
}

function doc(overrides: Partial<DokDocument>): DokDocument {
  return {
    id: "d1",
    original_filename: "note.txt",
    detected_mime: "text/plain",
    title: null,
    status: "active",
    created_at: "2026-06-10T00:00:00Z",
    metadata: { page_count: 1 },
    ...overrides,
  };
}

test("shows empty state when there are no documents", async () => {
  mockDocs([]);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText(/No documents match this filter/i)).toBeInTheDocument());
});


test("renders documents", async () => {
  mockDocs([doc({ id: "a", original_filename: "report.pdf", detected_mime: "application/pdf" })]);
  render(<DocumentsPanel />);
  // title is null so original_filename appears in the Name column
  await waitFor(() => expect(screen.getByText("report.pdf")).toBeInTheDocument());
  await showColumn("Type");
  // Type column shows a friendly label; raw mime is in the cell title attribute
  expect(screen.getByText("PDF")).toBeInTheDocument();
});


test("shows the unidentifiable badge and filters by it", async () => {
  const fetchMock = mockDocs([
    doc({ id: "u", original_filename: "junk.jpg", unidentifiable: true }),
  ]);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("junk.jpg")).toBeInTheDocument());
  // The neutral badge is shown for flagged documents.
  expect(screen.getByText("unidentifiable", { selector: ".badge-unidentifiable" })).toBeInTheDocument();

  // Ticking the disclosed filter sends unidentifiable=true on the next documents query.
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  fireEvent.click(screen.getByLabelText("Unidentifiable"));
  fireEvent.click(screen.getByRole("button", { name: /Show .* documents/ }));
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(
        ([u]) => String(u).includes("/api/v1/documents") && String(u).includes("unidentifiable=true"),
      ),
    ).toBe(true),
  );
});


test("shows per-feature processing chips per document", async () => {
  mockDocs(
    [doc({ id: "a", original_filename: "report.pdf" })],
    [
      { document_id: "a", feature: "chunk_embed", status: "done", feature_version: 1, attempts: 1, max_attempts: 3 },
      { document_id: "a", feature: "entities", status: "failed", feature_version: 1, attempts: 3, max_attempts: 3, last_error: "boom" },
    ],
  );
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("report.pdf")).toBeInTheDocument());
  await showColumn("Processing");
  // chips use short labels + a status glyph (chunk_embed done -> "rag ✓", entities failed -> "ents ✗")
  expect(screen.getByText("rag ✓")).toBeInTheDocument();
  expect(screen.getByText("ents ✗")).toBeInTheDocument();
});


test("selecting a failed document shows reingest + delete bulk actions", async () => {
  mockDocs([doc({ id: "f1", status: "failed", original_filename: "broken.pdf" })]);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("broken.pdf")).toBeInTheDocument());
   fireEvent.click(screen.getByLabelText("Select broken.pdf"));
  expect(screen.getByText("1 selected")).toBeInTheDocument();
  expect(screen.getByText("Reingest selected")).toBeInTheDocument();
  expect(screen.getByText("Delete selected")).toBeInTheDocument();
});


test("selecting an active document offers both reingest and delete", async () => {
  mockDocs([doc({ id: "a1", status: "active", original_filename: "ok.pdf" })]);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("ok.pdf")).toBeInTheDocument());
   fireEvent.click(screen.getByLabelText("Select ok.pdf"));
  expect(screen.getByText("Reingest selected")).toBeInTheDocument(); // any status, not just failed
  expect(screen.getByText("Delete selected")).toBeInTheDocument();
});


test("reprocess dropdown re-queues the chosen feature for selected documents", async () => {
  const fetchMock = mockDocs(
    [doc({ id: "a1", status: "active", original_filename: "ok.pdf" })],
    [],
    [{ name: "entities", version: 3, label: "Entities & keywords", description: "..." }],
  );
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("ok.pdf")).toBeInTheDocument());
   fireEvent.click(screen.getByLabelText("Select ok.pdf"));

  // The dropdown is populated from the catalog; choosing a feature + Reprocess posts the retry.
  fireEvent.change(screen.getByLabelText("Group or feature to reprocess"), {
    target: { value: "entities" },
  });
  fireEvent.click(screen.getByText("Reprocess"));

  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/documents/a1/features/entities/retry",
      expect.objectContaining({ method: "POST" }),
    ),
  );
});


test("preselects the failing feature when selecting documents that need attention", async () => {
  mockDocs(
    [doc({ id: "a1", status: "active", original_filename: "stmt.pdf" })],
    [
      {
        document_id: "a1",
        feature: "ner",
        status: "failed",
        feature_version: 1,
        attempts: 3,
        max_attempts: 3,
      },
    ],
    [
      { name: "entities", version: 3, label: "Entities & keywords", description: "..." },
      { name: "ner", version: 1, label: "People & orgs", description: "..." },
    ],
  );
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("stmt.pdf")).toBeInTheDocument());
   fireEvent.click(screen.getByLabelText("Select stmt.pdf"));

  const select = screen.getByLabelText("Group or feature to reprocess") as HTMLSelectElement;
  // The single failing feature is pre-selected, annotated with a count, and a hint is shown.
  await waitFor(() => expect(select.value).toBe("ner"));
  expect(screen.getByText(/1 item need attention in the selection/i)).toBeInTheDocument();
  expect(
    screen.getByRole("option", { name: /People & orgs - needs attention \(1\)/ }),
  ).toBeInTheDocument();
});


test("clicking a feature badge re-queues that feature for that document", async () => {
  const fetchMock = mockDocs(
    [doc({ id: "a1", status: "active", original_filename: "stmt.pdf" })],
    [
      {
        document_id: "a1",
        feature: "ner",
        status: "failed",
        feature_version: 1,
        attempts: 3,
        max_attempts: 3,
      },
    ],
    [{ name: "ner", version: 1, label: "People & orgs", description: "..." }],
  );
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("stmt.pdf")).toBeInTheDocument());
  await showColumn("Processing");

  // The badge is a button (short label "names"); clicking posts the retry for that doc + feature.
  fireEvent.click(screen.getByRole("button", { name: /names/ }));
  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/documents/a1/features/ner/retry",
      expect.objectContaining({ method: "POST" }),
    ),
  );
});


test("shows an error when the request fails", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response("nope", { status: 500 })),
  );
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Could not load documents"));
});



test("shows a count line and sends needs_attention when the filter is toggled", async () => {
  const fetchMock = mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText(/Showing 1 of 1 document/i)).toBeInTheDocument());

  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  fireEvent.click(screen.getByLabelText(/Needs attention/i));
  fireEvent.click(screen.getByRole("button", { name: /Show .* documents/ }));
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(([input]) => String(input).includes("needs_attention=true")),
    ).toBe(true),
  );
});


test("Load more pages through the keyset cursor", async () => {
  const all = Array.from({ length: 60 }, (_, i) => doc({ id: `d${i}`, original_filename: `d${i}.pdf` }));
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.includes("/api/v1/features/catalog")) return new Response("[]", { status: 200 });
    if (url.includes("/api/v1/features")) return new Response("[]", { status: 200 });
    if (url.includes("/api/v1/categories")) return new Response("[]", { status: 200 });
    const start = Number(new URL(url, "http://x").searchParams.get("cursor") ?? "0");
    const items = all.slice(start, start + 50);
    const nextStart = start + 50;
    const next_cursor = nextStart < all.length ? String(nextStart) : null;
    return new Response(JSON.stringify({ items, total: all.length, next_cursor }), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);

  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText(/Showing 50 of 60/i)).toBeInTheDocument());
  expect(screen.queryByText("d59.pdf")).not.toBeInTheDocument();

  fireEvent.click(screen.getByText("Load more"));
  await waitFor(() => expect(screen.getByText(/Showing 60 of 60/i)).toBeInTheDocument());
  expect(screen.getByText("d59.pdf")).toBeInTheDocument();
  expect(screen.queryByText("Load more")).not.toBeInTheDocument();
  const listUrls = fetchMock.mock.calls
    .map(([input]) => String(input))
    .filter((url) => url.startsWith("/api/v1/documents?"));
  expect(listUrls).toHaveLength(3);
  expect(new URL(listUrls[0], "http://x").searchParams.get("cursor")).toBeNull();
  expect(new URL(listUrls[1], "http://x").searchParams.get("cursor")).toBeNull();
  expect(new URL(listUrls[2], "http://x").searchParams.get("cursor")).toBe("50");
  for (const url of listUrls) {
    expect(new URL(url, "http://x").searchParams.get("sort")).toBe("acquired");
    expect(new URL(url, "http://x").searchParams.get("dir")).toBe("desc");
  }
});


test("Thumbnails subtab shows a thumbnail grid for the same documents", async () => {
  const fetchMock = mockDocs([doc({ id: "a", original_filename: "report.pdf", title: "Report" })]);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("Report")).toBeInTheDocument());

  fireEvent.click(screen.getByText("Thumbnails"));
  expect(screen.getByLabelText("Select all loaded documents")).toBeInTheDocument();
  const img = (await screen.findByAltText("Preview of Report")) as HTMLImageElement;
  expect(img.getAttribute("src")).toMatch(/^blob:/);
  expect(
    fetchMock.mock.calls.some(([input]) =>
      String(input).includes("/api/v1/documents/a/thumbnail"),
    ),
  ).toBe(true);
});


test("Advanced defaults show Everyday compact columns with Selection available for bulk actions", async () => {
  mockDocs(
    [doc({ id: "a", title: "Report", original_filename: "a.pdf" })],
    [],
    [],
    [],
    {},
    { stats: { a: { entity_count: 7, chunk_count: 3, category: "Invoices" } } },
  );
  render(<DocumentsPanel />);
  await screen.findByRole("button", { name: "Report" });

  const headers = document.querySelectorAll(".datatable thead th");
  expect([...headers].map((header) => header.textContent?.trim())).toEqual([
    "",
    "",
    "Document",
    "Category",
    "Entities",
    "Imported ↓",
    "Status",
  ]);
  expect(screen.getByText("7")).toBeInTheDocument();
  expect(screen.getByLabelText("Select all")).toBeInTheDocument();

  fireEvent.click(screen.getByLabelText("Select all"));
  expect(screen.getByText("1 selected")).toBeInTheDocument();
});


test("restores Selection visibility and leading order from a pre-#889 persisted table layout (#891)", async () => {
  localStorage.setItem("documents-table-v2", JSON.stringify({
    columnVisibility: { select: false, file: false, type: false, authored: false, tags: false, processing: false },
    columnSizing: { select: 40 },
    columnOrder: ["name", "category", "entities", "ingested", "status", "select", "file", "type", "authored", "tags", "processing"],
  }));
  mockDocs([doc({ id: "a", title: "Report", original_filename: "a.pdf" })], []);

  render(<DocumentsPanel />);
  await screen.findByRole("button", { name: "Report" });

  expect(screen.getByLabelText("Select all")).toBeInTheDocument();
  const headers = document.querySelectorAll(".datatable thead th");
  expect(headers[1].querySelector('input[aria-label="Select all"]')).not.toBeNull();

  const saved = JSON.parse(localStorage.getItem("documents-table-v2") ?? "{}");
  expect(saved.layoutVersion).toBe(2);
  expect(saved.columnVisibility.select).toBe(true);
  expect(saved.columnOrder[0]).toBe("select");
  expect(saved.columnSizing.select).toBeUndefined();
});


test("lets a user hide Selection after the layout migration and keeps it hidden (#891)", async () => {
  localStorage.setItem("documents-table-v2", JSON.stringify({
    columnVisibility: { select: false },
    columnOrder: ["name", "category", "select"],
  }));
  mockDocs([doc({ id: "a", title: "Report", original_filename: "a.pdf" })], []);

  const first = render(<DocumentsPanel />);
  await screen.findByRole("button", { name: "Report" });
  fireEvent.click(screen.getByRole("button", { name: "Columns" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Selection" }));
  expect(screen.queryByLabelText("Select all")).not.toBeInTheDocument();
  first.unmount();

  render(<DocumentsPanel />);
  await screen.findByRole("button", { name: "Report" });
  expect(screen.queryByLabelText("Select all")).not.toBeInTheDocument();
  const saved = JSON.parse(localStorage.getItem("documents-table-v2") ?? "{}");
  expect(saved.layoutVersion).toBe(2);
  expect(saved.columnVisibility.select).toBe(false);
});


test("the inline selected-actions toolbar exposes every action in a stable order", async () => {
  mockDocs([doc({ id: "a", original_filename: "report.pdf" })], [], [{ name: "entities", version: 3, label: "Entities", description: "..." }]);
  render(<DocumentsPanel />);
  await screen.findByText("report.pdf");
  fireEvent.click(screen.getByLabelText("Select report.pdf"));

  const toolbar = screen.getByRole("toolbar", { name: "Actions for selected documents" });
  expect(toolbar).toHaveTextContent("1 selected");
  const actions = within(toolbar).getAllByRole("button").map((button) => button.textContent);
  expect(actions).toEqual(["Tags…", "Reingest selected", "Reprocess", "Delete selected", "Clear"]);
  expect(within(toolbar).getByLabelText("Group or feature to reprocess")).toBeInTheDocument();
});


test("partial bulk failures clear selection after completion and preserve the outcome", async () => {
  const base = mockDocs([doc({ id: "d0", original_filename: "d0.pdf" }), doc({ id: "d1", original_filename: "d1.pdf" })]);
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === "DELETE") {
      const failed = String(input).endsWith("/d0");
      return new Response(null, { status: failed ? 500 : 204 });
    }
    return base(input);
  });
  vi.stubGlobal("fetch", fetchMock);
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<DocumentsPanel />);
  await screen.findByText("d0.pdf");
  fireEvent.click(screen.getByLabelText("Select all"));
  fireEvent.click(screen.getByRole("button", { name: "Delete selected" }));

  await screen.findByText("Delete: 1 succeeded, 1 failed.");
  expect(screen.queryByRole("toolbar", { name: "Actions for selected documents" })).not.toBeInTheDocument();
  expect(screen.queryByText("2 selected")).not.toBeInTheDocument();
});


test("Category header sorting maps to the server category field", async () => {
  const fetchMock = mockDocs([
    doc({ id: "a", title: "Report", original_filename: "a.pdf" }),
  ]);
  render(<DocumentsPanel />);
  await screen.findByRole("button", { name: "Report" });

  fireEvent.click(screen.getByRole("button", { name: "Category" }));
  await waitFor(() => expect(fetchMock.mock.calls.some(([input]) => {
    const url = new URL(String(input), "http://x");
    return url.searchParams.get("sort") === "category" && url.searchParams.get("dir") === "asc";
  })).toBe(true));
});


test("one named sort select exposes all eight outcomes and maps them to the API", async () => {
  const cases = [
    ["newest", "Newest imported", "acquired", "desc"],
    ["oldest", "Oldest imported", "acquired", "asc"],
    ["title-asc", "Title A–Z", "title", "asc"],
    ["title-desc", "Title Z–A", "title", "desc"],
    ["document-date-desc", "Document date, newest", "created", "desc"],
    ["document-date-asc", "Document date, oldest", "created", "asc"],
    ["category-asc", "Category A–Z", "category", "asc"],
    ["category-desc", "Category Z–A", "category", "desc"],
  ] as const;
  const fetchMock = mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  render(<DocumentsPanel />);
  await screen.findByText("report.pdf");

  const select = screen.getByLabelText("Sort by");
  expect(select.closest(".docs-filter-actions")).not.toBeNull();
  expect(select.closest(".docs-filter-controls")).not.toBeNull();
  expect(within(select).getAllByRole("option").map((option) => [option.getAttribute("value"), option.textContent])).toEqual(
    cases.map(([order, label]) => [order, label]),
  );
  expect(select).toHaveValue("newest");
  expect(screen.queryByRole("button", { name: /switch to (ascending|descending)/ })).not.toBeInTheDocument();

  for (const [order, , sort, dir] of cases) {
    fireEvent.change(select, { target: { value: order } });
    expect(select).toHaveValue(order);
    await waitFor(() => {
      const matched = fetchMock.mock.calls.some(([input]) => {
        const url = new URL(String(input), "http://x");
        return url.pathname === "/api/v1/documents" &&
          url.searchParams.get("sort") === sort &&
          url.searchParams.get("dir") === dir;
      });
      expect(matched).toBe(true);
    });
  }
});


test("Advanced header clicks update the named selection and all table indicators", async () => {
  localStorage.setItem("documents-table-v2", JSON.stringify({ columnVisibility: { authored: true } }));
  const fetchMock = mockDocs([
    doc({ id: "a", original_filename: "report.pdf", document_date: "2025-01-15" }),
  ]);
  const { container } = render(<DocumentsPanel />);
  await screen.findByRole("button", { name: "report.pdf" });
  const clickHeader = (name: string) => {
    const label = Array.from(container.querySelectorAll(".datatable-sort-button")).find((element) =>
      element.textContent?.trim().startsWith(name),
    );
    expect(label).toBeTruthy();
    fireEvent.click(label!);
  };

  expect(screen.getByRole("columnheader", { name: /Imported/ })).toHaveAttribute("aria-sort", "descending");
  expect(screen.getByRole("columnheader", { name: /^Document/ })).not.toHaveAttribute("aria-sort");

  clickHeader("Imported");
  expect(screen.getByLabelText("Sort by")).toHaveValue("oldest");
  expect(screen.getByRole("columnheader", { name: /Imported/ })).toHaveAttribute("aria-sort", "ascending");
  clickHeader("Imported");
  expect(screen.getByLabelText("Sort by")).toHaveValue("newest");
  expect(screen.getByRole("columnheader", { name: /Imported/ })).toHaveAttribute("aria-sort", "descending");

  clickHeader("Document");
  expect(screen.getByLabelText("Sort by")).toHaveValue("title-asc");
  expect(screen.getByRole("columnheader", { name: /^Document/ })).toHaveAttribute("aria-sort", "ascending");
  expect(screen.getByRole("columnheader", { name: /Imported/ })).not.toHaveAttribute("aria-sort");
  clickHeader("Document");
  expect(screen.getByLabelText("Sort by")).toHaveValue("title-desc");
  expect(screen.getByRole("columnheader", { name: /^Document/ })).toHaveAttribute("aria-sort", "descending");
  clickHeader("Document");
  expect(screen.getByLabelText("Sort by")).toHaveValue("title-asc");
  expect(screen.getByRole("columnheader", { name: /^Document/ })).toHaveAttribute("aria-sort", "ascending");

  clickHeader("Authored");
  expect(screen.getByLabelText("Sort by")).toHaveValue("document-date-asc");
  expect(screen.getByRole("columnheader", { name: /Authored/ })).toHaveAttribute("aria-sort", "ascending");
  expect(screen.getByRole("columnheader", { name: /^Document/ })).not.toHaveAttribute("aria-sort");
  await waitFor(() =>
    expect(fetchMock.mock.calls.some(([input]) => {
      const url = new URL(String(input), "http://x");
      return url.searchParams.get("sort") === "created" && url.searchParams.get("dir") === "asc";
    })).toBe(true),
  );
});


test("named ordering persists across remounts and explicit URL state wins on return", async () => {
  window.location.hash = "#/documents";
  const fetchMock = mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  const first = render(<DocumentsPanel />);
  await screen.findByText("report.pdf");
  fireEvent.change(screen.getByLabelText("Sort by"), { target: { value: "category-desc" } });
  await waitFor(() => {
    expect(JSON.parse(localStorage.getItem("doktok.docs.ui") ?? "{}")).toMatchObject({
      sort: "category",
      dir: "desc",
    });
    expect(new URLSearchParams(window.location.hash.split("?")[1]).get("order")).toBe("category-desc");
  });
  first.unmount();

  window.history.replaceState(null, "", "#/documents");
  const second = render(<DocumentsPanel />);
  expect(await screen.findByLabelText("Sort by")).toHaveValue("category-desc");
  second.unmount();

  window.history.replaceState(null, "", "#/documents?order=document-date-asc");
  render(<DocumentsPanel />);
  expect(await screen.findByLabelText("Sort by")).toHaveValue("document-date-asc");
  await waitFor(() =>
    expect(fetchMock.mock.calls.some(([input]) => {
      const url = new URL(String(input), "http://x");
      return url.searchParams.get("sort") === "created" && url.searchParams.get("dir") === "asc";
    })).toBe(true),
  );
});


test("changing named ordering aborts the superseded list request", async () => {
  let initialSignal: AbortSignal | undefined;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.startsWith("/api/v1/documents?")) {
      if (!url.includes("dir=asc")) {
        initialSignal = init?.signal ?? undefined;
        return new Promise<Response>(() => {});
      }
      return new Response(JSON.stringify({ items: [], total: 0, next_cursor: null }), { status: 200 });
    }
    return new Response("[]", { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<DocumentsPanel />);
  await waitFor(() => expect(initialSignal).toBeDefined());

  fireEvent.change(screen.getByLabelText("Sort by"), { target: { value: "oldest" } });

  await screen.findByText("No documents match this filter.");
  expect(initialSignal?.aborted).toBe(true);
  expect(fetchMock.mock.calls.some(([input]) => {
    const url = new URL(String(input), "http://x");
    return url.searchParams.get("sort") === "acquired" && url.searchParams.get("dir") === "asc";
  })).toBe(true);
});


test("typing in the unified query narrows the documents request", async () => {
  const fetchMock = mockDocs([doc({ id: "a", original_filename: "swm.pdf", title: "SWM Rechnung" })]);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("SWM Rechnung")).toBeInTheDocument());

  fireEvent.change(screen.getByLabelText("Search documents"), { target: { value: "rechnung" } });

  await waitFor(() => {
    const calledWithQuery = fetchMock.mock.calls.some((call) => {
      const url = String(call[0]);
      return url.includes("/api/v1/documents?") && url.includes("q=rechnung");
    });
    expect(calledWithQuery).toBe(true);
  });
});


test("a restored legacy token still narrows the query without adding a token input", async () => {
  localStorage.setItem("doktok.docs.ui", JSON.stringify({ tokens: ["Acme"] }));
  const fetchMock = mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("report.pdf")).toBeInTheDocument());

  expect(screen.queryByLabelText("Filter by token")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Remove token: Acme" })).toBeInTheDocument();
  await waitFor(() => {
    const calledWithToken = fetchMock.mock.calls.some((call) => {
      const url = String(call[0]);
      return url.includes("/api/v1/documents?") && url.includes("token=Acme");
    });
    expect(calledWithToken).toBe(true);
  });
});

// --- Select all matching (cross-page bulk selection) ---------------------------------------------


test("offers select-all-matching only when the page is full AND more match off-page", async () => {
  // Two loaded rows but five total: selecting the page reveals the cross-page affordance.
  mockSelectAll({
    pageDocs: [doc({ id: "d0", original_filename: "d0.pdf" }), doc({ id: "d1", original_filename: "d1.pdf" })],
    total: 5,
    ids: ["d0", "d1", "d2", "d3", "d4"],
  });
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("d0.pdf")).toBeInTheDocument());

  // Nothing selected yet -> no banner.
  expect(screen.queryByRole("button", { name: /Select all 5 matching/ })).not.toBeInTheDocument();

   fireEvent.click(screen.getByLabelText("Select all"));
  expect(screen.getByText("All 2 on this page are selected.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Select all 5 matching" })).toBeInTheDocument();
});


test("does not offer select-all-matching when total equals the loaded page", async () => {
  mockSelectAll({
    pageDocs: [doc({ id: "d0", original_filename: "d0.pdf" }), doc({ id: "d1", original_filename: "d1.pdf" })],
    total: 2,
    ids: ["d0", "d1"],
  });
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("d0.pdf")).toBeInTheDocument());

   fireEvent.click(screen.getByLabelText("Select all"));
  expect(screen.queryByText(/on this page are selected/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Select all .* matching/ })).not.toBeInTheDocument();
});


test("select-all-matching fetches ids, shows the count, and a bulk action targets all of them", async () => {
  const { fetchMock, deleted } = mockSelectAll({
    pageDocs: [doc({ id: "d0", original_filename: "d0.pdf" }), doc({ id: "d1", original_filename: "d1.pdf" })],
    total: 5,
    ids: ["d0", "d1", "d2", "d3", "d4"],
  });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("d0.pdf")).toBeInTheDocument());

   fireEvent.click(screen.getByLabelText("Select all"));
  fireEvent.click(screen.getByRole("button", { name: "Select all 5 matching" }));

  // The id endpoint is queried, and State B reports the cross-page count.
  await waitFor(() =>
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes("/api/v1/documents/ids"))).toBe(true),
  );
  await waitFor(() => expect(screen.getByText("All 5 matching are selected.")).toBeInTheDocument());

  // The confirm shows the real selection size, and the delete targets every matching id - including
  // the three that were never on the loaded page.
  fireEvent.click(screen.getByText("Delete selected"));
  expect((window.confirm as ReturnType<typeof vi.fn>).mock.calls[0][0]).toContain("Delete 5 document(s)?");
  await waitFor(() => expect(deleted.sort()).toEqual(["d0", "d1", "d2", "d3", "d4"]));
});


test("a truncated snapshot says 'first 10,000 of N' and never claims all", async () => {
  const { fetchMock } = mockSelectAll({
    pageDocs: [doc({ id: "d0", original_filename: "d0.pdf" }), doc({ id: "d1", original_filename: "d1.pdf" })],
    total: 25000,
    ids: ["d0", "d1", "d2"], // stand-in for the capped list
    truncated: true,
    idsTotal: 25000,
  });
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("d0.pdf")).toBeInTheDocument());

   fireEvent.click(screen.getByLabelText("Select all"));
  fireEvent.click(screen.getByRole("button", { name: "Select all 25,000 matching" }));

  await waitFor(() =>
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes("/api/v1/documents/ids"))).toBe(true),
  );
  expect(
    screen.getByText("Selected the first 10,000 of 25,000 — too many to select all."),
  ).toBeInTheDocument();
  expect(screen.queryByText(/matching are selected/)).not.toBeInTheDocument();
});


test("deselecting a row exits all-matching; a bulk action then targets only the loaded selection", async () => {
  const { deleted } = mockSelectAll({
    pageDocs: [doc({ id: "d0", original_filename: "d0.pdf" }), doc({ id: "d1", original_filename: "d1.pdf" })],
    total: 5,
    ids: ["d0", "d1", "d2", "d3", "d4"],
  });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("d0.pdf")).toBeInTheDocument());

   fireEvent.click(screen.getByLabelText("Select all"));
  fireEvent.click(screen.getByRole("button", { name: "Select all 5 matching" }));
  await waitFor(() => expect(screen.getByText("All 5 matching are selected.")).toBeInTheDocument());

  // Deselecting one loaded row collapses the snapshot back to the loaded page (minus that row).
  fireEvent.click(screen.getByLabelText("Select d1.pdf"));
  expect(screen.queryByText(/matching are selected/)).not.toBeInTheDocument();
  expect(screen.getByText("1 selected")).toBeInTheDocument();

  fireEvent.click(screen.getByText("Delete selected"));
  expect((window.confirm as ReturnType<typeof vi.fn>).mock.calls[0][0]).toContain("Delete 1 document(s)?");
  await waitFor(() => expect(deleted).toEqual(["d0"])); // cross-page ids were dropped on exit
});


test("a bulk action fans out to every selected id under a bounded concurrency cap", async () => {
  expect(BULK_CONCURRENCY).toBeGreaterThanOrEqual(6);
  expect(BULK_CONCURRENCY).toBeLessThanOrEqual(8);

  const ids = Array.from({ length: 20 }, (_, i) => `x${i}`);
  const { deleted } = mockSelectAll({
    pageDocs: [doc({ id: "x0", original_filename: "x0.pdf" }), doc({ id: "x1", original_filename: "x1.pdf" })],
    total: 20,
    ids,
  });
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("x0.pdf")).toBeInTheDocument());

   fireEvent.click(screen.getByLabelText("Select all"));
  fireEvent.click(screen.getByRole("button", { name: "Select all 20 matching" }));
  await waitFor(() => expect(screen.getByText("All 20 matching are selected.")).toBeInTheDocument());

  fireEvent.click(screen.getByText("Delete selected"));
  await waitFor(() => expect(deleted.sort()).toEqual([...ids].sort()));
});

// --- Thumbnail enhancements -----------------------------------------------------------------------

/** Build a feature object matching the DocumentFeature shape used by the test mock. */
function feat(document_id: string, feature: string, status = "done") {
  return { document_id, feature, status, feature_version: 1, attempts: 1, max_attempts: 3 };
}


test("Rich inspection: chevron toggles inline details while document name opens document view", async () => {
  const onOpen = vi.fn();
  mockDocs(
    [
      doc({ id: "a", title: "Report", original_filename: "a.pdf", summary: "A concise summary", document_date: "2025-01-15" }),
      doc({ id: "b", title: "Second", original_filename: "b.pdf", summary: "Second summary" }),
    ],
    [feat("a", "extract"), feat("a", "doc_metadata"), feat("a", "entities"), feat("a", "chunk_embed")],
    [],
    [],
    { a: [{ id: "finance", name: "Finance", color: "teal" }] },
  );
  render(<DocumentsPanel onOpenDocument={onOpen} />);
  const title = await screen.findByRole("button", { name: "Report" });
  expect(title).not.toHaveAttribute("aria-expanded");
  expect(title).not.toHaveAttribute("aria-controls");
  const expanders = screen.getAllByRole("button", { name: "Expand details" });
  expect(expanders[0]).toHaveAttribute("aria-expanded", "false");
  expect(expanders[0]).toHaveAttribute("aria-controls", "document-inline-a");
  expect(screen.queryByText("a.pdf")).not.toBeInTheDocument();

  fireEvent.click(expanders[0]);
  const detail = document.getElementById("document-inline-a");
  expect(detail).not.toBeNull();
  expect(screen.getAllByRole("button", { name: "Collapse details" })[0]).toHaveAttribute("aria-expanded", "true");
  expect(within(detail!).getByText("A concise summary")).toBeInTheDocument();
  expect(within(detail!).getByText("a.pdf")).toBeInTheDocument();
  expect(within(detail!).getByText("Finance")).toBeInTheDocument();
  expect(within(detail!).getByText(/2025/)).toBeInTheDocument();
  expect(within(detail!).getByText("Processing")).toBeInTheDocument();
  expect(within(detail!).getByTitle(/Text extraction from the document/)).toBeInTheDocument();
  expect(onOpen).not.toHaveBeenCalled();

  fireEvent.click(within(detail!).getByRole("button", { name: "Open details" }));
  expect(onOpen).toHaveBeenCalledWith("a");

  // Clicking another row's name opens that document instead of toggling inline details.
  onOpen.mockClear();
  fireEvent.click(screen.getByRole("button", { name: "Second" }));
  expect(onOpen).toHaveBeenCalledWith("b");
  expect(document.getElementById("document-inline-b")).toBeNull();
  expect(document.getElementById("document-inline-a")).not.toBeNull();

  // Clicking row B's chevron (the only remaining "Expand details" button) moves single expansion to B.
  fireEvent.click(screen.getByRole("button", { name: "Expand details" }));
  expect(document.getElementById("document-inline-b")).not.toBeNull();
  expect(document.getElementById("document-inline-a")).toBeNull();
  expect(screen.getAllByRole("button", { name: "Collapse details" })).toHaveLength(1);
  // Chevron click collapses again.
  fireEvent.click(screen.getByRole("button", { name: "Collapse details" }));
  expect(document.getElementById("document-inline-b")).toBeNull();
});


test("filtering away and restoring a document does not restore its stale expansion", async () => {
  const documents = [
    doc({ id: "a", title: "Report", original_filename: "a.pdf", summary: "A concise summary" }),
    doc({ id: "b", title: "Second", original_filename: "b.pdf" }),
  ];
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = new URL(String(input), "http://x");
    if (url.pathname.includes("/api/v1/features") || url.pathname === "/api/v1/categories" || url.pathname === "/api/v1/tags") {
      return new Response("[]", { status: 200 });
    }
    const query = (url.searchParams.get("q") ?? "").toLowerCase();
    const items = documents.filter((item) => (item.title ?? item.original_filename).toLowerCase().includes(query));
    return new Response(JSON.stringify({ items, total: items.length, next_cursor: null }), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<DocumentsPanel />);
  await screen.findByRole("button", { name: "Report" });
  fireEvent.click(screen.getAllByRole("button", { name: "Expand details" })[0]);
  await waitFor(() => expect(document.getElementById("document-inline-a")).not.toBeNull());

  const query = screen.getByRole("combobox", { name: "Search documents" });
  fireEvent.change(query, { target: { value: "Second" } });
  await waitFor(() => expect(screen.queryByRole("button", { name: "Report" })).not.toBeInTheDocument());
  fireEvent.change(query, { target: { value: "" } });
  await screen.findByRole("button", { name: "Report" });
  expect(document.getElementById("document-inline-a")).toBeNull();
});


test("thumbnail +N overflow chip appears when features exceed the size cap for size M (cap=4) (#896)", async () => {
  // Eight features, M cap = 4 -> four hidden -> "+4" chip.
  const features = [
    feat("a", "chunk_embed"),
    feat("a", "doc_classify"),
    feat("a", "doc_metadata"),
    feat("a", "entities"),
    feat("a", "extract"),
    feat("a", "ner"),
    feat("a", "structured_records"),
    feat("a", "thumbnail"),
  ];
  mockDocs([doc({ id: "a", original_filename: "multi.pdf" })], features);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("multi.pdf")).toBeInTheDocument());

  fireEvent.click(screen.getByText("Thumbnails"));

  // Default size is M (cap=4): 8 features -> 4 hidden -> "+4" button visible.
  const overflowBtn = await screen.findByRole("button", { name: /4 more features/ });
  expect(overflowBtn).toHaveTextContent("+4");
  expect(overflowBtn).toHaveAttribute("aria-expanded", "false");

  fireEvent.click(overflowBtn);
  expect(overflowBtn).toHaveAttribute("aria-expanded", "true");
  const list = screen.getByRole("list", { name: /hidden features/i });
  expect(list.textContent).toContain("recs");
  expect(list.textContent).toContain("thumb");
});


test("thumbnail +N chip tooltip includes status for each hidden badge", async () => {
  const features = [
    feat("a", "chunk_embed"),
    feat("a", "doc_classify"),
    feat("a", "doc_metadata"),
    feat("a", "entities"),
    feat("a", "extract"),
    feat("a", "ner"),
    // The 6th feature (past the M cap of 4) has a failed status.
    { ...feat("a", "structured_records"), status: "failed", last_error: "boom" },
  ];
  mockDocs([doc({ id: "a", original_filename: "fail.pdf" })], features);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("fail.pdf")).toBeInTheDocument());

  fireEvent.click(screen.getByText("Thumbnails"));

  const overflowBtn = await screen.findByRole("button", { name: /3 more features/ });
  fireEvent.click(overflowBtn);
  const list = screen.getByRole("list", { name: /hidden features/i });
  expect(list.textContent).toContain("recs");
  expect(list.textContent).toContain("failed");
  expect(list.textContent).toContain("boom");
});


test("tile field chooser toggles Summary off and persists to localStorage", async () => {
  mockDocs([doc({ id: "a", original_filename: "a.pdf", summary: "A brief summary" })]);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("a.pdf")).toBeInTheDocument());

  fireEvent.click(screen.getByText("Thumbnails"));

  // Chosen Layout A shows summary on L; M stays summary-free. Switch to L to verify default visibility.
  expect(screen.queryByText("A brief summary")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("radio", { name: "Large thumbnails" }));
  expect(await screen.findByText("A brief summary")).toBeInTheDocument();

  // Open the field chooser.
  fireEvent.click(screen.getByLabelText("Choose tile fields"));

  // Uncheck Summary.
  const summaryCheckbox = screen.getByRole("checkbox", { name: /Summary/i });
  fireEvent.click(summaryCheckbox);

  // Summary text should no longer appear on the tile.
  await waitFor(() => expect(screen.queryByText("A brief summary")).not.toBeInTheDocument());

  // Verify the change was persisted to localStorage.
  const stored = localStorage.getItem("doktok.docs.tileFields");
  expect(stored).not.toBeNull();
  const parsed = JSON.parse(stored!);
  expect(parsed.summary).toBe(false);
});


test("tile field chooser enables Filename and shows it on the tile", async () => {
  mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("report.pdf")).toBeInTheDocument());

  fireEvent.click(screen.getByText("Thumbnails"));

  // Filename is OFF by default — the meta line should not be present yet.
  // (The title button already shows the filename, but doc-card-meta-filename is separate.)
  fireEvent.click(screen.getByLabelText("Choose tile fields"));
  const filenameCheckbox = screen.getByRole("checkbox", { name: /Filename/i });
  expect(filenameCheckbox).not.toBeChecked();

  // Enable it.
  fireEvent.click(filenameCheckbox);

  await waitFor(() => expect(filenameCheckbox).toBeChecked());
  // localStorage should now have filename: true.
  const stored = localStorage.getItem("doktok.docs.tileFields");
  expect(JSON.parse(stored!).filename).toBe(true);
});


test("thumbnail preview and title open detail without a floating eye overlay (#896)", async () => {
  const onOpen = vi.fn();
  mockDocs([doc({ id: "doc-eye", original_filename: "eye.pdf" })]);
  render(<DocumentsPanel onOpenDocument={onOpen} />);
  await waitFor(() => expect(screen.getByText("eye.pdf")).toBeInTheDocument());

  fireEvent.click(screen.getByText("Thumbnails"));
  const card = await screen.findByRole("article", { name: "eye.pdf" });
  expect(card.querySelector(".doc-card-open")).toBeNull();

  fireEvent.click(within(card).getByRole("button", { name: "Open eye.pdf" }));
  expect(onOpen).toHaveBeenCalledWith("doc-eye");
});


test("thumbnail selection checkbox is present in the DOM for keyboard access (hover reveal is CSS)", async () => {
  mockDocs([doc({ id: "a", original_filename: "kbd.pdf" })]);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("kbd.pdf")).toBeInTheDocument());

  fireEvent.click(screen.getByText("Thumbnails"));

  // The checkbox must be in the DOM (opacity:0 at rest does not remove it from keyboard order).
  expect(await screen.findByLabelText("Select kbd.pdf")).toBeInTheDocument();
});


test("thumbnail selection activates from the padded label area", async () => {
  mockDocs([doc({ id: "a", original_filename: "touch.pdf" })]);
  render(<DocumentsPanel />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));

  const checkbox = await screen.findByLabelText("Select touch.pdf");
  const hitArea = checkbox.parentElement;
  expect(hitArea?.tagName).toBe("LABEL");
  fireEvent.click(hitArea!);

  expect(checkbox).toBeChecked();
  expect(screen.getByText("1 selected")).toBeInTheDocument();
});

// --- Feature group badge collapsing (#521) -------------------------------------------------------

const KG_GROUPS = [
  {
    id: "entities",
    label: "Entities",
    badge_members: ["entities", "ner"],
    reprocess_set: ["entities", "ner", "entity_graph", "relations"],
  },
  {
    id: "knowledge_graph",
    label: "Knowledge graph",
    badge_members: ["entity_graph", "relations"],
    reprocess_set: ["entity_graph", "relations"],
  },
];


test("grouped features render as 2 group chips not 4 individual chips", async () => {
  mockDocs(
    [doc({ id: "a", original_filename: "report.pdf" })],
    [
      feat("a", "entities"),
      feat("a", "ner"),
      feat("a", "entity_graph"),
      feat("a", "relations"),
      feat("a", "chunk_embed"),
    ],
    [],
    KG_GROUPS,
  );
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("report.pdf")).toBeInTheDocument());
  await showColumn("Processing");

  // Two group chips collapse the four KG features.
  expect(screen.getByText("Entities ✓")).toBeInTheDocument();
  expect(screen.getByText("Knowledge graph ✓")).toBeInTheDocument();

  // Individual KG feature labels must NOT appear as standalone chips.
  expect(screen.queryByText("ents ✓")).not.toBeInTheDocument();
  expect(screen.queryByText("names ✓")).not.toBeInTheDocument();
  expect(screen.queryByText("graph ✓")).not.toBeInTheDocument();
  expect(screen.queryByText("rel ✓")).not.toBeInTheDocument();

  // Non-grouped feature (chunk_embed) still renders individually.
  expect(screen.getByText("rag ✓")).toBeInTheDocument();
});


test("clicking the Entities group chip auto-chains the graph (resets the full reprocess_set)", async () => {
  const fetchMock = mockDocs(
    [doc({ id: "a", original_filename: "report.pdf" })],
    [feat("a", "entities"), feat("a", "ner"), feat("a", "entity_graph"), feat("a", "relations")],
    [],
    KG_GROUPS,
  );
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("report.pdf")).toBeInTheDocument());
  await showColumn("Processing");

  // Per-doc group reprocess must reset the group's FULL reprocess_set - including entity_graph +
  // relations - so the graph rebuilds too, not just the entities/ner badge members.
  fireEvent.click(screen.getByRole("button", { name: "Entities ✓" }));
  for (const feature of ["entities", "ner", "entity_graph", "relations"]) {
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        `/api/v1/documents/a/features/${feature}/retry`,
        expect.objectContaining({ method: "POST" }),
      ),
    );
  }
});


test("group chip shows worst-of member status and lists members in tooltip", async () => {
  mockDocs(
    [doc({ id: "a", original_filename: "report.pdf" })],
    [
      feat("a", "entities", "done"),
      { ...feat("a", "ner", "failed"), last_error: "NER timeout" },
    ],
    [],
    KG_GROUPS,
  );
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("report.pdf")).toBeInTheDocument());
  await showColumn("Processing");

  // Worst-of failed: the group chip shows the failed glyph.
  const groupChip = screen.getByText("Entities ✗");
  expect(groupChip).toBeInTheDocument();

  // Tooltip lists each member with its status glyph.
  const title = groupChip.getAttribute("title") ?? "";
  expect(title).toContain("ents ✓");
  expect(title).toContain("names ✗");
});


test("non-grouped features still render individually when no group member is present", async () => {
  mockDocs(
    [doc({ id: "a", original_filename: "report.pdf" })],
    [feat("a", "chunk_embed", "done")],
    [],
    KG_GROUPS,
  );
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText("report.pdf")).toBeInTheDocument());
  await showColumn("Processing");

  // chunk_embed is not in any group: renders as the "rag" individual chip.
  expect(screen.getByText("rag ✓")).toBeInTheDocument();

  // No group CHIP appears when no group members are present for the doc. The group names still show
  // as options in the reprocess dropdown, so scope this to the chip buttons (not any text).
  expect(screen.queryByRole("button", { name: /^Entities/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /^Knowledge graph/ })).not.toBeInTheDocument();
});


test("toolbar reprocess-all runs a group via the dropdown + group endpoint", async () => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.includes("/api/v1/features/catalog")) return new Response("[]", { status: 200 });
    if (url.includes("/api/v1/features/groups")) {
      return new Response(JSON.stringify(KG_GROUPS), { status: 200 });
    }
    if (url.includes("/api/v1/documents/features/group/entities/reprocess-all") && init?.method === "POST") {
      return new Response(
        JSON.stringify({ status: "queued", count: 5, features: ["entities", "ner"] }),
        { status: 200 },
      );
    }
    if (url.includes("/api/v1/features")) return new Response("[]", { status: 200 });
    if (url.includes("/api/v1/categories")) return new Response("[]", { status: 200 });
    return new Response(JSON.stringify({ items: [], total: 0, next_cursor: null }), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  vi.spyOn(window, "confirm").mockReturnValue(true);

  render(<DocumentsPanel />);
  // Pick the "Entities" group in the reprocess-all dropdown (groups fetched on mount), then run it.
  const select = await screen.findByLabelText("Group or feature to reprocess for all documents");
  expect(select.closest(".docs-reprocess-control")).not.toBeNull();
  expect(select.closest(".docs-filter-actions")).not.toBeNull();
  fireEvent.change(select, { target: { value: "group:entities" } });
  fireEvent.click(screen.getByRole("button", { name: "Reprocess all" }));

  // Confirm dialog mentions the group label and its members.
  await waitFor(() => expect(window.confirm).toHaveBeenCalled());
  expect((window.confirm as ReturnType<typeof vi.fn>).mock.calls[0][0]).toContain("Entities");
  expect((window.confirm as ReturnType<typeof vi.fn>).mock.calls[0][0]).toContain("entities, ner");

  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/documents/features/group/entities/reprocess-all",
      expect.objectContaining({ method: "POST" }),
    ),
  );
  await waitFor(() =>
    expect(screen.getByRole("status")).toHaveTextContent(/Re-queued Entities for 5 documents/),
  );
});


test("reprocess-all button confirms then calls endpoint and shows returned count", async () => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.includes("/api/v1/features/catalog")) {
      return new Response(
        JSON.stringify([{ name: "entities", version: 3, label: "Entities & keywords", description: "..." }]),
        { status: 200 },
      );
    }
    if (url.includes("/reprocess-all") && init?.method === "POST") {
      return new Response(JSON.stringify({ status: "queued", count: 7 }), { status: 200 });
    }
    if (url.includes("/api/v1/features")) return new Response("[]", { status: 200 });
    if (url.includes("/api/v1/categories")) return new Response("[]", { status: 200 });
    return new Response(JSON.stringify({ items: [], total: 0, next_cursor: null }), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  vi.spyOn(window, "confirm").mockReturnValue(true);

  render(<DocumentsPanel />);
  await waitFor(() =>
    expect(
      screen.getByLabelText("Group or feature to reprocess for all documents"),
    ).toBeInTheDocument(),
  );

  fireEvent.change(screen.getByLabelText("Group or feature to reprocess for all documents"), {
    target: { value: "entities" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Reprocess all" }));

  await waitFor(() => expect(window.confirm).toHaveBeenCalledWith(expect.stringContaining("every document")));

  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/documents/features/entities/reprocess-all",
      expect.objectContaining({ method: "POST" }),
    ),
  );
  await waitFor(() =>
    expect(screen.getByRole("status")).toHaveTextContent(/Re-queued Entities & keywords for 7 documents/),
  );
});


test("a resized Processing column survives leaving and remounting the panel (#522)", async () => {
  mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  const first = render(<DocumentsPanel />);
  await showColumn("Processing");
  const procHeader = await screen.findByRole("columnheader", { name: /Processing/ });
  const before = procHeader.style.width;
  const resizer = within(procHeader).getByRole("separator");
  fireEvent.mouseDown(resizer, { clientX: 500 });
  fireEvent.mouseMove(document, { clientX: 620 });
  fireEvent.mouseUp(document);
  const widened = procHeader.style.width;
  expect(widened).not.toBe(before);
  // The layout was persisted before the unmount.
  const saved = JSON.parse(localStorage.getItem("documents-table-v2") ?? "{}");
  expect(saved.columnSizing?.processing).toBeGreaterThan(0);
  first.unmount();

  render(<DocumentsPanel />);
  const remounted = await screen.findByRole("columnheader", { name: /Processing/ });
  expect(remounted.style.width).toBe(widened);
});


test("the documents view mode persists across remounts (#522)", async () => {
  mockDocs([doc({ id: "a", original_filename: "note.txt" })]);
  const first = render(<DocumentsPanel />);
  await showColumn("Processing");
  await screen.findByRole("columnheader", { name: /Processing/ });
  fireEvent.click(screen.getByRole("button", { name: "Thumbnails" }));
  await waitFor(() =>
    expect(screen.getByLabelText("Select all loaded documents")).toBeInTheDocument(),
  );
  first.unmount();

  render(<DocumentsPanel />);
  // The remount restores the thumbnails view (not the list).
  await waitFor(() =>
    expect(screen.getByLabelText("Select all loaded documents")).toBeInTheDocument(),
  );
  expect(screen.queryByRole("columnheader", { name: /Processing/ })).not.toBeInTheDocument();
});


test("the status filter persists across remounts (#522)", async () => {
  const fetchMock = mockDocs([doc({ id: "a", original_filename: "note.txt" })]);
  const first = render(<DocumentsPanel />);
  await screen.findByText("note.txt");
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Failed" }));
  fireEvent.click(screen.getByRole("button", { name: /Show .* documents/ }));
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(([u]) => String(u).includes("status=failed")),
    ).toBe(true),
  );
  first.unmount();

  render(<DocumentsPanel />);
  await screen.findByText("note.txt");
  fireEvent.click(screen.getByRole("button", { name: "Filters (1)" }));
  expect(screen.getByRole("checkbox", { name: "Failed" })).toBeChecked();
});


test("an App deep-link (initialCategory) wins over the stored filter prefs (#522)", async () => {
  localStorage.setItem("doktok.docs.ui", JSON.stringify({ category: "stored-cat" }));
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/v1/features/catalog")) return new Response("[]", { status: 200 });
      if (url.includes("/api/v1/features/groups")) return new Response("[]", { status: 200 });
      if (url.includes("/api/v1/features")) return new Response("[]", { status: 200 });
      if (url.includes("/api/v1/tags")) return new Response("[]", { status: 200 });
      if (url.includes("/api/v1/categories")) {
        return new Response(
          JSON.stringify([
            { name: "stored-cat", document_count: 1 },
            { name: "deep-cat", document_count: 2 },
          ]),
          { status: 200 },
        );
      }
      return new Response(
        JSON.stringify({
          items: [doc({ id: "a", original_filename: "note.txt" })],
          total: 1,
          next_cursor: null,
        }),
        { status: 200 },
      );
    }),
  );
  render(<DocumentsPanel initialCategory="deep-cat" />);
  await screen.findByText("note.txt");
  fireEvent.click(screen.getByRole("button", { name: "Filters (1)" }));
  expect(await screen.findByRole("checkbox", { name: "deep-cat 2" })).toBeChecked();
});


test("the bulk Tags dialog assigns the picked tags to the selection (#548)", async () => {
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
  const calls: { url: string; method: string; body?: string }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? "GET";
      calls.push({ url, method, body: init?.body as string | undefined });
      if (url === "/api/v1/tags")
        return new Response(JSON.stringify([TAG_A, TAG_B]), { status: 200 });
      if (url.endsWith("/documents/tags:bulk"))
        return new Response(JSON.stringify({ updated: 2 }), { status: 200 });
      if (url.includes("/api/v1/features/catalog")) return new Response("[]", { status: 200 });
      if (url.includes("/api/v1/features/groups")) return new Response("[]", { status: 200 });
      if (url.includes("/api/v1/features")) return new Response("[]", { status: 200 });
      if (url.includes("/api/v1/categories")) return new Response("[]", { status: 200 });
      return new Response(
        JSON.stringify({
          items: [
            doc({ id: "a", original_filename: "a.txt" }),
            doc({ id: "b", original_filename: "b.txt" }),
          ],
          total: 2,
          next_cursor: null,
        }),
        { status: 200 },
      );
    }),
  );
  render(<DocumentsPanel />);
  await screen.findByText("a.txt");
   fireEvent.click(screen.getByRole("checkbox", { name: "Select a.txt" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Select b.txt" }));
  fireEvent.click(screen.getByRole("button", { name: "Tags…" }));
  const dialog = await screen.findByRole("dialog", { name: "Bulk tag update" });
  fireEvent.click(within(dialog).getByRole("checkbox", { name: /Rome Trip/ }));
  fireEvent.click(within(dialog).getByRole("button", { name: "Apply" }));
  await waitFor(() => expect(screen.getByText(/2 document\(s\) updated/)).toBeInTheDocument());
  const bulk = calls.find((c) => c.url.endsWith("/documents/tags:bulk"));
  const body = JSON.parse(bulk!.body!);
  expect(body.add).toEqual(["t1"]);
  expect(body.remove).toEqual([]);
  expect(body.document_ids.sort()).toEqual(["a", "b"]);
});

// ---- Tag chips + tag filter (#549) ----

const TAG_A_549 = {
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


test("tag chips render in the list and clicking one filters to that tag (#549)", async () => {
  const fetchMock = mockDocs([doc({ id: "a", original_filename: "a.txt" })], [], [], [], {
    a: [{ id: "t1", name: "Rome Trip", color: "teal" }],
  });
  render(<DocumentsPanel />);
  await waitFor(() =>
    expect(document.querySelector(".docs-filter-controls")).toHaveAttribute("aria-busy", "false"),
  );
  await showColumn("Tags");
  const chip = await screen.findByRole("button", { name: "Rome Trip" });
  fireEvent.click(chip);
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(([u]) => String(u).includes("tag=t1")),
    ).toBe(true),
  );
});


test("tag badges stack on the thumbnail image and filter by tag on click (#549, #1288)", async () => {
  const fetchMock = mockDocs([doc({ id: "a", original_filename: "a.txt" })], [], [], [], {
    a: [{ id: "t1", name: "Rome Trip", color: "teal" }],
  });
  render(<DocumentsPanel />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));
  const chip = await screen.findByRole("button", { name: "Filter by tag Rome Trip" });
  expect(chip.closest(".doc-card-thumb-wrap .thumb-tstack")).not.toBeNull();
  fireEvent.click(chip);
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(([u]) => String(u).includes("/api/v1/documents?") && String(u).includes("tag=t1")),
    ).toBe(true),
  );
});


test("the Tags picker filters the query with the match mode and persists (#549)", async () => {
  const calls: { url: string; method: string; body?: string }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, method: init?.method ?? "GET", body: init?.body as string | undefined });
      if (url === "/api/v1/tags") return new Response(JSON.stringify([TAG_A_549]), { status: 200 });
      if (url.includes("/api/v1/features")) return new Response("[]", { status: 200 });
      if (url.includes("/api/v1/categories")) return new Response("[]", { status: 200 });
      return new Response(
        JSON.stringify({
          items: [doc({ id: "a", original_filename: "a.txt" })],
          total: 1,
          next_cursor: null,
        }),
        { status: 200 },
      );
    }),
  );
  render(<DocumentsPanel />);
  fireEvent.click(screen.getByRole("button", { name: "Tags" }));
  const dialog = await screen.findByRole("dialog", { name: "Tags" });
  fireEvent.click(await within(dialog).findByRole("button", { name: /Rome Trip/ }));
  fireEvent.click(within(dialog).getByRole("button", { name: "Any" }));
  await waitFor(() =>
    expect(
      calls.some((c) => c.url.includes("tag=t1") && c.url.includes("tag_match=any")),
    ).toBe(true),
  );
  // The selection persists via the synced per-user prefs.
  const prefs = JSON.parse(localStorage.getItem("doktok.docs.ui") ?? "{}");
  expect(prefs.tags).toEqual(["t1"]);
  expect(prefs.tagMatch).toBe("any");
});


test("the status filter offers Quarantined (audit F6)", async () => {
  mockDocs([]);
  render(<DocumentsPanel />);
  await waitFor(() =>
    expect(screen.getByText(/No documents match this filter/i)).toBeInTheDocument(),
  );
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  expect(screen.getByRole("checkbox", { name: "Quarantined" })).toBeInTheDocument();
});


test("a failed document row offers Reprocess, which reingests it (audit F6)", async () => {
  vi.spyOn(window, "confirm").mockReturnValue(true);
  const fetchMock = mockDocs([
    doc({ id: "fail-1", original_filename: "broken.pdf", status: "failed" }),
  ]);
  render(<DocumentsPanel />);
  await waitFor(() =>
    expect(document.querySelector(".docs-filter-controls")).toHaveAttribute("aria-busy", "false"),
  );
  const button = await screen.findByRole("button", { name: /Reprocess/i });
  fireEvent.click(button);
  await waitFor(() =>
    expect(
      (
        fetchMock.mock.calls as unknown as [RequestInfo | URL, RequestInit?][]
      ).some(
        ([input, init]) =>
          String(input).includes("/api/v1/documents/fail-1/reingest") && init?.method === "POST",
      ),
    ).toBe(true),
  );
});

// ---- Simple / Advanced document views ----


test("Simple lists Document, Category, Document date, and Status with document-level health", async () => {
  const onOpen = vi.fn();
  mockDocs(
    [doc({ id: "a", original_filename: "report.pdf", title: "Report", document_date: "2026-01-15" })],
    [],
    [],
    [],
    {},
    {
      processing: {
        a: {
          extraction_method: "text",
          ocr_outcome: "not_needed",
          page_count: 1,
          normalized_from_mime: "application/pdf",
          status: "active",
          features_done: 4,
          features_failed: 0,
        },
      },
      stats: { a: { entity_count: 2, chunk_count: 3, category: "Invoices" } },
    },
  );
  render(<DocumentsPanel mode="simple" onOpenDocument={onOpen} />);

  await screen.findByRole("button", { name: "Report" });
  const headers = screen.getAllByRole("columnheader");
  expect(headers.map((header) => header.textContent?.replace("⚠", "").trim()).slice(-4)).toEqual([
    "Document",
    "Category",
    "Document date Document date is extracted from the document's content and may be inaccurate — it is not the system ingest time.",
    "Status",
  ]);
  expect(screen.getByRole("checkbox", { name: "Select report.pdf" })).toBeInTheDocument();
  expect(screen.getByText("Invoices")).toBeInTheDocument();
  expect(screen.getByText("Ready", { selector: ".doc-health" })).toBeInTheDocument();
  expect(screen.getByTitle(/Ingested \(system\)/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Report" }));
  expect(onOpen).toHaveBeenCalledWith("a");
});


test("Simple Option E: selection banner Tag/Favorite/Delete/Download without reingest/reprocess (#1317)", async () => {
  const fetchMock = mockDocs(
    [doc({ id: "a", original_filename: "report.pdf" })],
    [],
    [{ name: "entities", version: 3, label: "Entities", description: "..." }],
  );
  render(<DocumentsPanel mode="simple" />);
  await screen.findByText("report.pdf");

  expect(screen.getByRole("button", { name: "Layout" })).toHaveAttribute("aria-expanded", "false");
  expect(document.querySelector(".docs-simple-below-count")).toHaveTextContent("1 of 1 documents");
  expect(screen.queryByRole("button", { name: "Refresh" })).toBeNull();

  fireEvent.click(screen.getByLabelText("Select report.pdf"));
  const toolbar = screen.getByRole("toolbar", { name: "Actions for selected documents" });
  expect(toolbar).toHaveTextContent("1 selected");
  expect(within(toolbar).getByRole("button", { name: "Tag" })).toBeInTheDocument();
  expect(within(toolbar).getByRole("button", { name: "Favorite" })).toBeInTheDocument();
  expect(within(toolbar).getByRole("button", { name: "Delete" })).toBeInTheDocument();
  expect(within(toolbar).getByRole("button", { name: "Download" })).toBeInTheDocument();
  expect(within(toolbar).queryByRole("button", { name: "Reingest selected" })).toBeNull();
  expect(within(toolbar).queryByRole("button", { name: "Reprocess" })).toBeNull();
  expect(screen.queryByRole("region", { name: "Reprocess all documents" })).toBeNull();

  // Sticky top block wraps search, icon bar and selection banner; count line stays below sticky
  const sticky = document.querySelector(".docs-simple-sticky-top") as HTMLElement;
  expect(sticky).not.toBeNull();
  expect(sticky.contains(toolbar)).toBe(true);
  expect(sticky.contains(screen.getByRole("button", { name: "Layout" }))).toBe(true);
  expect(sticky.contains(document.querySelector(".docs-simple-below-count"))).toBe(false);

  vi.spyOn(window, "confirm").mockReturnValue(true);
  fireEvent.click(within(toolbar).getByRole("button", { name: "Delete" }));
  await waitFor(() =>
    expect(
      (fetchMock.mock.calls as unknown as [RequestInfo | URL, RequestInit?][]).some(([, init]) => init?.method === "DELETE"),
    ).toBe(true),
  );
});

test("Simple sorts via inline Sort chips and auto-collapses rather than the Document header", async () => {
  const fetchMock = mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  const { container } = render(<DocumentsPanel mode="simple" />);
  await screen.findByText("report.pdf");

  const documentLabel = Array.from(container.querySelectorAll(".datatable-th-label")).find((el) =>
    el.textContent?.trim().startsWith("Document"),
  );
  expect(documentLabel).toBeTruthy();
  const callCount = fetchMock.mock.calls.length;
  fireEvent.click(documentLabel!);
  expect(fetchMock.mock.calls.length).toBe(callCount);
  expect(fetchMock.mock.calls.some(([input]) => String(input).includes("sort=title"))).toBe(false);

  fireEvent.click(screen.getByRole("button", { name: "Sort" }));
  const group = screen.getByRole("group", { name: "Sort options" });
  fireEvent.click(within(group).getByRole("button", { name: "Title A–Z" }));
  expect(screen.queryByRole("group", { name: "Sort options" })).toBeNull();
  await waitFor(() =>
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes("sort=title"))).toBe(true),
  );
});

test("Simple Option A: Filter opens modal dialog with draft apply while Layout stays inline", async () => {
  const fetchMock = mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  render(<DocumentsPanel mode="simple" />);
  await screen.findByText("report.pdf");

  expect(screen.queryByRole("tab", { name: "Tiles" })).toBeNull();
  expect(document.querySelector(".docs-simple-below-count")).toHaveTextContent("1 of 1 documents");

  fireEvent.click(screen.getByRole("button", { name: /^Filters/ }));
    const dialog = screen.getByRole("dialog", { name: "Filters" });
  expect(screen.queryByRole("region", { name: "Quick filters" })).toBeNull();
  fireEvent.click(within(dialog).getByRole("checkbox", { name: "Processing" }));
  expect(fetchMock.mock.calls.some(([input]) => String(input).includes("status=processing"))).toBe(false);
  fireEvent.click(within(dialog).getByRole("button", { name: /Show .* documents/ }));
  await waitFor(() =>
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes("status=processing"))).toBe(true),
  );
  expect(screen.queryByRole("dialog", { name: "Filters" })).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "Layout" }));
  fireEvent.click(screen.getByRole("button", { name: "List view" }));
  expect(screen.queryByRole("group", { name: "View layout" })).toBeNull();
  await screen.findByRole("button", { name: "Layout" });
});

test("mode changes preserve query state and all loaded pages", async () => {
  const all = Array.from({ length: 60 }, (_, i) =>
    doc({ id: `d${i}`, original_filename: `d${i}.pdf` }),
  );
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.includes("/api/v1/features/catalog")) return new Response("[]", { status: 200 });
    if (url.includes("/api/v1/features/groups")) return new Response("[]", { status: 200 });
    if (url.includes("/api/v1/features")) return new Response("[]", { status: 200 });
    if (url.includes("/api/v1/categories")) return new Response("[]", { status: 200 });
    const start = Number(new URL(url, "http://x").searchParams.get("cursor") ?? "0");
    const items = all.slice(start, start + 50);
    const nextStart = start + 50;
    return new Response(
      JSON.stringify({
        items,
        total: all.length,
        next_cursor: nextStart < all.length ? String(nextStart) : null,
      }),
      { status: 200 },
    );
  });
  vi.stubGlobal("fetch", fetchMock);

  const { rerender } = render(<DocumentsPanel mode="simple" />);
  await screen.findByText(/Showing 50 of 60/);
  fireEvent.change(screen.getByLabelText("Search documents"), { target: { value: "report" } });
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(([input]) => String(input).includes("q=report")),
    ).toBe(true),
  );
  fireEvent.click(screen.getByRole("button", { name: "Load more" }));
  await screen.findByText(/Showing 60 of 60/);
  expect(screen.getByText("d59.pdf")).toBeInTheDocument();

  rerender(<DocumentsPanel mode="advanced" />);
  expect(screen.getByLabelText("Search documents")).toHaveValue("report");
  expect(screen.getByText(/Showing 60 of 60/)).toBeInTheDocument();
  expect(screen.getByText("d59.pdf")).toBeInTheDocument();

  rerender(<DocumentsPanel mode="simple" />);
  expect(screen.getByLabelText("Search documents")).toHaveValue("report");
  expect(screen.getByText(/Showing 60 of 60/)).toBeInTheDocument();
  expect(screen.getByText("d59.pdf")).toBeInTheDocument();
});


test("mode changes preserve selection and Simple keeps simple bulk actions (#1317)", async () => {
  mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  const { rerender } = render(<DocumentsPanel mode="advanced" />);
  await waitFor(() =>
    expect(document.querySelector(".docs-filter-controls")).toHaveAttribute("aria-busy", "false"),
  );
  fireEvent.click(await screen.findByLabelText("Select report.pdf"));
  expect(screen.getByText("1 selected")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Tags…" })).toBeInTheDocument();
  expect(document.querySelector(".docs-simple-sticky-top")).toBeNull();

  rerender(<DocumentsPanel mode="simple" />);
  expect(screen.getByText("1 selected")).toBeInTheDocument();
  const toolbar = screen.getByRole("toolbar", { name: "Actions for selected documents" });
  expect(within(toolbar).getByRole("button", { name: "Delete" })).toBeInTheDocument();
  expect(within(toolbar).getByRole("button", { name: "Tag" })).toBeInTheDocument();
  expect(within(toolbar).getByRole("button", { name: "Favorite" })).toBeInTheDocument();
  expect(within(toolbar).queryByRole("button", { name: "Reingest selected" })).toBeNull();
  expect(document.querySelector(".docs-simple-sticky-top")).not.toBeNull();

  rerender(<DocumentsPanel mode="advanced" />);
  expect(screen.getByText("1 selected")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Tags…" })).toBeInTheDocument();
  expect(screen.getByLabelText("Select report.pdf")).toBeChecked();
});

test.each([
  { status: "failed", health: "Failed", featuresFailed: 0 },
  { status: "processing", health: "Processing", featuresFailed: 0 },
  { status: "active", health: "Needs attention", featuresFailed: 1 },
])("Simple thumbnails use shared $health health instead of raw $status status", async ({ status, health, featuresFailed }) => {
  mockDocs(
    [doc({ id: "a", original_filename: "report.pdf", status })],
    [],
    [],
    [],
    {},
    {
      processing: {
        a: {
          extraction_method: "text",
          ocr_outcome: "not_needed",
          page_count: 1,
          normalized_from_mime: "application/pdf",
          status,
          features_done: 4,
          features_failed: featuresFailed,
        },
      },
    },
  );
  render(<DocumentsPanel mode="simple" />);
  await openSimpleThumbnails();

  await waitFor(() =>
    expect(screen.getByText(health, { selector: ".status-micro" })).toBeVisible(),
  );
  expect(screen.queryByText(status, { selector: ".status-micro" })).not.toBeInTheDocument();
});


test("Simple thumbnail articles keep only essential fields and native open controls", async () => {
  const onOpen = vi.fn();
  mockDocs(
    [
      doc({
        id: "a",
        original_filename: "report.pdf",
        title: "Report",
        document_date: "2026-01-15",
        summary: "Operational summary",
      }),
    ],
    [feat("a", "chunk_embed")],
    [],
    [],
    { a: [{ id: "t1", name: "Rome Trip", color: "teal" }] },
    { stats: { a: { entity_count: 2, chunk_count: 3, category: "Invoices" } } },
  );
  render(<DocumentsPanel mode="simple" onOpenDocument={onOpen} />);
  await openSimpleThumbnails();

  const card = await screen.findByRole("article", { name: "Report" });
  expect(within(card).getByRole("heading", { name: "Report" })).toBeVisible();
  expect(within(card).getByText("Invoices")).toBeVisible();
  expect(within(card).getByText(new Date("2026-01-15").toLocaleDateString())).toBeVisible();
  expect(within(card).getByText("Ready", { selector: ".status-micro" })).toBeVisible();
  expect(within(card).queryByText("Operational summary")).not.toBeInTheDocument();
  expect(within(card).queryByRole("button", { name: "Rome Trip" })).not.toBeInTheDocument();
  expect(card.querySelector(".feature-chips")).not.toBeInTheDocument();
  expect(screen.queryByLabelText("Choose tile fields")).not.toBeInTheDocument();

  const preview = await within(card).findByAltText("Preview of Report");
  expect(preview).toHaveAttribute("loading", "lazy");
  const previewButton = within(card).getByRole("button", { name: "Open Report" });
  fireEvent.click(previewButton);
  expect(onOpen).toHaveBeenCalledWith("a");
});


test("Simple thumbnail image failure falls back to a native MIME button after 404 retries", async () => {
  vi.useFakeTimers();
  try {
    const onOpen = vi.fn();
    const baseFetch = mockDocs([
      doc({ id: "a", original_filename: "report.pdf", detected_mime: "application/pdf" }),
    ]);
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        if (String(input).includes("/thumbnail")) return new Response(null, { status: 404 });
        return baseFetch(input);
      }),
    );
    render(<DocumentsPanel mode="simple" onOpenDocument={onOpen} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(100); });
    openSimpleThumbnails();

    // 404 retries at 2s/6s/15s (~23s total) before onError latches the fallback glyph.
    for (let i = 0; i < 50; i++) {
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      if (screen.getByRole("button", { name: "Open report.pdf preview" }).textContent?.includes("PDF")) break;
    }

    const fallback = screen.getByRole("button", { name: "Open report.pdf preview" });
    expect(fallback.tagName).toBe("BUTTON");
    expect(fallback).toHaveTextContent("PDF");
    fireEvent.click(fallback);
    expect(onOpen).toHaveBeenCalledWith("a");
  } finally {
    vi.useRealTimers();
  }
});


test("thumbnail fallback recovers automatically once doc status changes and thumbnail becomes available (#1085)", async () => {
  vi.useFakeTimers();
  try {
    let docStatus = "processing";
    let thumbGenerated = false;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/thumbnail")) {
        return thumbGenerated
          ? new Response(new Blob(["img"], { type: "image/webp" }), { status: 200 })
          : new Response(null, { status: 404 });
      }
      if (url.includes("/api/v1/features")) return new Response("[]", { status: 200 });
      if (url.includes("/api/v1/categories") || url.includes("/api/v1/tags")) return new Response("[]", { status: 200 });
      return new Response(
        JSON.stringify({
          items: [
            doc({
              id: "a",
              original_filename: "report.pdf",
              detected_mime: "application/pdf",
              status: docStatus,
            }),
          ],
          total: 1,
          next_cursor: null,
        }),
        { status: 200 },
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<DocumentsPanel mode="simple" />);
    await act(async () => { await vi.advanceTimersByTimeAsync(100); });
    openSimpleThumbnails();

    for (let i = 0; i < 50; i++) {
      await act(async () => { await vi.advanceTimersByTimeAsync(1000); });
      if (document.querySelector(".doc-thumb-fallback")?.textContent?.includes("PDF")) break;
    }
    expect(document.querySelector(".doc-thumb-fallback")).toHaveTextContent("PDF");
    expect(document.querySelector('img[alt="Preview of report.pdf"]')).toBeNull();

    docStatus = "active";
    thumbGenerated = true;
    // Next 4s background poll picks up the new status -> new cacheKey resets imgFailed and reloads.
    for (let i = 0; i < 30; i++) {
      await act(async () => { await vi.advanceTimersByTimeAsync(500); });
      if (document.querySelector('img[alt="Preview of report.pdf"]')) break;
    }
    const img = document.querySelector('img[alt="Preview of report.pdf"]') as HTMLImageElement | null;
    expect(img).not.toBeNull();
    expect(img!.getAttribute("src")).toMatch(/^blob:/);
    expect(document.querySelector(".doc-thumb-fallback")).toBeNull();
  } finally {
    vi.useRealTimers();
  }
});


test("Load more reuses already loaded thumbnails from cache without re-downloading them (#1085)", async () => {
  const all = Array.from({ length: 60 }, (_, i) => doc({ id: `d${i}`, original_filename: `d${i}.pdf` }));
  const fetchedThumbs: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes("/thumbnail")) {
      fetchedThumbs.push(url);
      return new Response(new Blob(["img"], { type: "image/webp" }), { status: 200 });
    }
    if (url.includes("/api/v1/features")) return new Response("[]", { status: 200 });
    if (url.includes("/api/v1/categories") || url.includes("/api/v1/tags")) return new Response("[]", { status: 200 });
    const start = Number(new URL(url, "http://x").searchParams.get("cursor") ?? "0");
    return new Response(
      JSON.stringify({
        items: all.slice(start, start + 50),
        total: all.length,
        next_cursor: start + 50 < all.length ? String(start + 50) : null,
      }),
      { status: 200 },
    );
  });
  vi.stubGlobal("fetch", fetchMock);

  render(<DocumentsPanel />);
  await screen.findByText("d0.pdf");
  fireEvent.click(screen.getByRole("button", { name: "Thumbnails" }));
  await waitFor(() => {
    const unique = new Set(fetchedThumbs);
    expect(unique.size).toBe(50);
  });

  fetchedThumbs.length = 0;
  fireEvent.click(screen.getByRole("button", { name: "Load more" }));
  await screen.findByText(/Showing 60 of 60/);
  await waitFor(() => {
    const unique = new Set(fetchedThumbs);
    expect(unique.size).toBe(10);
  });
  for (const u of fetchedThumbs) {
    expect(u).toMatch(/\/api\/v1\/documents\/d(5[0-9])\/thumbnail/);
  }
});


test("Simple per-row choice persists without exposing Advanced field choices (#1317)", async () => {
  mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  const { unmount } = render(<DocumentsPanel mode="simple" />);
  await openSimpleThumbnails();
  fireEvent.click(screen.getByRole("button", { name: "Layout" }));
  fireEvent.click(screen.getByRole("button", { name: "1 per row" }));
  expect(localStorage.getItem("doktok.docs.phonePerRow")).toBe("1");
  expect(screen.queryByRole("radio", { name: "Large thumbnails" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Fields" })).toBeNull();
  unmount();

  render(<DocumentsPanel mode="simple" />);
  await screen.findByText("report.pdf");
  expect(screen.getByRole("grid", { name: "Documents thumbnail grid" })).toHaveAttribute("aria-colcount", "1");
});

test("Advanced thumbnail articles retain selection, badges, actions, and tile fields", async () => {
  const features = [
    feat("a", "chunk_embed"),
    feat("a", "doc_classify"),
    feat("a", "doc_metadata"),
    feat("a", "entities"),
    feat("a", "extract"),
    feat("a", "ner"),
    feat("a", "structured_records"),
    feat("a", "thumbnail"),
  ];
  mockDocs([
    doc({
      id: "a",
      original_filename: "report.pdf",
      title: "Report",
      status: "failed",
      document_date: "2026-01-15",
      summary: "A brief summary",
    }),
  ], features);
  render(<DocumentsPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));

  const card = await screen.findByRole("article", { name: "Report" });
  expect(within(card).getByLabelText("Select report.pdf")).toBeInTheDocument();
  expect(within(card).getByRole("button", { name: "Reprocess" })).toBeInTheDocument();
  expect(card.querySelector(".doc-card-open")).toBeNull();
  expect(within(card).getByRole("button", { name: "Open Report" })).toBeInTheDocument();
  expect(within(card).getByText("+4")).toBeInTheDocument();
  expect(card.querySelector(".tile-feature-chips")).toBeInTheDocument();
  // #905: failed cards show already-obtained summary on M as well as L (healthy M stays summary-free).
  expect(screen.getByText("A brief summary")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("radio", { name: "Large thumbnails" }));
  expect(await within(card).findByText("A brief summary")).toBeInTheDocument();
  expect(within(card).getByText(new Date("2026-01-15").toLocaleDateString())).toBeInTheDocument();
  expect(screen.getByLabelText("Choose tile fields")).toBeInTheDocument();
});


// ---- Filter disclosure, applied chips, and shared snapshots ----


test("desktop filter changes retain current rows without a scroll jump while the replacement loads", async () => {
  const replacement = (() => {
    let resolve!: (page: DocumentPage) => void;
    const promise = new Promise<DocumentPage>((done) => {
      resolve = done;
    });
    return { promise, resolve };
  })();
  const scrollTo = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/tokens/suggest")) return new Response("[]", { status: 200 });
      if (url.includes("/api/v1/tags")) return new Response("[]", { status: 200 });
      if (url.includes("/api/v1/features")) return new Response("[]", { status: 200 });
      if (url.includes("/api/v1/categories")) return new Response("[]", { status: 200 });
      if (url.includes("/api/v1/documents") && url.includes("status=failed")) {
        return new Response(JSON.stringify(await replacement.promise), { status: 200 });
      }
      return new Response(
        JSON.stringify({
          items: [doc({ id: "current", original_filename: "current.pdf" })],
          total: 1,
          next_cursor: null,
        }),
        { status: 200 },
      );
    }),
  );
  render(<DocumentsPanel />);
  await screen.findByText("current.pdf");

  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Failed" }));
  fireEvent.click(screen.getByRole("button", { name: /Show .* documents/ }));

  expect(screen.getByText("current.pdf")).toBeInTheDocument();
  expect(document.querySelector(".docs-filter-controls")).toHaveAttribute("aria-busy", "true");
  expect(scrollTo).not.toHaveBeenCalled();
  replacement.resolve({ items: [], total: 0, next_cursor: null });
  await screen.findByText("No documents match this filter.");
});


test("Clear all preserves view and order while resetting selection, loaded window, and legacy filters", async () => {
  localStorage.setItem(
    "doktok.docs.ui",
    JSON.stringify({
      view: "thumbnails",
      query: "report",
      statuses: ["active"],
      categories: ["Invoices"],
      tags: ["t1"],
      tagMatch: "any",
      needsAttention: true,
      unidentifiable: true,
      tokens: ["Acme"],
      tokenMatch: "any",
      sort: "title",
      dir: "asc",
    }),
  );
  const all = Array.from({ length: 60 }, (_, i) =>
    doc({ id: `d${i}`, original_filename: `d${i}.pdf` }),
  );
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes("/api/v1/tokens/suggest") || url.includes("/api/v1/tags")) {
      return new Response("[]", { status: 200 });
    }
    if (url.includes("/api/v1/features")) return new Response("[]", { status: 200 });
    if (url.includes("/api/v1/categories")) return new Response("[]", { status: 200 });
    const start = Number(new URL(url, "http://x").searchParams.get("cursor") ?? "0");
    const items = all.slice(start, start + 50);
    const nextStart = start + 50;
    return new Response(
      JSON.stringify({
        items,
        total: all.length,
        next_cursor: nextStart < all.length ? String(nextStart) : null,
      }),
      { status: 200 },
    );
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<DocumentsPanel />);

  await screen.findByText("Showing 50 of 60 documents (search + filtered)");
  fireEvent.click(screen.getByRole("button", { name: "Load more" }));
  await screen.findByText("Showing 60 of 60 documents (search + filtered)");
  fireEvent.click(screen.getByLabelText("Select d0.pdf"));
  expect(screen.getByText("1 selected")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Clear all" }));
  await screen.findByText("Showing 50 of 60 documents");
  expect(screen.queryByText("1 selected")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Thumbnails" })).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByLabelText("Sort by")).toHaveValue("title-asc");
  expect(screen.queryByRole("button", { name: /switch to (ascending|descending)/ })).not.toBeInTheDocument();
  expect(screen.getByLabelText("Search documents")).toHaveValue("");
  await waitFor(() => {
    const saved = JSON.parse(localStorage.getItem("doktok.docs.ui") ?? "{}");
    expect(saved.query).toBe("");
    expect(saved.statuses).toEqual([]);
    expect(saved.categories).toEqual([]);
    expect(saved.tags).toEqual([]);
    expect(saved.needsAttention).toBe(false);
    expect(saved.unidentifiable).toBe(false);
    expect(saved.tokens).toBeUndefined();
    expect(saved.dir).toBe("asc");
  });
});


test("the list and select-all-matching requests use the same unified multi-value snapshot", async () => {
  localStorage.setItem(
    "doktok.docs.ui",
    JSON.stringify({
      view: "list",
      query: "invoice",
      statuses: ["active", "failed"],
      categories: ["Invoices", "Receipts"],
      tags: ["t1"],
      tagMatch: "any",
      needsAttention: true,
      unidentifiable: true,
      tokens: ["Acme"],
      tokenMatch: "any",
    }),
  );
  const { fetchMock } = mockSelectAll({
    pageDocs: [doc({ id: "d0", original_filename: "d0.pdf" })],
    total: 2,
    ids: ["d0", "d1"],
  });
  render(<DocumentsPanel />);
  await screen.findByText("d0.pdf");
   fireEvent.click(screen.getByLabelText("Select all"));
  fireEvent.click(screen.getByRole("button", { name: "Select all 2 matching" }));
  await screen.findByText("All 2 matching are selected.");

  const listCall = fetchMock.mock.calls.find(([input]) => {
    const url = String(input);
    return url.includes("/api/v1/documents?") && !url.includes("/documents/ids");
  });
  const idsCall = fetchMock.mock.calls.find(([input]) => String(input).includes("/documents/ids?"));
  const listParams = new URL(String(listCall![0]), "http://x").searchParams;
  const idsParams = new URL(String(idsCall![0]), "http://x").searchParams;
  for (const params of [listParams, idsParams]) {
    expect(params.get("q")).toBe("invoice");
    expect(params.getAll("status")).toEqual(["active", "failed"]);
    expect(params.getAll("category")).toEqual(["Invoices", "Receipts"]);
    expect(params.getAll("tag")).toEqual(["t1"]);
    expect(params.get("tag_match")).toBe("any");
    expect(params.get("needs_attention")).toBe("true");
    expect(params.get("unidentifiable")).toBe("true");
    expect(params.getAll("token")).toEqual(["Acme"]);
    expect(params.get("token_match")).toBe("any");
  }
});


test("q and selected tokens compose in list and select-all requests", async () => {
  localStorage.setItem(
    "doktok.docs.ui",
    JSON.stringify({ view: "list", query: "Ac", tokens: ["Acme"], tokenMatch: "all" }),
  );
  const { fetchMock } = mockSelectAll({
    pageDocs: [doc({ id: "d0", original_filename: "d0.pdf" })],
    total: 2,
    ids: ["d0", "d1"],
  });
  render(<DocumentsPanel />);
  await screen.findByText("d0.pdf");
   fireEvent.click(screen.getByLabelText("Select all"));
  fireEvent.click(screen.getByRole("button", { name: "Select all 2 matching" }));
  await screen.findByText("All 2 matching are selected.");

  const calls = fetchMock.mock.calls.map(([input]) => String(input));
  expect(calls.some((url) => url.includes("q=Ac") && url.includes("token=Acme") && url.includes("token_match=all"))).toBe(true);
  expect(calls.some((url) => url.includes("/documents/ids") && url.includes("q=Ac") && url.includes("token=Acme"))).toBe(true);
});


test("zero filtered results offer a working Clear filters recovery", async () => {
  localStorage.setItem("doktok.docs.ui", JSON.stringify({ query: "nothing-matches" }));
  const fetchMock = mockDocs([]);
  render(<DocumentsPanel />);
  await screen.findByText("No documents match this filter.");

  fireEvent.click(screen.getByRole("button", { name: "Clear filters" }));
  expect(screen.queryByRole("button", { name: "Clear filters" })).not.toBeInTheDocument();
  expect(screen.getByLabelText("Search documents")).toHaveValue("");
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(([input]) => {
        const url = String(input);
        return url.includes("/api/v1/documents") && !url.includes("q=");
      }),
    ).toBe(true),
  );
});


// ---- Task 7: final operations and accessibility regressions ----

function mockControlledDeletes(pageDocs: DokDocument[], ids: string[]) {
  const deleted: string[] = [];
  const releases = new Map<string, () => void>();
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes("/api/v1/features/catalog") || url.includes("/api/v1/features/groups")) {
      return new Response("[]", { status: 200 });
    }
    if (url.includes("/api/v1/documents/ids")) {
      return new Response(
        JSON.stringify({ ids, total: ids.length, truncated: false }),
        { status: 200 },
      );
    }
    if (url.includes("/api/v1/features") || url.includes("/api/v1/categories") || url.includes("/api/v1/tags")) {
      return new Response("[]", { status: 200 });
    }
    if (init?.method === "DELETE") {
      const id = decodeURIComponent(url.replace("/api/v1/documents/", ""));
      deleted.push(id);
      return new Promise<Response>((resolve) => {
        releases.set(id, () => resolve(new Response(null, { status: 204 })));
      });
    }
    return new Response(
      JSON.stringify({ items: pageDocs, total: ids.length, next_cursor: null }),
      { status: 200 },
    );
  });
  vi.stubGlobal("fetch", fetchMock);
  return { deleted, releases };
}


test("shift selection selects the inclusive loaded range", async () => {
  mockDocs([
    doc({ id: "d0", original_filename: "d0.pdf" }),
    doc({ id: "d1", original_filename: "d1.pdf" }),
    doc({ id: "d2", original_filename: "d2.pdf" }),
  ]);
  render(<DocumentsPanel mode="advanced" />);
  await screen.findByText("d0.pdf");
   fireEvent.click(screen.getByLabelText("Select d0.pdf"));
  const shiftKeys: boolean[] = [];
  screen.getByLabelText("Select d2.pdf").addEventListener("click", (event) => {
    shiftKeys.push(event.shiftKey);
  });
  fireEvent.click(screen.getByLabelText("Select d2.pdf"), { shiftKey: true });

  expect(shiftKeys).toEqual([true]);
  expect(screen.getByText("3 selected")).toBeInTheDocument();
  expect(screen.getByLabelText("Select d0.pdf")).toBeChecked();
  expect(screen.getByLabelText("Select d1.pdf")).toBeChecked();
  expect(screen.getByLabelText("Select d2.pdf")).toBeChecked();
});


test("bulk actions expose live progress and a final outcome", async () => {
  const pageDocs = [
    doc({ id: "d0", original_filename: "d0.pdf" }),
    doc({ id: "d1", original_filename: "d1.pdf" }),
  ];
  const { deleted, releases } = mockControlledDeletes(pageDocs, ["d0", "d1"]);
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<DocumentsPanel mode="advanced" />);
  await screen.findByText("d0.pdf");
   fireEvent.click(screen.getByLabelText("Select all"));
  fireEvent.click(screen.getByText("Delete selected"));

  await screen.findByText("Delete: 0/2…");
  expect(deleted).toHaveLength(2);
  releases.get("d0")!();
  await screen.findByText("Delete: 1/2…");
  releases.get("d1")!();
  await screen.findByText("Delete: 2 document(s) succeeded.");
});


test("switching to Simple keeps running selection bulk operations and reports completion", async () => {
  const ids = Array.from({ length: 8 }, (_, index) => `d${index}`);
  const pageDocs = ids.slice(0, 2).map((id) => doc({ id, original_filename: `${id}.pdf` }));
  const { deleted, releases } = mockControlledDeletes(pageDocs, ids);
  vi.spyOn(window, "confirm").mockReturnValue(true);
  const { rerender } = render(<DocumentsPanel mode="advanced" />);
  await screen.findByText("d0.pdf");
  fireEvent.click(screen.getByLabelText("Select all"));
  fireEvent.click(screen.getByRole("button", { name: "Select all 8 matching" }));
  await screen.findByText("All 8 matching are selected.");
  fireEvent.click(screen.getByText("Delete selected"));
  await waitFor(() => expect(deleted).toHaveLength(BULK_CONCURRENCY));

  rerender(<DocumentsPanel mode="simple" />);
  expect(screen.getByRole("toolbar", { name: "Actions for selected documents" })).toBeInTheDocument();

  const released = new Set<string>();
  for (let round = 0; round < 20 && deleted.length < ids.length; round++) {
    await act(async () => {
      for (const id of deleted) {
        if (!released.has(id)) {
          released.add(id);
          releases.get(id)!();
        }
      }
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
  }
  await act(async () => {
    for (const id of deleted) {
      if (!released.has(id)) {
        released.add(id);
        releases.get(id)!();
      }
    }
    await new Promise((resolve) => setTimeout(resolve, 20));
  });

  expect(deleted).toHaveLength(ids.length);
  expect(await screen.findByText("Delete: 8 document(s) succeeded.")).toBeInTheDocument();
  await waitFor(() =>
    expect(screen.queryByRole("toolbar", { name: "Actions for selected documents" })).not.toBeInTheDocument(),
  );
});


test("result announcements are polite and debounced without delaying the visible count", async () => {
  mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  render(<DocumentsPanel />);
  await screen.findByText("Showing 1 of 1 document");

  const announcement = screen.getByRole("log", { name: "Document results" });
  expect(announcement).toHaveAttribute("aria-live", "polite");
  expect(announcement).toHaveAttribute("aria-atomic", "true");
  expect(announcement).toHaveTextContent("");
  await new Promise((resolve) => setTimeout(resolve, 200));
  expect(announcement).toHaveTextContent("");
  await waitFor(() => expect(announcement).toHaveTextContent("Showing 1 of 1 document"));
});


test("Escape closes tile fields and restores focus to their trigger", async () => {
  mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  render(<DocumentsPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));
  const preview = await screen.findByAltText("Preview of report.pdf");
  await waitFor(() => expect(preview.getAttribute("src")).toMatch(/^blob:/));
  const trigger = screen.getByRole("button", { name: "Choose tile fields" });
  fireEvent.click(trigger);
  const dialog = screen.getByRole("dialog", { name: "Tile fields" });
  screen.getByRole("checkbox", { name: "Summary" }).focus();

  fireEvent.keyDown(dialog, { key: "Escape" });

  expect(screen.queryByRole("dialog", { name: "Tile fields" })).not.toBeInTheDocument();
  expect(trigger).toHaveFocus();
});


test("cancelling bulk tags restores focus to the Tags trigger", async () => {
  mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  render(<DocumentsPanel mode="advanced" />);
  await screen.findByText("report.pdf");
   fireEvent.click(screen.getByLabelText("Select report.pdf"));
  const trigger = screen.getByRole("button", { name: "Tags…" });
  fireEvent.click(trigger);
  await screen.findByRole("dialog", { name: "Bulk tag update" });

  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

  expect(screen.queryByRole("dialog", { name: "Bulk tag update" })).not.toBeInTheDocument();
  expect(trigger).toHaveFocus();
});



test("an explicit hash change replaces an earlier App deep-link category", async () => {
  window.location.hash = "#/documents";
  mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  render(<DocumentsPanel initialCategory="deep-cat" />);
  await screen.findByRole("button", { name: "Remove category: deep-cat" });

  act(() => {
    window.location.hash = "#/documents?category=Invoices";
  });

  await screen.findByRole("button", { name: "Remove category: Invoices" });
  expect(screen.queryByRole("button", { name: "Remove category: deep-cat" })).not.toBeInTheDocument();
  expect(window.location.hash).toContain("category=Invoices");
});


test("Simple document-date explanations remain available without a tooltip", async () => {
  const explanation = "Document date is extracted from the document's content and may be inaccurate — it is not the system ingest time.";
  mockDocs([doc({ id: "a", original_filename: "report.pdf", document_date: "2026-01-15" })]);
  render(<DocumentsPanel mode="simple" />);
  await screen.findByText("report.pdf");
  expect(screen.getByText(explanation, { selector: ".visually-hidden" })).toBeInTheDocument();

  await openSimpleThumbnails();
  await screen.findByRole("article", { name: "report.pdf" });
  expect(screen.getByText(explanation, { selector: ".visually-hidden" })).toBeInTheDocument();
});


test("Advanced thumbnails show one described Unidentifiable health label", async () => {
  mockDocs([doc({ id: "u", original_filename: "junk.jpg", unidentifiable: true })]);
  render(<DocumentsPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));
  const card = await screen.findByRole("article", { name: "junk.jpg" });

  expect(card.querySelectorAll(".status-micro, .doc-card-unidentifiable")).toHaveLength(1);
  const health = within(card).getByText("Unidentifiable", { selector: ".status-micro" });
  expect(health).toHaveAccessibleDescription(
    "Extraction succeeded but the content is not meaningful",
  );
});


test("result summaries and polite announcements distinguish search, filters, and both", async () => {
  mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  render(<DocumentsPanel />);
  await screen.findByText("Showing 1 of 1 document");
  const announcement = screen.getByRole("log", { name: "Document results" });

  fireEvent.change(screen.getByLabelText("Search documents"), { target: { value: "report" } });
  await screen.findByText("Showing 1 of 1 document (search)");
  await waitFor(() => expect(announcement).toHaveTextContent("Results updated: Showing 1 of 1 document (search)"));

  fireEvent.click(screen.getByRole("button", { name: "Filters (1)" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Failed" }));
  fireEvent.click(screen.getByRole("button", { name: /Show .* documents/ }));
  await screen.findByText("Showing 1 of 1 document (search + filtered)");
  await waitFor(() => expect(announcement).toHaveTextContent("Results updated: Showing 1 of 1 document (search + filtered)"));

  fireEvent.click(screen.getByRole("button", { name: "Remove query: report" }));
  await screen.findByText("Showing 1 of 1 document (filtered)");
  await waitFor(() => expect(announcement).toHaveTextContent("Results updated: Showing 1 of 1 document (filtered)"));
});



test("Processing status filter sends status=processing to the documents API (#894)", async () => {
  const fetchMock = mockDocs([doc({ id: "a", original_filename: "a.pdf" })]);
  render(<DocumentsPanel />);
  await screen.findByText("a.pdf");
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Processing" }));
  fireEvent.click(screen.getByRole("button", { name: /Show .* documents/ }));
  await waitFor(() =>
    expect(
      fetchMock.mock.calls.some(
        ([input]) => String(input).startsWith("/api/v1/documents?") && String(input).includes("status=processing"),
      ),
    ).toBe(true),
  );
});


test("stale select-all-matching response cannot restore selection after filters change (#881)", async () => {
  let resolveIds!: (value: { ids: string[]; total: number; truncated: boolean }) => void;
  const idsPromise = new Promise<{ ids: string[]; total: number; truncated: boolean }>((done) => {
    resolveIds = done;
  });
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes("/documents/ids")) return new Response(JSON.stringify(await idsPromise), { status: 200 });
    if (url.includes("/api/v1/features")) return new Response("[]", { status: 200 });
    if (url.includes("/api/v1/categories") || url.includes("/api/v1/tags")) return new Response("[]", { status: 200 });
    const failed = new URL(url, "http://x").searchParams.getAll("status").includes("failed");
    const items = failed ? [doc({ id: "f", original_filename: "failed.pdf" })] : [doc({ id: "a", original_filename: "a.pdf" })];
    return new Response(JSON.stringify({ items, total: 2, next_cursor: null }), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<DocumentsPanel />);
  await screen.findByText("a.pdf");
  fireEvent.click(screen.getByLabelText("Select all"));
  fireEvent.click(screen.getByRole("button", { name: "Select all 2 matching" }));

  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Failed" }));
  fireEvent.click(screen.getByRole("button", { name: /Show .* documents/ }));
  await screen.findByText("failed.pdf");

  await act(async () => {
    resolveIds({ ids: ["a"], total: 2, truncated: false });
    await idsPromise;
  });
  expect(screen.queryByText("All 2 matching are selected.")).not.toBeInTheDocument();
  expect(screen.queryByText("1 selected")).not.toBeInTheDocument();
});


test("changing filters after Load more does not double-fetch the first page (#881)", async () => {
  const all = Array.from({ length: 120 }, (_, i) => doc({ id: `d${i}`, original_filename: `d${i}.pdf` }));
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes("/api/v1/features")) return new Response("[]", { status: 200 });
    if (url.includes("/api/v1/categories") || url.includes("/api/v1/tags")) return new Response("[]", { status: 200 });
    const params = new URL(url, "http://x").searchParams;
    if (params.getAll("status").includes("failed")) {
      return new Response(JSON.stringify({ items: [doc({ id: "f0", original_filename: "f0.pdf" })], total: 1, next_cursor: null }), { status: 200 });
    }
    const start = Number(params.get("cursor") ?? "0");
    return new Response(JSON.stringify({ items: all.slice(start, start + 50), total: all.length, next_cursor: start + 50 < all.length ? String(start + 50) : null }), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<DocumentsPanel />);
  await waitFor(() => expect(screen.getByText(/Showing 50 of 120/)).toBeInTheDocument());
  fireEvent.click(screen.getByText("Load more"));
  await waitFor(() => expect(screen.getByText(/Showing 100 of 120/)).toBeInTheDocument());

  fetchMock.mockClear();
  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Failed" }));
  fireEvent.click(screen.getByRole("button", { name: /Show .* documents/ }));
  await screen.findByText("f0.pdf");
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 80)); });
  const failedListCalls = fetchMock.mock.calls
    .map(([input]) => String(input))
    .filter((url) => url.startsWith("/api/v1/documents?") && url.includes("status=failed"));
  expect(failedListCalls).toHaveLength(1);
});


test("background poll failure keeps current rows and offers retry instead of unmounting the table (#881)", async () => {
  let listCalls = 0;
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes("/api/v1/features") || url.includes("/api/v1/categories") || url.includes("/api/v1/tags")) return new Response("[]", { status: 200 });
    listCalls += 1;
    if (listCalls === 1) {
      return new Response(JSON.stringify({ items: [doc({ id: "a", original_filename: "keep.pdf" })], total: 1, next_cursor: null }), { status: 200 });
    }
    return new Response("boom", { status: 500 });
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<DocumentsPanel />);
  await screen.findByText("keep.pdf");

  await screen.findByText(/Refresh failed/, undefined, { timeout: 8000 });
  expect(screen.getByText("keep.pdf")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Retry refresh" })).toBeInTheDocument();
}, 12000);


test("single feature reprocess confirms with an explicit count and blocks duplicate submission while busy (#883)", async () => {
  let resolveRetry!: () => void;
  const retryGate = new Promise<void>((done) => { resolveRetry = done; });
  const base = mockDocs(
    [doc({ id: "a1", status: "active", original_filename: "stmt.pdf" })],
    [{ document_id: "a1", feature: "ner", status: "done", feature_version: 1, attempts: 1, max_attempts: 3 }],
    [{ name: "ner", version: 1, label: "People & orgs", description: "..." }],
  );
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === "POST" && url.includes("/retry")) {
      await retryGate;
      return new Response(JSON.stringify({ status: "queued" }), { status: 200 });
    }
    return base(input);
  });
  vi.stubGlobal("fetch", fetchMock);
  const confirmSpy = vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<DocumentsPanel />);
  await screen.findByText("stmt.pdf");
  await showColumn("Processing");

  const chip = screen.getByRole("button", { name: /names/ });
  fireEvent.click(chip);
  await waitFor(() => expect(screen.getByRole("button", { name: /names/ })).toBeDisabled());
  expect(confirmSpy.mock.calls[0][0]).toContain("1 document");
  fireEvent.click(chip);
  expect(confirmSpy).toHaveBeenCalledTimes(1);

  await act(async () => { resolveRetry(); await retryGate; });
  await waitFor(() => expect(screen.getByRole("button", { name: /names/ })).not.toBeDisabled());
});


test("partial bulk reprocess failure offers Retry failed targeting only failed ids (#883)", async () => {
  const base = mockDocs(
    [doc({ id: "d0", original_filename: "d0.pdf" }), doc({ id: "d1", original_filename: "d1.pdf" })],
    [],
    [{ name: "entities", version: 3, label: "Entities", description: "..." }],
  );
  let failD0 = true;
  const retriedIds: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === "POST" && url.includes("/features/entities/retry")) {
      const id = url.split("/api/v1/documents/")[1].split("/")[0];
      retriedIds.push(id);
      if (id === "d0" && failD0) return new Response("fail", { status: 500 });
      return new Response(JSON.stringify({ status: "queued" }), { status: 200 });
    }
    return base(input);
  });
  vi.stubGlobal("fetch", fetchMock);
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<DocumentsPanel />);
  await screen.findByText("d0.pdf");
  fireEvent.click(screen.getByLabelText("Select all"));
  fireEvent.change(screen.getByLabelText("Group or feature to reprocess"), { target: { value: "entities" } });
  fireEvent.click(screen.getByRole("button", { name: "Reprocess" }));

  await screen.findByText("Reprocess Entities: 1 succeeded, 1 failed.");
  expect(retriedIds).toEqual(["d0", "d1"]);
  failD0 = false;
  fireEvent.click(screen.getByRole("button", { name: "Retry failed (1)" }));
  await screen.findByText("Reprocess Entities: 1 document(s) succeeded.");
  expect(retriedIds).toEqual(["d0", "d1", "d0"]);
  expect(screen.queryByRole("button", { name: /Retry failed/ })).not.toBeInTheDocument();
});


test("viewer role gets disabled reprocess controls with an explicit permission explanation (#883)", async () => {
  setSession("token", { id: "u1", email: "v@example.com", role: "viewer", tenant_id: "t1" });
  try {
    mockDocs(
      [doc({ id: "a1", original_filename: "report.pdf" })],
      [],
      [{ name: "entities", version: 3, label: "Entities", description: "..." }],
    );
    render(<DocumentsPanel />);
    await screen.findByText("report.pdf");
    fireEvent.click(screen.getByLabelText("Select report.pdf"));
    const toolbar = screen.getByRole("toolbar", { name: "Actions for selected documents" });
    expect(within(toolbar).getByRole("button", { name: "Reprocess" })).toBeDisabled();
    expect(within(toolbar).getByText(/editor or admin role/i)).toBeInTheDocument();
  } finally {
    clearSession();
  }
});


test("Columns menu closes on Escape and returns focus to the Columns button (#884)", async () => {
  mockDocs([doc({ id: "a1", original_filename: "report.pdf" })]);
  render(<DocumentsPanel />);
  await screen.findByText("report.pdf");
  const toggle = screen.getByRole("button", { name: "Columns" });
  fireEvent.click(toggle);
  expect(screen.getByRole("dialog", { name: "Configure columns" })).toBeInTheDocument();
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("dialog", { name: "Configure columns" })).not.toBeInTheDocument();
  expect(toggle).toHaveFocus();
});


test("drag handles are removed from keyboard Tab order and sort changes announce (#884)", async () => {
  mockDocs([doc({ id: "a1", original_filename: "report.pdf" })]);
  render(<DocumentsPanel />);
  await screen.findByText("report.pdf");
  const handles = document.querySelectorAll(".datatable-drag-handle");
  expect(handles.length).toBeGreaterThan(0);
  handles.forEach((handle) => expect(handle).toHaveAttribute("tabindex", "-1"));

  const announcer = document.querySelector("[data-sort-announcement]")!;
  expect(announcer).not.toBeNull();
  expect(announcer.textContent).toBe("");
  fireEvent.click(screen.getByRole("button", { name: "Category" }));
  await waitFor(() => expect(announcer.textContent).toMatch(/Category/));
});


test("S thumbnails use the stage meter and a bottom-left micro status badge on the image (#1290)", async () => {
  const features = [feat("a", "extract"), feat("a", "entities", "failed"), feat("a", "chunk_embed", "pending")];
  mockDocs([doc({ id: "a", title: "Metered report", original_filename: "metered.pdf", status: "active" })], features);
  render(<DocumentsPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));
  fireEvent.click(screen.getByRole("radio", { name: "Small thumbnails" }));

  const card = await screen.findByRole("article", { name: "Metered report" });
  expect(card.querySelector(".doc-card-meter")).not.toBeNull();
  expect(card.querySelector(".doc-card-meter")).toHaveTextContent("1 failed");
  expect(card.querySelector(".feature-chips")).toBeNull();
  expect(card.querySelectorAll(".status-micro")).toHaveLength(1);
  expect(card.querySelectorAll(".doc-card-status")).toHaveLength(0);
  const badge = card.querySelector(".status-micro") as HTMLElement;
  expect(card.querySelector(".doc-card-body")?.contains(badge)).toBe(false);
  expect(card.querySelector(".doc-card-thumb-wrap")?.contains(badge)).toBe(true);
});


test("S thumbnails without features show a quiet empty meter label (#896)", async () => {
  mockDocs([doc({ id: "a", title: "Fresh upload", original_filename: "fresh.pdf" })], []);
  render(<DocumentsPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));
  fireEvent.click(screen.getByRole("radio", { name: "Small thumbnails" }));

  const card = await screen.findByRole("article", { name: "Fresh upload" });
  expect(card.querySelector(".doc-card-meter")).toHaveTextContent(/Not processed yet|0 stages/);
});


test("M thumbnails place tags and feature chips in the body flow below the preview (#896)", async () => {
  const features = [feat("a", "extract"), feat("a", "ner")];
  mockDocs(
    [doc({ id: "a", title: "Flow report", original_filename: "flow.pdf" })],
    features,
    [],
    [],
    { a: [{ id: "t1", name: "Finance", color: "teal" }] },
  );
  render(<DocumentsPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));

  const card = await screen.findByRole("article", { name: "Flow report" });
  const badges = card.querySelector(".doc-card-badges");
  expect(badges).not.toBeNull();
  expect(card.querySelector(".doc-card-body")?.contains(badges)).toBe(true);
  expect(card.querySelector(".doc-card-thumb-wrap")?.contains(badges)).toBe(false);
  expect(card.querySelector(".doc-card-body")?.textContent).toContain("Flow report");
});


test("Fields chooser acquired toggle is visible independently of authored on M (#896)", async () => {
  mockDocs([
    doc({ id: "a", title: "Dated", original_filename: "dated.pdf", document_date: "2026-01-15", created_at: "2026-03-02T10:00:00Z" }),
  ]);
  render(<DocumentsPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));
  const card = await screen.findByRole("article", { name: "Dated" });
  expect(within(card).getByText(new Date("2026-01-15").toLocaleDateString())).toBeInTheDocument();
  expect(within(card).queryByText(/Ingested/)).not.toBeInTheDocument();

  fireEvent.click(screen.getByLabelText("Choose tile fields"));
  fireEvent.click(screen.getByRole("checkbox", { name: /Acquired|Ingested/i }));
  expect(within(card).getByText(/Ingested/)).toBeInTheDocument();
  expect(within(card).getByText(new Date("2026-03-02T10:00:00Z").toLocaleDateString())).toBeInTheDocument();
});



test("+N overflow popover toggles closed, closes on Escape with focus return, and closes via Close and outside click (#897)", async () => {
  const features = [
    feat("a", "extract"), feat("a", "chunk_embed"), feat("a", "doc_metadata"), feat("a", "entities"),
    feat("a", "doc_classify"), feat("a", "ner"), feat("a", "structured_records"), feat("a", "thumbnail"),
  ];
  mockDocs([doc({ id: "a", title: "Overflow card", original_filename: "overflow.pdf" })], features);
  render(<DocumentsPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));

  const trigger = await screen.findByRole("button", { name: /4 more features/ });
  fireEvent.click(trigger);
  expect(trigger).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("list", { name: /hidden features/i })).toBeInTheDocument();

  fireEvent.keyDown(document, { key: "Escape" });
  expect(trigger).toHaveAttribute("aria-expanded", "false");
  expect(trigger).toHaveFocus();

  fireEvent.click(trigger);
  fireEvent.click(screen.getByRole("button", { name: "Close hidden features" }));
  expect(trigger).toHaveAttribute("aria-expanded", "false");
  expect(trigger).toHaveFocus();

  fireEvent.click(trigger);
  expect(trigger).toHaveAttribute("aria-expanded", "true");
  fireEvent.mouseDown(document.body);
  expect(trigger).toHaveAttribute("aria-expanded", "false");
});


test("thumbnail selection label exposes idle, bulk, and selected state attributes (#897)", async () => {
  mockDocs([
    doc({ id: "a", title: "First", original_filename: "first.pdf" }),
    doc({ id: "b", title: "Second", original_filename: "second.pdf" }),
  ]);
  render(<DocumentsPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));

  const first = await screen.findByLabelText("Select first.pdf");
  const second = screen.getByLabelText("Select second.pdf");
  expect(first.closest("label")).toHaveAttribute("data-selection-state", "idle");
  expect(second.closest("label")).toHaveAttribute("data-selection-state", "idle");

  fireEvent.click(first.closest("label")!);
  expect(first.closest("label")).toHaveAttribute("data-selection-state", "selected");
  expect(second.closest("label")).toHaveAttribute("data-selection-state", "bulk");
});


test("+N overflow uses native Popover API when available and stays in sync via toggle events (#897)", async () => {
  const proto = HTMLElement.prototype;
  const names = ["popover", "showPopover", "hidePopover"] as const;
  const originals = names.map((name) => Object.getOwnPropertyDescriptor(proto, name));
  let nativeOpen = false;
  const origMatches = Element.prototype.matches;
  Object.defineProperty(Element.prototype, "matches", {
    configurable: true,
    value: function (this: Element, selector: string) {
      if (selector === ":popover-open" && this.classList.contains("tile-overflow-popover")) return nativeOpen;
      return origMatches.call(this, selector);
    },
  });
  const showSpy = vi.fn(function (this: HTMLElement) {
    nativeOpen = true;
    this.dispatchEvent(new Event("toggle"));
  });
  const hideSpy = vi.fn(function (this: HTMLElement) {
    nativeOpen = false;
    this.dispatchEvent(new Event("toggle"));
  });
  Object.defineProperty(proto, "popover", { configurable: true, value: "auto" });
  Object.defineProperty(proto, "showPopover", { configurable: true, value: showSpy });
  Object.defineProperty(proto, "hidePopover", { configurable: true, value: hideSpy });

  try {
    const features = [
      feat("a", "extract"), feat("a", "chunk_embed"), feat("a", "doc_metadata"), feat("a", "entities"),
      feat("a", "doc_classify"), feat("a", "ner"), feat("a", "structured_records"),
    ];
    mockDocs([doc({ id: "a", title: "Native overflow", original_filename: "native.pdf" })], features);
    render(<DocumentsPanel mode="advanced" />);
    fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));
    const trigger = await screen.findByRole("button", { name: /3 more features/ });

    fireEvent.click(trigger);
    expect(showSpy).toHaveBeenCalledTimes(1);
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(document.querySelector(".tile-overflow-popover")).toHaveAttribute("data-fallback", "false");

    // Simulate native light-dismiss (e.g. Escape handled by browser) firing toggle with nativeOpen=false.
    await act(async () => {
      nativeOpen = false;
      document.querySelector(".tile-overflow-popover")?.dispatchEvent(new Event("toggle"));
    });
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  } finally {
    Object.defineProperty(Element.prototype, "matches", { configurable: true, value: origMatches });
    names.forEach((name, i) => {
      const desc = originals[i];
      if (desc) Object.defineProperty(proto, name, desc);
      else delete (proto as unknown as Record<string, unknown>)[name];
    });
  }
});


test("mouse click on +N trigger closes popover even when light-dismiss fired before click (#897)", async () => {
  const proto = HTMLElement.prototype;
  const names = ["popover", "showPopover", "hidePopover"] as const;
  const originals = names.map((name) => Object.getOwnPropertyDescriptor(proto, name));
  let nativeOpen = false;
  const origMatches = Element.prototype.matches;
  Object.defineProperty(Element.prototype, "matches", {
    configurable: true,
    value: function (this: Element, selector: string) {
      if (selector === ":popover-open" && this.classList.contains("tile-overflow-popover")) return nativeOpen;
      return origMatches.call(this, selector);
    },
  });
  Object.defineProperty(proto, "popover", { configurable: true, value: "auto" });
  Object.defineProperty(proto, "showPopover", {
    configurable: true,
    value: vi.fn(function (this: HTMLElement) { nativeOpen = true; }),
  });
  Object.defineProperty(proto, "hidePopover", {
    configurable: true,
    value: vi.fn(function (this: HTMLElement) { nativeOpen = false; }),
  });

  try {
    const features = [
      feat("a", "extract"), feat("a", "chunk_embed"), feat("a", "doc_metadata"), feat("a", "entities"),
      feat("a", "doc_classify"),
    ];
    mockDocs([doc({ id: "a", title: "Toggle race", original_filename: "race.pdf" })], features);
    render(<DocumentsPanel mode="advanced" />);
    fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));
    const trigger = await screen.findByRole("button", { name: /1 more feature/ });

    // Open with mouse-like pointerDown + click
    fireEvent.pointerDown(trigger, { detail: 1 });
    fireEvent.click(trigger, { detail: 1 });
    expect(nativeOpen).toBe(true);
    expect(trigger).toHaveAttribute("aria-expanded", "true");

    // Native light-dismiss on pointerdown hides popover BEFORE click and dispatches toggle before click
    fireEvent.pointerDown(trigger, { detail: 1 });
    await act(async () => {
      nativeOpen = false;
      document.querySelector(".tile-overflow-popover")?.dispatchEvent(new Event("toggle"));
    });
    fireEvent.click(trigger, { detail: 1 });
    expect(nativeOpen).toBe(false);
    expect(trigger).toHaveAttribute("aria-expanded", "false");
  } finally {
    Object.defineProperty(Element.prototype, "matches", { configurable: true, value: origMatches });
    names.forEach((name, i) => {
      const desc = originals[i];
      if (desc) Object.defineProperty(proto, name, desc);
      else delete (proto as unknown as Record<string, unknown>)[name];
    });
  }
});

function mockCellRects(grid: HTMLElement, cols = 2, cellW = 180, cellH = 200, gap = 20) {
  const cells = Array.from(grid.querySelectorAll<HTMLElement>('[role="gridcell"]'));
  cells.forEach((cell, i) => {
    const left = (i % cols) * (cellW + gap);
    const top = Math.floor(i / cols) * (cellH + gap);
    cell.getBoundingClientRect = () => ({
      left, top, width: cellW, height: cellH, right: left + cellW, bottom: top + cellH, x: left, y: top, toJSON: () => ({}),
    } as DOMRect);
  });
  return cells;
}


test("Thumbnails grid supports roving tabindex, geometric arrow navigation, Home/End, and Enter to open (#898)", async () => {
  const docs = Array.from({ length: 5 }, (_, i) => doc({ id: `d${i}`, title: `Doc ${i}`, original_filename: `d${i}.pdf` }));
  const onOpen = vi.fn();
  mockDocs(docs);
  render(<DocumentsPanel mode="advanced" onOpenDocument={onOpen} />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));
  await screen.findByRole("grid");

  const grid = screen.getByRole("grid", { name: /thumbnail grid/i });
  const cells = mockCellRects(grid);
  expect(cells).toHaveLength(5);
  expect(cells[0]).toHaveAttribute("tabindex", "0");
  expect(cells[1]).toHaveAttribute("tabindex", "-1");

  act(() => cells[0].focus());
  fireEvent.keyDown(cells[0], { key: "ArrowRight" });
  expect(document.activeElement).toBe(cells[1]);
  expect(cells[1]).toHaveAttribute("tabindex", "0");
  expect(cells[0]).toHaveAttribute("tabindex", "-1");

  fireEvent.keyDown(cells[1], { key: "ArrowDown" });
  expect(document.activeElement).toBe(cells[3]);

  fireEvent.keyDown(cells[3], { key: "End" });
  expect(document.activeElement).toBe(cells[3]); // last cell of its row (row 1: cells 2,3)
  fireEvent.keyDown(cells[3], { key: "Home" });
  expect(document.activeElement).toBe(cells[2]); // first cell of its row

  fireEvent.keyDown(cells[2], { key: "End", ctrlKey: true });
  expect(document.activeElement).toBe(cells[4]); // last cell in grid
  fireEvent.keyDown(cells[4], { key: "Home", ctrlKey: true });
  expect(document.activeElement).toBe(cells[0]); // first cell in grid

  // Boundary key does not prevent native browser scrolling and keeps focus put.
  const leftBoundary = new KeyboardEvent("keydown", { key: "ArrowLeft", bubbles: true, cancelable: true });
  act(() => cells[0].dispatchEvent(leftBoundary));
  expect(leftBoundary.defaultPrevented).toBe(false);
  expect(document.activeElement).toBe(cells[0]);

  fireEvent.keyDown(cells[0], { key: "Enter" });
  expect(onOpen).toHaveBeenCalledWith("d0");
});


test("Thumbnails grid leaves inner-control arrow keys and Tab alone and Escape returns focus to gridcell (#898)", async () => {
  mockDocs([
    doc({ id: "d0", title: "Doc 0", original_filename: "d0.pdf" }),
    doc({ id: "d1", title: "Doc 1", original_filename: "d1.pdf" }),
  ]);
  render(<DocumentsPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));
  const grid = await screen.findByRole("grid");
  mockCellRects(grid, 2);
  const cells = Array.from(grid.querySelectorAll<HTMLElement>('[role="gridcell"]'));
  const innerCheckbox = within(cells[0]).getByRole("checkbox", { name: "Select d0.pdf" });
  act(() => cells[0].focus());
  act(() => innerCheckbox.focus());

  const arrowEvent = new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true, cancelable: true });
  innerCheckbox.dispatchEvent(arrowEvent);
  expect(arrowEvent.defaultPrevented).toBe(false);
  expect(document.activeElement).toBe(innerCheckbox);

  const tabEvent = new KeyboardEvent("keydown", { key: "Tab", bubbles: true, cancelable: true });
  cells[0].dispatchEvent(tabEvent);
  expect(tabEvent.defaultPrevented).toBe(false);

  fireEvent.keyDown(innerCheckbox, { key: "Escape" });
  expect(document.activeElement).toBe(cells[0]);
});


test("Thumbnails open controls have distinct accessible names and one primary Tab stop (#898)", async () => {
  mockDocs([doc({ id: "d0", title: "Alpha report", original_filename: "alpha.pdf" })]);
  render(<DocumentsPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));
  const card = await screen.findByRole("article", { name: "Alpha report" });
  expect(within(card).getByRole("button", { name: "Open Alpha report" })).toHaveProperty("tabIndex", 0);
  const preview = card.querySelector(".doc-card-preview") as HTMLButtonElement;
  expect(preview.getAttribute("aria-label")).toBe("Open Alpha report preview");
  expect(preview).toHaveProperty("tabIndex", -1);
});


test("S/M/L radio group supports ArrowRight/Down and ArrowLeft/Up wrapping and roving tabindex (#898)", async () => {
  mockDocs([doc({ id: "d0", title: "Doc 0", original_filename: "d0.pdf" })]);
  render(<DocumentsPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));
  const group = await screen.findByRole("radiogroup", { name: "Thumbnail size" });
  const s = within(group).getByRole("radio", { name: "Small thumbnails" });
  const m = within(group).getByRole("radio", { name: "Medium thumbnails" });
  const l = within(group).getByRole("radio", { name: "Large thumbnails" });

  expect(m).toHaveAttribute("aria-checked", "true");
  expect(m).toHaveAttribute("tabindex", "0");
  expect(s).toHaveAttribute("tabindex", "-1");
  expect(l).toHaveAttribute("tabindex", "-1");

  act(() => m.focus());
  fireEvent.keyDown(m, { key: "ArrowRight" });
  expect(l).toHaveAttribute("aria-checked", "true");
  expect(l).toHaveAttribute("tabindex", "0");
  expect(l).toHaveFocus();
  expect(m).toHaveAttribute("tabindex", "-1");

  fireEvent.keyDown(l, { key: "ArrowRight" });
  expect(s).toHaveAttribute("aria-checked", "true");
  expect(s).toHaveFocus();

  fireEvent.keyDown(s, { key: "ArrowLeft" });
  expect(l).toHaveAttribute("aria-checked", "true");
  expect(l).toHaveFocus();

  fireEvent.keyDown(l, { key: "ArrowUp" });
  expect(m).toHaveAttribute("aria-checked", "true");
  expect(m).toHaveFocus();

  fireEvent.keyDown(m, { key: "ArrowDown" });
  expect(l).toHaveAttribute("aria-checked", "true");
  expect(l).toHaveFocus();
});


test("Fields popover closes on focus moving outside without stealing focus, and Escape from trigger closes (#898)", async () => {
  mockDocs([doc({ id: "d0", title: "Doc 0", original_filename: "d0.pdf" })]);
  render(<DocumentsPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));
  const trigger = screen.getByRole("button", { name: "Choose tile fields" });

  fireEvent.click(trigger);
  expect(screen.getByRole("dialog", { name: "Tile fields" })).toBeInTheDocument();

  const outside = screen.getByRole("button", { name: "Thumbnails" });
  act(() => outside.focus());
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Tile fields" })).not.toBeInTheDocument());
  expect(outside).toHaveFocus();

  act(() => trigger.focus());
  fireEvent.click(trigger);
  expect(screen.getByRole("dialog", { name: "Tile fields" })).toBeInTheDocument();
  fireEvent.keyDown(trigger, { key: "Escape" });
  expect(screen.queryByRole("dialog", { name: "Tile fields" })).not.toBeInTheDocument();
  expect(trigger).toHaveFocus();
});


test("failed List rows show size, partial facts, summary, and failure label; unknown size is honest (#905)", async () => {
  const sized = doc({
    id: "f1", title: "Broken sized PDF", original_filename: "broken1.pdf", status: "failed", detected_mime: "application/pdf",
    summary: "Partial summary extracted before failure",
    metadata: { size_bytes: 2048, page_count: 6, error_code: "source_missing", error_message: "staged source file is gone" },
  });
  const unknown = doc({
    id: "f2", title: "Missing source PDF", original_filename: "broken2.pdf", status: "failed", detected_mime: "application/pdf",
    metadata: { error_code: "source_missing", error_message: "staged source file is gone" },
  });
  const healthy = doc({ id: "h1", title: "Healthy doc", original_filename: "healthy.pdf", status: "active" });
  mockDocs([sized, healthy, unknown]);
  render(<DocumentsPanel mode="advanced" />);
  await screen.findByText("Broken sized PDF");

  const rows = document.querySelectorAll("tbody tr");
  expect(rows).toHaveLength(3);
  expect(within(rows[1] as HTMLElement).queryByText(/size unknown/i)).toBeNull();
  const sizedRow = rows[0];
  const unknownRow = rows[2];
  expect(within(sizedRow as HTMLElement).getByText(/2 KB/)).toBeInTheDocument();
  expect(within(sizedRow as HTMLElement).getByText(/6 pages/)).toBeInTheDocument();
  expect(within(sizedRow as HTMLElement).getByText("Partial summary extracted before failure")).toBeInTheDocument();
  expect(within(sizedRow as HTMLElement).getAllByText(/Source file missing/).length).toBeGreaterThan(0);
  expect(within(unknownRow as HTMLElement).getByText(/size unknown/i)).toBeInTheDocument();
  expect(document.querySelectorAll(".failed-doc-info")).toHaveLength(2);

  // Rich expanded details include Size metadata row for failed docs
  fireEvent.click(sizedRow.querySelector(".datatable-expander") as HTMLElement);
  await screen.findByText("Filename");
  expect(document.querySelector(".doc-inline-details")?.textContent).toContain("2 KB");
});


test("failed rows render the same failed-info block in Simple list view (#905)", async () => {
  mockDocs([doc({
    id: "f1", title: "Simple failed", original_filename: "sf.pdf", status: "failed", detected_mime: "application/pdf",
    metadata: { size_bytes: 1024 * 1024, error_code: "intake_interrupted", error_message: "intake crashed" },
  })]);
  render(<DocumentsPanel mode="simple" />);
  await screen.findByText("Simple failed");
  expect(screen.getByText(/1 MB/)).toBeInTheDocument();
  expect(screen.getAllByText(/Intake interrupted/).length).toBeGreaterThan(0);
});


test("failed thumbnail cards show size and failure reason on M and S sizes and summary on M (#905)", async () => {
  mockDocs([doc({
    id: "f1", title: "Thumb failed", original_filename: "tf.pdf", status: "failed", detected_mime: "application/pdf",
    summary: "Summary known on failed card",
    metadata: { size_bytes: 5120, page_count: 3, error_code: "too_large", error_message: "rejected mime=pdf" },
  })]);
  render(<DocumentsPanel mode="advanced" />);
  fireEvent.click(await screen.findByRole("button", { name: "Thumbnails" }));
  const card = await screen.findByRole("article", { name: "Thumb failed" });
  expect(within(card).getByText(/5 KB/)).toBeInTheDocument();
  expect(within(card).getByText(/File too large/)).toBeInTheDocument();
  expect(within(card).getByText("Summary known on failed card")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("radio", { name: "Small thumbnails" }));
  expect(within(card).getByText(/5 KB/)).toBeInTheDocument();
  expect(within(card).getByText(/File too large/)).toBeInTheDocument();

  // Healthy rows/cards do not render failed-info blocks
  expect(document.querySelectorAll(".failed-doc-info")).toHaveLength(0);
});


test("source_missing failed document offers Re-upload, uploads replacement and removes dead row", async () => {
  const { deleted, fetchMock } = mockSelectAll({
    pageDocs: [
      doc({
        id: "fail-lost",
        original_filename: "0002500.pdf",
        status: "failed",
        metadata: { error_code: "source_missing", error_message: "staged source file is gone" },
      }),
    ],
    total: 1,
    ids: ["fail-lost"],
  });
  const { FakeXMLHttpRequest, stubFakeXhr } = await import("./test/fakeXhr");
  stubFakeXhr();
  FakeXMLHttpRequest.onSend = (xhr) => {
    queueMicrotask(() => xhr.respond(200, { accepted: ["0002500.pdf"], rejected: [] }));
  };

  render(<DocumentsPanel />);
  await waitFor(() =>
    expect(document.querySelector(".docs-filter-controls")).toHaveAttribute("aria-busy", "false"),
  );
  const btn = await screen.findByRole("button", { name: "Re-upload" });
  fireEvent.click(btn);

  const input = screen.getByLabelText("Choose original file to re-upload");
  fireEvent.change(input, {
    target: { files: [new File(["%PDF"], "0002500.pdf", { type: "application/pdf" })] },
  });

  await waitFor(() => expect(deleted).toContain("fail-lost"));
  expect(FakeXMLHttpRequest.instances.length).toBeGreaterThan(0);
  expect(
    fetchMock.mock.calls.some(([input]) => String(input).includes("/reingest")),
  ).toBe(false);
  expect(await screen.findByText(/re-uploaded for processing/)).toBeInTheDocument();
});



test("Simple list view also supports chevron inline expand and name opens document view", async () => {
  const onOpen = vi.fn();
  mockDocs(
    [doc({ id: "s1", title: "Simple report", original_filename: "simple.pdf", summary: "Summary text" })],
    [],
    [],
    [],
  );
  render(<DocumentsPanel mode="simple" onOpenDocument={onOpen} />);
  const nameBtn = await screen.findByRole("button", { name: "Simple report" });
  expect(nameBtn).not.toHaveAttribute("aria-expanded");

  const chev = screen.getByRole("button", { name: "Expand details" });
  expect(chev).toHaveAttribute("aria-controls", "document-inline-s1");
  fireEvent.click(chev);
  expect(document.getElementById("document-inline-s1")).not.toBeNull();
  expect(onOpen).not.toHaveBeenCalled();

  // Clicking chevron again collapses without opening document view.
  fireEvent.click(screen.getByRole("button", { name: "Collapse details" }));
  expect(document.getElementById("document-inline-s1")).toBeNull();
  expect(onOpen).not.toHaveBeenCalled();

  // Name click opens document view without expanding inline details.
  fireEvent.click(nameBtn);
  expect(onOpen).toHaveBeenCalledWith("s1");
  expect(document.getElementById("document-inline-s1")).toBeNull();
});



test("Fresh visitors default to Thumbnails view when no prefs or URL view param exist (#1035)", async () => {
  localStorage.removeItem("doktok.docs.ui");
  window.location.hash = "";
  mockDocs([doc({ id: "a", original_filename: "report.pdf", title: "Report" })]);
  render(<DocumentsPanel mode="simple" />);
  expect(await screen.findByRole("grid", { name: "Documents thumbnail grid" })).toBeInTheDocument();
});

function stubPhoneViewport() {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === "(max-width: 640px)",
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    onchange: null,
    dispatchEvent: () => false,
  }));
}


test("Phone tiles (Option A): light checkbox, bottom-left fav + status, bottom-right Tags + open-new, tile tap opens Document View", async () => {
  stubPhoneViewport();
  const onOpen = vi.fn();
  const openSpy = vi.spyOn(window, "open").mockImplementation(() => null);
  const base = mockDocs(
    [doc({ id: "a", original_filename: "phone.pdf", title: "Phone Doc", document_date: "2026-02-10" })],
    [],
    [],
    [],
    { a: [{ id: "t1", name: "Casa", color: "teal" }] },
    { favorites: ["a"], stats: { a: { entity_count: 0, chunk_count: 0, category: "Invoices" } } },
  );
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes("/api/v1/documents/favorites:bulk")) {
      return new Response(JSON.stringify({ updated: 1 }), { status: 200 });
    }
    return base(input);
  });
  vi.stubGlobal("fetch", fetchMock);
  render(<DocumentsPanel mode="simple" onOpenDocument={onOpen} />);
  await openSimpleThumbnails();

  const card = await screen.findByRole("article", { name: "Phone Doc" });
  expect(card).toHaveClass("doc-card-phone");
  expect(card.querySelector(".thumb-hover-layer")).toBeNull();
  expect(card.querySelectorAll(".phone-mini-expand")).toHaveLength(0);
  expect(card.querySelector(".doc-fav-star")).toBeNull();
  expect(within(card).getByText("Ready", { selector: ".status-micro" })).toBeVisible();

  const blGroup = card.querySelector(".doc-tile-acts-bl") as HTMLElement;
  expect(blGroup).not.toBeNull();
  expect(within(blGroup).getByRole("button", { name: "Remove Phone Doc from favorites" })).toHaveAttribute("aria-pressed", "true");
  expect(blGroup.querySelector(".status-micro")).not.toBeNull();

  const brGroup = card.querySelector(".doc-tile-acts-br") as HTMLElement;
  expect(brGroup).not.toBeNull();
  expect(within(brGroup).getByRole("button", { name: "Edit tags for Phone Doc" })).toBeVisible();
  const openNewBtn = within(brGroup).getByRole("button", { name: "Open Phone Doc in new tab" });

  fireEvent.click(openNewBtn);
  expect(openSpy).toHaveBeenCalledTimes(1);
  const [openUrl, openTarget] = openSpy.mock.calls[0];
  expect(String(openUrl)).toContain("#/documents?doc=a");
  expect(openTarget).toBe("_blank");
  expect(onOpen).not.toHaveBeenCalled();

  fireEvent.click(within(blGroup).getByRole("button", { name: "Remove Phone Doc from favorites" }));
  await waitFor(() =>
    expect(within(card).getByRole("button", { name: "Add Phone Doc to favorites" })).toHaveAttribute("aria-pressed", "false"),
  );
  expect(
    (fetchMock.mock.calls as unknown as [RequestInfo | URL, RequestInit?][]).some(([u, init]) =>
      String(u).includes("/api/v1/documents/favorites:bulk") && String(init?.body).includes('"favorite":false'),
    ),
  ).toBe(true);

  // Selection checkbox still works via its native input
  const cb = within(card).getByLabelText("Select phone.pdf") as HTMLInputElement;
  fireEvent.click(cb);
  await waitFor(() => expect(cb.checked).toBe(true));

  fireEvent.click(within(card).getByRole("button", { name: "Open Phone Doc preview" }));
  expect(onOpen).toHaveBeenCalledWith("a");
});

function mockPhoneTagApis() {
  stubPhoneViewport();
  const tag1 = { id: "t1", tenant_id: "dev", name: "Casa", normalized: "casa", description: "", color: "teal", status: "active", merged_into: null, scope: "tenant", owner_user_id: null, created_at: "2026-01-01T00:00:00Z", updated_at: null, document_count: 3 };
  const tag2 = { ...tag1, id: "t2", name: "Ferrari", normalized: "ferrari", color: "red", document_count: 5 };
  const base = mockDocs(
    [doc({ id: "a", original_filename: "phone.pdf", title: "Phone Doc" })],
    [],
    [],
    [],
    { a: [{ id: "t1", name: "Casa", color: "teal" }] },
  );
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url === "/api/v1/tags" && init?.method === "POST") {
      const body = JSON.parse(String(init.body)) as { name: string; color: string };
      const created = { ...tag1, id: "t9", name: body.name, normalized: body.name.toLowerCase(), color: body.color };
      return new Response(JSON.stringify(created), { status: 201 });
    }
    if (url.startsWith("/api/v1/tags")) return new Response(JSON.stringify([tag1, tag2]), { status: 200 });
    if (url.includes("/api/v1/documents/tags:bulk")) return new Response(JSON.stringify({ updated: 1 }), { status: 200 });
    return base(input);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

test("Phone tile Tags button opens tag editor sheet, toggles tags and saves via tags:bulk with Undo toast", async () => {
  const fetchMock = mockPhoneTagApis();
  render(<DocumentsPanel mode="simple" />);
  await openSimpleThumbnails();
  const card = await screen.findByRole("article", { name: "Phone Doc" });

  fireEvent.click(within(card).getByRole("button", { name: "Edit tags for Phone Doc" }));
  const dialog = await screen.findByRole("dialog", { name: "Edit tags" });
  const casaBtn = within(dialog).getByRole("button", { name: /Casa/ });
  const ferrariBtn = within(dialog).getByRole("button", { name: /Ferrari/ });
  expect(casaBtn).toHaveAttribute("aria-pressed", "true");
  expect(ferrariBtn).toHaveAttribute("aria-pressed", "false");

  // Diacritic/case-insensitive pool filter narrows chips
  fireEvent.change(within(dialog).getByLabelText("Filter tags"), { target: { value: "ferr" } });
  expect(within(dialog).queryByRole("button", { name: /Casa/ })).toBeNull();
  expect(within(dialog).getByRole("button", { name: /Ferrari/ })).toBeInTheDocument();
  fireEvent.change(within(dialog).getByLabelText("Filter tags"), { target: { value: "" } });

  fireEvent.click(within(dialog).getByRole("button", { name: /Ferrari/ }));
  fireEvent.click(within(dialog).getByRole("button", { name: /Casa/ }));
  const doneBtns = within(dialog).getAllByRole("button", { name: "Done" });
  fireEvent.click(doneBtns[doneBtns.length - 1]);

  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Edit tags" })).toBeNull());
  const bulkCalls = (fetchMock.mock.calls as unknown as [RequestInfo | URL, RequestInit?][]).filter(([u, init]) =>
    String(u).includes("/api/v1/documents/tags:bulk") && init?.method === "POST",
  );
  expect(bulkCalls).toHaveLength(1);
  const body = JSON.parse(String(bulkCalls[0][1]?.body)) as { document_ids: string[]; add: string[]; remove: string[] };
  expect(body.document_ids).toEqual(["a"]);
  expect(body.add).toEqual(["t2"]);
  expect(body.remove).toEqual(["t1"]);

  await within(card).findByText("Ferrari");
  expect(await screen.findByRole("button", { name: "Undo" })).toBeInTheDocument();
});

test("Phone tag editor sheet creates a new tag and includes it on Done", async () => {
  const fetchMock = mockPhoneTagApis();
  render(<DocumentsPanel mode="simple" />);
  await openSimpleThumbnails();
  const card = await screen.findByRole("article", { name: "Phone Doc" });

  fireEvent.click(within(card).getByRole("button", { name: "Edit tags for Phone Doc" }));
  const dialog = await screen.findByRole("dialog", { name: "Edit tags" });
  fireEvent.change(within(dialog).getByLabelText("New tag name"), { target: { value: "Scanned 2026" } });
  fireEvent.click(within(dialog).getByRole("button", { name: "Add" }));

  const chip = await within(dialog).findByRole("button", { name: /Scanned 2026/ });
  await waitFor(() => expect(chip).toHaveAttribute("aria-pressed", "true"));

  fireEvent.click(within(dialog).getByRole("button", { name: "Clear all tags" }));
  expect(chip).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(chip);

  fireEvent.click(within(dialog).getAllByRole("button", { name: "Done" })[0]);
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Edit tags" })).toBeNull());
  const bulkCalls = (fetchMock.mock.calls as unknown as [RequestInfo | URL, RequestInit?][]).filter(([u, init]) =>
    String(u).includes("/api/v1/documents/tags:bulk") && init?.method === "POST",
  );
  expect(bulkCalls).toHaveLength(1);
  const body = JSON.parse(String(bulkCalls[0][1]?.body)) as { add: string[]; remove: string[] };
  expect(body.add).toEqual(["t9"]);
  expect(body.remove).toEqual(["t1"]);
});


test("Phone thumbnails offer 1 per row and 2 per row choice and persist it (#1035)", async () => {
  stubPhoneViewport();
  mockDocs([
    doc({ id: "a", original_filename: "a.pdf", title: "Doc A" }),
    doc({ id: "b", original_filename: "b.pdf", title: "Doc B" }),
  ]);
  render(<DocumentsPanel mode="simple" />);
  await openSimpleThumbnails();
  fireEvent.click(screen.getByRole("button", { name: "Layout" }));
  const group = await screen.findByRole("group", { name: "View layout" });
  expect(within(group).getByRole("button", { name: "2 per row" })).toHaveAttribute("aria-pressed", "true");
  fireEvent.click(within(group).getByRole("button", { name: "1 per row" }));
  await waitFor(() =>
    expect(screen.getByRole("grid", { name: "Documents thumbnail grid" })).toHaveAttribute("aria-colcount", "1"),
  );
  expect(document.querySelector(".docs-grid-row")).toHaveStyle({ gridTemplateColumns: "repeat(1, minmax(0, 1fr))" });
  expect(localStorage.getItem("doktok.docs.phonePerRow")).toBe("1");

  fireEvent.click(screen.getByRole("button", { name: "Layout" }));
  fireEvent.click(screen.getByRole("button", { name: "2 per row" }));
  await waitFor(() =>
    expect(screen.getByRole("grid", { name: "Documents thumbnail grid" })).toHaveAttribute("aria-colcount", "2"),
  );
  expect(localStorage.getItem("doktok.docs.phonePerRow")).toBe("2");
  // S/M/L hidden on phone in favour of direct per-row choice, no Advanced field chooser in Simple.
  expect(screen.queryByRole("radio", { name: "Large thumbnails" })).not.toBeInTheDocument();
});


test("Status filter options render in a 2-column grid in the Filter modal (#1035)", async () => {
  mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  render(<DocumentsPanel mode="simple" />);
  fireEvent.click(await screen.findByRole("button", { name: /Filters/ }));
  const dialog = await screen.findByRole("dialog", { name: "Filters" });
  const statusGroup = within(dialog).getByRole("group", { name: "Status" });
  expect(statusGroup.querySelector(".docs-fm-grid")).not.toBeNull();
  expect(within(statusGroup).getByRole("checkbox", { name: "Processing" })).toBeInTheDocument();
  expect(within(statusGroup).getByRole("checkbox", { name: "Failed" })).toBeInTheDocument();
  const healthGroup = within(dialog).getByRole("group", { name: "Health" });
  expect(within(healthGroup).getByRole("checkbox", { name: "Needs attention" })).toBeInTheDocument();
});


test("Tile hover actions (#1292): Expand opens DocumentPreviewModal in place and Open view calls onOpenDocument", async () => {
  const onOpen = vi.fn();
  mockDocs([doc({ id: "a", original_filename: "report.pdf", title: "Report" })]);
  render(<DocumentsPanel mode="simple" onOpenDocument={onOpen} />);
  await openSimpleThumbnails();

  const card = await screen.findByRole("article", { name: "Report" });
  expect(card.querySelector(".thumb-hover-veil")).not.toBeNull();

  fireEvent.click(within(card).getByRole("button", { name: "Expand preview of Report" }));
  const modal = await screen.findByRole("dialog", { name: "Mock document preview modal" });
  expect(modal).toHaveAttribute("data-doc-id", "a");
  expect(onOpen).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "Close preview modal" }));
  await waitFor(() =>
    expect(screen.queryByRole("dialog", { name: "Mock document preview modal" })).not.toBeInTheDocument(),
  );

  fireEvent.click(within(card).getByRole("button", { name: "Open document view for Report" }));
  expect(onOpen).toHaveBeenCalledWith("a");
  expect(screen.queryByRole("dialog", { name: "Mock document preview modal" })).not.toBeInTheDocument();
});


test("List rows (#1292 listRowsToo) expose row hover Expand and Open view actions", async () => {
  const onOpen = vi.fn();
  mockDocs([doc({ id: "a", original_filename: "report.pdf", title: "List Report" })]);
  render(<DocumentsPanel mode="simple" onOpenDocument={onOpen} />);
  await screen.findByText("List Report");

  fireEvent.click(screen.getByRole("button", { name: "Expand preview of List Report" }));
  const modal = await screen.findByRole("dialog", { name: "Mock document preview modal" });
  expect(modal).toHaveAttribute("data-doc-id", "a");
  expect(onOpen).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "Close preview modal" }));
  await waitFor(() =>
    expect(screen.queryByRole("dialog", { name: "Mock document preview modal" })).not.toBeInTheDocument(),
  );

  fireEvent.click(screen.getByRole("button", { name: "Open document view for List Report" }));
  expect(onOpen).toHaveBeenCalledWith("a");
});


test("Simple bulk Favorite posts per-user favorite flag, shows star and supports Undo (#1317)", async () => {
  const fetchMock = mockDocs([doc({ id: "a", original_filename: "report.pdf" })]);
  render(<DocumentsPanel mode="simple" />);
  await screen.findByText("report.pdf");

  fireEvent.click(screen.getByLabelText("Select report.pdf"));
  const toolbar = screen.getByRole("toolbar", { name: "Actions for selected documents" });
  fireEvent.click(within(toolbar).getByRole("button", { name: "Favorite" }));

  await waitFor(() =>
    expect(
      (fetchMock.mock.calls as unknown as [RequestInfo | URL, RequestInit?][]).some(([u, init]) =>
        String(u).includes("/api/v1/documents/favorites:bulk") &&
        init?.method === "POST" &&
        String(init.body).includes('"favorite":true'),
      ),
    ).toBe(true),
  );
  await waitFor(() => expect(document.querySelectorAll(".doc-fav-star").length).toBe(1));

  // Standard 5s ActionToast with Undo button -> POST favorite:false
  const undoBtn = await screen.findByRole("button", { name: "Undo" });
  fireEvent.click(undoBtn);
  await waitFor(() =>
    expect(
      (fetchMock.mock.calls as unknown as [RequestInfo | URL, RequestInit?][]).some(([u, init]) =>
        String(u).includes("/api/v1/documents/favorites:bulk") &&
        String(init?.body).includes('"favorite":false'),
      ),
    ).toBe(true),
  );
});

test("Simple shows server favorite stars from list sidecar and Select all on this page works", async () => {
  mockDocs([doc({ id: "a", original_filename: "a.pdf" }), doc({ id: "b", original_filename: "b.pdf" })], [], [], [], {}, { favorites: ["a"] });
  render(<DocumentsPanel mode="simple" />);
  await screen.findByText("a.pdf");
  await openSimpleThumbnails();
  await waitFor(() => expect(document.querySelectorAll(".doc-fav-star").length).toBe(1));

  fireEvent.click(screen.getByRole("button", { name: "Layout" }));
  fireEvent.click(screen.getByRole("button", { name: "List view" }));
  fireEvent.click(screen.getByRole("button", { name: "Layout" }));
  fireEvent.click(screen.getByRole("button", { name: "2 per row" }));
  fireEvent.click(screen.getByLabelText("Select a.pdf"));
  fireEvent.click(screen.getByRole("button", { name: "Select all on this page" }));
  expect(screen.getByText("2 selected")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Unselect" }));
  expect(screen.queryByRole("toolbar", { name: "Actions for selected documents" })).toBeNull();
});

test("Laptop tiles expose star toggle wired to user_document_favorites (#1371)", async () => {
  mockDocs(
    [doc({ id: "lap1", original_filename: "laptop-doc.pdf", title: "Laptop Doc" })],
    [],
    [],
    [],
    {},
    { favorites: [] },
  );
  render(<DocumentsPanel mode="simple" />);
  await screen.findByText("Laptop Doc");
  await openSimpleThumbnails();

  const addBtn = await screen.findByRole("button", { name: "Add Laptop Doc to favorites" });
  fireEvent.click(addBtn);
  await waitFor(() =>
    expect(
      screen.getByRole("button", { name: "Remove Laptop Doc from favorites" }),
    ).toHaveAttribute("aria-pressed", "true"),
  );
  expect(document.querySelectorAll(".doc-fav-star").length).toBe(1);
});
