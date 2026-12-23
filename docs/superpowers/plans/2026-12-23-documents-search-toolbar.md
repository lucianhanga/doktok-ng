# Documents Compact Multi-Value Search Toolbar Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Correct the Documents search interaction and consolidate its visually inconsistent controls into a compact responsive interface.

**Architecture:** Keep filter state and API behavior in the existing components. Refactor `QueryInput` into an inline multi-value combobox, then pass Documents-only actions into `DocumentsFilterControls` through one optional React node so sorting, thumbnail controls, and reprocessing keep their current state owners.

**Tech Stack:** React 18, TypeScript, Vitest, Testing Library, CSS, pnpm, existing Chrome/CDP layout checks.

**Spec:** `docs/superpowers/specs/2026-12-23-documents-search-toolbar-design.md`

## Global Constraints

- Reuse existing React components, API helpers, design tokens, and native controls; add no dependency or backend/schema change.
- Preserve free-text search, scoped suggestions, list/select-all filters, mobile draft/Cancel/Apply behavior, keyboard navigation, IME handling, and live announcements.
- Show non-token applied filters separately without duplicating token chips.
- Use existing theme variables, at least 24px desktop targets and 44px coarse-pointer targets, visible `:focus-visible` states, and no horizontal overflow at 320px.
- Keep the existing `QueryInput` callback types and `suggestTokens(prefix, selected, signal)` API.

## Review Focus

- A pending free-text debounce must not restore the old query after a suggestion clears it; pin this in Task 1.
- Chip removal buttons must not activate the surrounding input label or submit the search form; pin structure and behavior in Task 1.
- Backspace and IME composition must not remove tokens accidentally; pin this in Task 1.
- Long or numerous chips and wrapped controls must remain inside a 320px viewport with touch-safe targets; pin this in Task 3.
- Moving Sort/Reprocess must preserve their request behavior and Simple/Advanced visibility; pin this in Task 2.

---

### Task 1: Inline Multi-Value Combobox

**Files:**
- Modify: `apps/ui/src/DocumentsFilterControls.tsx:55-271`
- Test: `apps/ui/src/DocumentsFilterControls.test.tsx`

**Interfaces:**
- Consumes: existing `value`, `tokens`, `immediate`, `onChange`, `onSelectToken(value, query)`, and `onRemoveToken(value)` props.
- Produces: `.docs-query-control` containing `.docs-query-tokens` and the combobox input; selection commits `onSelectToken(suggestion.value, "")` and empties the input. No prop signature changes.

- [ ] **Step 1: Write failing selection-flow tests**

Add tests proving that a selected suggestion produces an inline chip inside `.docs-query-control`, commits `query: ""` with the new token, clears and focuses the input, and lets the next typed prefix request suggestions with the selected `token` parameter. Assert that clicking non-interactive space in the control focuses the input and that token-only state does not render an empty secondary `.docs-applied-filters` row. Use fake timers to prove a pending 300ms free-text update cannot restore the pre-selection query. Update the previous atomic-selection expectation, which intentionally preserved `q`.

- [ ] **Step 2: Run the selection tests and verify the old behavior fails**

Run: `pnpm --filter @doktok/ui test -- DocumentsFilterControls.test.tsx`
Expected: FAIL because selection retains `input.trim()` and chips are below the form.

- [ ] **Step 3: Implement inline chips and atomic query clearing**

Replace the wrapping input label with an explicit `label htmlFor` and a bordered `.docs-query-control`; keep interactive chip buttons outside that label and focus the input when non-interactive space in the control is clicked. Move `.docs-query-tokens` before the flexible input inside the control. In `select`, call `onSelectToken(suggestion.value, "")`, `setInput("")`, close the popup, and preserve focus. Render the secondary applied-filter area only for non-token chips; token-only state keeps its inline chips and Filters count without an empty secondary row. Retain existing deduplication, scoped fetching, keyboard, and mobile behavior.

- [ ] **Step 4: Run the selection tests**

Run: `pnpm --filter @doktok/ui test -- DocumentsFilterControls.test.tsx`
Expected: PASS, including the debounce-race regression.

- [ ] **Step 5: Add failing chip-removal keyboard tests**

Prove that clicking a chip removes exactly one token without submitting or opening suggestions and that the next suggestion request omits the removed token, restoring broader results. Prove that Backspace in an empty non-composing input removes the last token and announces the removal. Prove Backspace with text or active IME composition changes no tokens.

- [ ] **Step 6: Implement the removal behavior and rerun Task 1 tests**

Handle only empty-input, non-composing Backspace; delegate removal to `onRemoveToken`, announce it, and return focus. Run the Task 1 command; expected PASS.

- [ ] **Step 7: Commit the combobox correction**

```bash
git add apps/ui/src/DocumentsFilterControls.tsx apps/ui/src/DocumentsFilterControls.test.tsx
git commit -m "fix(documents): make value selection continuous (#886)"
```

### Task 2: Consolidate Documents Actions

**Files:**
- Modify: `apps/ui/src/DocumentsFilterControls.tsx:277-686`
- Modify: `apps/ui/src/DocumentsPanel.tsx:877-902,2027-2110`
- Test: `apps/ui/src/DocumentsPanel.test.tsx`
- Test: `apps/ui/src/DocumentsFilterControls.test.tsx`

**Interfaces:**
- Consumes: the existing `SortControl`, thumbnail controls, and reprocess-all state/handlers in `DocumentsPanel`.
- Produces: optional `actions?: ReactNode` on `DocumentsFilterControls`, rendered in `.docs-filter-actions` after the Filters disclosure and before secondary applied-filter chips. Existing component callback signatures remain unchanged.

- [ ] **Step 1: Write failing composition tests**

Assert that Sort and the advanced Reprocess-all controls are inside `.docs-filter-actions` within `.docs-filter-controls`. Retain assertions for their accessible names and region label, Simple-mode absence of Reprocess-all, and thumbnail-only controls. Keep existing sort-request and reprocess-confirmation tests as behavior checks.

- [ ] **Step 2: Run the composition tests and verify failure**

Run: `pnpm --filter @doktok/ui test -- DocumentsPanel.test.tsx DocumentsFilterControls.test.tsx`
Expected: FAIL because Sort and Reprocess-all are still separate siblings.

- [ ] **Step 3: Add the actions slot and move the existing controls**

Render the optional actions slot in `DocumentsFilterControls`. In `DocumentsPanel`, pass Sort, thumbnail controls when applicable, and the advanced Reprocess-all block through that slot. Remove the standalone `.docs-toolbar` and the full-width Reprocess `.bulk-bar`; use `.docs-reprocess-control` while preserving `role="region"`, `aria-label="Reprocess all documents"`, both control labels, disabled states, and handlers.

- [ ] **Step 4: Run composition and behavior tests**

Run: `pnpm --filter @doktok/ui test -- DocumentsPanel.test.tsx DocumentsFilterControls.test.tsx`
Expected: PASS, with unchanged sort and reprocess requests and Simple/Advanced visibility.

- [ ] **Step 5: Commit the control consolidation**

```bash
git add apps/ui/src/DocumentsFilterControls.tsx apps/ui/src/DocumentsFilterControls.test.tsx apps/ui/src/DocumentsPanel.tsx apps/ui/src/DocumentsPanel.test.tsx
git commit -m "feat(documents): group search and document actions (#886)"
```

### Task 3: Compact Theme and Responsive Layout

**Files:**
- Modify: `apps/ui/src/styles.css:2317-2588`
- Modify: `apps/ui/scripts/check-documents-layout.mjs`

**Interfaces:**
- Consumes: `.docs-query-control`, `.docs-filter-actions`, and `.docs-reprocess-control` from Tasks 1–2.
- Produces: consistent token-based surfaces for search, Filters, Sort, Reprocess, and chips; the existing layout-check command also covers inline chips, control alignment, and 320px overflow.

- [ ] **Step 1: Add failing real-browser layout assertions**

Extend the existing Chrome/CDP scenario to restore representative long token values from the Documents URL. Assert chips are inside `.docs-query-control`, desktop control bottoms align, the mostly empty Reprocess `.bulk-bar` is absent, controls have positive non-overlapping bounds, and document/app-main widths do not overflow at 1280px, 390px, or 320px. Under coarse pointer emulation, assert applicable controls and chip removal targets are at least 44px. Add an optional `DOKTOK_LAYOUT_SCREENSHOT_DIR` that saves desktop dark, desktop light, and 320px PNGs through `Page.captureScreenshot` without changing the default check. Preserve all current table, thumbnail, filter-dialog, and history checks.

- [ ] **Step 2: Run the browser check and verify styling failure**

Run: `pnpm --filter @doktok/ui test:documents-layout`
Expected: FAIL on the new inline-control, alignment, target-size, or overflow assertions while existing behavior remains operational.

- [ ] **Step 3: Implement scoped Documents styling**

Style `.docs-query-control` as a flex-wrapping field using `--surface`, `--border`, `--text`, and `--selected-fill`; give its input a flexible minimum width and no duplicate border. Align top-level controls by their control-box bottoms and make `.docs-filter-actions` wrap with consistent gaps. Apply shared sizing, padding, border radius, hover, disabled, and `:focus-visible` treatment to Filters, Sort, and Reprocess without altering global buttons. Keep chips compact, allow long values to wrap, and make secondary applied filters full-width. Add coarse-pointer target rules and narrow-container wrapping down to 320px.

- [ ] **Step 4: Run the browser check and capture actual output**

Run: `DOKTOK_LAYOUT_SCREENSHOT_DIR="${TMPDIR:-/tmp}/doktok-toolbar-886" pnpm --filter @doktok/ui test:documents-layout`
Expected: `Documents layout and real-App checks passed.` The screenshot directory contains desktop dark, desktop light, and 320px PNGs.

- [ ] **Step 5: Inspect the screenshots and correct visual defects**

Read the captured desktop and narrow images and check spacing, dark/light theme consistency, chip wrapping, and popup placement. For each visual defect, correct the scoped CSS and rerun Step 4 until the automated check and captured output agree with the approved design.

- [ ] **Step 6: Commit the visual correction**

```bash
git add apps/ui/src/styles.css apps/ui/scripts/check-documents-layout.mjs
git commit -m "style(documents): polish compact search controls (#886)"
```

### Task 4: Independent UX Review and Full Verification

**Files:**
- Modify only for demonstrated review or test findings: the Task 1–3 files and their tests.

**Interfaces:**
- Consumes: all Task 1–3 behavior and the approved spec.
- Produces: a review-ready branch with no unverified UX findings.

- [ ] **Step 1: Request an independent UI/UX review**

Have a fresh reviewer compare the implementation and desktop/narrow output against the spec, the production screenshot feedback, and accessible multi-value combobox behavior. For every accepted finding, add a failing regression before the smallest fix and rerun its focused suite.

- [ ] **Step 2: Run the complete web verification**

Run from the repository root: `pnpm test`, `pnpm typecheck`, `pnpm lint`, and `pnpm build`.
Expected: every workspace test passes and all commands exit 0.

- [ ] **Step 3: Run shared-state/backend compatibility verification**

Run from the repository root: `uv run pytest`.
Expected: all applicable tests pass; record skips exactly. Run `pnpm --filter @doktok/ui test:documents-layout` again if Task 4 changed layout or interaction code.

- [ ] **Step 4: Commit review fixes and update the ticket**

Commit any review corrections separately with `fix(documents): address toolbar review findings (#886)`. Comment on #886 with the verification results and PR link after opening it; use `Closes #886` and `Refs #848` in the PR and leave the PR unmerged for user review.
