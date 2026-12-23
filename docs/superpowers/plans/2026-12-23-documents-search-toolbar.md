# Documents Compact Search and List Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the final mockup selections: compact utility toolbar, continuous multi-value search, compact title-only rows, Rich inspection expansion, and Everyday compact configurable columns.

**Architecture:** Preserve existing filter state and APIs. Refactor the existing combobox and filter controls, then extend the existing TanStack `DataTable` with compact density and controlled single expansion. Reuse its visibility, sizing, drag order, sorting, and persistence infrastructure rather than adding a second table implementation.

**Tech Stack:** React 18, TypeScript, TanStack Table v8, Vitest, Testing Library, CSS, pnpm, Chrome/CDP layout checks.

**Spec:** `docs/superpowers/specs/2026-12-23-documents-search-toolbar-design.md`

## Global Constraints

- Add no dependency, backend sort field, API/schema change, or production preset-selection UI.
- Preserve free text, scoped suggestions, list/select-all filters, mobile drafts, bulk operations, thumbnails, and full Document detail navigation.
- Match the selected Everyday compact defaults: Document, Category, Entities, Imported, Status; 38px title-only rows; one Rich inspection row open at a time.
- Keep Selection optional and hidden by default in Advanced mode. Use `documents-table-v2` for new Advanced defaults.
- Only Title, Category, Document date, and Imported are server-sortable. Other columns are display-only.
- Use existing theme tokens, at least 24px desktop targets and 44px coarse-pointer targets, visible focus, and no page overflow at 320px.

## Review Focus

- A pending free-text debounce must not restore an old query after suggestion selection; pin in Task 1.
- Title/chevron expansion must stay synchronized and survive sorting without losing focus or opening full detail accidentally; pin in Tasks 3 and 5.
- Hiding Selection must not remove bulk behavior when the user restores it; pin in Task 4.
- Existing persisted table state must not force the old layout onto the new version, while new custom order/visibility must survive reload; pin in Task 4.
- Long chips, expanded metadata, and reordered columns must remain usable at 320px with touch-safe controls; pin in Task 5.

---

### Task 1: Continuous Inline Multi-Value Combobox

**Files:**
- Modify: `apps/ui/src/DocumentsFilterControls.tsx:55-271,576-638`
- Test: `apps/ui/src/DocumentsFilterControls.test.tsx`
- Test: `apps/ui/src/DocumentsPanel.test.tsx`

**Interfaces:**
- Consumes: existing `value`, `tokens`, `immediate`, `onChange`, `onSelectToken(value, query)`, and `onRemoveToken(value)` props.
- Produces: `.docs-query-control` containing `.docs-query-tokens` and the input; selection commits `onSelectToken(suggestion.value, "")`. No callback type changes.

- [ ] **Step 1: Write failing selection-flow regressions**

Prove inline chip containment, `query: ""`, cleared/focused input, consecutive scoped suggestion requests, and no empty secondary `.docs-applied-filters` row for token-only state. Use fake timers to prove a pending 300ms free-text update cannot restore the pre-selection query. Keep list and select-all request assertions for tokens and remaining free text.

- [ ] **Step 2: Verify the old interaction fails**

Run: `pnpm --filter @doktok/ui test -- DocumentsFilterControls.test.tsx DocumentsPanel.test.tsx`
Expected: FAIL because selection preserves `input.trim()` and chips render below the form.

- [ ] **Step 3: Implement inline chips and query clearing**

Use an explicit `label htmlFor`; keep chip buttons outside that label. Move chips before the flexible input inside `.docs-query-control`, focus the input from non-interactive surface clicks, and call `onSelectToken(suggestion.value, "")` plus `setInput("")` on selection. Render secondary applied filters only for non-token chips. Preserve deduplication, scoped fetching, keyboard behavior, and mobile drafts.

- [ ] **Step 4: Add and satisfy removal regressions**

Test chip removal without form submission or suggestion opening, broader requests after removal, empty-input Backspace, and no removal for non-empty input or IME composition. Implement only empty non-composing Backspace removal with focus and announcement. Run the Task 1 suites; expected PASS.

- [ ] **Step 5: Commit the combobox correction**

```bash
git add apps/ui/src/DocumentsFilterControls.tsx apps/ui/src/DocumentsFilterControls.test.tsx apps/ui/src/DocumentsPanel.test.tsx
git commit -m "fix(documents): make value selection continuous (#886)"
```

### Task 2: Compact Utility Toolbar and Visual System

**Files:**
- Modify: `apps/ui/src/DocumentsFilterControls.tsx`
- Modify: `apps/ui/src/DocumentsPanel.tsx:877-902,2027-2110`
- Modify: `apps/ui/src/styles.css:2317-2588`
- Test: `apps/ui/src/DocumentsFilterControls.test.tsx`
- Test: `apps/ui/src/DocumentsPanel.test.tsx`

**Interfaces:**
- Produces: optional `actions?: ReactNode` on `DocumentsFilterControls`, rendered in `.docs-filter-actions`; `.docs-reprocess-control` wraps the existing Reprocess-all controls.

- [ ] **Step 1: Write failing composition tests**

Assert Sort and Advanced Reprocess-all are inside `.docs-filter-actions`, with their existing accessible names, disabled states, handlers, and Simple/Advanced visibility. Assert compact utility controls retain accessible names when visible text becomes icon-led.

- [ ] **Step 2: Add the actions slot and consolidate controls**

Pass Sort, thumbnail controls when applicable, and the existing Reprocess-all block through `actions`. Remove the standalone `.docs-toolbar` and full-width Reprocess `.bulk-bar`; preserve `role="region"` and `aria-label="Reprocess all documents"` on `.docs-reprocess-control`.

- [ ] **Step 3: Implement the selected compact styling**

Use 36px comfortable desktop controls, soft-rectangle chips, small muted search label, icon-led Filters with count, consistent Sort/Reprocess surfaces, visible focus, theme tokens, and wrapping action rows. Keep coarse-pointer targets at least 44px and secondary applied filters below the primary controls.

- [ ] **Step 4: Run focused suites and commit**

Run: `pnpm --filter @doktok/ui test -- DocumentsFilterControls.test.tsx DocumentsPanel.test.tsx`
Expected: PASS, including unchanged sort/reprocess requests and Simple-mode behavior.

```bash
git add apps/ui/src/DocumentsFilterControls.tsx apps/ui/src/DocumentsFilterControls.test.tsx apps/ui/src/DocumentsPanel.tsx apps/ui/src/DocumentsPanel.test.tsx apps/ui/src/styles.css
git commit -m "feat(documents): add compact utility search toolbar (#886)"
```

### Task 3: Compact Rows and Rich Inspection Expansion

**Files:**
- Modify: `apps/ui/src/DataTable.tsx`
- Modify: `apps/ui/src/DocumentsPanel.tsx`
- Modify: `apps/ui/src/styles.css`
- Test: `apps/ui/src/DataTable.persist.test.tsx`
- Test: `apps/ui/src/DocumentsPanel.test.tsx`

**Interfaces:**
- `DataTable` gains `density?: "comfortable" | "compact"`, `expanded?: Record<string, boolean>`, `onExpandedChange?: (next: Record<string, boolean>) => void`, `singleExpansion?: boolean`, and `detailIdPrefix?: string`.
- Existing `renderDetail(row)` remains the expansion renderer. Uncontrolled tables retain independent multi-row expansion by default.
- `DocumentsPanel` owns `expandedDocumentId: string | null`, passes a one-entry controlled map, and uses `detailIdPrefix="document-inline"`; title and chevron call the same toggle.

- [ ] **Step 1: Write failing DataTable expansion tests**

Prove compact density markup, controlled expansion callbacks, single-row behavior, and `aria-expanded`/`aria-controls` with a stable detail row id. Preserve the existing uncontrolled expansion contract and persistence tests.

- [ ] **Step 2: Implement DataTable density and controlled expansion**

Rename internal expansion state where needed, derive controlled versus uncontrolled state, and implement single-expansion toggling. Add the density data attribute and detail row id/aria relationships without changing existing callers.

- [ ] **Step 3: Write failing Documents Rich inspection tests**

Prove Advanced title-only rows, chevron/title parity, one expanded row, summary, filename, tags, document date, processing badges, and Open details calling `onOpenDocument`. Prove sorting/filtering removes an expansion whose row disappeared and Simple title behavior remains unchanged.

- [ ] **Step 4: Implement Rich inspection and compact rows**

Add an inline-details renderer in `DocumentsPanel` using existing `FeatureChips` and tag helpers in display-only mode. Advanced title buttons toggle inline expansion; Simple title buttons keep opening full detail. Clear stale expansion when its document leaves the loaded rows. Style the selected 38px rows and three-part Rich inspection panel responsively.

- [ ] **Step 5: Run focused suites and commit**

Run: `pnpm --filter @doktok/ui test -- DataTable.persist.test.tsx DocumentsPanel.test.tsx`
Expected: PASS.

```bash
git add apps/ui/src/DataTable.tsx apps/ui/src/DataTable.persist.test.tsx apps/ui/src/DocumentsPanel.tsx apps/ui/src/DocumentsPanel.test.tsx apps/ui/src/styles.css
git commit -m "feat(documents): add rich inline document inspection (#886)"
```

### Task 4: Everyday Columns, Sorting, and Reordering

**Files:**
- Modify: `apps/ui/src/DataTable.tsx`
- Modify: `apps/ui/src/DataTable.persist.test.tsx`
- Modify: `apps/ui/src/DocumentsPanel.tsx:207-221,1719-2025,2305-2322`
- Modify: `apps/ui/src/DocumentsPanel.test.tsx`
- Modify: `apps/ui/src/styles.css`

**Interfaces:**
- Advanced visible defaults are `name`, `category`, `entities`, `ingested`, `status`; optional IDs are `select`, `file`, `type`, `authored`, `tags`, `processing`.
- New `entities` displays `state.stats[doc.id]?.entity_count` and is non-sortable. `category` joins the existing controlled sort mapping.
- DataTable sorting uses real buttons and `aria-sort` only on the active header. Dedicated drag handles coexist with visible Move left/right controls and polite position announcements.

- [ ] **Step 1: Write failing default-column and behavior tests**

Assert the exact visible order and title-only cells, entity counts, Imported descending, optional Selection/Filename/File type/Document date/Tags/Processing, and restored Selection bulk operations. Assert Category header sorting maps to `sort=category` with the correct direction.

- [ ] **Step 2: Implement the selected column defaults**

Add Entities, make Selection and Processing hideable, update initial visibility, use `documents-table-v2`, and preserve all existing cell renderers. Keep Document required and other columns reorderable/hideable. Do not add entity sorting.

- [ ] **Step 3: Write failing accessible sort/reorder/persistence tests**

Cover sort buttons and active-only `aria-sort`, dedicated drag handles, keyboard left/right movement including boundary focus, announcements, new-key persistence across remount, and non-interference from the old `documents-table` key.

- [ ] **Step 4: Implement accessible header and column controls**

Replace clickable header labels with sort buttons and dedicated drag handles. Add Move left/right actions to the column configuration, using before/after placement so both directions work. Retain focus and announce changed positions. Keep existing drag order, resize, and visibility persistence.

- [ ] **Step 5: Run focused suites and commit**

Run: `pnpm --filter @doktok/ui test -- DataTable.persist.test.tsx DocumentsPanel.test.tsx documentsState.test.ts`
Expected: PASS.

```bash
git add apps/ui/src/DataTable.tsx apps/ui/src/DataTable.persist.test.tsx apps/ui/src/DocumentsPanel.tsx apps/ui/src/DocumentsPanel.test.tsx apps/ui/src/styles.css
git commit -m "feat(documents): configure compact list columns (#886)"
```

### Task 5: Browser Validation, Independent UX Review, and Full Verification

**Files:**
- Modify: `apps/ui/scripts/check-documents-layout.mjs`
- Modify only for demonstrated findings: Tasks 1–4 files and tests.

**Interfaces:**
- Consumes: all final behavior and the selected mockup configuration.
- Produces: review-ready implementation with matching desktop/narrow screenshots and complete verification evidence.

- [ ] **Step 1: Extend real-browser checks for the selected design**

Add compact toolbar alignment, inline chip containment, 38px rows, exact default column order, Rich inspection expansion, title/chevron parity, sort controls, keyboard column movement, restored Selection, and 1280px/390px/320px overflow assertions. Add optional `DOKTOK_LAYOUT_SCREENSHOT_DIR` captures for desktop dark, desktop light, and 320px.

- [ ] **Step 2: Run browser checks and inspect screenshots**

Run: `DOKTOK_LAYOUT_SCREENSHOT_DIR="${TMPDIR:-/tmp}/doktok-toolbar-886" pnpm --filter @doktok/ui test:documents-layout`
Expected: `Documents layout and real-App checks passed.` Inspect all captured images against the selected mockup; fix demonstrated visual mismatches with focused regressions and rerun.

- [ ] **Step 3: Request independent UI/UX review**

Have a fresh UI/UX reviewer compare code and screenshots with the spec, final mockup selections, and accessible combobox/table guidance. Add a failing regression for every accepted finding before its fix and rerun the affected browser/focused checks.

- [ ] **Step 4: Run complete verification**

From repository root run `pnpm test`, `pnpm typecheck`, `pnpm lint`, `pnpm build`, and `uv run pytest`. Expected: all commands exit 0; record test counts and skips exactly. Check `git status --short` for generated artifacts and remove only those created by verification that are not deliverables.

- [ ] **Step 5: Commit remaining fixes and open the review PR**

Commit any review/browser corrections separately with `fix(documents): address compact list review findings (#886)`. Open the PR with `Closes #886` and `Refs #848`, include final choices and verification, comment on the ticket and epic, and leave it unmerged for user review.
