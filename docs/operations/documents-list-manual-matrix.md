# Documents List view — manual responsive & accessibility matrix (#884)

Automated checks (`pnpm --filter @doktok/ui test:documents-layout`, real Chrome via CDP) cover
desktop 1280px, phone 320/360/390px, tablet 834px (coarse pointer), grouped/mobile filter panels,
row selection, bulk toolbar containment, focus restoration, and touch targets. Run this manual
matrix on physical devices after each Documents UI release; record build commit and result.

| Platform | Viewport / device | Checks | Expected |
| --- | --- | --- | --- |
| Chrome desktop (macOS/Windows/Linux) | 1280×800, fine pointer, keyboard only | Tab through search → Filters → sort → Reprocess-all; open Filters with Enter, Tab through fields and footer, Tab past last control | Native popover closes when focus moves outside without stealing focus; Escape closes and returns focus to Filters; `data-open`/`aria-expanded` stay false |
| Chrome desktop | 1280×800, fine pointer | Open Columns menu, move a column with ←/→, press Escape | Columns menu closes on Escape, focus returns to Columns button; announcements read `Selection` and moved label, drag handles are not in Tab order |
| Chrome desktop | 1280×800, dark and light theme | Select rows, open Filters panel | `Selection` checkbox column is first data column; inline bulk toolbar order Tags…, Reingest selected, Reprocess, Delete selected, Clear; Delete confirms; completed bulk action clears selection |
| Chrome desktop | 1280×800, throttled network (Slow 3G) | Apply a filter while rows are visible, then let a poll tick fail (DevTools offline briefly) | Existing rows stay mounted without scroll jump; failed background refresh shows a non-destructive `Refresh failed` banner with `Retry refresh` instead of replacing the table with an error page |
| Chrome desktop | 1280×800 | Remove applied filter chips with keyboard | Focus moves to adjacent chip or back to Filters trigger when the last chip is removed; `Clear all` in the popover footer clears filters and closes the panel |
| Android Chrome (physical phone) | 360×800, touch (coarse pointer) | Filter dialog open/Cancel/Apply, row selection, bulk toolbar | Filter dialog fits viewport with 44px Close/Cancel/Show buttons; Cancel returns focus to Filters; stage dropdown and Reprocess wrap inside the bulk bar card; no page or `app-main` horizontal scroll |
| iPhone Safari (standalone PWA or Safari) | 375×812 or 390×844 | Status filter including `Processing`, token search chips, select-all-matching, bulk Reprocess/Delete confirmations | Safe-area layout fits; token chips removable in search input; confirmations state explicit document counts and scope; buttons disable while an action is running |
| iPad Safari | 834×1112 portrait and 1112×834 landscape, touch | Filters dialog, S/M/L and Fields (Thumbnails), List selection and bulk actions | Touch devices get the modal filter dialog (`pointer: coarse`); dialog fits portrait width, actions ≥44px, no page overflow at either orientation |

## Known scope notes (deliberate behavior, documented for #881 / #883)

- **URL history:** in-app search/filter/sort edits use `history.replaceState` on the current Documents
  entry (coalescing debounced typing rather than pushing one entry per keystroke). Back/Forward across
  Documents URLs (deep links, `location.hash` navigation, `popstate`/`hashchange`) restores the URL's
  filters, tokens, and sort without stale responses. Bare `#/documents` restores the user's last
  persisted library prefs; explicit URL params win over stored prefs.
- **Select-all-matching sort:** `/documents/ids` returns the same matching set and `total` as the list
  (shared filter WHERE clause). Ordering of IDs is irrelevant to bulk actions; above the 10,000-ID cap
  the banner explicitly states how many of how many were selected.
- **Selection after completed bulk actions:** selection is intentionally cleared after a bulk action
  completes (including partial failures, per #889 review); failed document IDs are retained for the
  `Retry failed (N)` action, which re-runs only those failed items without losing the active filters.
