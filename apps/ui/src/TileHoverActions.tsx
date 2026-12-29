import type { MouseEvent } from "react";

function stop(e: MouseEvent) {
  e.stopPropagation();
}

/** Option E laptop hover overlay (#1292): two frosted rounded-square icon tiles with tiny caption
 * pills underneath, centered on the thumbnail. Wrapper is pointer-events:none so clicks outside
 * the two buttons pass straight through to the card preview below. */
export function TileHoverActions({
  title,
  onExpand,
  onOpen,
}: {
  title: string;
  onExpand: () => void;
  onOpen: () => void;
}) {
  return (
    <>
      <div className="thumb-hover-veil" aria-hidden="true" />
      <div className="thumb-hover-layer" onClick={stop}>
        <button
          type="button"
          className="thumb-hover-item"
          aria-label={`Expand preview of ${title}`}
          title="Expand preview (full-screen modal)"
          onClick={(e) => {
            e.stopPropagation();
            onExpand();
          }}
        >
          <span className="thumb-hover-tile" aria-hidden="true">⤢</span>
          <span className="thumb-hover-cap">Expand</span>
        </button>
        <button
          type="button"
          className="thumb-hover-item"
          aria-label={`Open document view for ${title}`}
          title="Open document view"
          onClick={(e) => {
            e.stopPropagation();
            onOpen();
          }}
        >
          <span className="thumb-hover-tile" aria-hidden="true">↗</span>
          <span className="thumb-hover-cap">Open view</span>
        </button>
      </div>
    </>
  );
}

/** Phone tile action (#1292, saved Option P2, 40px): a single frosted ⤢ mini button at bottom-right
 * of the thumbnail. Tapping anywhere else on the tile still opens Document View; no long-press,
 * no extra button inside the preview modal, Document View untouched. */
export function PhoneExpandButton({
  title,
  onExpand,
}: {
  title: string;
  onExpand: () => void;
}) {
  return (
    <button
      type="button"
      className="phone-mini-expand"
      aria-label={`Expand preview of ${title}`}
      title="Expand preview"
      onClick={(e) => {
        e.stopPropagation();
        onExpand();
      }}
    >
      <span aria-hidden="true">⤢</span>
    </button>
  );
}

/** List-row hover actions (#1292, saved listRowsToo=true): compact translucent buttons revealed
 * next to the document title on row hover or keyboard focus-within. */
export function RowHoverActions({
  title,
  onExpand,
  onOpen,
}: {
  title: string;
  onExpand: () => void;
  onOpen: () => void;
}) {
  return (
    <span className="doc-row-hover-actions" onClick={stop}>
      <button
        type="button"
        className="row-hover-act-btn"
        aria-label={`Expand preview of ${title}`}
        title="Expand preview (full-screen modal)"
        onClick={(e) => {
          e.stopPropagation();
          onExpand();
        }}
      >
        <span aria-hidden="true">⤢</span> Expand
      </button>
      <button
        type="button"
        className="row-hover-act-btn"
        aria-label={`Open document view for ${title}`}
        title="Open document view"
        onClick={(e) => {
          e.stopPropagation();
          onOpen();
        }}
      >
        <span aria-hidden="true">↗</span> Open view
      </button>
    </span>
  );
}
