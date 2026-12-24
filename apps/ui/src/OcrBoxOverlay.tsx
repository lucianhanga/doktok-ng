import { useState } from "react";

import { AuthImg } from "./AuthImg";
import { documentPageImageUrl, type LayoutPage } from "./api";

export interface OcrBoxOverlayProps {
  docId: string;
  pages: LayoutPage[];
  embedded?: boolean;
  index?: number;
  onIndexChange?: (index: number) => void;
  showBoxes?: boolean;
  pageNumber?: number;
  selectedLine?: number | null;
  onSelectLine?: (lineIndex: number) => void;
  onImageError?: () => void;
}

/**
 * Renders a document page image with its OCR line boxes drawn on top. Boxes are positioned as a
 * proportion of the page's pixel size, so they line up at any display size.
 *
 * Standalone mode (default) keeps its own toolbar/checkbox/pager and non-interactive boxes.
 * Embedded mode (`embedded`) renders ONLY the page image and boxes inside a relative wrapper, so
 * the caller (preview modal or inline detail preview) owns the pager, zoom and OCR region list.
 */
export function OcrBoxOverlay({
  docId,
  pages,
  embedded = false,
  index,
  onIndexChange,
  showBoxes: controlledShowBoxes,
  pageNumber,
  selectedLine,
  onSelectLine,
  onImageError,
}: OcrBoxOverlayProps) {
  const [idx, setIdx] = useState(0);
  const [showBoxes, setShowBoxes] = useState(true);
  const curIdx = index ?? idx;

  function goTo(next: number) {
    setIdx(next);
    onIndexChange?.(next);
  }

  if (embedded) {
    const fallbackIdx = Math.max(0, Math.min(pages.length - 1, curIdx));
    const layoutPage =
      pageNumber != null
        ? pages.find((p) => p.page_number === pageNumber)
        : pages[fallbackIdx];
    const targetPage = pageNumber ?? layoutPage?.page_number ?? curIdx + 1;
    const lines = layoutPage?.lines ?? [];
    const sized =
      layoutPage != null && layoutPage.width_px > 0 && layoutPage.height_px > 0;
    const boxesVisible = controlledShowBoxes ?? showBoxes;

    return (
      <div className="ocr-overlay ocr-overlay-embedded">
        <div className="ocr-overlay-canvas">
          <AuthImg
            src={documentPageImageUrl(docId, targetPage)}
            alt={`Page ${targetPage}`}
            onError={onImageError}
          />
          {boxesVisible && sized && layoutPage && (
            <div className="ocr-overlay-boxes">
              {lines.map((ln, i) => {
                const style: React.CSSProperties = {
                  left: `${(ln.x0 / layoutPage.width_px) * 100}%`,
                  top: `${(ln.y0 / layoutPage.height_px) * 100}%`,
                  width: `${((ln.x1 - ln.x0) / layoutPage.width_px) * 100}%`,
                  height: `${((ln.y1 - ln.y0) / layoutPage.height_px) * 100}%`,
                };
                if (onSelectLine) {
                  return (
                    <button
                      key={i}
                      type="button"
                      className={selectedLine === i ? "ocr-box selected" : "ocr-box"}
                      tabIndex={-1}
                      aria-pressed={selectedLine === i}
                      aria-label={`Text region ${i + 1}: ${ln.text}`}
                      title={ln.text}
                      data-ocr-box={i}
                      onClick={() => onSelectLine(i)}
                      style={style}
                    />
                  );
                }
                return (
                  <div
                    key={i}
                    className="ocr-box"
                    title={ln.text}
                    style={style}
                  />
                );
              })}
            </div>
          )}
        </div>
      </div>
    );
  }

  const page = pages[Math.min(curIdx, pages.length - 1)];
  const sized = page.width_px > 0 && page.height_px > 0;
  const boxesOn = controlledShowBoxes ?? showBoxes;

  return (
    <div className="ocr-overlay">
      <div className="ocr-overlay-toolbar">
        <label className="ocr-overlay-toggle">
          <input
            type="checkbox"
            checked={boxesOn}
            onChange={(e) => setShowBoxes(e.target.checked)}
          />
          <span>Show text regions ({page.lines.length})</span>
        </label>
        {pages.length > 1 && (
          <span className="ocr-overlay-pager">
            <button
              type="button"
              onClick={() => goTo(Math.max(0, curIdx - 1))}
              disabled={curIdx === 0}
            >
              ‹
            </button>
            <span className="muted">
              Page {page.page_number} / {pages.length}
            </span>
            <button
              type="button"
              onClick={() => goTo(Math.min(pages.length - 1, curIdx + 1))}
              disabled={curIdx >= pages.length - 1}
            >
              ›
            </button>
          </span>
        )}
      </div>
      <div className="ocr-overlay-canvas">
        <AuthImg src={documentPageImageUrl(docId, page.page_number)} alt={`Page ${page.page_number}`} onError={onImageError} />
        {boxesOn && sized && (
          <div className="ocr-overlay-boxes" aria-hidden="true">
            {page.lines.map((ln, i) => (
              <div
                key={i}
                className="ocr-box"
                title={ln.text}
                style={{
                  left: `${(ln.x0 / page.width_px) * 100}%`,
                  top: `${(ln.y0 / page.height_px) * 100}%`,
                  width: `${((ln.x1 - ln.x0) / page.width_px) * 100}%`,
                  height: `${((ln.y1 - ln.y0) / page.height_px) * 100}%`,
                }}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
