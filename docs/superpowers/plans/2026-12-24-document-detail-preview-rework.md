# Document Detail & Preview Modal Rework Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the approved Option A "Split desk" document detail page and Option A "canvas + OCR rail" near-full-screen preview modal (#900).

**Architecture:** React + TypeScript in `apps/ui/src`, existing CSS custom properties and `styles.css`, container queries on the detail root. Modal reuses a new embedded/controlled mode of `OcrBoxOverlay` and owns single page-index and zoom state so toggling `Document` ↔ `Text regions` never resets page or zoom.

**Tech Stack:** React 18, TypeScript, Vitest + @testing-library/react + userEvent, real-Chrome CDP layout script (`apps/ui/scripts/check-documents-layout.mjs`).

**Spec:** `docs/superpowers/specs/2026-12-24-document-detail-preview-rework-design.md` (plus user-approved mockup `.superpowers/brainstorm/52096-1798113445/content/detail-modal-options-v3.html`).

## Global Constraints

- Work only inside worktree `/Users/lucian.hanga/private/lgit/doktok-ng/.kimi/worktrees/detail-900` on branch `feat/document-detail-900-rework`. Never touch main checkout working tree.
- Modal PDF `Document` view = **Option 1**: paginated page-image canvas (`documentPageImageUrl(id, page)`), `<iframe src={pdfBlobUrl}>` fallback when page image fails to load. Page and zoom carry across `Document` ↔ `Text regions`.
- `ocrDefault: "off"`: modal opens in `mode = "document"` even when `layout.pages.length > 0`. Inline preview `Text regions` toggle also defaults off.
- `headerActions: "grouped"`: Advanced shows inline action buttons; Simple shows `Preview` (primary), `Download`, `Open ↗`, plus `⋯` (`aria-label="More actions"`) holding Rotate/Re-OCR variants when `canWrite` and PDF/image.
- `modalSize: "full"`: desktop `width: min(1320px, 97vw); height: 95vh`; phone (`max-width: 640px`) `100vw × 100dvh`, `border-radius: 0`.
- RBAC: `canWrite = currentUser()?.role !== "viewer"` gates `Rename document` pencil, `Rotate`, `Re-OCR`/`Re-OCR enhanced`, `reset to auto`, `Retry ingestion →`, and per-step `Retry`. Keep `canEdit` (`editor`/`admin`) for tag edit and notes composer; note delete stays author-or-admin. Viewer sees a `read-only` hint.
- Keep accessible names used by existing tests/scripts: `section[aria-label="Document detail"]`, `← Back to documents`, `Rename document`, `reset to auto`, `Rotate right ↻`, `Re-OCR`, `Re-OCR enhanced`, `Retry ingestion →`, `Preview`, `Download`, `<dt>Pages</dt>` with immediately adjacent `<dd>`, modal `Close preview`, `Open in new tab ↗`, `Download`.
- Do NOT add `role="dialog"`/`aria-modal` or manual focus trap to the native `<dialog>`; no fake OCR confidence numbers (LayoutLine has no confidence field).
- `[hidden] { display: none !important }` already exists globally in `styles.css`.

## Review Focus

1. `layout.pages` only contains OCR'd pages (subset of page numbers): page image must render for current `pageNumber` (1-based `pageIdx + 1`) even when `layoutPages` has no entry for it — boxes lookup by `p.page_number === pageNumber`, never `pages[index]` blindly in embedded mode. (Test: layout with only `page_number: 2`, view page 1 -> clean page image, 0 boxes; page 2 -> boxes for page 2.)
2. `mode` switches from `"advanced"` to `"simple"` while `activity` or `details` tab is active -> reset `tab` to `"content"`. (Test in Task 3.)
3. `records` tab open on doc with records, navigate to doc without records -> existing effect falls back to `content`. Ensure effect and `visitedTabs` still work with lazy panels. (Test existing `Records tab is absent...` plus fallback assertion.)
4. Page image 404s (e.g. text file or missing normalized PDF): inline preview falls back to `DocumentThumbnail`; modal PDF falls back to `<iframe>` instead of blank canvas. (Tests in Tasks 2 and 3 simulating failed fetch.)
5. Many OCR lines: boxes have `tabIndex={-1}` so keyboard users are not forced through 50+ stops; rail `<button>` items are normal Tab stops. (Assert `tabIndex === -1` on boxes in Task 1.)

---

### Task 1: `OcrBoxOverlay` embedded and controlled mode

**Files:**
- Modify: `apps/ui/src/OcrBoxOverlay.tsx`
- Test: `apps/ui/src/OcrBoxOverlay.test.tsx`

**Interfaces:**
- Consumes: `LayoutPage` from `./api`, `AuthImg` from `./AuthImg`, `documentPageImageUrl`.
- Produces:
  ```ts
  export interface OcrBoxOverlayProps {
    docId: string;
    pages: LayoutPage[];
    embedded?: boolean;                 // default false: exact existing standalone toolbar/pager/boxes
    index?: number;                     // controlled 0-based page index (standalone only fallback: internal state)
    onIndexChange?: (index: number) => void;
    showBoxes?: boolean;                // controlled showBoxes for embedded (default true when omitted)
    pageNumber?: number;                // embedded: 1-based page to display (overrides index lookup)
    selectedLine?: number | null;       // embedded: highlighted line index
    onSelectLine?: (lineIndex: number) => void; // embedded: if given, boxes are <button type="button">
    onImageError?: () => void;          // forwarded to page AuthImg onError
  }
  ```
  In `embedded` mode:
  - Render `<div className="ocr-overlay ocr-overlay-embedded">` containing ONE `<div className="ocr-overlay-canvas">` (no toolbar, no checkbox, no pager, no `aria-hidden` on `.ocr-overlay-boxes`).
  - Target page: `pageNumber != null ? pageNumber : (pages[index ?? idx]?.page_number ?? (index ?? idx) + 1)`; lines come from `pages.find(p => p.page_number === targetPage)?.lines ?? []`. Render `<AuthImg src={documentPageImageUrl(docId, targetPage)} alt={`Page ${targetPage}`} onError={onImageError} />` inside `.ocr-overlay-canvas`.
  - Render boxes when `showBoxes !== false` and `page.width_px > 0 && page.height_px > 0` (use found page's width/height; if page not in `pages`, width/height are 0 so no boxes — image still renders).
  - If `onSelectLine` is provided: boxes are `<button type="button" className={selectedLine === i ? "ocr-box selected" : "ocr-box"} tabIndex={-1} aria-pressed={selectedLine === i} aria-label={`Text region ${i + 1}: ${ln.text}`} title={ln.text} data-ocr-box={i} onClick={() => onSelectLine(i)} style={...} />`. Otherwise `<div className="ocr-box" ... />` (no aria-hidden wrapper).

- [ ] **Step 1: Write failing tests** in `OcrBoxOverlay.test.tsx` (keep existing test untouched):
  - `embedded mode omits toolbar/pager and renders controlled page without aria-hidden`: render with `embedded pages={pages} pageNumber={1} showBoxes index={0}` -> `queryByRole("checkbox")` null; box wrapper `.ocr-overlay-boxes` does not have `aria-hidden="true"`.
  - `embedded mode renders clickable buttons that report line selection and mark selected box`: `onSelectLine = vi.fn()`, click `screen.getByRole("button", { name: /Text region 1: Hello world/ })` -> `onSelectLine` called with `0`; with `selectedLine={0}` box has `aria-pressed="true"` and `tabIndex === -1`.
  - `embedded mode renders page image even when layout pages lack that page number`: `pages={pages}` (only page 1), `pageNumber={2}` -> `findByAltText("Page 2")` present, `queryByTitle("Hello world")` null.

- [ ] **Step 2: Run tests, verify new ones fail**

Run from `apps/ui`: `./node_modules/.bin/vitest run src/OcrBoxOverlay.test.tsx`
Expected: 3 new tests FAIL (toolbar still present / buttons absent / Page 2 absent).

- [ ] **Step 3: Implement `OcrBoxOverlay` changes** per the interface block; keep standalone branch (`!embedded`) byte-for-byte behavior for toolbar, checkbox, pager, `aria-hidden="true"` boxes and internal `idx`/`showBoxes` state (use `index`/`onIndexChange` override in standalone too: `const currentIdx = index ?? idx` and `setIdx` also calls `onIndexChange?.`).

- [ ] **Step 4: Run tests, verify all pass**

Run: `./node_modules/.bin/vitest run src/OcrBoxOverlay.test.tsx`
Expected: 4 passed.

- [ ] **Step 5: Commit**

`git add apps/ui/src/OcrBoxOverlay.tsx apps/ui/src/OcrBoxOverlay.test.tsx && git commit -m "feat(ui): add embedded controlled mode to OcrBoxOverlay (#900)"`

---

### Task 2: `DocumentPreviewModal` Option A rework

**Files:**
- Modify: `apps/ui/src/DocumentPreviewModal.tsx`
- Test: `apps/ui/src/DocumentPreviewModal.test.tsx`

**Interfaces:**
- Consumes: `OcrBoxOverlay` from Task 1 (`embedded`, `pageNumber`, `showBoxes`, `selectedLine`, `onSelectLine`, `onImageError`); `documentPageImageUrl` if needed directly (not needed if overlay renders image); `useAuthBlobUrl`, `openInNewTab`, `downloadFile`, `AuthImg`.
- Produces: `DocumentPreviewModal({ doc, onClose }: { doc: DokDocument; onClose: () => void })` (signature unchanged).

Structure & behavior:
- State: `mode: "document" | "regions"` initial `"document"` and NEVER auto-set to `"regions"` when layout arrives. `pageIdx` (`0`-based, default 0), `zoomPct` (`100`, clamp 60–250, step 15), `selectedLine` (`number | null`, initial `0`), `selectedLine` resets to `0` and selection cleared? (keep `selectedLine` reset to `0` on page change via pager/keys handler `goPage(next)`), `failedPages: Set<number>` for page image error on PDF.
- Derived: `pageNumbers` / `pageCount = Math.max(Number(doc.metadata?.page_count) || 0, 0, ...layoutPages.map(p => p.page_number), 1)`; current 1-based page `pageNumber = pageIdx + 1`. Pager clamps `pageIdx` to `0 .. pageCount - 1`. If layout has pages with page numbers not contiguous, still use `1..pageCount` (page image endpoint is 1-based PDF pages).
- Layout fetch effect (`kind === "pdf" || kind === "image"`): `fetchDocumentLayout(doc.id, c.signal)` -> `if (!c.signal.aborted) setLayoutPages(layout.pages)` (guard `Array.isArray(layout.pages) ? layout.pages : []`), NO `setMode`.
- Native dialog:
  - `<dialog ref={ref} className="preview-modal" aria-labelledby="preview-title" onPointerDown={...} onPointerUp={...}>` (NO `role`, NO `aria-modal`, NO `onClick` backdrop handler).
  - Outside click: `pointerDownOutside` ref boolean set on pointerdown if coords outside `dialog.getBoundingClientRect()`; on pointerup if `pointerDownOutside.current && outside` call `onClose()` and reset ref false.
  - Existing `showModal()` + fallback `setAttribute("open", "")` and `cancel` listener (`e.preventDefault(); onClose()`) preserved.
- Header `.preview-head`:
  - `<h3 id="preview-title" title={doc.original_filename}>{doc.original_filename}</h3>` (keep mime suffix `<span className="muted">` optional — omit or keep; omit for clean mockup look).
  - When `layoutPages.length > 0`: `<div className="seg preview-mode-seg" role="group" aria-label="Preview mode">` with `<button type="button" aria-pressed={mode === "document"} onClick={() => setMode("document")}>Document</button>` and `<button type="button" aria-pressed={mode === "regions"} onClick={() => setMode("regions")}>Text regions</button>`.
  - Links `Open in new tab ↗` (`href={newTabUrl} target="_blank" rel="noopener noreferrer"` with existing `openInNewTab` click handler) and `Download` (`href={downloadUrl} download={doc.original_filename}` with `downloadFile` click handler), and `<button type="button" aria-label="Close preview" onClick={onClose}>✕</button>`.
- Body:
  - Regions view (`mode === "regions"` and `layoutPages.length > 0`): `<div className="preview-body preview-main" aria-busy={...}>` wrapping `<div className="preview-canvas">` + `<aside className="preview-ocr-rail" aria-label="Text regions">`. Canvas inner `<div className="preview-zoom-wrap" style={{ width: `${zoomPct}%` }}>` containing `<OcrBoxOverlay embedded docId={doc.id} pages={layoutPages} pageNumber={pageNumber} showBoxes selectedLine={selectedLine} onSelectLine={setSelectedLine} />`. Rail:
    - `<h3>Page {pageNumber} text regions ({currentLines.length})</h3>` where `currentLines = layoutPages.find(p => p.page_number === pageNumber)?.lines ?? []`.
    - `<div className="ocr-selected"><strong>Selected region</strong><p>{selectedLine != null && currentLines[selectedLine] ? currentLines[selectedLine].text : "Click a text region on the page or below."}</p></div>`
    - `<div className="preview-ocr-list">` with `<button type="button" className={selectedLine === i ? "m-ocr-item preview-ocr-item sel" : "m-ocr-item preview-ocr-item"} aria-pressed={selectedLine === i} onClick={() => selectLineFromRail(i)}>` containing `<span>{ln.text}</span><small>line {i + 1}</small>`. `selectLineFromRail` sets `selectedLine` and calls `dialogRef.current?.querySelector(`[data-ocr-box="${i}"]`)?.scrollIntoView?.({ block: "nearest", inline: "nearest" })`.
  - Document view (`mode === "document"` or `layoutPages.length === 0`):
    - PDF (`kind === "pdf"`): if `!failedPages.has(pageNumber)`, render page canvas `<div className="preview-canvas"><div className="preview-zoom-wrap" style={{ width: `${zoomPct}%` }}><OcrBoxOverlay embedded ... pageNumber={pageNumber} showBoxes={false} onImageError={() => setFailedPages(s => new Set(s).add(pageNumber))} /></div></div>` plus pager/zoom footer. If `failedPages.has(pageNumber)`, render existing loading/error + `<iframe title={`Preview of ${doc.original_filename}`} src={pdfBlobUrl} onLoad={() => setStatus("ready")} />` fallback.
    - Image (`kind === "image"`): `<AuthImg alt={`Preview of ${doc.original_filename}`} src={fileUrl} onLoad={() => setStatus("ready")} onError={() => setStatus("error")} />` inside `.preview-body` (plus `Text regions` mode available via toggle if layout exists).
    - Text and unsupported: unchanged from current component (status loading/error, `<pre className="content">{text}</pre>`, unsupported message).
  - Footer `<footer className="preview-foot">` shown when page canvas is active (`kind === "pdf"` or `mode === "regions"`):
    - Page nav when `pageCount > 1`: `<button type="button" aria-label="Previous page" disabled={pageIdx === 0} onClick={() => goPage(pageIdx - 1)}>‹</button><span>Page {pageNumber} / {pageCount}</span><button type="button" aria-label="Next page" disabled={pageIdx >= pageCount - 1} onClick={() => goPage(pageIdx + 1)}>›</button>`
    - Zoom: `<button type="button" aria-label="Zoom out" onClick={zoomOut}>−</button><span className="preview-zoom-label">{zoomPct}%</span><button type="button" aria-label="Zoom in" onClick={zoomIn}>+</button><button type="button" onClick={() => setZoomPct(100)}>Fit</button>`
    - `<span className="preview-shortcuts muted">Esc close · ←/→ pages · +/− zoom · click box to inspect</span>`
  - Keyboard effect (`document` keydown listener, cleaned up on unmount): skip if `e.ctrlKey || e.metaKey || e.altKey` or target tag in `INPUT/TEXTAREA/SELECT` or `isContentEditable`; `ArrowLeft` -> `setPageIdx(i => Math.max(0, i - 1))` (only when `pageCount > 1`), `ArrowRight` -> `setPageIdx(i => Math.min(pageCount - 1, i + 1))` (only when `pageCount > 1`), `+`/`=` -> zoom in, `-`/`_` -> zoom out, `0` -> `setZoomPct(100)`. Do not handle Escape here (native `cancel` handles it once).

Tests in `DocumentPreviewModal.test.tsx`:
- Update office test: Option 1 expects page-image canvas (alt `Page 1`) in default `document` mode AND that toggling/failing back to iframe works; add specific test `falls back to PDF iframe when page image fails`: stub fetch so `/file?variant=normalized` returns blob and `/page/1/image` returns `new Response("no", { status: 404 })` -> `await screen.findByTitle("Preview of report.docx")` appears with `src="blob:mock"`. Update original office test to assert page-image canvas renders by default (`findByAltText("Page 1")`) and download still hands original `.docx`. Keep image preview test and unsupported test unchanged.
- New tests:
  - `stays in Document mode when layout pages load and toggles to Text regions without resetting page or zoom`: stub fetch routing `/layout` -> `{ document_id: "d1", pages: [p1, p2] }` (2 pages with lines "Alpha line"/"Beta line") and `/page/` -> PNG blob, `/file` -> blob. Open PDF doc with `metadata: { page_count: 2 }`. Assert `Document` button `aria-pressed="true"` and NO `.preview-ocr-rail` initially. Click `Next page` -> `Page 2 / 2`, click `Zoom in` -> `115%`. Click `Text regions` -> rail heading `Page 2 text regions (1)` visible, `Page 2` image alt present, `aria-pressed` on `Text regions` true. Click box or rail row -> `Selected region` panel shows its text. Click `Document` -> back on `Page 2 / 2` and `115%` (no rail). Click `Text regions` again -> still `Page 2` and `115%`.
  - `supports zoom shortcuts and arrow page navigation when not typing`: fireEvent.keyDown(document, { key: "+" }) -> `115%`, `{ key: "0" }` -> `100%`, `{ key: "ArrowRight" }` -> page 2.
  - `closes on Close preview and on outside pointerdown+pointerup`: `onClose` mock called once on `Close preview` click; mock `dialog.getBoundingClientRect` `{ left: 10, right: 500, top: 10, bottom: 500, width: 490, height: 490 }`, pointerDown(1,1)+pointerUp(1,1) -> `onClose` called; pointerDown(20,20)+pointerUp(20,20) -> not called again.

- [ ] Run `vitest run src/DocumentPreviewModal.test.tsx` — red first, implement, green. Commit.

---

### Task 3: `DocumentDetail` Option A split desk + ARIA tabs + RBAC

**Files:**
- Modify: `apps/ui/src/DocumentDetail.tsx`
- Modify: `apps/ui/src/App.tsx` (pass `mode={uiMode}` to `<DocumentDetail>` at ~line 188)
- Modify: `apps/ui/src/ChatPanel.tsx` (pass `mode={mode}` to `<DocumentDetail>` at ~line 1693)
- Test: `apps/ui/src/DocumentDetail.test.tsx`

**Interfaces:**
- Produces: `DocumentDetail({ id, mode = "advanced", onClose, onOpenDocument }: { id: string; mode?: UiMode; onClose: () => void; onOpenDocument?: (id: string) => void })` (`UiMode` imported from `./mode`).
- Internal detail tab type: `type Tab = "content" | "entities" | "records" | "activity" | "notes" | "details"`.
- `visibleTabs`: array of `{ key: Tab; label: string }`:
  - Always `content` (`Content`), `entities` (`Entities (${data.entities.total})`), `records` if `hasRecords` (`Records (${records.total.toLocaleString()})`), `notes` (`Notes (${notes?.length ?? 0})`).
  - Only when `mode !== "simple"`: insert `activity` (`Activity`) after `records`/before `notes` (order: content, entities, records?, activity, notes, details) and append `details` (`Details & pipeline`) last.
- `visitedTabs: Set<Tab>` state initial `new Set<Tab>(["content"])`; `activateTab(next: Tab)` adds to `visitedTabs` and sets `tab`.
- Effect: if `mode === "simple" && (tab === "activity" || tab === "details")` -> `setTab("content")`. Existing `records` fallback effect stays.
- Tablist `<div className="tabs doc-tabs doc-detail-tabs" role="tablist" aria-label="Document sections">` (note: keep `doc-tabs` or replace — replace `.tabs` base to avoid `.tabs button` overriding border-bottom? Use `className="doc-detail-tabs"` only and write fresh CSS matching mockup `.tablist` so `.tabs button.active` rules don't fight). Buttons: `type="button" role="tab" id={`doc-tab-${t.key}`} aria-selected={tab === t.key} aria-controls={`doc-panel-${t.key}`} tabIndex={tab === t.key ? 0 : -1} className={tab === t.key ? "active" : ""}` and `onKeyDown` handling `ArrowRight`/`ArrowLeft` (wrap over `visibleTabs`, call `activateTab(nextKey)` and focus button via `tabRefs.current[nextKey]?.focus()`), `Home`/`End`.
- Panels: for each `t` of `visibleTabs` render `<div key={t.key} role="tabpanel" id={`doc-panel-${t.key}`} aria-labelledby={`doc-tab-${t.key}`} hidden={tab !== t.key} className="doc-tabpanel">` and inside `{visitedTabs.has(t.key) && renderTabContent(t.key)}` (extract existing JSX bodies into small local render helpers or inline blocks — no new component files needed; keep `<pre className="content" aria-label="Document content">`, `Show full text (... chars)`, `EntitiesSplit`, `Show all ...`, `Relations`, `<RecordsTab>` only mounted when visited & active panel rendered, `ActivityTable`, notes composer/list unchanged).
- Root `<section aria-label="Document detail" className="panel doc-card doc-detail">` (style `.doc-detail` with `container-type: inline-size; container-name: docdetail; background: transparent; padding: 0;` or keep panel surface and inner split clean — mockup `.dtl` is bg surface with cards on top; `.panel` has `padding: 1rem 1.25rem` — set `.doc-detail { background: var(--bg); border: 0; padding: 0; }`).
- Header `.doc-card-head.doc-detail-head` (styled like mockup `.dtl-head` rounded surface box, `flex-wrap: wrap`):
  - `← Back to documents` (`link-button doc-back`, unchanged).
  - `<div className="doc-detail-title-wrap">`:
    - Row `<div className="doc-detail-title-row">` containing existing `<h2>` (with pencil `Rename document` gated by `canWrite`), `doc-renamed` marker (`reset to auto` button gated by `canWrite`), status pill `<span className={`badge status-pill status-${doc.status}`}>`.
    - Sub `<p className="doc-detail-sub">` with plain text `[doc.original_filename, shortMimeLabel, pageCount != null ? `${pageCount} page${pageCount===1?"":"s"}` : null].filter(Boolean).join(" · ")` plus for `!canWrite` a `<span className="doc-readonly-hint muted"> · viewer (read-only)</span>` (separate span text is `" · viewer (read-only)"` — does not equal `"note.txt"` so `getByText("note.txt")` still unique).
    - Rename error `<p role="alert">` kept.
  - Actions `<div className="doc-actions doc-detail-actions">` (styled with `flex-wrap: wrap; gap: 6px`):
    - `Preview` `<button type="button" className="primary" onClick={() => setPreviewOpen(true)}>Preview</button>` styled primary accent in `.doc-detail-actions button.primary` (check global button styles; write explicit `.doc-detail-actions .primary-btn` background accent).
    - When `mode !== "simple"` (Advanced):
      - `Open ↗` `<a href={documentFileUrl(id)} target="_blank" rel="noopener noreferrer">Open ↗</a>`, `Download` `<a href={...disposition...} download={...}>Download</a>`.
      - When `canWrite && isOcrKind` (PDF or image): `Rotate right ↻`, `Re-OCR`, `Re-OCR enhanced` inline (existing handlers & titles).
    - When `mode === "simple"`:
      - `Open ↗` `<a>` and `Download` `<a>` inline.
      - If `canWrite && isOcrKind`: `<div className="doc-more-wrap">` with `<button type="button" aria-label="More actions" aria-haspopup="menu" aria-expanded={moreOpen} onClick={toggleMore}>⋯</button>` and when `moreOpen` `<div role="menu" aria-label="More actions" className="doc-more-menu">` with `<button type="button" role="menuitem">Rotate right ↻</button>`, `<button role="menuitem">Re-OCR</button>`, `<button role="menuitem">Re-OCR enhanced</button>` (each runs handler then `setMoreOpen(false)`). Escape on menu/trigger closes and focuses trigger (`moreBtnRef.current?.focus()`); document `mousedown` listener when `moreOpen` closes if click target outside `moreWrapRef`. Also Simple `⋯` menu available for non-PDF/image `canWrite`? Only render `⋯` when it has items (`canWrite && isOcrKind`) so no empty menu. Note: spec also allowed Rename in `⋯` but builder resolution explicitly said NO duplicate rename entry. Follow builder resolution.
  - `Read-only` visibility: viewer sees `<span className="doc-readonly-hint">viewer (read-only)</span>` in subtitle area and no `Rename document` button (`getByRole("button", { name: "Rename document" })` null), no Rotate/Re-OCR/reset/Retry ingestion/per-step Retry.
- Banners: duplicate unchanged; failed banner `<div className="banner-warning" role="status">` keeps text and shows `Retry ingestion →` button ONLY when `canWrite` (for viewer show banner text without button).
- Body (`data && doc`): `<div className="doc-detail-body">` (NO `doc-card-body`):
  - Left `<aside className="doc-detail-preview-pane" aria-label="Page preview">`:
    - Bar `<div className="doc-detail-preview-bar">`: `<span>Page {inlinePage} / {inlinePageCount}</span>` and controls: `<button aria-label="Previous page" disabled={inlinePage <= 1} onClick={prevInline}>‹</button>`, `<button aria-label="Next page" disabled={inlinePage >= inlinePageCount} onClick={nextInline}>›</button>`, `{layoutPages.length > 0 && <button type="button" aria-pressed={inlineBoxes} onClick={() => setInlineBoxes(v => !v)}>Text regions</button>}`, `<button type="button" className="primary-btn" onClick={() => setPreviewOpen(true)}>Expand</button>`.
    - Canvas `<div className="doc-detail-canvas">`:
      - Fetch `layoutPages` for detail preview too (for `kind === pdf || image` — `fetchDocumentLayout(id)` best-effort `.catch(() => undefined)`, store `layoutPages: LayoutPage[]`).
      - If `!inlineImgFailed`: `<OcrBoxOverlay embedded docId={id} pages={layoutPages} pageNumber={inlinePage} showBoxes={inlineBoxes && inlinePageHasBoxes} onImageError={() => setInlineImgFailed(true)} />` (wrapper `div.doc-detail-canvas-paper` centers/limits width). If `inlineImgFailed`: render `<DocumentThumbnail id={id} title={title} />` fallback (existing `DocumentThumbnail` component stays in file).
      - `inlinePageCount`: `Math.max(Number(pageCount) || 0, ...layoutPages.map(p => p.page_number), 1)`. Clamp `inlinePage` in `useEffect` when `id` or `inlinePageCount` changes; reset `inlinePage` to 1 and `inlineImgFailed` false when `id` changes (add `key={id}` or effect).
      - Inline `Text regions` toggle: show whenever `layoutPages.length > 0` (or always for pdf/image? Only when `layoutPages.length > 0` is honest since boxes only exist then; if no layout, inline pane still shows clean page image + pager + Expand).
  - Right `<div className="doc-detail-main">`:
    - Summary hero `<section className="doc-overview doc-hero doc-detail-hero" aria-label="Document understanding">` WITHOUT `<DocumentThumbnail>`: summary `<p className="doc-hero-summary">` or `No summary yet.`, `fact-ribbon` `<ul>`, `<DocumentTagsRow>`, trust strip `<p className="trust-strip...">` — all preserved.
    - Always-visible compact metadata strip `<dl className="doc-meta doc-detail-meta">` with `<div>` pairs: File (`<dd title={...}>{doc.original_filename}</dd>`), Type (`{doc.detected_mime ?? "-"}`), **Pages** (`<dd>{String(doc.metadata?.page_count ?? data.processing?.page_count ?? "-")}</dd>` — keep `doc.metadata?.page_count` first to match existing value; both equal 42/1 in script), Document date, Location, Ingested — exact `<dt>/<dd>` pairs as today.
    - Similar documents `<section className="doc-aside-section doc-similar">` (moved here, OUTSIDE tab panels so visible on initial render in all modes): `<h3>Similar documents</h3>` + existing `<ul className="doc-similar-list">` when `similar !== null && similar.length > 0`.
    - Tablist + tabpanels above. Order in right pane per mockup: summary hero -> metadata strip -> tabs + tabpanels -> similar documents below tabs? Mockup puts tabs right under summary card. Put summary hero -> tablist/tabpanels, and metadata strip + similar documents below tabs (still always mounted & visible in DOM regardless of active tab!). This matches mockup visually (`renderDetailA` = summaryCard then tabListHtml) AND keeps `<dt>Pages</dt>` and `Similar documents` always visible outside `hidden` panels. Also style metadata strip as compact card/grid below tabs.
    - `details` tab panel content (`Details & pipeline`): `<section className="doc-aside-section"><h3>Processing</h3>` with existing `data.processing ? <ProcessingTelemetrySection ... onRetry={canWrite ? retry : undefined} /> : <ul className="proc-list">...` (in fallback list only render Retry button when `canWrite && f.status !== "done"`). Make `ProcessingTelemetrySection` `onRetry?: (feature: string) => void` optional and pass `onRetry` down to `ProcStepRow` (which already accepts optional `onRetry`).

Existing `DocumentDetail.test.tsx` updates:
- Replace `getByRole("button", { name: /Entities .../ })`, `queryByRole("button", { name: /Records/ })`, `getByRole("button", { name: /Records \(N\)/ })`, and `openActivityTab`/`openNotesTab` helpers to use `getByRole("tab", ...)` / `queryByRole("tab", ...)`. (Line 245 `queryByRole("button", { name: /Re-OCR/ })` stays `button` and stays 0 for text/plain.)
- In processing tests (lines 257, 318, 391, 400, 742): after render, `await waitFor(() => expect(screen.getByRole("tab", { name: "Details & pipeline" })).toBeInTheDocument()); fireEvent.click(screen.getByRole("tab", { name: "Details & pipeline" }));` then existing assertions. Also update `similar documents` test? Similar stays outside panels so no change needed.
- New tests:
  - Simple vs Advanced tabs & overflow: with `mode="simple"` `Details & pipeline` and `Activity` tabs absent; `⋯` (`More actions`) opens menu with `Rotate right ↻`/`Re-OCR` on PDF doc, Escape closes and returns focus to `More actions`, outside `mousedown` closes. With `mode="advanced"` (default) inline `Rotate right ↻` and `Details & pipeline` tab present; `queryByRole("tab", { name: "Activity" })` present in Advanced.
  - ARIA tabs keyboard & visited lazy mount: initial `Content` tab `aria-selected="true"`, tabpanels for other tabs have `hidden` attribute; `Entities (9)` `tabIndex === -1` initially, ArrowRight on `Content` moves selection to `Entities (9)` and focuses it; `Records` content NOT fetched before clicking `Records (N)` tab (`calls.filter(c => c.url.includes("/records"))` length 0 before click, >0 after).
  - `Details & pipeline` `Retry` gated for viewer: `setSession("tok", { ..., role: "viewer" })` with failed `processing.steps` -> click `Details & pipeline` -> `queryByRole("button", { name: "Retry" })` null; with role `editor` -> present. Also viewer hides `Rename document`, `Rotate right`, `Re-OCR`, `reset to auto` (`title_source: "manual"`), `Retry ingestion →` (`status: "failed"`) and shows `/read-only/i`; keeps `Preview`, `Download`, `Open ↗`.
  - Layout wrapper & inline preview: `.doc-detail-body` and `.doc-detail-preview-pane` exist; page image alt `Page 1` loads via `/api/v1/documents/d1/page/1/image` URL; `Text regions` inline button defaults `aria-pressed="false"` (when layout mock returns pages).
  - Mode switch resets hidden tab: render `mode="advanced"`, click `Activity` tab, rerender `mode="simple"` -> `Content` tab `aria-selected="true"`.

- [ ] Run `vitest run src/DocumentDetail.test.tsx src/App.test.tsx src/ChatPanel.test.tsx` — update existing tests (red for new features first), implement, all green. Commit.

---

### Task 4: Styles matching mockup v3 + full verification + real-Chrome checks

**Files:**
- Modify: `apps/ui/src/styles.css`
- Modify: `apps/ui/scripts/check-documents-layout.mjs`

**Interfaces & CSS requirements:**
- `.doc-detail` (`container-type: inline-size; container-name: docdetail; padding: 0; border: 0; background: var(--bg);`)
- `.doc-detail-head` matching mockup `.dtl-head` (`position: sticky; top: 0; z-index: 5; background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; margin-bottom: 12px; display: flex; align-items: center; gap: 10px; flex-wrap: wrap;`) — ensure `.doc-card-head` rules don't conflict (`.doc-detail .doc-card-head` specificity override for `margin`, `background`, `border`). Title `h2` `white-space: normal; overflow-wrap: anywhere; text-wrap: balance; font-size: 1.08rem` (override `.doc-card-head h2` nowrap).
- `.doc-detail-actions` (`display: flex; align-items: center; gap: 6px; flex-wrap: wrap`), buttons/links styled like mockup `.btn` (`min-height: 36px; padding: 0 11px; border: 1px solid var(--border-strong); border-radius: 7px; background: var(--surface); color: var(--text); display: inline-flex; align-items: center; justify-content: center; font-size: 0.8rem; text-decoration: none;`), `.primary-btn` accent background `var(--accent)` color `var(--accent-contrast)` border `var(--accent)` font-weight 600. `.doc-more-wrap { position: relative; }`, `.doc-more-menu { position: absolute; right: 0; top: calc(100% + 4px); z-index: 20; background: var(--surface); border: 1px solid var(--border-strong); border-radius: 8px; box-shadow: 0 10px 28px var(--shadow); padding: 4px; display: flex; flex-direction: column; min-width: 180px; }` menu buttons full-width left-aligned border 0.
- `.doc-detail-body { display: grid; grid-template-columns: minmax(0, 44%) minmax(0, 1fr); gap: 14px; align-items: start; }` (NOT `.doc-card-body`).
- `.doc-detail-preview-pane { position: sticky; top: 12px; background: var(--surface); border: 1px solid var(--border); border-radius: 10px; overflow: hidden; min-width: 0; }` (app header is non-sticky in scroll flow: `.app-header` flex item, `.app-main` scrolls -> `top: 12px` is right offset inside `.app-main`).
- `.doc-detail-preview-bar` matching `.preview-pane-bar`; buttons compact `.btn.small` look (`min-height: 28px`). `.doc-detail-canvas` matching `.page-canvas` (`background: #dfe3e8; padding: 12px; display: flex; justify-content: center; align-items: flex-start; overflow: auto; max-height: 460px; min-height: 220px;`) with inner paper wrapper `width: 100%; max-width: 420px; position: relative; box-shadow: 0 2px 8px rgba(0,0,0,.15); border-radius: 3px; overflow: hidden;` and `.ocr-overlay-embedded, .ocr-overlay-embedded .ocr-overlay-canvas { width: 100%; position: relative; margin: 0; }` `.ocr-overlay-embedded img { display: block; width: 100%; max-width: none; max-height: none; height: auto; }` `.ocr-overlay-embedded .ocr-overlay-boxes { position: absolute; inset: 0; }` `button.ocr-box { padding: 0; cursor: pointer; }` `.ocr-box.selected, button.ocr-box[aria-pressed="true"] { border: 2px solid var(--warning); background: rgba(216,165,63,.28); z-index: 2; }`.
- Hero + metadata strip: `.doc-detail-hero` card (`background: var(--surface); border: 1px solid var(--border); border-radius: 9px; padding: 11px 12px; margin-bottom: 10px;`), `.doc-detail-meta` card grid `grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px 14px; background: var(--surface); border: 1px solid var(--border); border-radius: 9px; padding: 10px 12px; margin: 10px 0 0;` (`.doc-meta dd` allows wrap or ellipsis). `.doc-detail-main` min-width 0.
- `.doc-detail-tabs` matching mockup `.tablist` (`display: flex; gap: 4px; flex-wrap: wrap; border-bottom: 1px solid var(--border); margin-bottom: 10px;`) and `.doc-detail-tabs [role="tab"]` matching `.tab-btn` (`border: 0; border-bottom: 2px solid transparent; background: transparent; color: var(--muted); min-height: 36px; padding: 0 11px; font-size: 0.85rem; border-radius: 6px 6px 0 0; cursor: pointer;`) with `[aria-selected="true"]` (`color: var(--accent); border-bottom-color: var(--accent); background: var(--selected-fill); font-weight: 600;`). `.doc-tabpanel` min-width 0 (and `overflow-x: auto` for wide tables). `.doc-detail-sub` mockup `.dtl-sub` (`font-size: 0.75rem; color: var(--muted); margin: 2px 0 0; overflow-wrap: anywhere;`).
- Container queries on `docdetail`:
  - `@container docdetail (max-width: 860px)` -> `.doc-detail-body { grid-template-columns: minmax(0, 1fr); }`, `.doc-detail-preview-pane { position: static; }`, `.doc-detail-meta { grid-template-columns: repeat(2, minmax(0, 1fr)); }`.
  - `@container docdetail (max-width: 640px)` -> `.doc-detail-canvas { max-height: 260px; min-height: 160px; }`, `.doc-detail-preview-bar button { min-height: 44px; min-width: 44px; }` (coarse/narrow touch targets).
  - `@media (pointer: coarse)` -> `.doc-detail-head button, .doc-detail-head a, .doc-detail-tabs [role="tab"], .doc-more-menu button, .preview-modal button, .preview-modal a { min-height: 44px; min-width: 44px; }` and `.doc-detail-tabs { flex-wrap: nowrap; overflow-x: auto; }`.
- Modal CSS:
  - Replace `.preview-modal` sizing with `width: min(1320px, 97vw); height: 95vh; max-width: 97vw; max-height: 95vh; margin: auto; padding: 0; border: 1px solid var(--border-strong); border-radius: 12px; background: var(--surface); color: var(--text); box-shadow: 0 20px 60px rgba(0,0,0,.45); overflow: hidden; overscroll-behavior: contain;` and `.preview-modal[open] { display: flex; flex-direction: column; }` (never bare `.preview-modal { display: flex }`). `::backdrop` `background: rgba(6, 8, 12, 0.72); overscroll-behavior: contain;`.
  - `.preview-head` `flex: 0 0 auto; ... border-bottom: 1px solid var(--border); background: var(--surface);` `.preview-head h3` min-width 0 flex-shrink. `.preview-mode-seg` segmented control styling like mockup `.seg`/`.seg-btn` (`[aria-pressed="true"]` surface bg + border shadow). `.preview-actions` flex-wrap allowed? Keep `flex-wrap: wrap` and `flex-shrink: 1` at narrow widths so Close button never clips off-screen on 360px.
  - Replace `.preview-body` height rule: `.preview-body { flex: 1 1 auto; min-height: 0; overflow: auto; display: flex; flex-direction: column; }` (keep iframe rules; keep standalone overlay rules intact).
  - Add `.preview-main { flex: 1 1 auto; min-height: 0; display: flex; position: relative; overflow: hidden; }` `.preview-canvas { flex: 1 1 auto; min-height: 0; min-width: 0; overflow: auto; background: #dfe3e8; padding: 12px; touch-action: pan-x pan-y; overscroll-behavior: contain; }` `.preview-zoom-wrap { margin: 0 auto; min-width: 260px; max-width: none; background: var(--thumb-bg); box-shadow: 0 2px 8px rgba(0,0,0,.15); border-radius: 3px; overflow: hidden; }` — note width % comes from inline style; remove `max-width: 100%` so zoom >100% actually widens and pans. `.preview-canvas img` width 100% height auto (override `.preview-body img` `max-height: 100%` by scoping `.preview-body .preview-canvas img { max-height: none; width: 100%; height: auto; margin: 0; }`).
  - `.preview-ocr-rail` matching `.m-rail` (`flex: 0 0 280px; width: 280px; border-left: 1px solid var(--border); background: var(--surface); overflow-y: auto; padding: 10px; font-size: 12px; overscroll-behavior: contain;`) `.ocr-selected` (`.ocr-text-preview` look) `.preview-ocr-item` (`.m-ocr-item` + `.sel` accent border and `background: var(--selected-fill)`).
  - `.preview-foot` matching `.m-foot` (`flex: 0 0 auto; display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 9px 12px; border-top: 1px solid var(--border); background: var(--surface-2); flex-wrap: wrap; font-size: 12px;`) with compact buttons. Hide `.preview-shortcuts` below 900px (`@media (max-width: 900px)`).
  - `@media (max-width: 640px)` modal: `100vw`, `100dvh`, `max-width: 100vw`, `max-height: 100dvh`, `border-radius: 0`, `border: 0`; `.preview-main { flex-direction: column; }` `.preview-ocr-rail { flex: 0 0 auto; width: 100%; max-height: 130px; border-left: 0; border-top: 1px solid var(--border); }` `.preview-shortcuts { display: none; }`.
- Real-Chrome script (`check-documents-layout.mjs`):
  - In `apiResponse`, handle `/layout` -> `{ status: 200, body: { document_id: id, pages: [{ page_number: 1, width_px: 1000, height_px: 1400, dpi: 150, lines: [{ text: "ACME invoice line 1", x0: 100, y0: 120, x1: 600, y1: 170 }, { text: "Total EUR 5236.00", x0: 100, y0: 400, x1: 500, y1: 450 }] }] } }`; handle `/page/{n}/image` -> `{ status: 200, rawBase64: <1x1 PNG or generate 200x280 PNG>, contentType: "image/png" }` (existing 1x1 PNG base64 works — boxes positioned by % of container still lay out; for layout checks canvas height uses aspect-ratio or image natural ratio — 1x1 image is 1px tall -> canvas min-height 220px keeps bar visible. Better use a slightly larger real PNG? 1x1 fine with `aspect-ratio` not forced; check bars/controls/overflow rather than image height).
  - Extend e2e checks after line 721 (where `<dt>Pages</dt>` 42/1 and return already checked):
    - At 1280 desktop: verify `.doc-detail-body` computed `display === "grid"` and two columns (`getComputedStyle(...).gridTemplateColumns.split(" ").length === 2`), `<dt>Pages</dt>` adjacent `<dd>` still `42`, click `Preview` -> `dialog.preview-modal[open]` present, `Document` toggle `aria-pressed="true"` (layout mocked so `Text regions` button exists and starts unpressed), modal `getBoundingClientRect()` fits viewport (`width <= innerWidth` and `height <= innerHeight` and `top >= 0` and `bottom <= innerHeight + 1`), click `Text regions` -> `.preview-ocr-rail` visible and `.preview-ocr-rail` to right of canvas (`railRect.left >= canvasRect.right - 2`), click first `.preview-ocr-item` -> `Selected region` panel contains line text, press `Escape` via `Input.dispatchKeyEvent` (or `dialog.close()`? Use CDP rawKeyDown/keyUp Escape so native cancel fires) -> dialog removed from DOM, focus returns or detail still present, click `← Back to documents` returns list with 60 docs preserved.
    - At 360px (coarse pointer enabled): open document detail -> `.doc-detail-body` single column (`gridTemplateColumns.split(" ").length === 1`), no horizontal page overflow (`document.documentElement.scrollWidth <= 360`), open `Preview` modal -> `dialog` rect width ~360 and height <= innerHeight + 1, click `Text regions` -> `.preview-ocr-rail` below canvas (`railRect.top >= canvasRect.bottom - 2`) or if rail max-height 130 inside flex column check `getComputedStyle(rail).width` equals canvas width (`railRect.width >= canvasRect.width - 2`), touch buttons in header/footer >=44px height (check key controls `Close preview`, `Zoom in`, `Next page` if rendered). Escape closes modal, back to documents works.
  - Keep all existing checks in script passing (note: earlier line 714 `<dt>Pages</dt>` check at 1280 runs BEFORE our additions — it passes due to metadata strip outside tabs).

- [ ] Run unit tests, typecheck, lint, build, and `pnpm test:documents-layout` (or `pnpm build && node scripts/check-documents-layout.mjs`). All pass. Commit.

## Execution note

Execution method already chosen by user ("implement now"): native inline implementation with TDD in this session, one whole-branch review at the end, then open PR (leave unmerged unless user asks to merge).
