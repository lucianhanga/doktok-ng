import { Suspense, lazy, useCallback, useEffect, useRef, useState } from "react";

import { documentFileUrl, fetchDocumentLayout, type DokDocument, type LayoutPage } from "./api";
import { AuthImg } from "./AuthImg";
import { downloadFile, openInNewTab } from "./authMedia";
import { OcrBoxOverlay } from "./OcrBoxOverlay";

const PdfJsDocumentView = lazy(() => import("./PdfJsDocumentView"));

type Kind = "pdf" | "image" | "text" | "unsupported";

const MIN_ZOOM = 60;
const MAX_ZOOM = 250;
const ZOOM_STEP = 15;

function kindFor(mime: string | null): Kind {
  if (mime === "application/pdf") return "pdf";
  if (mime && mime.startsWith("image/") && mime !== "image/tiff") return "image";
  if (mime === "text/plain" || mime === "text/markdown") return "text";
  return "unsupported";
}

/** Office (and other) documents are converted to a normalized PDF at ingest (#313); that PDF is the
 * canonical viewable form, so it previews inline exactly like a native PDF. */
export function hasNormalizedPdf(doc: DokDocument): boolean {
  const sd = doc.metadata?.["system_document"];
  return typeof sd === "string" && sd.toLowerCase().endsWith(".pdf");
}

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
}

/** Accessible file preview overlay (native <dialog>: focus trap + ESC for free).
 * Modal with pdf.js canvas + selectable text layer + clickable OCR regions rail. Document view
 * for PDFs and Office-converted PDFs renders via Mozilla pdf.js on <canvas> + TextLayer (no
 * <iframe> — browser PDF plugins fail under CSP and on Android Chrome, #1296); Text regions keeps
 * the paginated OCR box canvas, and page images serve as fallback if the PDF itself cannot load. */
export function DocumentPreviewModal({ doc, onClose }: { doc: DokDocument; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  const pointerDownOutside = useRef(false);
  const [status, setStatus] = useState<"loading" | "ready" | "error">("loading");
  const [layoutPages, setLayoutPages] = useState<LayoutPage[]>([]);
  const [mode, setMode] = useState<"document" | "regions">("document");
  const [pageIdx, setPageIdx] = useState(0);
  const [zoomPct, setZoomPct] = useState(100);
  const [selectedLine, setSelectedLine] = useState<number | null>(0);
  const [failedPages, setFailedPages] = useState<ReadonlySet<number>>(() => new Set());
  const [text, setText] = useState("");

  // A type we can't show directly (e.g. docx/pptx) previews via its normalized PDF, so the modal
  // behaves like it does for native PDFs; "Download" still hands back the original file.
  const originalKind = kindFor(doc.detected_mime);
  const usesNormalizedPdf = originalKind === "unsupported" && hasNormalizedPdf(doc);
  const kind = usesNormalizedPdf ? "pdf" : originalKind;
  const fileUrl = documentFileUrl(doc.id);
  // variant=normalized resolves system_document: normalized/searchable.pdf (OCR text layer) for
  // scanned PDFs, normalized/original.pdf for born-digital PDFs, and the converted PDF for Office.
  const pdfPreviewUrl = documentFileUrl(doc.id, {
    variant: hasNormalizedPdf(doc) ? "normalized" : "original",
  });
  const newTabUrl = kind === "pdf" ? pdfPreviewUrl : fileUrl;
  const downloadUrl = documentFileUrl(doc.id, {
    ...(originalKind === "pdf" && hasNormalizedPdf(doc) ? { variant: "normalized" as const } : {}),
    disposition: "attachment",
  });
  // If the normalized PDF is missing/unreadable, retry the original PDF once before falling
  // back to page images. PdfJsDocumentView fetches bytes itself via authenticated fetch.
  const [pdfTryOriginal, setPdfTryOriginal] = useState(false);
  const activePdfUrl = pdfTryOriginal ? fileUrl : pdfPreviewUrl;
  const [pdfState, setPdfState] = useState<{ url: string; error: boolean; ready: boolean }>({
    url: activePdfUrl,
    error: false,
    ready: false,
  });
  const pdfError = pdfState.url === activePdfUrl ? pdfState.error : false;
  const pdfReady = pdfState.url === activePdfUrl ? pdfState.ready : false;

  const closeDialog = useCallback(() => {
    const dialog = ref.current;
    // Close natively first so the browser restores focus to the invoker before unmount.
    if (dialog?.open) {
      if (typeof dialog.close === "function") dialog.close();
      else dialog.removeAttribute("open");
    }
    onClose();
  }, [onClose]);

  useEffect(() => {
    const dialog = ref.current;
    if (dialog && !dialog.open) {
      try {
        dialog.showModal();
      } catch {
        // jsdom (tests) / older browsers: fall back to a non-modal open so content is reachable.
        dialog.setAttribute("open", "");
      }
    }
    // Native dialog already closes on ESC; make sure React state follows.
    const onCancel = (e: Event) => {
      e.preventDefault();
      closeDialog();
    };
    dialog?.addEventListener("cancel", onCancel);
    return () => dialog?.removeEventListener("cancel", onCancel);
  }, [closeDialog]);

  useEffect(() => {
    if (kind === "text") {
      let active = true;
      fetch(fileUrl)
        .then((r) => (r.ok ? r.text() : Promise.reject(new Error(String(r.status)))))
        .then((t) => active && setText(t))
        .then(() => active && setStatus("ready"))
        .catch(() => active && setStatus("error"));
      return () => {
        active = false;
      };
    }
    if (kind === "unsupported") setStatus("ready");
  }, [fileUrl, kind]);

  useEffect(() => {
    if (pdfError && !pdfTryOriginal) setPdfTryOriginal(true);
  }, [pdfError, pdfTryOriginal]);

  // Load OCR geometry best-effort. Never auto-switch to regions: modal opens on Document view.
  useEffect(() => {
    setLayoutPages([]);
    setPageIdx(0);
    setSelectedLine(0);
    setFailedPages(new Set());
    setPdfTryOriginal(false);
    setMode("document");
  }, [doc.id]);

  useEffect(() => {
    if (kind !== "pdf" && kind !== "image") return;
    const c = new AbortController();
    fetchDocumentLayout(doc.id, c.signal)
      .then((layout) => {
        if (c.signal.aborted) return;
        setLayoutPages(Array.isArray(layout.pages) ? layout.pages : []);
      })
      .catch(() => undefined);
    return () => c.abort();
  }, [doc.id, kind]);

  const metaPages = Number(doc.metadata?.page_count);
  const layoutMaxPage = layoutPages.reduce((m, p) => Math.max(m, p.page_number), 0);
  const pageCount = Math.max(
    Number.isFinite(metaPages) && metaPages > 0 ? metaPages : 0,
    layoutMaxPage,
    1,
  );
  const pageNumber = Math.min(pageIdx + 1, pageCount);
  const safePageIdx = pageNumber - 1;

  const zoomIn = useCallback(
    () => setZoomPct((z) => Math.min(MAX_ZOOM, z + ZOOM_STEP)),
    [],
  );
  const zoomOut = useCallback(
    () => setZoomPct((z) => Math.max(MIN_ZOOM, z - ZOOM_STEP)),
    [],
  );

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (kind !== "pdf" && !(mode === "regions" && layoutPages.length > 0)) return;
      if (e.ctrlKey || e.metaKey || e.altKey || isEditableTarget(e.target)) return;
      if (e.key === "ArrowLeft" && pageCount > 1) {
        e.preventDefault();
        setPageIdx((i) => Math.max(0, i - 1));
        setSelectedLine(0);
      } else if (e.key === "ArrowRight" && pageCount > 1) {
        e.preventDefault();
        setPageIdx((i) => Math.min(pageCount - 1, i + 1));
        setSelectedLine(0);
      } else if (e.key === "+" || e.key === "=") {
        e.preventDefault();
        zoomIn();
      } else if (e.key === "-" || e.key === "_") {
        e.preventDefault();
        zoomOut();
      } else if (e.key === "0") {
        e.preventDefault();
        setZoomPct(100);
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [pageCount, zoomIn, zoomOut, kind, mode, layoutPages.length]);

  function goPage(next: number) {
    setPageIdx(Math.max(0, Math.min(pageCount - 1, next)));
    setSelectedLine(0);
  }

  function selectLineFromRail(i: number) {
    setSelectedLine(i);
    const boxEl = ref.current?.querySelector(`[data-ocr-box="${i}"]`);
    if (boxEl && typeof boxEl.scrollIntoView === "function") {
      boxEl.scrollIntoView({ block: "nearest", inline: "nearest" });
    }
  }

  function isOutside(e: React.PointerEvent<HTMLDialogElement>): boolean {
    if (typeof e.clientX !== "number" || typeof e.clientY !== "number") return false;
    const r = e.currentTarget.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  }

  const showRegions = mode === "regions" && layoutPages.length > 0;
  const pageImgFailed = failedPages.has(pageNumber);
  const pdfNativeFailed = kind === "pdf" && pdfTryOriginal && pdfError;
  const pdfLoading = kind === "pdf" && mode === "document" && !pdfReady && !pdfNativeFailed;

  const currentLines =
    layoutPages.find((p) => p.page_number === pageNumber)?.lines ?? [];
  const showTransport = kind === "pdf" || showRegions;

  const regionsBody = (
    <div className="preview-main">
      <div className="preview-canvas" aria-label="Document canvas">
        <div className="preview-zoom-wrap" style={{ width: `${zoomPct}%` }}>
          <OcrBoxOverlay
            embedded
            docId={doc.id}
            pages={layoutPages}
            pageNumber={pageNumber}
            showBoxes
            selectedLine={selectedLine}
            onSelectLine={setSelectedLine}
            onImageError={() => setFailedPages((s) => new Set(s).add(pageNumber))}
          />
        </div>
      </div>
      <aside className="preview-ocr-rail" aria-label="Text regions">
        <h3>
          Page {pageNumber} text regions ({currentLines.length})
        </h3>
        <div className="ocr-selected">
          <strong>Selected region</strong>
          <p>
            {selectedLine != null && currentLines[selectedLine]
              ? currentLines[selectedLine].text
              : "Click a text region on the page or below."}
          </p>
        </div>
        <div className="preview-ocr-list">
          {currentLines.map((ln, i) => (
            <button
              key={i}
              type="button"
              className={
                selectedLine === i
                  ? "m-ocr-item preview-ocr-item sel"
                  : "m-ocr-item preview-ocr-item"
              }
              aria-pressed={selectedLine === i}
              onClick={() => selectLineFromRail(i)}
            >
              <span>{ln.text}</span>
              <small>line {i + 1}</small>
            </button>
          ))}
        </div>
      </aside>
    </div>
  );

  const pdfPageBody = (
    <div className="preview-canvas" aria-label="Document canvas">
      <div className="preview-zoom-wrap" style={{ width: `${zoomPct}%` }}>
        <OcrBoxOverlay
          embedded
          docId={doc.id}
          pages={layoutPages}
          pageNumber={pageNumber}
          showBoxes={false}
          onImageError={() => setFailedPages((s) => new Set(s).add(pageNumber))}
        />
      </div>
    </div>
  );

  return (
    <dialog
      ref={ref}
      className="preview-modal"
      aria-labelledby="preview-title"
      onPointerDown={(e) => {
        pointerDownOutside.current = isOutside(e);
      }}
      onPointerUp={(e) => {
        if (pointerDownOutside.current && isOutside(e)) {
          pointerDownOutside.current = false;
          closeDialog();
        } else {
          pointerDownOutside.current = false;
        }
      }}
    >
      <header className="preview-head">
        <h3 id="preview-title" title={doc.original_filename}>
          {doc.original_filename}
        </h3>
        <div className="preview-actions">
          {layoutPages.length > 0 && (
            <div className="seg preview-mode-seg" role="group" aria-label="Preview mode">
              <button
                type="button"
                aria-pressed={mode === "document"}
                onClick={() => setMode("document")}
              >
                Document
              </button>
              <button
                type="button"
                aria-pressed={mode === "regions"}
                onClick={() => setMode("regions")}
              >
                Text regions
              </button>
            </div>
          )}
          <a
            href={newTabUrl}
            target="_blank"
            rel="noopener noreferrer"
            onClick={(e) => {
              e.preventDefault();
              openInNewTab(newTabUrl);
            }}
          >
            Open in new tab ↗
          </a>
          <a
            href={downloadUrl}
            download={doc.original_filename}
            onClick={(e) => {
              e.preventDefault();
              downloadFile(downloadUrl, doc.original_filename);
            }}
          >
            Download
          </a>
          <button type="button" aria-label="Close preview" onClick={closeDialog}>
            ✕
          </button>
        </div>
      </header>

      {showRegions ? (
        <div className="preview-body" aria-busy={false}>
          {regionsBody}
        </div>
      ) : kind === "pdf" && !pdfNativeFailed ? (
        <div className="preview-body preview-body-pdf" aria-busy={!pdfReady}>
          {pdfLoading && <p role="status" className="pdfjs-loading empty">Loading preview…</p>}
          <Suspense fallback={<p role="status" className="empty">Loading preview engine…</p>}>
            <PdfJsDocumentView
              url={activePdfUrl}
              pageNumber={pageNumber}
              zoomPct={zoomPct}
              onReady={() => setPdfState({ url: activePdfUrl, error: false, ready: true })}
              onError={() => setPdfState({ url: activePdfUrl, error: true, ready: false })}
            />
          </Suspense>
        </div>
      ) : kind === "pdf" && pdfNativeFailed && !pageImgFailed ? (
        <div className="preview-body" aria-busy={false}>
          {pdfPageBody}
        </div>
      ) : (
        <div
          className="preview-body"
          aria-busy={pdfLoading || (mode === "document" && status === "loading" && kind === "image")}
        >
          {((mode === "document" && status === "loading" && kind === "image") || pdfLoading) && (
            <p role="status" className="empty">
              Loading preview...
            </p>
          )}
          {((kind === "pdf" && pdfNativeFailed && pageImgFailed) ||
            (kind !== "pdf" && status === "error")) && (
            <p role="alert" className="status-error">
              This file could not be loaded. Try opening it in a new tab or downloading it.
            </p>
          )}
          {mode === "document" && kind === "image" && (
            <AuthImg
              alt={`Preview of ${doc.original_filename}`}
              src={fileUrl}
              onLoad={() => setStatus("ready")}
              onError={() => setStatus("error")}
            />
          )}
          {mode === "document" && kind === "text" && status === "ready" && (
            <pre className="content">{text}</pre>
          )}
          {mode === "document" && kind === "unsupported" && (
            <p role="status" className="empty">
              Preview is not available for this file type ({doc.detected_mime ?? "unknown"}). Use
              &quot;Open in new tab&quot; or &quot;Download&quot;.
            </p>
          )}
        </div>
      )}

      {showTransport && (
        <footer className="preview-foot">
          <div className="preview-pager">
            {pageCount > 1 && (
              <>
                <button
                  type="button"
                  aria-label="Previous page"
                  disabled={safePageIdx === 0}
                  onClick={() => goPage(safePageIdx - 1)}
                >
                  ‹
                </button>
                <span>
                  Page {pageNumber} / {pageCount}
                </span>
                <button
                  type="button"
                  aria-label="Next page"
                  disabled={safePageIdx >= pageCount - 1}
                  onClick={() => goPage(safePageIdx + 1)}
                >
                  ›
                </button>
              </>
            )}
          </div>
          <div className="preview-zoom">
            <button type="button" aria-label="Zoom out" onClick={zoomOut}>
              −
            </button>
            <span className="preview-zoom-label">{zoomPct}%</span>
            <button type="button" aria-label="Zoom in" onClick={zoomIn}>
              +
            </button>
            <button type="button" onClick={() => setZoomPct(100)}>
              Fit
            </button>
          </div>
          <span className="preview-shortcuts muted">
            {mode === "document" && kind === "pdf"
              ? "Esc close · ←/→ pages · +/− zoom · select text to copy"
              : "Esc close · ←/→ pages · +/− zoom · click box to inspect"}
          </span>
        </footer>
      )}
    </dialog>
  );
}
