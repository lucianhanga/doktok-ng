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
