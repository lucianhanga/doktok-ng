# Documents filter panel and bulk actions design (#888, #889)

## Intent

Finish the toolbar and selection UX chosen through the interactive mockups. Make search controls visually consistent, give the Filters panel a coherent structure, and make row selection and bulk actions discoverable.

## Final choices

- **Filter panel A — Grouped popover:** two-column groups, sticky title/close header, Clear all and Done footer, 36px controls, dark theme with equivalent light-theme support.
- **Selection/actions B — Inline toolbar:** visible Selection column and an action toolbar above the document table. Clear selection after successful actions.

## Filter toolbar and panel

Search, Filters, Sort, and Reprocess share one 36px control height, matching borders, alignment, and spacing. Desktop search remains a single-line field with horizontal overflow inside the control rather than changing its base height. Mobile filter controls wrap and retain touch-safe sizing.

The desktop Filters popover uses a sticky header with title, short description, and Close button. Status and Category form two groups; Tags and Document health use full-width groups. The footer keeps Clear all on the left and Done on the right. Existing native popover behavior, light dismissal, focus return, field values, counts, and mobile draft/Cancel/Apply behavior remain intact.

## Selection and bulk actions

Selection is visible by default in Advanced list view. The loaded-page header selector, per-row checkboxes, shift-range selection, all-matching snapshot, and existing optional-column controls continue to work.

The inline bulk toolbar appears above the table when at least one document is selected. It shows selected count or progress, Tags, Reingest, stage-specific Reprocess, Delete, and Clear. The selected count leads; Clear is the trailing action. Controls have explicit accessible names, disabled states, and touch-safe targets.

Delete keeps confirmation. Reprocess uses the existing feature groups and catalog. Reingest, tag updates, bounded-concurrency execution, progress reporting, and existing after-action clearing remain preserved. Selection is cleared only after the action finishes, with success or partial-failure feedback. Switching modes cancels in-flight behavior as it does today.

## Constraints

- No backend or schema changes and no new dependency.
- Preserve all-matching selection, select-all request filters, list loading, Rich inspection, and optional column persistence.
- Keep existing `documents-table-v2` persistence. Selection becomes visible in new defaults; users who customized visibility keep their choice.
- Preserve mobile draft behavior, keyboard dismissal, focus return, and live announcements.
- Use at least 24px desktop and 44px coarse-pointer targets with no page overflow at 320px.

## Verification

Add regressions for popover structure and dismissal, control-height alignment, visible Selection, bulk toolbar actions, selection after completion, and mobile/touch behavior. Extend real-browser checks for popover appearance, inline toolbar actions, all-matching selection, and narrow layouts. Run complete UI and Python suites and independent UI/UX review before PR creation.
