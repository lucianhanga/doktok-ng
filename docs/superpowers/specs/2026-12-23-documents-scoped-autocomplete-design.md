# Documents Scoped Autocomplete Design

## Intent

Improve discovery and filtering in the Documents List view without changing the existing free-text search semantics. Users should be able to recognize and select existing metadata values instead of typing them exactly, then refine or reverse those choices with little interaction cost.

Parent epic: #848. Iteration: #882.

## Current state

- Free-text `q` is trimmed and committed after 300 ms. Its whitespace terms are deduplicated and ANDed using case-insensitive substring matching against title, original filename, or normalized entity values.
- Native `<datalist>` suggestions start after 180 ms, abort stale requests, and insert text into `q`; they do not create exact-token filters.
- `DocumentsUiPrefs.tokens` and `tokenMatch` already provide exact normalized-entity filtering with All/Any composition. Legacy token migration and removable applied-filter chips already exist.
- `/tokens/suggest` already narrows suggestions by all selected tokens, excludes selected values, prefix-matches case-insensitively, and ranks by document count.
- Full-content hybrid retrieval under `/api/v1/search` is a separate surface and is outside this iteration.

## Goals

- Show relevant existing values while the user types.
- Turn a selected value into a visible, removable chip while keeping the input available for another value.
- Recompute suggestions from the currently filtered document set, excluding selected values and values that would produce no results.
- Preserve free-text `q`, facets, sort order, loaded state, and Simple/Advanced behavior.
- Support keyboard-only, screen-reader, and touch interaction with restrained announcements.
- Reuse existing backend and state support rather than creating a parallel search subsystem.

## Non-goals

- Changing free-text tokenization or adding category, tag, summary, chunk, or full-content fields to `q`.
- Rewriting the Documents List view, sorting, reprocess workflows, or mobile native app.
- Adding a new suggestion endpoint or changing hybrid RAG retrieval.
- Building a general-purpose design-system component beyond what this view needs.

## Approaches considered

1. **Reuse token state and `/tokens/suggest` with a custom accessible combobox (chosen).** Existing exact filtering and scoped suggestions support the requested behavior with the smallest change and consistent backend semantics.
2. Native `<datalist>` plus chip rendering. This is smaller but provides limited keyboard, focus, and screen-reader control for a multiselect workflow.
3. A new autocomplete endpoint and new token state. This duplicates existing behavior and risks diverging query and tenant semantics.
4. Replace free-text search with selected chips. Rejected by the product decision: chips compose additively with free-text search.

## Interaction and query model

- The input retains its current free-text behavior and commits `q` after 300 ms.
- A separate suggestion flow queries existing values after 180 ms, aborting superseded requests.
- Selecting a suggestion appends its normalized value to `DocumentsUiPrefs.tokens`; it does not overwrite `q`.
- Selected tokens default to `tokenMatch: "all"`: free-text terms, selected tokens, and other facets all compose with AND. Existing All/Any behavior remains available for legacy state.
- Selected tokens render as rectangular chips with a visible remove button and an accessible name such as `Remove value: Invoices`.
- Removing a chip deletes that exact token, restores the broader result set, and returns focus to the search input.
- Suggestions use all selected tokens to narrow the remaining document set. They exclude selected values and must not produce a zero-result document set.
- Prefix matches rank before substring matches; typed characters are visually distinguished. Suggestion counts describe documents with the selected tokens, not necessarily the full currently filtered result set.

## Accessibility and responsive behavior

- Use an editable ARIA combobox with a listbox: accessible label, `aria-expanded`, `aria-controls`, `aria-autocomplete="list"`, and `aria-activedescendant` when DOM focus remains in the input.
- Arrow keys move the active option, Enter selects, Escape closes, Home/End move to boundaries, and removal restores focus to the input.
- Respect IME composition and abort stale suggestion requests. Do not announce every keystroke; use concise, debounced status updates only for meaningful changes.
- On coarse pointers, use a simple single-column suggestion list and touch targets of at least 44 px. Avoid a rich multi-panel dropdown.
- Preserve existing mobile draft/Apply semantics: suggestions and chips update the draft, while document results commit only on Apply.

## Implementation shape

- Extract or wrap the existing private `QueryInput` in `DocumentsFilterControls.tsx` rather than rewriting filter state management.
- Introduce a focused web `TokenCombobox` component responsible for draft suggestions, active option, chips, keyboard interaction, and accessible status.
- Reuse `DocumentsUiPrefs.tokens`, `tokenMatch`, existing persistence/migration, and applied-filter chip styling.
- Reuse `/tokens/suggest` and exact normalized-entity filtering without backend or state-schema changes.
- Keep changes localized to the combobox, its caller, focused tests, and existing suggestion/token APIs.

## Verification

- Backend: suggestion ranking, selected-token exclusion, active-facet narrowing, tenant isolation, bounded results, and no zero-result suggestions.
- UI: chip add/remove, additive `q`/token composition, All/Any behavior, stale response handling, keyboard navigation, focus restoration, mobile draft behavior, and persistence.
- Accessibility: names, expanded/active states, keyboard-only flows, and concise live-region behavior.
- Regression: existing free-text search, filters, sorting, selection, and reprocess tests remain green.
- Final: full Python and web checks, independent review, and PR for human approval before merge and production deployment.
