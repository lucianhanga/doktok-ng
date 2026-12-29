import { useState, type MouseEvent } from "react";

import { tagColor } from "./tagPalette";

export interface StackTag {
  id: string;
  name: string;
  color: string;
}

/** Most specific tags first (fewer corpus docs first; tie-break A–Z). Pure, unit-testable. */
export function sortSpecificFirst(
  tags: StackTag[],
  docCounts?: Record<string, number>,
): StackTag[] {
  return [...tags].sort((a, b) => {
    const ca = docCounts?.[a.id] ?? Number.MAX_SAFE_INTEGER;
    const cb = docCounts?.[b.id] ?? Number.MAX_SAFE_INTEGER;
    return ca - cb || a.name.localeCompare(b.name);
  });
}

/** Option D tag stack (#1288): solid pills stacked vertically at top-right ON the thumbnail image.
 * Small/medium thumbnails show up to `maxOnSmall` badges + a `+N` popover button (with all tags).
 * Large thumbnails (`forceAll`) show ALL tags stacked one under the other (no cap / no `+N`).
 * Clicking any badge filters by that tag via `onTagClick`; clicks never bubble to open the document. */
export function ThumbTagStack({
  tags,
  docCounts,
  maxOnSmall = 2,
  forceAll = false,
  onTagClick,
  docsTopOffset = false,
}: {
  tags: StackTag[];
  docCounts?: Record<string, number>;
  maxOnSmall?: number;
  forceAll?: boolean;
  onTagClick?: (tagId: string) => void;
  docsTopOffset?: boolean;
}) {
  const [open, setOpen] = useState(false);
  if (!tags.length) return null;

  const ordered = sortSpecificFirst(tags, docCounts);
  const cap = Math.max(1, Math.min(3, maxOnSmall));
  const hiddenCount = Math.max(0, ordered.length - cap);

  function solidChipStyle(color: string) {
    const c = tagColor(color);
    return {
      backgroundColor: "var(--surface)",
      color: "var(--text)",
      borderColor: c.dot,
    };
  }

  function pick(e: MouseEvent, tagId: string) {
    e.stopPropagation();
    e.preventDefault();
    setOpen(false);
    onTagClick?.(tagId);
  }

  return (
    <>
      <div
        className={`thumb-tstack${forceAll ? " thumb-tstack-all" : ""}${docsTopOffset ? " thumb-tstack-docs" : ""}`}
        data-max={cap}
        data-testid="thumb-tag-stack"
        onClick={(e) => e.stopPropagation()}
      >
        {ordered.map((t) => (
          <button
            key={t.id}
            type="button"
            className="tbs-slot tag-chip"
            style={solidChipStyle(t.color)}
            title={`Filter by tag ${t.name}`}
            aria-label={`Filter by tag ${t.name}`}
            onClick={(e) => pick(e, t.id)}
          >
            <span
              className="tag-dot"
              style={{ backgroundColor: tagColor(t.color).dot }}
              aria-hidden="true"
            />
            <span className="tbs-name">{t.name}</span>
          </button>
        ))}
        {!forceAll && hiddenCount > 0 && (
          <button
            type="button"
            className="tbs-more-btn"
            onClick={(e) => {
              e.stopPropagation();
              setOpen((v) => !v);
            }}
            aria-expanded={open}
            aria-label={`Show ${hiddenCount} more tags`}
            title={ordered.slice(cap).map((t) => t.name).join(", ")}
          >
            +{hiddenCount}
          </button>
        )}
      </div>
      {open && !forceAll && (
        <div
          className="tbs-popover"
          role="dialog"
          aria-label="All tags on document"
          onClick={(e) => e.stopPropagation()}
          onKeyDown={(e) => {
            if (e.key === "Escape") setOpen(false);
          }}
        >
          <div className="tbs-pop-head">
            <span>All tags ({ordered.length})</span>
            <button
              type="button"
              className="tbs-pop-close"
              aria-label="Close tags list"
              onClick={(e) => {
                e.stopPropagation();
                setOpen(false);
              }}
            >
              ×
            </button>
          </div>
          <div className="tbs-pop-chips">
            {ordered.map((t) => (
              <button
                key={t.id}
                type="button"
                className="tbs-pop-chip tag-chip"
                style={solidChipStyle(t.color)}
                aria-label={`Filter by tag ${t.name}`}
                onClick={(e) => pick(e, t.id)}
              >
                <span
                  className="tag-dot"
                  style={{ backgroundColor: tagColor(t.color).dot }}
                  aria-hidden="true"
                />
                <span className="tbs-name">{t.name}</span>
              </button>
            ))}
          </div>
        </div>
      )}
    </>
  );
}
