# Documents Scoped Autocomplete Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add scoped metadata-value suggestions with removable chips while preserving the existing free-text search and Documents behavior.

**Architecture:** Reuse `/tokens/suggest`, exact normalized-entity filtering, and `DocumentsUiPrefs.tokens/tokenMatch` without backend or state-schema changes. Extend the private `QueryInput` into an accessible combobox, with additive `q` + token + facet composition and mobile draft-only updates.

**Tech Stack:** React 18, TypeScript, Vitest/Testing Library, existing FastAPI/PostgreSQL token APIs.

**Spec:** `docs/superpowers/specs/2026-12-23-documents-scoped-autocomplete-design.md`

## Global Constraints

- Preserve free-text `q` semantics and separate full-content retrieval.
- Selected tokens use AND with free text and other facets; preserve existing All/Any behavior for legacy state.
- Reuse tenant-scoped token filtering and `/tokens/suggest`; no backend or state-schema changes.
- Keep Simple/Advanced behavior, URL/per-user persistence, and mobile draft/Apply semantics.
- Support keyboard-only and screen-reader interaction, 44px coarse-pointer targets, IME composition, and stale-request cancellation.
- Keep changes localized to `QueryInput`, its callers, styles, and tests.

## Review Focus

- Selecting a token before the desktop 300ms debounce completes must preserve both the pending `q` and token.
- Case-insensitive duplicate selection must be idempotent while retaining server-returned spelling.
- Stale suggestions must not replace newer results or select an unintended active option.
- Mobile Cancel must discard chips and query edits; Apply must commit them once.
- Chip removal must preserve `q`, reset match mode after the last token, and restore input focus.

---

### Task 1: Build the Accessible Combobox in QueryInput

**Files:**
- Modify: `apps/ui/src/DocumentsFilterControls.tsx`
- Modify: `apps/ui/src/styles.css`
- Test: `apps/ui/src/DocumentsFilterControls.test.tsx`

**Interfaces:**
- Consumes: Existing `TokenSuggestion`, `suggestTokens`, and `QueryInput` draft/debounce behavior.
- Produces: `QueryInputProps` extended with `tokens`, `onSelectToken`, and `onRemoveToken`; an ARIA combobox with removable chips.

- [ ] **Step 1: Replace the native-datalist test with failing combobox tests**

Cover additive pointer selection, selection before the 300ms debounce, no implicit selection on Tab/blur/results, Arrow/Enter/Escape/Home/End behavior, ARIA expanded/active state, IME composition, stale responses, and duplicate selection. Assert input text and `q` are preserved after selection.

- [ ] **Step 2: Verify the new tests fail**

Run: `pnpm --filter @doktok/ui exec vitest run src/DocumentsFilterControls.test.tsx`
Expected: new combobox cases fail while existing filter cases still run.

- [ ] **Step 3: Implement the combobox in `QueryInput`**

Retain full `TokenSuggestion[]` including document counts. Replace the native datalist with a manual-selection listbox using `role="combobox"`, `aria-expanded`, `aria-controls`, `aria-autocomplete="list"`, and `aria-activedescendant`. Keep DOM focus in the input, use no initial active option, and add/remove tokens only through the new callbacks. Close and reset active navigation after selection without clearing query text.

- [ ] **Step 4: Add localized popup and touch styling**

Reuse `.docs-applied-chip` and the existing overlay visual language. Add a capped, scrollable listbox with visible active option and 44px coarse-pointer options/remove controls. Do not add a rich multi-panel dropdown.

- [ ] **Step 5: Verify the combobox tests**

Run: `pnpm --filter @doktok/ui exec vitest run src/DocumentsFilterControls.test.tsx`
Expected: all tests pass.

- [ ] **Step 6: Commit the combobox slice**

```bash
git add apps/ui/src/DocumentsFilterControls.tsx apps/ui/src/DocumentsFilterControls.test.tsx apps/ui/src/styles.css
git commit -m "feat(documents): add accessible value combobox"
```

### Task 2: Integrate Tokens with Documents State and Mobile Drafts

**Files:**
- Modify: `apps/ui/src/DocumentsFilterControls.tsx`
- Modify: `apps/ui/src/DocumentsFilterControls.test.tsx`
- Modify: `apps/ui/src/DocumentsPanel.test.tsx`
- Modify: `apps/ui/src/documentsState.ts` only if existing token migration needs no change; leave unchanged otherwise

**Interfaces:**
- Consumes: `QueryInput` combobox, `DocumentsUiPrefs.tokens/tokenMatch`, `legacyTokens`, `update`, and mobile draft/Apply contracts.
- Produces: Selected chips persisted and composed with `q` and facets without changing existing free-text behavior.

- [ ] **Step 1: Add failing integration tests**

Verify selection composes with `q`, facets, and All/Any; duplicate selection is idempotent; removal preserves `q`, resets match mode after the last token, and restores focus; URL/local-storage restoration recreates both; list and select-all requests contain both values; mobile Cancel discards chips and Apply commits once.

- [ ] **Step 2: Verify integration failures**

Run: `pnpm --filter @doktok/ui exec vitest run src/DocumentsFilterControls.test.tsx src/DocumentsPanel.test.tsx`
Expected: new integration cases fail.

- [ ] **Step 3: Wire token add/remove through the existing `update` seam**

Deduplicate case-insensitively while retaining server spelling. Keep `q` and all facets. Render token chips inside `QueryInput` for both layouts so mobile users can edit drafts before Apply. Remove token entries from the general applied-chip array, count general chips plus tokens in the trigger, and rename “Legacy token” to “Token”. Preserve legacy migration and reset match mode after the last removal.

- [ ] **Step 4: Verify integration tests**

Run: `pnpm --filter @doktok/ui exec vitest run src/DocumentsFilterControls.test.tsx src/DocumentsPanel.test.tsx`
Expected: all focused tests pass.

- [ ] **Step 5: Commit the integration slice**

```bash
git add apps/ui/src/DocumentsFilterControls.tsx apps/ui/src/DocumentsFilterControls.test.tsx apps/ui/src/DocumentsPanel.test.tsx apps/ui/src/documentsState.ts
git commit -m "feat(documents): integrate scoped value chips"
```

### Task 3: Verify and Review the Iteration

**Files:**
- Verify all modified files and remove only generated artifacts created by this work that are not required by the deliverable.

**Interfaces:**
- Consumes: Completed combobox and integration slices.
- Produces: Verification evidence and a reviewable PR for #882.

- [ ] **Step 1: Run focused backend and UI tests**

Run: `uv run pytest apps/backend/tests/test_tokens_api.py storage/postgres/tests/test_token_search_integration.py storage/postgres/tests/test_document_search_integration.py`
Run: `pnpm --filter @doktok/ui exec vitest run src/DocumentsFilterControls.test.tsx src/DocumentsPanel.test.tsx src/documentsState.test.ts src/api.test.ts`
Expected: all pass.

- [ ] **Step 2: Run full Python and web checks**

Run: `uv run ruff check . && uv run ruff format --check . && uv run lint-imports && uv run mypy contracts core apps/backend apps/worker apps/mcp storage modalities && uv run pytest`
Run: `pnpm -r typecheck && pnpm -r lint && pnpm -r test && pnpm -r build`
Expected: all pass.

- [ ] **Step 3: Review accessibility and diff quality**

Perform an independent code review covering additive query composition, case-insensitive deduplication, keyboard/screen-reader behavior, stale responses, mobile state, and unintended changes. Address Critical/Important findings with regression tests.

- [ ] **Step 4: Commit, push, and open the PR**

Commit remaining changes, push `feat/documents-autocomplete-882`, and open a PR linked to #882 and parent epic #848. Do not merge or deploy; the user will review/merge and then update production manually.
