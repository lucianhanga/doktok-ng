import { useEffect, useRef, useState } from "react";

import { documentThumbnailUrl, type LayoutPage } from "./api";
import { AuthImg } from "./AuthImg";
import { OcrBoxOverlay } from "./OcrBoxOverlay";

export const DEFAULT_INSPECTOR_WIDTH = 380;
export const MIN_INSPECTOR_WIDTH = 280;
export const INSPECTOR_WIDTH_STORAGE_KEY = "doktok.dv.inspectorWidth";
export const INSPECTOR_STEP_PX = 24;

export function maxInspectorWidth(viewportWidth?: number): number {
  const vw =
    viewportWidth ??
    (typeof window !== "undefined" && window.innerWidth ? window.innerWidth : 1280);
  return Math.max(MIN_INSPECTOR_WIDTH, Math.min(760, Math.floor(vw * 0.65)));
}

export function clampInspectorWidth(w: number, viewportWidth?: number): number {
  if (!Number.isFinite(w)) return DEFAULT_INSPECTOR_WIDTH;
  return Math.round(Math.min(maxInspectorWidth(viewportWidth), Math.max(MIN_INSPECTOR_WIDTH, w)));
}

export function readInspectorWidth(): number {
  try {
    const raw = localStorage.getItem(INSPECTOR_WIDTH_STORAGE_KEY);
    if (raw !== null && raw.trim() !== "") return clampInspectorWidth(Number(raw));
  } catch {
    // storage unavailable (private mode quota) - fall back to default
  }
  return DEFAULT_INSPECTOR_WIDTH;
}

export function saveInspectorWidth(w: number): void {
  try {
    localStorage.setItem(INSPECTOR_WIDTH_STORAGE_KEY, String(w));
  } catch {
    // storage unavailable - non-fatal
  }
}

/** Accessible draggable splitter for the laptop Document View right inspector (#1304).
 * Drag left widens inspector, drag right narrows; ArrowLeft/ArrowRight step, Home resets;
 * double-click resets to default. Width is persisted in localStorage by the caller. */
export function InspectorResizeHandle({
  width,
  onChange,
}: {
  width: number;
  onChange: (next: number) => void;
}) {
  const dragRef = useRef<{ startX: number; startWidth: number } | null>(null);

  useEffect(() => {
    function onMove(e: PointerEvent) {
      const d = dragRef.current;
      if (!d) return;
      // Handle is to the LEFT of the inspector: moving pointer left increases inspector width.
      const next = clampInspectorWidth(d.startWidth + (d.startX - e.clientX));
      onChange(next);
    }
    function onUp() {
      if (!dragRef.current) return;
      dragRef.current = null;
      document.body.style.cursor = "";
      document.body.style.userSelect = "";
    }
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    return () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };
  }, [onChange]);

  return (
    <div
      role="separator"
      aria-label="Resize information panel"
      aria-orientation="vertical"
      aria-valuenow={Math.round(width)}
      aria-valuemin={MIN_INSPECTOR_WIDTH}
      aria-valuemax={maxInspectorWidth()}
      tabIndex={0}
      className="dv-c-splitter"
      title="Drag to resize information panel · double-click to reset"
      onDoubleClick={() => onChange(DEFAULT_INSPECTOR_WIDTH)}
      onKeyDown={(e) => {
        if (e.key === "ArrowLeft") {
          e.preventDefault();
          onChange(clampInspectorWidth(width + INSPECTOR_STEP_PX));
        } else if (e.key === "ArrowRight") {
          e.preventDefault();
          onChange(clampInspectorWidth(width - INSPECTOR_STEP_PX));
        } else if (e.key === "Home") {
          e.preventDefault();
          onChange(DEFAULT_INSPECTOR_WIDTH);
        }
      }}
      onPointerDown={(e) => {
        e.preventDefault();
        dragRef.current = { startX: e.clientX, startWidth: width };
        document.body.style.cursor = "col-resize";
        document.body.style.userSelect = "none";
      }}
    />
  );
}

function PageFallbackThumb({ id, title }: { id: string; title: string }) {
  const [failed, setFailed] = useState(false);
  if (failed) return <div className="doc-thumb doc-thumb-fallback">PDF</div>;
  return (
    <AuthImg
      className="doc-thumb"
      src={documentThumbnailUrl(id)}
      alt={`First-page preview of ${title}`}
      onError={() => setFailed(true)}
    />
  );
}

function LazyDocPage({
  docId,
  title,
  page,
  pageCount,
  layoutPages,
  showBoxes,
  active,
  registerRef,
}: {
  docId: string;
  title: string;
  page: number;
  pageCount: number;
  layoutPages: LayoutPage[];
  showBoxes: boolean;
  active: boolean;
  registerRef: (page: number, el: HTMLDivElement | null) => void;
}) {
  const [mounted, setMounted] = useState(
    () => typeof IntersectionObserver === "undefined" || page === 1 || active,
  );
  const [imgFailed, setImgFailed] = useState(false);
  const elRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = elRef.current;
    if (mounted || !el || typeof IntersectionObserver === "undefined") return undefined;
    const io = new IntersectionObserver(
      (entries) => {
        if (entries.some((e) => e.isIntersecting)) {
          setMounted(true);
          io.disconnect();
        }
      },
      { rootMargin: "900px 0px" },
    );
    io.observe(el);
    return () => io.disconnect();
  }, [mounted]);

  const lp = layoutPages.find((p) => p.page_number === page);
  const aspectRatio =
    lp && lp.width_px > 0 && lp.height_px > 0 ? `${lp.width_px} / ${lp.height_px}` : "3 / 4";

  return (
    <div
      ref={(el) => {
        elRef.current = el;
        registerRef(page, el);
      }}
      className={`dv-scroll-page${active ? " active" : ""}`}
      data-page={page}
    >
      <div className="dv-scroll-page-cap muted">
        Page {page} of {pageCount}
      </div>
      <div className="dv-paper">
        {imgFailed ? (
          <PageFallbackThumb id={docId} title={title} />
        ) : mounted ? (
          <OcrBoxOverlay
            embedded
            docId={docId}
            pages={layoutPages}
            pageNumber={page}
            showBoxes={showBoxes}
            onImageError={() => setImgFailed(true)}
          />
        ) : (
          <div className="dv-scroll-placeholder" style={{ aspectRatio }} aria-label={`Loading page ${page}`} />
        )}
      </div>
    </div>
  );
}

/** Continuous vertical page scroll for laptop Document View (#1304): renders every page in order
 * (lazy-mounting page images near viewport), tracks the top-most visible page while scrolling,
 * and keeps OCR text-region boxes toggleable on each page. */
export function LaptopContinuousPages({
  docId,
  title,
  pageCount,
  layoutPages,
  showBoxes,
  activePage,
  onActivePageChange,
  registerRef,
}: {
  docId: string;
  title: string;
  pageCount: number;
  layoutPages: LayoutPage[];
  showBoxes: boolean;
  activePage: number;
  onActivePageChange: (page: number) => void;
  registerRef: (page: number, el: HTMLDivElement | null) => void;
}) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const lastReportedRef = useRef(activePage);
  lastReportedRef.current = activePage;

  function handleScroll() {
    const root = scrollRef.current;
    if (!root) return;
    const rootTop = root.getBoundingClientRect().top;
    const pages = Array.from(root.querySelectorAll<HTMLElement>(".dv-scroll-page"));
    let bestPage: number | null = null;
    let bestScore = Number.POSITIVE_INFINITY;
    let measurable = false;
    for (const el of pages) {
      const r = el.getBoundingClientRect();
      if (r.height <= 0) continue; // jsdom / hidden layout: skip geometry-based tracking
      measurable = true;
      const score = Math.abs(r.top - rootTop - 16);
      if (score < bestScore) {
        bestScore = score;
        bestPage = Number(el.dataset.page);
      }
    }
    if (measurable && bestPage !== null && bestPage !== lastReportedRef.current) {
      onActivePageChange(bestPage);
    }
  }

  return (
    <div
      ref={scrollRef}
      className="dv-c-canvas dv-c-canvas-scroll"
      data-testid="laptop-continuous-pages"
      onScroll={handleScroll}
    >
      {Array.from({ length: Math.max(1, pageCount) }, (_, i) => i + 1).map((p) => (
        <LazyDocPage
          key={`${docId}:${p}`}
          docId={docId}
          title={title}
          page={p}
          pageCount={Math.max(1, pageCount)}
          layoutPages={layoutPages}
          showBoxes={showBoxes}
          active={p === activePage}
          registerRef={registerRef}
        />
      ))}
    </div>
  );
}
