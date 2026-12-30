import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { DocumentsPanel } from "./DocumentsPanel";
import type { DokDocument } from "./api";

vi.mock("./DocumentPreviewModal", () => ({
  DocumentPreviewModal: ({ onClose }: { onClose: () => void }) => (
    <button type="button" onClick={onClose}>Close preview</button>
  ),
}));

const DOCS: DokDocument[] = [
  {
    id: "d1", original_filename: "a.pdf", title: "Chair invoice", status: "active",
    detected_mime: "application/pdf", created_at: "2026-12-22T10:00:00Z", document_date: "2026-12-20",
    summary: "Chairs summary", metadata: {},
  } as DokDocument,
  {
    id: "d2", original_filename: "b.pdf", title: "Electricity bill", status: "active",
    detected_mime: "application/pdf", created_at: "2026-12-01T10:00:00Z", document_date: "2026-12-01",
    summary: "Power summary", metadata: {},
  } as DokDocument,
  {
    id: "d3", original_filename: "c.pdf", title: "Broken scan", status: "failed",
    detected_mime: "application/pdf", created_at: "2026-12-05T10:00:00Z", document_date: "2026-12-05",
    summary: null, metadata: {},
  } as DokDocument,
];

function mockMatchMedia(mobile: boolean) {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: mobile && (query.includes("48rem") || query.includes("max-width: 640px") || query.includes("pointer: coarse")),
    media: query,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    onchange: null,
    dispatchEvent: () => false,
  }));
}

function mockFetch(serverTotal?: number) {
  const total = serverTotal ?? DOCS.length;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const u = new URL(url, "http://localhost");
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
    if (url.includes("/api/v1/features/catalog")) {
      return json([{ name: "text_extract", version: 1, label: "Text extraction (OCR)", description: "OCR text" }]);
    }
    if (url.includes("/api/v1/features/groups")) return json([]);
    if (url.includes("/api/v1/features")) return json([]);
    if (url.includes("/api/v1/categories")) return json([{ name: "Rechnungen", document_count: 2 }]);
    if (url.includes("/api/v1/tags")) return json([]);
    if (url.includes("/api/v1/tokens/suggest")) return json([]);
    if (url.includes("/api/v1/documents/ids")) {
      return json({ ids: Array.from({ length: total }, (_, i) => `doc-${i}`), total, truncated: false });
    }
    if (url.includes("/thumbnail")) return new Response(null, { status: 404 });
    if (init?.method && init.method !== "GET") {
      return json({ ok: true, updated: 1 });
    }
    if (u.pathname === "/api/v1/documents" || u.pathname === "/api/v1/documents/") {
      const statuses = u.searchParams.getAll("status");
      const filtered = statuses.length ? DOCS.filter((d) => statuses.includes(d.status)) : DOCS;
      return json({
        items: filtered,
        total: statuses.length ? filtered.length : total,
        next_cursor: null,
        processing: {},
        stats: {},
        tags: {},
        favorites: [],
      });
    }
    return json({});
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

beforeEach(() => {
  localStorage.clear();
  window.location.hash = "";
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
  window.location.hash = "";
});

test("phone Advanced D2 shows one command row with inline search and icon buttons only at rest", async () => {
  mockMatchMedia(true);
  mockFetch();
  render(<DocumentsPanel mode="advanced" />);
  await screen.findByText("Chair invoice");

  expect(document.querySelector(".docs-adv-mobile-sticky")).not.toBeNull();
  expect(document.querySelector(".docs-adv-mobile-bar")).not.toBeNull();
  expect(document.querySelector(".docs-adv-cmd-row")?.contains(screen.getByLabelText("Search documents"))).toBe(true);
  expect(screen.getByRole("button", { name: "Sort" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Layout" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Tools" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /^Filters$/ })).toBeInTheDocument();

  expect(screen.queryByRole("button", { name: "Refresh" })).toBeNull();
  expect(screen.queryByLabelText("Sort by")).toBeNull();
  expect(screen.queryByLabelText("Choose tile fields")).toBeNull();
  expect(screen.queryByLabelText("Select all loaded documents")).toBeNull();
  expect(document.querySelector(".bulk-bar")).toBeNull();
});

test("phone Advanced Sort band lists all 8 orders and auto-collapses on pick", async () => {
  mockMatchMedia(true);
  const fetchMock = mockFetch();
  render(<DocumentsPanel mode="advanced" />);
  await screen.findByText("Chair invoice");

  fireEvent.click(screen.getByRole("button", { name: "Sort" }));
  const group = screen.getByRole("group", { name: "Sort options" });
  expect(within(group).getAllByRole("button")).toHaveLength(8);
  fireEvent.click(within(group).getByRole("button", { name: /Title A–Z/ }));

  expect(screen.queryByRole("group", { name: "Sort options" })).toBeNull();
  await waitFor(() =>
    expect(fetchMock.mock.calls.some(([input]) => {
      const u = new URL(String(input), "http://x");
      return u.pathname === "/api/v1/documents" && u.searchParams.get("sort") === "title";
    })).toBe(true),
  );
});

test("phone Advanced Layout band switches view and toggles Fields without closing band", async () => {
  mockMatchMedia(true);
  mockFetch();
  render(<DocumentsPanel mode="advanced" />);
  await screen.findByText("Chair invoice");

  fireEvent.click(screen.getByRole("button", { name: "Layout" }));
  fireEvent.click(screen.getByRole("button", { name: "List view" }));
  expect(screen.queryByRole("group", { name: "View layout" })).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "Layout" }));
  fireEvent.click(screen.getByRole("button", { name: "2 per row" }));
  expect(await screen.findByRole("grid", { name: "Documents thumbnail grid" })).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Layout" }));
  const fieldsGroup = screen.getByRole("group", { name: "Tile fields" });
  const summary = within(fieldsGroup).getByRole("checkbox", { name: "Summary" });
  const before = (summary as HTMLInputElement).checked;
  fireEvent.click(summary);
  expect((screen.getByRole("group", { name: "View layout" })).isConnected).toBe(true);
  expect((screen.getByRole("checkbox", { name: "Summary" }) as HTMLInputElement).checked).toBe(!before);
});

test("phone Advanced Filter button opens modal dialog that applies draft via Show documents", async () => {
  mockMatchMedia(true);
  const fetchMock = mockFetch();
  render(<DocumentsPanel mode="advanced" />);
  await screen.findByText("Chair invoice");

  const row = document.querySelector(".docs-adv-cmd-row")!;
  expect(within(row as HTMLElement).getByRole("button", { name: "Tags" })).toBeInTheDocument();
  expect(within(row as HTMLElement).getByRole("button", { name: "Filters" })).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Filters" }));
  const dialog = screen.getByRole("dialog", { name: "Filters" });
  expect(screen.queryByRole("region", { name: "Filters panel" })).toBeNull();
  fireEvent.click(within(dialog).getByRole("checkbox", { name: "Failed" }));

  expect(fetchMock.mock.calls.some(([input]) => String(input).includes("status=failed"))).toBe(false);
  expect(within(dialog).queryByRole("group", { name: "Tags" })).toBeNull();
  fireEvent.click(within(dialog).getByRole("button", { name: /Show .* documents/ }));

  await waitFor(() =>
    expect(fetchMock.mock.calls.some(([input]) => String(input).includes("status=failed"))).toBe(true),
  );
  expect(screen.getByRole("button", { name: "Filters (1)" })).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByRole("checkbox", { name: "Failed" })).not.toBeInTheDocument();
});

test("phone Advanced Tools band hosts Reprocess all, Refresh, Select all loaded; bottom dock runs bulk actions", async () => {
  mockMatchMedia(true);
  const fetchMock = mockFetch(25);
  vi.spyOn(window, "confirm").mockReturnValue(true);
  render(<DocumentsPanel mode="advanced" />);
  await screen.findByText("Chair invoice");

  fireEvent.click(screen.getByRole("button", { name: "Tools" }));
  expect(screen.getByRole("region", { name: "Reprocess all documents" })).toBeInTheDocument();
  fireEvent.click(screen.getByLabelText("Select all loaded documents"));

  const dock = screen.getByRole("toolbar", { name: "Actions for selected documents" });
  expect(dock).toHaveClass("adv-m-bulk-dock");
  expect(dock).toHaveTextContent("3 selected");
  expect(within(dock).getByRole("button", { name: "Tags…" })).toBeInTheDocument();
  expect(within(dock).getByRole("button", { name: "Reprocess" })).toBeInTheDocument();
  expect(within(dock).getByRole("button", { name: "Reingest selected" })).toBeInTheDocument();
  expect(within(dock).getByRole("button", { name: "Delete selected" })).toBeInTheDocument();
  expect(document.querySelector(".bulk-bar")).toBeNull();

  fireEvent.click(within(dock).getByRole("button", { name: /Select all 25 matching/ }));
  await waitFor(() => expect(dock).toHaveTextContent("25 selected"));
  expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/api/v1/documents/ids"))).toBe(true);

  const reprocessSelect = within(dock).getByLabelText("Group or feature to reprocess");
  fireEvent.change(reprocessSelect, { target: { value: "text_extract" } });
  fireEvent.click(within(dock).getByRole("button", { name: "Reprocess" }));
  await waitFor(() =>
    expect(fetchMock.mock.calls.some(([input, init]) =>
      String(input).includes("/features/text_extract/retry") && (init as RequestInit | undefined)?.method === "POST"
    )).toBe(true),
  );

  fireEvent.click(within(dock).getByRole("button", { name: "Clear" }));
  expect(screen.queryByRole("toolbar", { name: "Actions for selected documents" })).toBeNull();
});

test("desktop Advanced is unchanged by phone D2 controls", async () => {
  mockMatchMedia(false);
  mockFetch();
  render(<DocumentsPanel mode="advanced" />);
  await screen.findByText("Chair invoice");

  expect(screen.getByLabelText("Sort by")).toBeInTheDocument();
  expect(screen.getByLabelText("Choose tile fields")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Refresh" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Tools" })).toBeNull();
  expect(document.querySelector(".docs-adv-mobile-bar")).toBeNull();

  fireEvent.click(screen.getByLabelText("Select a.pdf"));
  expect(document.querySelector(".bulk-bar")).not.toBeNull();
  expect(document.querySelector(".adv-m-bulk-dock")).toBeNull();
});
