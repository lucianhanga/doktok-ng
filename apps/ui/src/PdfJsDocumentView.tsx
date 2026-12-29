import { useEffect, useRef, useState } from "react";
import * as pdfjs from "pdfjs-dist";
import type { PDFDocumentProxy } from "pdfjs-dist";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;

export function computeFitScale(pageWidth: number, stageWidth: number, zoomPct: number): number {
  const usable = Math.max(120, stageWidth - 28);
  const fit = usable / Math.max(1, pageWidth);
  return Math.max(0.1, fit * (zoomPct / 100));
}

function isRenderCancel(err: unknown): boolean {
  return (
    typeof err === "object" &&
    err !== null &&
    "name" in err &&
    (err as { name?: unknown }).name === "RenderingCancelledException"
  );
}

/** Renders one PDF page via Mozilla pdf.js onto <canvas> with an official TextLayer on top
 * for native text selection/copy. Replaces browser <iframe> PDF plugins, which fail under CSP
 * on desktop Chrome and have no viewer on Android Chrome (#1296). Lazy-loaded by DocumentPreviewModal. */
export default function PdfJsDocumentView({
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
}) {
  const stageRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const textLayerRef = useRef<HTMLDivElement>(null);
  const onReadyRef = useRef(onReady);
  const onErrorRef = useRef(onError);
  onReadyRef.current = onReady;
  onErrorRef.current = onError;

  const [pdfDoc, setPdfDoc] = useState<PDFDocumentProxy | null>(null);
  const [stageWidth, setStageWidth] = useState<number>(() =>
    typeof window !== "undefined" && window.innerWidth ? window.innerWidth - 40 : 800,
  );
  const [pageDims, setPageDims] = useState<{ w: number; h: number } | null>(null);

  useEffect(() => {
    const stage = stageRef.current;
    if (!stage) return undefined;
    const update = () => {
      const w = stage.clientWidth;
      if (w > 0) setStageWidth(w);
    };
    update();
    if (typeof ResizeObserver !== "undefined") {
      const ro = new ResizeObserver(update);
      ro.observe(stage);
      return () => ro.disconnect();
    }
    window.addEventListener("resize", update);
    return () => window.removeEventListener("resize", update);
  }, []);

  useEffect(() => {
    let cancelled = false;
    setPdfDoc(null);
    setPageDims(null);

    const controller = new AbortController();
    let loadingTask: ReturnType<typeof pdfjs.getDocument> | null = null;

    fetch(url, { signal: controller.signal })
      .then((res) => (res.ok ? res.arrayBuffer() : Promise.reject(new Error(String(res.status)))))
      .then((buf) => {
        if (cancelled) return null;
        loadingTask = pdfjs.getDocument({
          data: new Uint8Array(buf),
          isEvalSupported: false,
        });
        return loadingTask.promise;
      })
      .then((doc) => {
        if (!doc) return;
        if (cancelled) {
          void doc.destroy();
          return;
        }
        setPdfDoc(doc);
      })
      .catch((err: unknown) => {
        if (cancelled || (err instanceof DOMException && err.name === "AbortError")) return;
        onErrorRef.current();
      });

    return () => {
      cancelled = true;
      controller.abort();
      if (loadingTask) void loadingTask.destroy();
    };
  }, [url]);

  useEffect(() => {
    if (!pdfDoc) return undefined;
    let cancelled = false;
    let renderTask: ReturnType<Awaited<ReturnType<PDFDocumentProxy["getPage"]>>["render"]> | null = null;
    let textLayer: pdfjs.TextLayer | null = null;

    const targetPage = Math.max(1, Math.min(pdfDoc.numPages, pageNumber));

    (async () => {
      const page = await pdfDoc.getPage(targetPage);
      const baseVp = page.getViewport({ scale: 1 });
      const scale = computeFitScale(baseVp.width, stageWidth, zoomPct);
      const cssViewport = page.getViewport({ scale });
      const dpr = Math.min(typeof window !== "undefined" ? window.devicePixelRatio || 1 : 1, 2);

      if (cancelled) return;
      setPageDims({ w: Math.floor(cssViewport.width), h: Math.floor(cssViewport.height) });

      const canvas = canvasRef.current;
      const ctx = canvas?.getContext("2d");
      if (!canvas || !ctx) throw new Error("Canvas 2D context unavailable");

      canvas.width = Math.max(1, Math.floor(cssViewport.width * dpr));
      canvas.height = Math.max(1, Math.floor(cssViewport.height * dpr));
      canvas.style.width = `${Math.floor(cssViewport.width)}px`;
      canvas.style.height = `${Math.floor(cssViewport.height)}px`;

      renderTask = page.render({
        canvasContext: ctx,
        viewport: cssViewport,
        transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : undefined,
      });

      const textDiv = textLayerRef.current;
      if (textDiv) {
        textDiv.replaceChildren();
        textLayer = new pdfjs.TextLayer({
          textContentSource: page.streamTextContent(),
          container: textDiv,
          viewport: cssViewport,
        });
        await Promise.all([renderTask.promise, textLayer.render()]);
      } else {
        await renderTask.promise;
      }

      if (!cancelled) onReadyRef.current();
    })().catch((err: unknown) => {
      if (cancelled || isRenderCancel(err)) return;
      onErrorRef.current();
    });

    return () => {
      cancelled = true;
      if (renderTask) renderTask.cancel();
      if (textLayer) textLayer.cancel();
    };
  }, [pdfDoc, pageNumber, stageWidth, zoomPct]);

  return (
    <div ref={stageRef} className="pdfjs-stage" data-testid="pdfjs-stage">
      <div
        className="pdfjs-sheet"
        style={
          pageDims
            ? { width: `${pageDims.w}px`, height: `${pageDims.h}px` }
            : { minWidth: `${Math.min(480, Math.max(160, stageWidth - 28))}px`, minHeight: 320 }
        }
      >
        <canvas ref={canvasRef} className="pdfjs-canvas" aria-label={`Page ${pageNumber}`} />
        <div ref={textLayerRef} className="textLayer pdfjs-text-layer" />
      </div>
    </div>
  );
}
