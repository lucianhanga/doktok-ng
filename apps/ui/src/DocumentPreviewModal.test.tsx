import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";

import { DocumentPreviewModal } from "./DocumentPreviewModal";
import type { DokDocument, LayoutPage } from "./api";

vi.mock("./PdfJsDocumentView", async () => {
  const { useEffect } = await import("react");
  return {
    default: ({
      url,
      pageNumber,
      zoomPct,
      onReady,
      onError,
    }: {
      url: string;
      pageNumber: number;
      zoomPct: number;
      onReady: () => void;
      onError: () => void;
    }) => {
      useEffect(() => {
        let active = true;
        fetch(url)
          .then((r) => (r.ok ? r.arrayBuffer() : Promise.reject(new Error(String(r.status)))))
          .then(() => {
            if (active) onReady();
          })
          .catch(() => {
            if (active) onError();
          });
        return () => {
          active = false;
        };
      }, [url]);
      return (
        <div
          role="region"
          aria-label={`PDF canvas page ${pageNumber}`}
          className="pdfjs-test-double"
          data-page={pageNumber}
          data-zoom={zoomPct}
          data-url={url}
        >
          PDF canvas page {pageNumber} at {zoomPct}%
        </div>
      );
    },
  };
});

// jsdom 25 has no PointerEvent class; testing-library then builds a plain Event that drops clientX.
if (typeof window.PointerEvent === "undefined") {
  window.PointerEvent = window.MouseEvent as unknown as typeof window.PointerEvent;
}

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

/** Media loads go through the (authenticated) fetch and come back as blob URLs. */
function stubMediaFetch() {
  const fetchMock = vi.fn(
    async () => new Response(new Blob(["x"], { type: "application/octet-stream" })),
  );
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function doc(overrides: Partial<DokDocument> = {}): DokDocument {
  return {
    id: "d1",
    original_filename: "scan.png",
    detected_mime: "image/png",
    title: "scan",
    status: "active",
    created_at: "2026-06-11T00:00:00Z",
    metadata: {},
    ...overrides,
  };
}

const TWO_PAGES: LayoutPage[] = [
  {
    page_number: 1,
    width_px: 1000,
    height_px: 1400,
    dpi: 150,
    lines: [
      { text: "First page heading", x0: 100, y0: 100, x1: 600, y1: 150 },
      { text: "First page body", x0: 100, y0: 200, x1: 800, y1: 240 },
    ],
  },
  {
    page_number: 2,
    width_px: 1000,
    height_px: 1400,
    dpi: 150,
    lines: [{ text: "Second page total 42", x0: 100, y0: 300, x1: 700, y1: 350 }],
  },
];

function stubLayoutAndMedia(pages: LayoutPage[] = TWO_PAGES, failPageImages = false) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.includes("/layout")) {
      return new Response(JSON.stringify({ document_id: "d1", pages }), { status: 200 });
    }
    if (url.includes("/page/") && url.endsWith("/image?dpi=150")) {
      if (failPageImages) return new Response("missing", { status: 404 });
      return new Response(new Blob(["png"], { type: "image/png" }), { status: 200 });
    }
    return new Response(new Blob(["file"], { type: "application/pdf" }), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

test("renders an image preview with new-tab + download and a safe rel", async () => {
  const fetchMock = stubMediaFetch();
  render(<DocumentPreviewModal doc={doc()} onClose={() => {}} />);

  // The image bytes load through the authenticated fetch and render as a blob object URL.
  const img = (await screen.findByAltText("Preview of scan.png")) as HTMLImageElement;
  expect(img.getAttribute("src")).toBe("blob:mock");
  expect(fetchMock).toHaveBeenCalledWith("/api/v1/documents/d1/file");

  const newTab = screen.getByRole("link", { name: /Open in new tab/ });
  expect(newTab).toHaveAttribute("target", "_blank");
  expect(newTab).toHaveAttribute("rel", "noopener noreferrer");

  expect(screen.getByRole("link", { name: "Download" })).toHaveAttribute(
    "href",
    "/api/v1/documents/d1/file?disposition=attachment",
  );
  expect(screen.getByLabelText("Close preview")).toBeInTheDocument();
});

test("previews an office document via pdf.js canvas (no iframe) and download keeps original", async () => {
  const fetchMock = stubMediaFetch();
  render(
    <DocumentPreviewModal
      doc={doc({
        detected_mime:
          "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        original_filename: "report.docx",
        metadata: { system_document: "normalized/searchable.pdf", page_count: 3 },
      })}
      onClose={() => {}}
    />,
  );

  expect(await screen.findByRole("region", { name: "PDF canvas page 1" })).toBeInTheDocument();
  expect(document.querySelector("iframe")).toBeNull();
  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/documents/d1/file?variant=normalized"),
  );
  expect(screen.queryByAltText("Page 1")).not.toBeInTheDocument();
  expect(screen.getByText("Page 1 / 3")).toBeInTheDocument();

  // Download still hands back the original .docx, not the converted PDF.
  expect(screen.getByRole("link", { name: "Download" })).toHaveAttribute(
    "href",
    "/api/v1/documents/d1/file?disposition=attachment",
  );
});

test("PDF document view uses pdf.js canvas even when page-image requests would fail (no iframe)", async () => {
  stubLayoutAndMedia([], true);
  render(
    <DocumentPreviewModal
      doc={doc({
        detected_mime: "application/pdf",
        original_filename: "report.pdf",
        metadata: { page_count: 2 },
      })}
      onClose={() => {}}
    />,
  );

  expect(await screen.findByRole("region", { name: "PDF canvas page 1" })).toBeInTheDocument();
  expect(document.querySelector("iframe")).toBeNull();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("stays in Document mode on open and preserves page and zoom across Text regions toggles", async () => {
  stubLayoutAndMedia();
  const user = userEvent.setup();
  render(
    <DocumentPreviewModal
      doc={doc({
        detected_mime: "application/pdf",
        original_filename: "invoice.pdf",
        metadata: { page_count: 2 },
      })}
      onClose={() => {}}
    />,
  );

  // Layout arrives, Text regions toggle is offered, but modal stays on Document view.
  const regionsToggle = await screen.findByRole("button", { name: "Text regions" });
  expect(regionsToggle).toHaveAttribute("aria-pressed", "false");
  expect(screen.getByRole("button", { name: "Document" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  expect(screen.queryByLabelText("Text regions")).not.toBeInTheDocument();

  await user.click(regionsToggle);
  expect(regionsToggle).toHaveAttribute("aria-pressed", "true");

  await user.click(screen.getByRole("button", { name: "Next page" }));
  expect(screen.getByText("Page 2 / 2")).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Zoom in" }));
  expect(screen.getByText("115%")).toBeInTheDocument();
  const rail = screen.getByRole("complementary", { name: "Text regions" });
  expect(rail).toHaveTextContent("Page 2 text regions (1)");
  expect(await screen.findByAltText("Page 2")).toBeInTheDocument();

  // Clicking an OCR box selects it and shows full text in the rail's Selected region card.
  await user.click(
    screen.getByRole("button", { name: "Text region 1: Second page total 42" }),
  );
  expect(screen.getByText("Selected region").parentElement).toHaveTextContent(
    "Second page total 42",
  );

  // Rail row click selects too (rail buttons are real keyboard Tab stops).
  const railButtons = rail.querySelectorAll("button.preview-ocr-item");
  expect(railButtons.length).toBe(1);

  // Toggle back and forth: pdf.js canvas is restored and page/zoom state is preserved.
  await user.click(screen.getByRole("button", { name: "Document" }));
  expect(await screen.findByRole("region", { name: "PDF canvas page 2" })).toBeInTheDocument();
  expect(screen.queryByRole("complementary", { name: "Text regions" })).not.toBeInTheDocument();

  await user.click(screen.getByRole("button", { name: "Text regions" }));
  expect(screen.getByText("Page 2 / 2")).toBeInTheDocument();
  expect(screen.getByText("115%")).toBeInTheDocument();
});

test("supports keyboard shortcuts for page, zoom and fit when not typing in an input", async () => {
  const fetchMock = stubLayoutAndMedia();
  render(
    <DocumentPreviewModal
      doc={doc({
        detected_mime: "application/pdf",
        original_filename: "invoice.pdf",
        metadata: { page_count: 2 },
      })}
      onClose={() => {}}
    />,
  );
  // Page/zoom keyboard shortcuts operate on the OCR page canvas (Text regions mode).
  await userEvent.click(await screen.findByRole("button", { name: "Text regions" }));
  await screen.findByAltText("Page 1");
  expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/file"))).toBe(true);

  fireEvent.keyDown(document, { key: "+" });
  expect(screen.getByText("115%")).toBeInTheDocument();
  fireEvent.keyDown(document, { key: "-" });
  expect(screen.getByText("100%")).toBeInTheDocument();
  fireEvent.keyDown(document, { key: "0" });
  expect(screen.getByText("100%")).toBeInTheDocument();

  fireEvent.keyDown(document, { key: "ArrowRight" });
  expect(screen.getByText("Page 2 / 2")).toBeInTheDocument();
  fireEvent.keyDown(document, { key: "ArrowLeft" });
  expect(screen.getByText("Page 1 / 2")).toBeInTheDocument();
  await screen.findByAltText("Page 1");
});

test("closes via Close preview button and via outside pointerdown+pointerup (not inside clicks)", async () => {
  stubMediaFetch();
  const onClose = vi.fn();
  const { container } = render(<DocumentPreviewModal doc={doc()} onClose={onClose} />);
  await screen.findByAltText("Preview of scan.png");
  const dialog = container.querySelector("dialog")!;
  dialog.getBoundingClientRect = () =>
    ({ left: 10, top: 10, right: 500, bottom: 500, width: 490, height: 490 }) as DOMRect;

  // Inside pointer pair does not close.
  fireEvent.pointerDown(dialog, { clientX: 50, clientY: 50 });
  fireEvent.pointerUp(dialog, { clientX: 50, clientY: 50 });
  expect(onClose).not.toHaveBeenCalled();

  // Outside pointerdown + pointerup closes (native dialog ESC cancel also wired).
  fireEvent.pointerDown(dialog, { clientX: 2, clientY: 2 });
  fireEvent.pointerUp(dialog, { clientX: 2, clientY: 2 });
  expect(onClose).toHaveBeenCalledTimes(1);
  expect(dialog.hasAttribute("open")).toBe(false);

  dialog.setAttribute("open", "");
  fireEvent.click(screen.getByLabelText("Close preview"));
  expect(onClose).toHaveBeenCalledTimes(2);
  expect(dialog.hasAttribute("open")).toBe(false);
});

test("shows a not-previewable fallback for unsupported types", () => {
  render(
    <DocumentPreviewModal
      doc={doc({ detected_mime: "application/zip", original_filename: "archive.zip" })}
      onClose={() => {}}
    />,
  );
  expect(screen.getByText(/Preview is not available/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Open in new tab/ })).toBeInTheDocument();
});


test("scanned PDF Document view loads variant=normalized PDF via pdf.js canvas for selectable text", async () => {
  const fetchMock = stubLayoutAndMedia();
  render(
    <DocumentPreviewModal
      doc={doc({
        detected_mime: "application/pdf",
        original_filename: "scan.pdf",
        metadata: { system_document: "normalized/searchable.pdf", page_count: 2 },
      })}
      onClose={() => {}}
    />,
  );

  expect(await screen.findByRole("region", { name: "PDF canvas page 1" })).toBeInTheDocument();
  expect(document.querySelector("iframe")).toBeNull();
  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/documents/d1/file?variant=normalized"),
  );
  expect(fetchMock.mock.calls.some(([input]) => String(input).includes("/page/"))).toBe(false);
  expect(screen.getByRole("link", { name: /Open in new tab/ })).toHaveAttribute(
    "href",
    "/api/v1/documents/d1/file?variant=normalized",
  );
  expect(screen.getByRole("link", { name: "Download" })).toHaveAttribute(
    "href",
    "/api/v1/documents/d1/file?variant=normalized&disposition=attachment",
  );
});

test("retries original PDF URL when normalized PDF fetch fails, then still renders pdf.js canvas", async () => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.includes("variant=normalized")) return new Response("missing", { status: 404 });
    if (url.includes("/layout")) {
      return new Response(JSON.stringify({ document_id: "d1", pages: TWO_PAGES }), { status: 200 });
    }
    return new Response(new Blob(["pdf"], { type: "application/pdf" }), { status: 200 });
  });
  vi.stubGlobal("fetch", fetchMock);

  render(
    <DocumentPreviewModal
      doc={doc({
        detected_mime: "application/pdf",
        original_filename: "report.pdf",
        metadata: { system_document: "normalized/searchable.pdf", page_count: 2 },
      })}
      onClose={() => {}}
    />,
  );

  expect(await screen.findByRole("region", { name: "PDF canvas page 1" })).toBeInTheDocument();
  expect(document.querySelector("iframe")).toBeNull();
  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith("/api/v1/documents/d1/file"),
  );
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("falls back to page-image canvas when both PDF variants fail to load", async () => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = typeof input === "string" ? input : input.toString();
    if (url.includes("/layout")) {
      return new Response(JSON.stringify({ document_id: "d1", pages: TWO_PAGES }), { status: 200 });
    }
    if (url.includes("/page/")) {
      return new Response(new Blob(["png"], { type: "image/png" }), { status: 200 });
    }
    return new Response("missing", { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);

  render(
    <DocumentPreviewModal
      doc={doc({
        detected_mime: "application/pdf",
        original_filename: "broken.pdf",
        metadata: { system_document: "normalized/searchable.pdf", page_count: 2 },
      })}
      onClose={() => {}}
    />,
  );

  const img = await screen.findByAltText("Page 1");
  expect(img).toBeInTheDocument();
  expect(screen.getByText("Page 1 / 2")).toBeInTheDocument();
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
