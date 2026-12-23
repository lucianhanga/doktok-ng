# Documents compact search and list design (#886)

## Intent

Follow up #882 with the interaction and visual correction requested after production review. Implement the final configuration chosen through the interactive mockups, with the Documents preview as the visual target.

## Final choices

- **Toolbar C — Compact utility:** small visible search label, inline rectangular value chips, icon-led Filters with count, Sort and Reprocess controls, existing blue accent, and comfortable desktop density. Dark theme was selected; the existing light theme must remain equivalent.
- **List B — Compact data grid:** 38px title-only rows with compact spacing and no filename subtitle by default.
- **Expansion C — Rich inspection:** chevron-plus-title expansion, one row open at a time, with brief summary, filename, tags, document date, processing badges, and an Open details action.
- **Columns A — Everyday compact:** Document, Category, Entities, Imported, Status, ordered as listed, with Imported descending as the initial sort.

## Goals

- Render selected entity values as removable soft-rectangle chips inside the search field.
- After choosing a suggestion, clear the free-text query, close the dropdown, retain input focus, and allow the next keystroke to start a newly scoped suggestion search.
- Preserve direct free-text search and additive filtering with tokens, facets, list requests, and select-all requests.
- Align search, Filters, Sort, and Reprocess into a responsive control group with consistent theme styling.
- Replace the mostly empty Reprocess strip with compact action controls.
- Use compact title-only rows and Rich inspection expansion in Advanced list view.
- Make default and optional columns configurable, reorderable, and persistent.
- Preserve accessible combobox behavior, mobile draft/Cancel/Apply semantics, and touch-friendly targets.

## Non-goals

- Shipping the mockup's preset cards or design-selection controls in production.
- Reworking thumbnails or the full Document detail view.
- Adding backend sort fields or changing `/tokens/suggest`, filter semantics, or URL filter schemas.
- Introducing a new UI component library.

## Constraints

- Reuse existing React components, API helpers, design tokens, native controls, and TanStack Table behavior.
- Keep visible labels, accessible names, keyboard navigation, IME handling, stale-request cancellation, and live announcements.
- Show non-token applied filters separately without duplicating token chips.
- Use at least 24px desktop targets and 44px coarse-pointer targets, visible `:focus-visible` states, and no horizontal page overflow at 320px.
- Only Document/Title, Category, Document date, and Imported use existing server-side sorting. Entities, Filename, Tags, Processing, Status, and File type remain display-only.
- Existing Selection remains available as an optional Advanced-only column, hidden by default, so bulk operations remain reachable without changing the selected default.
- New Advanced defaults use a versioned table persistence key; subsequent user visibility, order, and sizing choices must not be reset on reload.

## Architecture

Refactor `QueryInput` into a true multi-value combobox. Token chips precede a flexible input inside one bordered surface. Selection commits query and token state atomically with an empty query. Backspace in an empty non-composing input removes the last token; chip removal broadens subsequent suggestions.

Pass Documents-only actions into `DocumentsFilterControls` through an optional React node. Search remains primary and flexible while Filters, Sort, thumbnail controls when relevant, and Reprocess share aligned control styling.

Extend `DataTable` with a compact density variant, controlled single-expansion support, and title-trigger support owned by `DocumentsPanel`. Keep expansion state independent from full Document detail navigation: chevron and title toggle Rich inspection, while Open details calls the existing `onOpenDocument` callback.

Use the existing table column visibility, sizing, drag order, and persistence infrastructure. Add dedicated drag handles and visible keyboard movement controls. Advanced defaults are Document, Category, Entities, Imported, Status; optional columns are Selection, Filename, File type, Document date, Tags, and Processing. A Rich inspection row spans the currently visible columns and shows summary, filename, tags, document date, feature badges, and Open details.

## Responsive and accessibility behavior

The search field wraps chips without clipping. Controls wrap below search on narrower containers. The mobile filter dialog retains draft behavior and touch-safe targets. The Documents table keeps its keyboard-scrollable region for horizontal overflow.

Sortable headers use real buttons with `aria-sort` only on the active column; non-sortable headers remain plain text. Expansion chevrons expose `aria-expanded` and `aria-controls`; title buttons expose the same relationship. Column drag handles have accessible names, and Move left/right buttons provide an equivalent keyboard path with focus retention and polite position announcements.

## Verification

Add regressions for inline chips, query clearing, consecutive selection, debounce races, chip removal, empty-input Backspace, free-text preservation, scoped suggestions, and mobile drafts. Cover Rich inspection content, single-row expansion, title/chevron parity, Open details, entities, optional Selection, and unchanged bulk operations. Cover column visibility, order, drag/keyboard reordering, sorting mappings, persistence migration, and focus behavior.

Run the complete UI test, typecheck, lint, and production-build suites, real-browser layout checks at desktop/390px/320px, and the existing Python compatibility suite. Capture desktop dark/light and narrow screenshots and compare them with the selected mockup before independent UI/UX review and PR creation.
