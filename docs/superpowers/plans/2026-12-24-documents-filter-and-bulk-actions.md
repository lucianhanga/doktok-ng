# Documents Filter Panel and Bulk Actions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the grouped Filters popover and inline selected-row action toolbar with consistent controls and accessible desktop/mobile behavior.

**Architecture:** Restructure the existing `DocumentsFilterControls` popover without changing its state or native dismissal behavior. Make the existing Selection column visible by default and refine the existing inline bulk toolbar; preserve all current action implementations and after-action clearing.

**Tech Stack:** React 18, TypeScript, TanStack Table v8, Vitest, Testing Library, CSS, pnpm, Chrome/CDP.

**Spec:** `docs/superpowers/specs/2026-12-24-documents-filter-and-bulk-actions-design.md`

## Global Constraints

- No backend/schema changes or new dependencies.
- Preserve filter values/counts, native popover dismissal and focus return, mobile draft/Cancel/Apply, all-matching selection, Rich inspection, and `documents-table-v2` persistence.
- Use 36px desktop controls and at least 44px coarse-pointer targets, with no page overflow at 320px.
- Clear selection after completed bulk actions, retaining success/partial-failure feedback and bounded concurrency.

## Review Focus

- Long chip content must not change the desktop control height; mobile content must wrap safely. Pin in Task 1.
- Native popover dismissal and Done must return focus to the Filters trigger. Pin in Task 1.
- Selection must be discoverable in new defaults while restored user visibility choices remain respected. Pin in Task 2.
- All-matching selection and select-all requests must retain current facets. Pin in Task 2.
- Partial failures must clear selection after completion and preserve the outcome message. Pin in Task 2.

---

### Task 1: Grouped Filters Popover and Toolbar Alignment

**Files:**
- Modify: `apps/ui/src/DocumentsFilterControls.tsx`
- Modify: `apps/ui/src/styles.css`
- Test: `apps/ui/src/DocumentsFilterControls.test.tsx`

**Interfaces:**
- Produces: `.docs-filter-panel-header`, `.docs-filter-panel-footer`, and grouped fieldsets for Status/Category/Tags/Health. Existing `DocumentsUiPrefs`, popover refs, and `count(draft, signal)` contracts stay unchanged.

- [ ] **Step 1: Write failing structure and dismissal tests**

Assert title/description/Close, Clear all and Done placement, grouped fieldsets, preserved options, native popover dismissal, and focus return. Assert desktop control class structure without changing the existing combobox/mobile contracts.

- [ ] **Step 2: Run the tests and verify failure**

Run: `pnpm --filter @doktok/ui test -- DocumentsFilterControls.test.tsx`
Expected: FAIL because the current popover has no structured header/footer or grouped panel layout.

- [ ] **Step 3: Implement the grouped panel**

Add the sticky header and footer, move Clear all into the footer, and keep the existing fields and refs. Use two-column Status/Category groups and full-width Tags/Health groups with native checkboxes, explicit labels, and consistent disabled/focus states.

- [ ] **Step 4: Implement 36px alignment and responsive panel styling**

Give search and action controls the same 36px height. Keep desktop chip content on one line with internal horizontal overflow; allow wrapping inside the mobile dialog. Style sticky header/footer, panel width/max-height, group borders, checkbox accents, and mobile bottom-sheet behavior.

- [ ] **Step 5: Run focused tests and commit**

Run: `pnpm --filter @doktok/ui test -- DocumentsFilterControls.test.tsx DocumentsPanel.test.tsx`
Expected: PASS, including filter requests and mobile draft behavior.

```bash
git add apps/ui/src/DocumentsFilterControls.tsx apps/ui/src/DocumentsFilterControls.test.tsx apps/ui/src/styles.css
git commit -m "feat(documents): redesign grouped filters panel (#888)"
```

### Task 2: Visible Selection and Inline Bulk Toolbar

**Files:**
- Modify: `apps/ui/src/DocumentsPanel.tsx`
- Modify: `apps/ui/src/styles.css`
- Test: `apps/ui/src/DocumentsPanel.test.tsx`

**Interfaces:**
- Advanced initial visibility makes `select` visible. Existing `selected`, `selectionMode`, `runBulk`, `clearSelection`, and all-matching snapshot behavior remain unchanged.

- [ ] **Step 1: Write failing selection and action tests**

Assert Selection is visible in new defaults, per-row and header selection work, and the inline toolbar exposes selected count, Tags, Reingest, stage Reprocess, Delete, and Clear. Verify the select-all request keeps active facets and completed actions clear selection, including partial failures.

- [ ] **Step 2: Run the tests and verify failure**

Run: `pnpm --filter @doktok/ui test -- DocumentsPanel.test.tsx`
Expected: FAIL because Selection is hidden by default and the toolbar lacks the selected inline structure/styling.

- [ ] **Step 3: Make Selection visible and refine the inline toolbar**

Remove `select: false` from new defaults while preserving stored visibility. Give the bulk region `role="toolbar"` and `aria-label="Actions for selected documents"`, keep count/progress first and Clear last, and preserve all handlers and disabled states. Use compact inline groups with accessible labels and touch-safe controls.

- [ ] **Step 4: Run focused tests and commit**

Run: `pnpm --filter @doktok/ui test -- DocumentsPanel.test.tsx`
Expected: PASS, including loaded/all-matching selection and after-action clearing.

```bash
git add apps/ui/src/DocumentsPanel.tsx apps/ui/src/DocumentsPanel.test.tsx apps/ui/src/styles.css
git commit -m "feat(documents): expose inline bulk selection actions (#889)"
```

### Task 3: Browser Validation and Independent UX Review

**Files:**
- Modify: `apps/ui/scripts/check-documents-layout.mjs`
- Modify only for demonstrated findings: Tasks 1–2 files and tests.

**Interfaces:**
- Produces: desktop/mobile evidence for the grouped popover, visible Selection, and inline bulk toolbar.

- [ ] **Step 1: Extend real-browser checks**

Verify 36px control heights, grouped panel appearance and dismissal, visible Selection, inline action availability, reprocess stage selection, delete confirmation, after-action clearing, and 320px/44px touch behavior. Capture desktop dark/light, open Filters, inline bulk actions, and mobile filter screenshots.

- [ ] **Step 2: Run browser checks and fix visual mismatches**

Run: `DOKTOK_LAYOUT_SCREENSHOT_DIR="${TMPDIR:-/tmp}/doktok-filter-888" pnpm --filter @doktok/ui test:documents-layout`
Expected: `Documents layout and real-App checks passed.` Inspect all captures against the selected mockups and fix demonstrated mismatches with regressions.

- [ ] **Step 3: Request independent UI/UX review**

Have a fresh reviewer compare code and screenshots against the final choices, accessibility, and action behavior. Add a failing regression for every accepted Critical/Important finding before fixing it and rerunning affected checks.

- [ ] **Step 4: Run complete verification**

Run from repository root: `pnpm test`, `pnpm typecheck`, `pnpm lint`, `pnpm build`, and `uv run pytest`. Expected: all exit 0; record counts/skips and remove generated artifacts that are not deliverables.

- [ ] **Step 5: Commit remaining fixes and open the PR**

Commit review corrections with `fix(documents): address filter and bulk action review findings (#888 #889)`. Open the PR with `Closes #888`, `Closes #889`, and `Refs #848`; include verification and leave it unmerged for user review.
