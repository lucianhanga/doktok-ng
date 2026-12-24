# Document detail and preview modal rework — #900

Ticket: #900 (last open sub-issue under epic #848). Built only after interactive browser options review.

## Intent and recorded user choice

Make Document detail follow Simple/Advanced progressive disclosure, fix its broken two-column layout
and mobile behavior, add viewer/editor/admin permission gating, preserve library context on return,
and make preview usable on touch without losing page/zoom when toggling OCR boxes.

Saved `final-detail-design` config from the browser session (timestamp 1798118328849):
```json
{
  "layout": "a", "detailOverride": "a", "modalOverride": "", "resolvedDetail": "a", "resolvedModal": "a",
  "ocrDefault": "off", "headerActions": "grouped", "modalSize": "full", "notes": ""
}
```
(The review session was viewed at `mode: "advanced"`, `role: "admin"`, `theme: "dark"`. This design also
defines Simple mode and viewer/editor roles explicitly below, following the A mockup's Simple behavior.)

## Approaches considered (interactive options A–E)
- **A — Split desk + OCR rail modal (CHOSEN):** live page preview left, summary + tabs right; modal
  canvas + clickable OCR rail (rail moves below canvas on narrow widths). Balanced scan-vs-data verification.
- **B — Focused reader + full-bleed lightbox:** collapsible stacked sections + jump rail; floating modal bars.
  Best pure reading/`Ctrl+F`, weaker side-by-side comparison. Not chosen.
- **C — Workbench + fixed bottom transport bar:** tabs + persistent metadata/related rail; dense operational UI.
  Not chosen (A already puts metadata & pipeline in a clean Advanced tab without a crowded rail).
- **D — Side-peek sheet over library:** detail as slide-over panel with library mounted behind. Chosen not as a
  modal sheet, **but A preserves return state directly** (see Return state below) and keeps full page width.
- **E — Summary bento + tabbed workspace modal:** card dashboard with drill-in dialogs. More clicks to read full
  text. Not chosen.

## Detail page design (Option A)

### Mode and props
- Add `mode?: UiMode` prop to `DocumentDetail` (`"simple" | "advanced"`, default `"advanced"` when omitted so
  direct test renders and existing callers stay deterministic). `App.tsx` passes `mode={uiMode}`.
  `ChatPanel.tsx` (chat right rail) passes its `uiMode` (or `loadUiMode()`) — detail root uses CSS container
  queries (`container-type: inline-size`) so narrow embedded rails stack cleanly just like phone widths.
- Introduce `DocumentDetail` root class `doc-detail` (keep `section[aria-label="Document detail"]` and
  `panel doc-card` classes for compatibility) and rename detail body wrapper from `doc-card-body` to
  `doc-detail-body` with its own explicit CSS grid rules — eliminating the CSS collision with thumbnail
  `.doc-card-body` so two-column detail layouts render side-by-side.

### Sticky header and actions
- Keep `← Back to documents` (`onClose`), `<h2>` title, status pill, and inline rename (`Rename document` button,
  Save/Cancel, Enter/Escape).
- **Grouped actions** (matching the A mockup as seen by user):
  - **Advanced mode (for editor/admin roles):** visible buttons `Preview` (primary), `Open ↗`, `Download`,
    and for PDF/image: `Rotate right ↻`, `Re-OCR` (with existing Re-OCR variants inside a small overflow or
    grouped menu so the bar doesn't overflow at tablet widths; keep `Re-OCR enhanced` reachable).
  - **Simple mode:** compact actions `Preview` (primary), `Download` (and `Open ↗`), plus `⋯` (`More actions`)
    overflow menu holding Rotate / Re-OCR / Rename / Open. Menu closes on Escape (focus back to `⋯` button) and
    outside click. Do NOT invent new Delete backend behavior (current detail has no header Delete).
- **RBAC (`currentUser()?.role`):**
  - `viewer`: hide write actions (`Rename`, `Rotate`, `Re-OCR`, per-feature `Retry`); show read-only `Preview`,
    `Open ↗`, `Download` plus a small muted `Read-only` hint. Tags read-only, notes composer hidden (already
    enforced internally; keep). Note deletion unchanged (author or admin).
  - `editor` / `admin`: show write actions as above; per-feature `Retry` in Advanced processing tab only.
- Banners preserved: duplicate banner (`Open original →`) and failed banner (`Retry ingestion →`), trust strip.

### Desktop body: two panes
- Left pane (`doc-detail-preview-pane`, sticky top offset, ~44% column): live current page image via
  `<AuthImg src={documentPageImageUrl(id, page)}>` (authenticated blob URL) with page counter `Page X / N`
  (`N` from `metadata.page_count` or layout page count), prev/next buttons (`‹` / `›`, disabled at bounds),
  `Text regions` toggle on the inline preview (optional boxes overlay via CSS or reuse `OcrBoxOverlay` with
  embedded flag — default boxes OFF matching `ocrDefault: "off"`), and `Expand`/`Preview` button opening modal.
  Graceful fallback to the existing `DocumentThumbnail` when page image unavailable (e.g. non-paginated file).
- Right pane: summary hero card (summary text, `fact-ribbon` key facts, tags row, trust strip) + **real ARIA tabs**
  (`role="tablist"`, buttons with `role="tab"` `aria-selected` `aria-controls`, `role="tabpanel"`, keyboard
  Left/Right arrow between tabs and roving tabindex):
  - **Simple tabs:** `Content` (default), `Entities (N)`, `Records (N)` (only when `records.total > 0`),
    `Notes (N)`. `Activity` and `Details & pipeline` are hidden in Simple; Simple shows only friendly health
    status, not token/model/duration telemetry. `Clear`/tab labels match existing text (`Entities (9)` etc.) so
    existing tests only need role updates from `button` to `tab` where applicable.
  - **Advanced tabs:** `Content`, `Entities (N)`, `Records` (conditional as today), `Activity`, `Notes (N)`,
    and `Details & pipeline` (combines the metadata `<dl>` — preserving `<dt>Pages</dt><dd>` structure! — similar
    documents links, and the full `Processing` summary/steps/`Retry`/`<details className="proc-details">`).
    Also expose `Metadata` link in header overflow on mobile so metadata is reachable without tab hunting.
- Preserve `<dt>Pages</dt>` adjacent `<dd>` value (`DocumentList` browser script checks `<dt>Pages</dt>` next
  sibling `'42'`/`'1'`): render metadata `<dl>` including Pages in the default-visible DOM (either inside
  `Details & pipeline` tab content mounted hidden via `hidden` attribute OR render the compact metadata strip
  below summary hero in all modes — prefer mounting a compact metadata strip or keeping Pages `<dl>` mounted
  with CSS `hidden` tab panels so existing DOM queries pass). Decision: keep inactive `tabpanel` elements mounted
  with `hidden` (instead of unmounting) so screen readers don't see inactive panels and existing DOM `<dt>`
  lookups keep working; lazy full-text/full-entities buttons inside them remain unchanged.

### Phone / tablet layout (≤820px and ≤560px container widths)
- Stacks left preview below a collapsible summary/preview header OR hides inline left preview behind a
  `Preview page` button on narrow phones (container ≤640px: show compact horizontal preview strip or single
  preview card above summary, not sticky; modal opens full-screen sheet). Choose: on container ≤640px, hide
  sticky split and render compact first-page thumbnail card (clickable to open modal) above summary, with tabs
  horizontally scrollable (keyboard-scrollable row, 44px min touch tab buttons).
- Touch targets ≥44px under `@media (pointer: coarse)` for header buttons, tabs, pagination, and modal controls.

### Return state preservation
- Keep `App.tsx` behavior of keeping Documents mounted under `<div className="app-content" hidden>` so list
  pages, scroll, filters, sort, and selection stay untouched (already exists and tested in `App.test.tsx:217`).
- Do NOT change deep-link hash contract (`section[aria-label="Document detail"]` and `← Back to documents` stay).

## Preview modal design (Option A modal, `modalSize: "full"`, `ocrDefault: "off"`)

- Keep native `<dialog className="preview-modal">` with `showModal()` and `cancel`/`close` handling:
  - Add `dialog[open]` scoped display (never bare `.preview-modal { display: flex }` overriding closed dialog).
  - Flex column layout: `header` (`flex: 0 0 auto`), body/main (`flex: 1 1 auto; min-height: 0; overflow: hidden`),
    footer/transport (`flex: 0 0 auto`). Remove hardcoded `calc(90vh - 52px)` and fixed header assumption.
  - Desktop modal size per `modalSize: "full"`: `width: min(1320px, 96vw); height: 94vh` (near full-screen, not 100%
    so backdrop edge visible; on `max-width: 640px` / `pointer: coarse` full-screen `100vw × 100dvh`, `border-radius: 0`).
  - Overscroll containment on `dialog:modal` and `dialog::backdrop` (`overscroll-behavior: contain`). Do not add
    `role="dialog"`/`aria-modal` or manual focus trap (native modal supplies them); keep `aria-labelledby`.
  - Dismissal: native `Esc` (`cancel` -> `onClose`), visible `Close preview` button (`aria-label="Close preview"`),
    and outside click via pointer coordinates outside dialog rect on pointerdown AND pointerup (Safari-safe light
    dismiss — guide fallback pattern). Browser returns focus to invoker on close.
- **Header (`.preview-head`):** filename (`Acme_Invoice_2026_12.pdf`) as `aria-labelledby` target title + segmented
  toggle `Document` | `Text regions` (explicit labels, `aria-pressed`) — default mode **`"document"` on open even
  when layout pages exist** (fix current auto-switch to `"regions"`); OCR text available via `Text regions` toggle.
  Keep links/buttons with existing accessible names: `Open in new tab ↗` (`target="_blank" rel="noopener noreferrer"`),
  `Download` (`?disposition=attachment`), `Close preview` (`aria-label="Close preview"`), plus zoom controls
  (`Zoom out` / `%` / `Zoom in` / `Fit`) and page navigation when pages > 1.
- **State preservation across toggles:** keep ONE page-index state (`pageIdx`) and zoom state (`zoomPct`) in
  `DocumentPreviewModal` and pass them to `OcrBoxOverlay` as controlled props (optional `index`/`onIndexChange`
  props added to `OcrBoxOverlay` with internal fallback so existing standalone `OcrBoxOverlay` tests pass).
  Toggling `Document` ↔ `Text regions` **never resets page or zoom**.
- **Canvas & OCR regions (`Text regions`):**
  - Page image inside scrollable pan canvas (`overflow: auto`, `touch-action: pan-x pan-y` for pan scrolling) with
    zoom width percentage (e.g. 60%–250% via buttons, `0` reset/`Fit`, `+`/`-` keyboard shortcuts inside dialog
    when not typing in an input; `ArrowLeft`/`ArrowRight` page prev/next when focus not in inputs/selects).
  - **Clickable, keyboard-focusable OCR region boxes**: render line boxes as `<button type="button" className="ocr-box">`
    (or `<div>` with button? Use `<button>` for native keyboard support, `tabIndex={-1}` if many boxes? Keep boxes
    clickable via mouse/touch AND rail items keyboard-focusable to avoid 100+ Tab stops: boxes `tabIndex={-1}` with
    `aria-label` line text, rail `<button>` items normal Tab stops — document choice). Clicking/tapping a box selects
    it (`aria-pressed` / `.selected` style in accent/warning color) and shows its **full text in the rail's
    `Selected region` panel** (replaces hover-`title`-only text access). Keep `title` on boxes for mouse hover too.
  - **Right OCR rail (`.preview-ocr-rail`)**: heading `Page X text regions (N)`, `Selected region` text card, and
    scrollable list of `<button>` rows per OCR line (line text + line/confidence subtitle) synced with selected box
    (clicking rail item highlights corresponding box and scrolls it into view if needed). Rail `flex: 0 0 280px`.
  - On narrow widths (dialog body container ≤640px or media ≤640px): rail moves **below canvas** as a compact
    collapsible/scrollable strip (`max-height: 130px`, `width: 100%`, top border, `flex-direction: column` main).
  - Touch usability: modal zoom/page/close/toggle buttons ≥44×44px on coarse pointers; canvas `overscroll-behavior: contain`
    so panning page doesn't scroll page behind dialog.

## Non-goals (out of #900 scope)
- Backend API/schema changes (uses existing `DocumentDetail`, layout endpoint, page image endpoint, retry endpoints).
- Server-side text/plain preview auth fix beyond ensuring consistent fetch behavior.
- Changing detail RBAC backend (frontend visibility gating only; backend permissions unchanged).

## Testing plan
- Update `DocumentDetail.test.tsx` / `DocumentPreviewModal.test.tsx` / `OcrBoxOverlay.test.tsx` via TDD for:
  - Layout wrapper `.doc-detail-body` grid present; two-column structure classes on desktop, container-query stacking CSS.
  - Simple vs Advanced tab visibility (Simple hides Activity & Details/pipeline, Advanced shows them); real `role="tab"` semantics (update existing `button` queries to `tab`).
  - Grouped Simple overflow menu open/Escape/outside/focus return; viewer role hides Rename/Rotate/Re-OCR/Retry while keeping Preview/Download; editor/admin show them.
  - Modal starts in `document` mode even when layout pages exist; toggle to regions shows clickable OCR boxes; clicking a box or rail row updates `Selected region` text; toggling back and forth **preserves page index and zoom**.
  - Modal zoom buttons/shortcuts, arrow page keys, native close button `aria-label="Close preview"`, Open/Download links, PDF iframe and image modes unchanged.
  - RBAC unchanged for tags/notes (viewer read-only, note delete author/admin).
- Real-Chrome layout script: verify `<dt>Pages</dt>` check and `← Back to documents` return at 42-page/1-page docs; add detail checks at 1280, 834, and 360px (no horizontal page overflow, side-by-side `.doc-detail-body` desktop columns, stacked mobile layout, modal fits viewport with header/footer visible and OCR rail below canvas on phone, 44px touch targets on coarse pointers, `Text regions` not auto-enabled on open, Escape closes modal and returns focus to Preview button).

## Explicit builder calls (to review in the doc)
1. Inactive tabs stay mounted with `hidden` so `<dt>Pages</dt>` remains in DOM and tab switching is instant.
2. `headerActions: "grouped"` means Simple groups secondary actions under `⋯`, while Advanced shows main action
   buttons inline (matching what the user saw on the Advanced A mockup screenshot) and `Re-OCR enhanced` tucked in a
   small menu if bar wraps on mid-widths.
3. OCR boxes themselves are mouse/touch clickable (`tabIndex={-1}` to avoid 50+ Tab stops per page); keyboard users
   navigate the adjacent OCR line list buttons (normal Tab stops) which select and highlight boxes.
4. Modal desktop `modalSize: "full"` uses `96vw × 94vh` near-full-screen sheet (as in mockup), full `100dvh` on phones.

## Resolutions after builder check (2026-12-24)

- **Metadata placement (settles `Metadata` mobile link and `<dt>Pages</dt>` without hidden-panel reliance):**
  Render an always-visible compact metadata strip (`<dl className="doc-meta doc-detail-meta">`) directly
  below the summary hero card on ALL modes (Simple and Advanced): File, Type, **Pages** (`<dt>Pages</dt>`
  with adjacent `<dd>` value), Document date, Location, Ingested date. Grid of 2–3 columns on desktop,
  wraps cleanly on phone. Therefore no `Metadata` jump link or hidden-tab DOM dependence is needed, and
  `Pages` `<dt>`/`<dd>` is always in the live accessibility tree and DOM.
- **Tab panels and lazy data fetching:** track `visitedTabs: Set<string>` (initially `{ "content" }`).
  Render tabpanel containers for all visible tabs with `hidden={tab !== activeTab}` (ARIA `hidden` on inactive
  panels), but only mount a tab's *content* (`<RecordsTab>` etc.) once its tab has been visited (`visitedTabs`
  contains it). Default `Content` is active initially. This preserves panel state on switching, never mounts
  hidden `RecordsTab` eagerly (no premature `fetchDocumentRecords`), and keeps `<dt>Pages</dt>` in the always-
  visible metadata strip. Existing tests that assert Processing/pipeline content on default render are updated
  to click `Details & pipeline` tab first; tab queries updated from `role="button"` to `role="tab"`.
- **`OcrBoxOverlay` composition:** add `embedded?: boolean`, controlled `index?: number` / `onIndexChange?: (i: number) => void`,
  and `showBoxes?: boolean` props to `OcrBoxOverlay`. When `embedded` is true it renders ONLY the page canvas
  and OCR boxes (no internal toolbar, checkbox, pager, or outer canvas max-height/padding wrapper — the modal or
  inline left pane owns a single pan/zoom canvas and pager). In embedded mode the boxes wrapper is NOT
  `aria-hidden` (so interactive `<button>` boxes are never inside an `aria-hidden` subtree). Standalone default
  mode (`embedded` omitted) keeps its exact existing toolbar/checkbox/pager/non-button boxes so existing
  `OcrBoxOverlay.test.tsx` tests pass unchanged.
- **RBAC defaults in tests and write controls:**
  - Header/recompute write visibility uses `canWrite = currentUser()?.role !== "viewer"` (so `user === null`
    platform/test sessions keep existing buttons visible by default; explicit viewer tests set role `"viewer"`).
  - Gate with `canWrite`: `Rotate`, `Re-OCR`/`Re-OCR enhanced`, `Retry ingestion →` on the failed banner,
    and title `reset to auto` link, in addition to per-feature `Retry` (Advanced processing tab). Keep the
    single existing pencil `Rename document` button in `<h2>` (gated by `canWrite`) and do NOT add a second
    `Rename` entry in the `⋯` menu — zero duplicate rename controls, existing rename tests untouched.
  - Keep `canEdit` (`role` editor/admin) for tag editing and notes composer exactly as today so existing
    tag/note RBAC tests pass unchanged.
- **Simple `⋯` overflow menu contents (when `headerActions: "grouped"` and Simple mode):**
  `Preview` primary, `Download` (and `Open ↗` inline if space), `⋯` menu containing `Open ↗` (if not inline),
  `Rotate right ↻`, `Re-OCR`, `Re-OCR enhanced` (only when `canWrite` and PDF/image; `Download`/`Open ↗` available
  for viewer). Menu has `role="menu"` (or labelled disclosure `role="dialog"`), closes on Escape returning focus
  to `⋯` button and on outside mousedown, ≥44px touch items on coarse pointers.

## Resolved user decision (2026-12-24)

User approved implementation ("implement now what we decided on how the documents should be presented")
and chose **Option 1** (paginated page-image canvas in `Document` mode for PDFs, `<iframe>` fallback when
page images cannot load). Modal desktop size follows the approved v3 mockup (`min(1320px, 97vw)` × `95vh`).
Metadata strip placement below hero/tabs remains always-visible in the DOM outside tabpanels so `<dt>Pages</dt>`
and `Similar documents` never depend on opening a tab. `Open ↗` stays inline in Simple mode for all roles;
Simple `⋯` renders only when `canWrite && isOcrKind` so the menu is never empty.

## Original open question (superseded by Option 1 above)

**In modal `Document` mode for PDFs and office PDFs, what should display?**
- **Option 1 (recommended): Paginated page-image canvas** (same page PNG canvas as `Text regions`, without OCR
  boxes). `←`/`→` pages and zoom buttons work identically in `Document` and `Text regions`, and page + zoom are
  preserved when toggling OCR regions on/off (the core of your chosen Option A modal). Fallback to `<iframe>` for
  PDFs with no rendered page images. Trade-off: PDFs show page-by-page inside modal rather than native multi-page
  PDF scroll/`Ctrl+F` (full text remains in the detail `Content` tab).
- **Option 2: Keep native PDF `<iframe>` in `Document` mode** (native multi-page scroll/`Ctrl+F` inside modal),
  with page/zoom controls active in `Text regions` and page/zoom remembered for when user returns to `Text regions`.
  Trade-off: page/zoom do not carry across `Document` ↔ `Text regions`, and modal page indicator does not apply to
  iframe mode.
