import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { DocumentBucket } from "./DocumentBucket";
import type { Citation } from "./api";
import { clearThumbnailBlobCache } from "./authMedia";

const WEBP = new Blob([new Uint8Array([82, 73, 70, 70])], { type: "image/webp" });

const citation: Citation = {
  index: 1,
  document_id: "doc-bucket-1",
  chunk_id: "c1",
  original_filename: "bucket-invoice.pdf",
  snippet: "Total 42",
  relevance: 0.9,
  cited: true,
};

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  localStorage.clear();
  let seq = 0;
  vi.stubGlobal("URL", {
    ...URL,
    createObjectURL: vi.fn(() => `blob:bucket-${++seq}`),
    revokeObjectURL: vi.fn(),
  });
  fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    if (String(input).includes("/thumbnail")) return new Response(WEBP, { status: 200 });
    return new Response("{}", { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  cleanup();
  clearThumbnailBlobCache();
  localStorage.clear();
  vi.unstubAllGlobals();
});

test("DocumentBucket loads thumbnails immediately via shared cache and reuses them in the lightbox (#1085)", async () => {
  const { container } = render(<DocumentBucket citations={[citation]} title="Invoices" />);

  await waitFor(() => expect(container.querySelector("img.cdb-thumb-img")).not.toBeNull());
  const thumbSrc = container.querySelector("img.cdb-thumb-img")!.getAttribute("src");
  expect(thumbSrc).toMatch(/^blob:bucket-/);
  const thumbCalls = () =>
    fetchMock.mock.calls.filter(([input]) => String(input).includes("/api/v1/documents/doc-bucket-1/thumbnail"));
  expect(thumbCalls()).toHaveLength(1);

  fireEvent.click(screen.getByRole("button", { name: "Inspect bucket-invoice.pdf" }));
  await waitFor(() => expect(container.querySelector("img.cdb-lightbox-img")).not.toBeNull());
  const lightboxImg = screen.getByAltText("bucket-invoice.pdf");
  expect(lightboxImg.getAttribute("src")).toBe(thumbSrc);
  expect(thumbCalls()).toHaveLength(1);
});

test("DocumentBucket defaults to All sources when 0 cited docs and Relevant shows clean empty state (#1192)", () => {
  const nonCited: Citation[] = [
    { index: 1, document_id: "decoy-1", chunk_id: "c1", original_filename: "Rezept.pdf", snippet: "rezept", relevance: 0.95, cited: false },
    { index: 4, document_id: "decoy-2", chunk_id: "c2", original_filename: "Absenzen.pdf", snippet: "absenzen", relevance: 0.9, cited: false },
    { index: 7, document_id: "decoy-3", chunk_id: "c3", original_filename: "Mathe.pdf", snippet: "mathe", relevance: 0.85, cited: false },
  ];
  render(<DocumentBucket citations={nonCited} title="Brief" answer="Kein expliziter Beleg im Text." />);

  const allTab = screen.getByRole("tab", { name: "All sources (3)" });
  const relTab = screen.getByRole("tab", { name: "Relevant (0)" });
  expect(allTab).toHaveAttribute("aria-selected", "true");
  expect(relTab).toHaveAttribute("aria-selected", "false");
  expect(screen.getAllByText("Retrieved").length).toBeGreaterThanOrEqual(3);
  expect(screen.queryByText("Rezept.pdf")?.closest(".cdb-pick-label")).not.toHaveClass("cdb-card-dim");

  fireEvent.click(relTab);
  expect(relTab).toHaveAttribute("aria-selected", "true");
  expect(screen.getByText("No explicitly cited documents in this answer — see All sources")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Inspect / })).toBeNull();
});

test("DocumentBucket shows only cited docs under Relevant with [index] badges and opens cited doc", () => {
  const opened: string[] = [];
  const mixed: Citation[] = [
    { index: 92, document_id: "doc-6904", chunk_id: "c92", original_filename: "0006904.pdf", snippet: "s92", relevance: 0.88, cited: true },
    { index: 93, document_id: "doc-6077", chunk_id: "c93", original_filename: "0006077.pdf", snippet: "s93", relevance: 0.8, cited: true },
    { index: 4, document_id: "decoy-1", chunk_id: "c4", original_filename: "Rezept.pdf", snippet: "s4", relevance: 0.97, cited: false },
  ];
  render(
    <DocumentBucket
      citations={mixed}
      title="Brief"
      answer="Antwort mit [92] und [93]."
      messageId="msg-bucket-docs"
      onOpenDocument={(id) => opened.push(id)}
    />,
  );
  expect(screen.getByRole("tab", { name: "Relevant (2)" })).toHaveAttribute("aria-selected", "true");
  expect(screen.getByText("[92]")).toBeInTheDocument();
  expect(screen.getByText("[93]")).toBeInTheDocument();
  expect(screen.queryByText("Rezept.pdf")).toBeNull();

  fireEvent.click(screen.getByRole("tab", { name: "All sources (3)" }));
  expect(screen.getAllByText("Retrieved").length).toBeGreaterThanOrEqual(1);
  expect(screen.getAllByText("Relevant").length).toBeGreaterThanOrEqual(2);
  expect(screen.getByText("[92]")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("tab", { name: "Relevant (2)" }));
  fireEvent.click(screen.getByRole("button", { name: "List" }));
  fireEvent.click(screen.getByRole("button", { name: /0006904\.pdf/ }));
  expect(opened).toEqual(["doc-6904"]);
});

test("DocumentBucket renders message-bound ratings only with messageId and keeps single pair inside bucket", async () => {
  localStorage.setItem(
    (await import("./chatBucketPrefs")).bucketPrefsStorageKey(),
    JSON.stringify({ good: {}, notGood: { "doc-bucket-1": true }, favorites: [] }),
  );
  const without = render(<DocumentBucket citations={[citation]} title="Invoices" />);
  expect(screen.queryByRole("button", { name: "Good" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Not good" })).toBeNull();
  without.unmount();

  render(<DocumentBucket citations={[citation]} title="Invoices" messageId="msg-bucket-docs" />);
  expect(screen.getAllByRole("button", { name: "Good" })).toHaveLength(1);
  expect(screen.getAllByRole("button", { name: "Not good" })).toHaveLength(1);

  // Lightbox preview no longer carries a stray second Good button.
  fireEvent.click(screen.getByRole("button", { name: "Inspect bucket-invoice.pdf" }));
  await waitFor(() => expect(screen.getByRole("dialog")).toBeInTheDocument());
  expect(screen.getAllByRole("button", { name: "Good" })).toHaveLength(1);
});
