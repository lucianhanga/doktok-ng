# Thumbnails card layout & S/M/L density rework — #896

Ticket: #896 (sub-issue of epic #848). Implemented only after interactive browser options review.

## Intent
Replace the current Thumbnails card (which stacks an overlay chip gradient strip and hover eye button
over the scan preview, uses ~8px feature chips, collapses S to a single column on phones, and lets
overlays crowd each other) with a clean spartan card layout where the document scan is unobstructed
and S/M/L presets are genuinely distinct.

## Approaches considered (from interactive options review)
- **A — Spartan gallery (chosen by user):** clean scan with zero chips/gradients on the image; title,
  health, metadata, tags, and larger readable chips in aligned rows below the image. Trade-off: slightly
  taller cards, chosen for unobstructed previews and legible chips.
- **B — Horizontal row cards:** media left, stack right; higher vertical density but smaller previews.
  Not chosen.
- **C — Cleaned overlay gallery:** frosted bottom chip bar on the image; compact visual gallery but still
  obscures the bottom of the scan. Not chosen.
- **D — Status-meter cards for all sizes:** grouped stage meter everywhere; quietest but drops per-feature
  chips on cards. Not chosen (its meter is used only for **S** inside chosen Layout A).

## Chosen configuration (saved `final-thumbnails-design` event, timestamp 1798107149877)
```json
{
  "layout": "a", "sizeView": "all", "viewport": "desktop", "mode": "advanced", "theme": "dark",
  "aspect": "3/4", "fit": "contain", "sMin": 128, "mMin": 180, "lMin": 250,
  "chrome": "minimal", "titleLines": 2, "selectVis": "smart", "notes": ""
}
```
Notes on the choice:
- `chrome: "minimal"` (borderless minimal) — card background transparent and border transparent at rest
  (`border: 1px solid transparent` so selection never changes layout); subtle hover surface fill;
  selected state uses accent border color + 1px accent ring with no width/padding change. The preview
  frame itself keeps a 1px `var(--border)` hairline and 8px radius.
- `aspect: 3/4`, `fit: contain` — preview box `aspect-ratio: 3 / 4`, image `object-fit: contain`.
- `titleLines: 2` — title clamped at 2 lines via `-webkit-line-clamp`/`line-clamp` (not `text-overflow`).
- `selectVis: "smart"` — existing behavior preserved: checkbox visible on hover, focus-within, when card
  is selected or bulk mode active, and always on touch (`hover: none` / coarse pointers ≥44px label).
- S/M/L minimum grid tracks: `128px` / `180px` / `250px`, grid gap `0.75rem` (`0.625rem` on ≤48rem), so
  S renders 2 columns on 390px/360px phone widths where space allows (unlike current 1 column).

## Layout structure per size
- **Shared media region:** `3/4` preview button (opens detail, `aria-label="Open <title>"`), smart
  selection checkbox overlay top-left. **Health status badge** (`Ready` / `Processing` / `Failed` /
  `Unidentifiable` / `Needs attention`, `.doc-card-status.doc-health`) sits as a small frosted surface pill
  top-right on **M and L**, and **inline below the title on S** (never colliding with the checkbox).
  The floating `.doc-card-open` eye overlay is removed (preview and title buttons both open detail).
  Any secondary unidentifiable marker is inline, never absolute top-left over the checkbox.
  Failed-document `Reprocess` stays available in Advanced in a non-overlapping footer/row position.
- **S body:** title (12px, 2-line clamp) → inline health badge → Simple: category meta (with document-date
  screen-reader explanation preserved); Advanced: compact stage meter (segmented status bars + summary
  text such as `7 stages ready` / `1 failed` / `1 running`; `Not processed yet` if no features).
- **M body:** title (13px) → compact `category · date` meta line (or `doc-card-meta` field lines per
  `tileFields` flags `filename` / `authored` / `acquired`) → tags (cap 2) → feature chips row (cap 4 +
  `+N` overflow span with existing tooltip) in a flat flow container with a top hairline (`.doc-card-badges`
  retained as class, repositioned in flow). Chips legible at 10px (was ~8px).
- **L body:** title (13.5px) → category/date + `tileFields` meta lines → summary (2-line clamp, when
  `tileFields.summary` and `doc.summary` present) → tags (cap 3) → feature chips row (cap 5 + `+N`).
- Simple mode never renders feature chips, meter, Fields chooser, or selection controls.

## Non-goals (deferred to follow-up tickets)
- `+N` popover and checkbox always-on-touch behavior details (#897) — `+N` keeps its existing tooltip.
- Roving grid arrow-key navigation and distinct multi-button open labeling (#898) — though removing the
  duplicate eye button already removes one redundant tab stop.
- IntersectionObserver lazy blob fetching and thumbnail URL caching (#899) — `loading="lazy"` retained.

## Verification
- Update/add Vitest coverage in `DocumentsPanel.test.tsx` for S meter vs M/L chips, caps (M=4, L=5),
  S inline `.doc-card-status` (exactly one health badge), Summary on L + Fields toggle, filename/date
  fields, and no `.doc-card-open` overlay.
- Real-Chrome `check-documents-layout.mjs`: S/M/L at 390px coarse pointer pass containment/overflow,
  selection labels ≥44px; new Layout A checks that `.doc-card-badges` top is at/below preview bottom
  (no image overlay chips), chip font-size ≥10px, S renders 2 columns at phone width, `.doc-card-open`
  absent. Capture and inspect dark/light desktop and phone screenshots.
