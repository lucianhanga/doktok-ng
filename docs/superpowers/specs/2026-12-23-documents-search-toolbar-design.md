# Documents compact multi-value search toolbar (#886)

## Intent

Follow up #882 with the interaction and visual correction requested after production review. Make consecutive entity-value selection immediate and turn the Documents controls into one coherent, compact interface.

## Goals

- Render selected entity values as removable chips inside the search field.
- After choosing a suggestion, clear the free-text query, close the dropdown, retain input focus, and allow the next keystroke to start a newly scoped suggestion search.
- Preserve direct free-text search and additive filtering with tokens, facets, list requests, and select-all requests.
- Align search, Filters, Sort, and Reprocess into a responsive control group with consistent dark-theme styling.
- Replace the mostly empty Reprocess strip with a compact action control.
- Preserve accessible combobox behavior, mobile draft/Cancel/Apply semantics, and touch-friendly targets.

## Non-goals

- Reworking the Documents table, thumbnails, or detail view.
- Changing backend search semantics, URL schemas, or `/tokens/suggest`.
- Introducing a new UI component library.

## Constraints

- Reuse the existing React components, API helpers, design tokens, and native form controls.
- Keep visible labels, accessible names, keyboard navigation, IME handling, stale-request cancellation, and live announcements.
- Show non-token applied filters separately without duplicating token chips.
- Use at least 24px desktop targets and 44px coarse-pointer targets, with visible `:focus-visible` states and no horizontal overflow at 320px.

## Approaches

1. **CSS-only cleanup:** aligns the existing controls but leaves selected values below the input and preserves the interrupted selection flow.
2. **Compact toolbar and true multi-value combobox (selected):** corrects both the production visual feedback and the interaction in one localized UI iteration.
3. **Full Documents page redesign:** exceeds the approved scope and mixes unrelated table and content decisions into this correction.

## Design

The search field becomes a flex-wrapping multi-value control. Token chips precede a flexible text input inside the same bordered surface. Clicking the surface focuses the input; chip buttons remove their token and return focus to it. Backspace in an empty input removes the last token. Free text retains its existing debounced behavior until a suggestion is selected, at which point query and token state update atomically and the query becomes empty.

The suggestion popup remains anchored to the search control and retains prefix highlighting, result counts, the eight-option cap, and keyboard support. Removing a token broadens subsequent suggestions.

On desktop, search is the primary flexible-width control. Filters, Sort, and Reprocess share aligned sizing, spacing, surfaces, hover states, and focus treatment. Secondary applied-filter chips and result metadata remain below the primary controls. Columns stays associated with the list header. On narrow or coarse-pointer layouts, controls wrap without clipping and retain mobile filter-dialog semantics.

## Verification

Add regression coverage for inline chip rendering, query clearing, consecutive selection, chip removal, empty-input Backspace, free-text preservation, scoped suggestions, and mobile draft behavior. Update layout/accessibility tests for the consolidated controls. Run the complete UI test, typecheck, lint, and production-build suite, followed by the existing Python checks for shared-state compatibility. Review desktop and narrow-layout output before opening the PR.
