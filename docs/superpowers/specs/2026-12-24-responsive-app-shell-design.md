# Responsive app shell (Story 2, Option A) — design doc

Ticket: **#910** (sub-issue of epic **#848**, Story 2).
Chosen interactively in browser mockup (`final-shell-design` event, timestamp 1798146940600), and
confirmed in chat ("go with A"):

```json
{
  "option": "a",
  "optionName": "A — Bottom tab bar",
  "phoneNav": "bottom-tabbar-5-with-more",
  "breakpoints": { "phoneMax": 640, "tabletMax": 1024 },
  "touchMinPx": 44,
  "statusBar": { "phoneCompact": true, "priority": "connection > no-egress warning > version/details" },
  "safeAreaInsets": true,
  "shellHeightUnit": "100dvh"
}
```

## Intent and why

Today's header (`.app-header-bar` in `App.tsx`) wraps `h1`, 7 text tabs, `BackendDot` with text label,
`ModeToggle`, and `ThemeToggle` into ~4 rows (~180px tall) at 360px width — verified in real Chrome
during #900 — and `StatusBar` wraps its long string and full egress warning into 2 lines of small text.
Story 2 of epic #848 fixes the shell so phone/tablet have a compact single-row header, a thumb-friendly
phone navigation model with Chat unread dot visible, ≥44px touch targets on coarse pointers, safe-area
insets for standalone/PWA mode, and `100dvh` viewport height.

## Goals

- Clean shell geometry at phone (`≤640px`), tablet (`641–1024px`), and desktop (`>1024px`) widths.
- Option A phone navigation: slim 1-row top header + bottom 5-slot tab bar with `More` bottom sheet.
- Chat unread dot visible in phone bottom nav (`Chat` slot) and desktop/tablet `Chat` tab.
- Compact single-line phone `StatusBar` with priority: **connection status > no-egress warning > version/details**.
- Touch targets ≥ 44×44px under `@media (pointer: coarse)` for shell controls (header buttons, bottom nav
  items, More sheet links/close).
- Safe-area insets (`env(safe-area-inset-*)`) on header top/left/right and bottom nav bottom/left/right,
  `100dvh` shell height (with `100vh` fallback), and `viewport-fit=cover` in `apps/ui/index.html`.
- Preserve hash deep-linking, real `<a href="#/...">` anchors (cmd/middle/right-click new tab works),
  `App` test contracts, chat keep-mounted behavior, and `openDoc` detail keep-mounted behavior.

## Non-goals

- No PWA `beforeinstallprompt` install button (Story 1 optional item) and no service worker.
- No panel-level reworks (Story 3: DataTable card mode, Chat `visualViewport` keyboard docking, etc.).
- No backend API changes, no changes to `ModeToggle` props or `ThemeToggle` toggle behavior.
- No changes to `OcrBoxOverlay` / detail modal from #909.

## Anti-goals

- Don't duplicate visible nav links in DOM on phone (screen-reader clutter and `getByRole` ambiguity).
- Don't put `role="tab"` on phone bottom nav links or `More` sheet links (avoids non-tablist tab roles and
  duplicate `role="tab"` matches with the desktop/tablet `tablist`).
- Don't cover content with a fixed-position bottom bar or add magic bottom padding to `.app-main` — the
  bottom bar is a flex child of `.app-shell` so `.app-main` (already `flex: 1 1 auto; min-height: 0;
  overflow-y: auto`) sizes itself between header and StatusBar/bottom nav naturally.
- Don't abbreviate `Simple`/`Advanced` visible text or accessible names (`App.test.tsx` queries exact
  names `"Simple"` / `"Advanced"`).

## Approaches considered (browser options A–D + Current baseline)

- **Option A — Bottom tab bar on phone + slim header (CHOSEN):** thumb-friendly native/PWA feel, only a
  slim 1-row top bar on phone; trade-off is Insights/Settings/Admin live under `More` (2 taps).
- **Option B — Hamburger drawer:** slim header, but every tab switch is 2 taps and needs full drawer
  focus handling. Not chosen.
- **Option C — Scrollable label strip:** real text labels without menus, but still a 2-row header
  (~96px) and off-screen right-side tabs. Not chosen.
- **Option D — 7-icon grid row:** all 7 icons visible at once, but tiny ~9.5px sub-labels. Not chosen.

## Detailed design

### 1. Breakpoints and phone-state hook

- Breakpoints (shell-wide):
  - Phone: `@media (max-width: 640px)` (`phoneMax: 640`)
  - Tablet: `@media (min-width: 641px) and (max-width: 1024px)` (`641–1024`)
  - Desktop: `>1024px`
- Add `useMediaQuery(query: string): boolean` to `apps/ui/src/hooks.ts` (alongside `useInterval`):
  - Initial state lazy `() => typeof window !== "undefined" && typeof window.matchMedia === "function" ? window.matchMedia(query).matches : false`.
  - Subscribe in `useEffect` to `mql.addEventListener("change", handler)` (fallback `addListener` for
    older Safari), remove on cleanup. Update state via `setMatches(mql.matches)` so mount after a
    changed media matches and live resize/rotation updates React.
- In `App.tsx` compute `const isPhone = useMediaQuery("(max-width: 640px)")`.
  - **Why conditional rendering by `isPhone`:** `vite.config.ts` sets Vitest `css: false`, so CSS
    `display:none` does NOT hide elements from Testing Library role queries in jsdom. Conditionally
    rendering `{!isPhone && <nav className="tabs" ...>}` and `{isPhone && <MobileBottomNav .../>}` means
    only one navigation tree exists in DOM at a time. Default `matchMedia` stub in `setup.ts` returns
    `matches: false`, so all existing `App.test.tsx` tests run against the non-phone shell unchanged.

### 2. Desktop (`>1024px`)

- Top header markup and order unchanged: `h1` (`DokTok NG`), `nav.tabs` (`aria-label="Sections"`,
  `role="tablist"`, links with `role="tab"`, `aria-selected`, `href`, `onNavClick`, Chat unread span),
  `.app-header-end` (`BackendDot`, `ModeToggle`, `ThemeToggle`).
- `StatusBar` rendered as `<StatusBar />` (`compact` omitted -> `compact = false`, exact current markup).
- `StatusBar` sits directly below `<main>` as today (no bottom nav rendered).

### 3. Tablet (`641–1024px`) — single-row condensed top bar

- Keep the same `nav.tabs` (`role="tablist"`, `<a role="tab">` anchors — zero `App.test.tsx` changes).
- CSS `@media (min-width: 641px) and (max-width: 1024px)`:
  - `.app-header-bar { flex-wrap: nowrap; gap: 0.5rem; padding: 0.4rem 0; }` (single non-wrapping row).
  - `.app-header h1` font-size `1rem` (or `1.05rem`), `white-space: nowrap; flex: 0 0 auto`.
  - `.app-header .tabs` `flex-wrap: nowrap; overflow-x: auto; min-width: 0; flex: 1 1 auto; scrollbar-width: none;`
    links `padding: 0.35rem 0.5rem; font-size: 0.82rem; white-space: nowrap; flex: 0 0 auto` (scrolls
    horizontally inside strip instead of wrapping header to 2 lines).
  - `.app-header-end` `margin-left: auto; flex: 0 0 auto; gap: 0.5rem;` (already margin-left auto).
  - `.app-header .app-backend-dot-label { display: none; }` — dot-only backend indicator with full
    `title` and `aria-label` already provided by `BackendDot` (`role="status"` + `aria-label`).
  - `.app-header .mode-toggle-btn { padding: 4px 7px; font-size: 11.5px; }` — keeps full text
    `Simple` / `Advanced`.
- `StatusBar` non-compact (existing full text, single line CSS `white-space: nowrap; overflow: hidden;
  text-overflow: ellipsis` at tablet width so long egress warning truncates cleanly instead of wrapping).

### 4. Phone (`≤640px`) — Option A

**Top header** (`.app-header-bar`, rendered when `isPhone`):
- One row, `flex-wrap: nowrap`, `min-height: 48px`, padding `6px 10px` (`box-sizing: border-box`).
- `<h1>` `DokTok NG` font-size `1.05rem` (`flex: 0 0 auto; white-space: nowrap`).
- Omit `.tabs` nav on phone (`{!isPhone && <nav ...>}`).
- `.app-header-end` on phone:
  - `BackendDot` dot-only via CSS (`.app-backend-dot-label { display: none }`).
  - `ModeToggle` unchanged component (full `Simple` / `Advanced` button text); CSS on phone sets
    `.mode-toggle-btn { padding: 4px 6px; font-size: 11px; }`.
  - `ThemeToggle` unchanged component (`role="switch"`, `aria-label="Dark mode"`); CSS keeps default
    switch on fine pointers and 44px-tall target on coarse pointers (see touch section).

**Bottom area order in `.app-shell` DOM:**
`<header className="app-header">` → `<main className="app-main">` → `<StatusBar compact={isPhone} />` →
`{isPhone && <MobileBottomNav ... />}`.
So on phone `StatusBar` renders **immediately above** the bottom tab bar (matches approved mockup), and
the bottom nav is a normal flex item at the bottom of `.app-shell` (no overlay over content).

**`MobileBottomNav` (new small component in `apps/ui/src/MobileBottomNav.tsx`):**
- `<nav className="app-bottom-nav" aria-label="Mobile sections">` — CSS grid
  `grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 2px; padding: 3px 4px calc(3px + env(safe-area-inset-bottom, 0px));`
  background `var(--surface)`, `border-top: 1px solid var(--border)`, `flex: 0 0 auto; z-index: 10`.
- 4 real anchor links `<a href="#/{id}">` for `overview` (`Overview`), `documents` (`Documents`),
  `chat` (`Chat`), `activity` (`Activity`) using the same `hrefFor` + `onNavClick` handlers passed from
  `App.tsx` (`onNavigate` callback or pass `onNavClick(e, id)` prop signature — pass `activeView: View`,
  `openDocOpen: boolean`, `chatUnread: boolean`, `onNavClick(e, view)` props so parent owns routing).
  - Each link: inline SVG icon (~19×19, `aria-hidden="true"`, simple stroke paths) + `<span>` label text,
    plain link role (**no `role="tab"`**), `aria-current={isActive ? "page" : undefined}` where
    `isActive = view === id && !openDocOpen` (same active condition as desktop `aria-selected`).
  - Active CSS class `.active`: `color: var(--accent); background: var(--selected-fill); font-weight: 600`.
  - Chat link when `chatUnread && view !== "chat"`: `<span className="tab-unread" aria-label="new answer"
    title="New answer ready" />` (exact existing class & `aria-label` reused; positioned cleanly in flex
    item or inline after label without shifting layout wildly — use inline `<span>` like desktop).
- 5th slot `<button type="button" className="app-bottom-more" aria-expanded={moreOpen}
  aria-controls="mobile-more-sheet" aria-label="More sections" onClick={onToggleMore}>`:
  - `⋯` / three-dot SVG (`aria-hidden`) + `<span>More</span>`.
  - Gets `.active` class when `moreOpen` OR `view` is one of `"insights"`, `"settings"`, `"admin"`.

**More bottom sheet** (inside `MobileBottomNav.tsx` or `MobileMoreSheet.tsx` in same file — keep both
in `MobileBottomNav.tsx` for cohesion):
- Rendered conditionally from `MobileBottomNav` as `{moreOpen && <MoreSheet onClose={...} ... />}` (same
  conditional-mount pattern as `DocumentPreviewModal` in `DocumentDetail`).
- Native `<dialog ref={ref} className="mobile-more-sheet" aria-label="More sections">` (no explicit
  `role="dialog"`, no `aria-modal` — native modal supplies semantics):
  - Mount effect: `if (dialog && !dialog.open) { try { dialog.showModal(); } catch { dialog.setAttribute("open", ""); } }`,
    `cancel` listener `e.preventDefault(); onClose()` (`onClose` calls `dialog.close()` if open/available else
    removes `open` attr first, then parent `setMoreOpen(false)` — exact safe close pattern from
    `DocumentPreviewModal` so focus returns to `More` button before unmount).
  - Close via `✕` button (`aria-label="Close sections menu"`), Escape (`cancel`), and outside
    pointerdown+pointerup outside dialog rect (reuse pointer-down/pointer-up pattern from #900 modal).
  - Visual sheet anchored to bottom of viewport (`margin: auto auto 0 auto` or UA centered bottom
    sheet styles: `position: fixed; inset: auto 0 0 0; margin: 0 auto; width: min(480px, 100%); max-height: 60dvh;
    border-radius: 12px 12px 0 0; border: 1px solid var(--border-strong); background: var(--surface);
    padding-bottom: env(safe-area-inset-bottom, 0px);`). Scope display flex only on `[open]`
    (`.mobile-more-sheet[open] { display: flex; flex-direction: column; }`) so closed dialog stays hidden.
  - Contents: small grab bar/header + 3 real anchor links `Insights` (`#/insights`), `Settings`
    (`#/settings`), `Admin` (`#/admin`) with icons + labels, `aria-current="page"` on active, plain link
    role, `min-height: 48px`, clicking calls parent's `onNavClick(e, id)` and closes sheet immediately
    (so sheet closes even when clicking current route — also close on `hashchange` via effect in
    `MobileBottomNav` or parent `view`/`openDocOpen` change effect `useEffect(() => setMoreOpen(false), [view, openDocOpen])`).

### 5. StatusBar (`StatusBar.tsx` gains optional `compact?: boolean`, default `false`)

- `compact = false` (desktop & tablet, and all direct `<StatusBar />` test renders): renders **exact current
  JSX unchanged**.
- `compact = true` (phone from `<StatusBar compact={isPhone} />`):
  - Root `<footer className="app-statusbar app-statusbar-compact" aria-label="Backend status">` with
    `.app-inner.app-statusbar-inner` single-line CSS: `flex-wrap: nowrap; overflow: hidden;
    white-space: nowrap; gap: 0.5rem; font-size: 0.7rem; padding: 0.2rem 0; min-height: 28px`.
  - Priority 1 connection status:
    - `state.kind === "error"`: `<span className="status-error" role="alert">Backend unreachable: {state.message}</span>`
    - `state.kind === "ok"`: `<span role="status">Connected</span>`
    - loading: `<span role="status">Connecting…</span>`
  - Priority 2 `noEgress === false` warning: `<span className="status-error statusbar-egress-compact"
    role="alert" title="No-egress is off — document data may be sent to external services"
    aria-label="No-egress is off — document data may be sent to external services">⚠ Egress off</span>`
    (single `role="alert"` per element — note if `state.kind === "error"` there would be two `role="alert"`
    elements in footer which is fine — screen reader reads both; no `InfoHint` inside compact bar to
    keep height single-line; full help text preserved on non-compact StatusBar).

### 6. Viewport height, safe-area insets, touch targets

- `apps/ui/index.html` line 5: change viewport meta content to
  `"width=device-width, initial-scale=1.0, viewport-fit=cover"`.
- `styles.css` (update existing shell rules + append new scoped shell section so specificity wins):
  - `.app-shell { height: 100vh; height: 100dvh; }` (fallback first, `100dvh` second).
  - `.app-header { padding-top: env(safe-area-inset-top, 0px); padding-left: env(safe-area-inset-left, 0px);
    padding-right: env(safe-area-inset-right, 0px); }` — surface background covers notch area cleanly.
  - On desktop/tablet `.app-statusbar` existing styling unchanged (optional tablet nowrap override from §3).
- Touch targets under `@media (pointer: coarse)`:
  - `.app-bottom-nav a, .app-bottom-nav button { min-height: 44px; min-width: 44px; }` (design already
    gives `min-height: 48px` on phone).
  - `.app-header-end button` min-height `44px` — for `.theme-toggle` specifically use
    `.app-header .theme-toggle { width: 64px; height: 44px; padding: 0 8px; }` with
    `.theme-toggle-knob { width: 32px; height: 32px; top: 5px; left: 5px; }` and
    `.theme-toggle[aria-checked="true"] .theme-toggle-knob { transform: translateX(22px); }` so visual
    knob aligns with track ends (`5 + 32 + 22 = 59`, `59 + 5 = 64` -> right inset 5px matches left 5px:
    `5 + 22 = 27` start of knob on right? Verify exact math: track inner width `64 - 2*5 = 54`; knob `32`;
    travel distance = `54 - 32 = 22px` -> checked `translateX(22px)` puts knob from x=27 to x=59 leaving
    right margin `64 - 59 = 5px` -> **exact symmetric 5px margins on both ends**! Keep those exact values).
  - `.mode-toggle-btn` `min-height: 44px` (inside `.mode-toggle` `align-items: stretch` container so
    segmented border stays aligned), `.mobile-more-sheet a, .mobile-more-sheet button` `min-height: 44px`.

### 7. Non-navigation invariants preserved

- `<div className="app-content" hidden={openDoc !== null}>` and `<div className="app-chat-mount"
  hidden={view !== "chat"}>` untouched — panel state & chat streaming preservation tests keep passing.
- `BackendDot`, `ModeToggle`, `ThemeToggle`, `StatusBar` non-compact props/markup unchanged (no
  changes needed inside `ModeToggle.tsx` or `ThemeToggle.tsx`).
- All top-nav `<a role="tab">` keep `href`, `aria-selected`, `onNavClick` and `role="tablist"` parent
  `aria-label="Sections"` — deep links, right-click open-in-new-tab, and existing `App.test.tsx` pass.

## Testing plan

### Unit tests (`apps/ui`)

- `hooks.test.ts` or tests via `App.test.tsx`: `useMediaQuery` returns `mql.matches` initially and updates
  on `change` event.
- `MobileBottomNav.test.tsx` (new, using stubbed `HTMLDialogElement.prototype.showModal` if needed —
  catch fallback already covers jsdom):
  - Renders 4 anchor links with correct `href`s and `aria-current="page"` on active view, `More sections`
    button `aria-expanded` false initially.
  - Chat unread: when `chatUnread` true and view != `"chat"`, renders element `aria-label="new answer"`.
  - Opens More sheet (`role` native dialog / `open` attribute present on `dialog.mobile-more-sheet`),
    3 links (`Insights`, `Settings`, `Admin`), clicking `Insights` calls `onNavClick` and closes sheet;
    close button calls close; `view` prop change closes sheet.
  - Active `More` state when `view === "settings"` even when sheet closed.
- `StatusBar` compact tests (in `App.test.tsx` or new `StatusBar.test.tsx` mocking `fetch`):
  - Non-compact default renders full `doktok-ng-backend · v...` string (preserves `App.test.tsx:148`).
  - `compact` shows `Connected` (not `doktok-ng-backend`), compact egress alert with full `aria-label`
    when no-egress off, and `role="alert"` error when fetch rejects.
- `App.test.tsx` phone shell integration tests (mock `window.matchMedia` before render to return
  `matches: true` for `(max-width: 640px)` and restore after):
  - Phone renders `.app-bottom-nav` and NO `role="tablist"` (`queryByRole("tablist")` null).
  - Clicking bottom `Documents` link updates `location.hash` / view (active `aria-current`).
  - Opening `More sections` and clicking `Settings` navigates to Settings (`location.hash` contains
    `settings`), sheet closes, `More` keeps active styling while on Settings.
  - Header controls still present and unique by accessible name: `getByRole("button", { name: "Simple" })`,
    `"Advanced"`, `getByRole("switch", { name: "Dark mode" })`.
  - Desktop (default stub `matches: false`) keeps `role="tablist"` with 7 `role="tab"` links and no
    `.app-bottom-nav` in DOM.

### Real-Chrome layout script (`apps/ui/scripts/check-documents-layout.mjs`)

Append a self-contained block at the very end of the script (after all existing checks, before the
summary `console.log`), restoring device metrics/touch flags to the pre-block state or leaving at final
clean desktop state so nothing after depends on it:
- At **1280px non-touch**: verify `.app-bottom-nav` absent (`querySelector === null`), `nav.tabs` visible
  in one row, header height < 70px; verify viewport meta `viewport-fit=cover`.
- At **834px touch (`mobile: true`, `setTouchEmulationEnabled` enabled)**:
  - `role="tablist"` present and `.app-bottom-nav` absent.
  - `.app-header-bar` height ≤ 60px (single row, not wrapped); `.app-header-bar` children rects all within
    viewport width (`max right <= 834`); `.app-main` `scrollWidth <= innerWidth` (no page horizontal
    overflow).
- At **360px touch (`mobile: true`, coarse)**:
  - `.app-bottom-nav` visible (`getComputedStyle(...).display !== "none"`), `nav.tabs` absent from DOM.
  - Header height (`.app-header` rect height) ≤ 90px (slim single row including any padding), well below
    old ~180px.
  - Bottom nav visible and fully inside viewport (`navRect.bottom <= innerHeight + 1`), 5 slots equal-ish
    width, `More sections` button works by real click -> `.mobile-more-sheet[open]` present -> click
    `Insights` link inside sheet -> hash includes `insights`, dialog closed.
  - All bottom nav links/buttons have `getBoundingClientRect().height >= 44 && width >= 44`; coarse header
    buttons (`ModeToggle` buttons, `ThemeToggle`) ≥ 44px height.
  - `.app-statusbar-compact` rect height ≤ 32px and top >= header bottom (sits above bottom nav:
    `statusbarRect.bottom <= navRect.top + 1`).
  - `.app-main.scrollWidth <= innerWidth + 1` (no horizontal page overflow); chat view at 360px renders
    chat input composer inside viewport bottom (`composerRect.bottom <= statusbarRect.top + 1` or
    `<= navRect.top + 1`) — verify chat layout still fits between header and bottom StatusBar/nav.
  - Restore `Emulation.setDeviceMetricsOverride` to `{ width: 1280, height: 900, mobile: false }` and
    `setTouchEmulationEnabled({ enabled: false })` before script exits.

## What's left to the builder

- Exact SVG icon paths for the 5 bottom-nav items (clean simple stroke SVGs, `aria-hidden="true"`).
- Component prop names internal to `MobileBottomNav.tsx` (public exported component
  `MobileBottomNav` from `apps/ui/src/MobileBottomNav.tsx`).
- Whether `MoreSheet` is co-located in `MobileBottomNav.tsx` (recommended — small ~120 lines total).
- Small spacing adjustments within the stated min/max bounds (`min-height` ≥44px coarse, bottom nav
  slot height ≥48px on fine pointers too or 44px uniformly — builder may use 48px uniformly on phone).

## Builder-check resolutions (2026-12-24)

1. **Phone `.app-inner` full width & `h1` flex-shrink:** on phone `.app-header > .app-inner { width: 100%; max-width: none; padding: 0; }` (otherwise default `width:90%; padding:0 1.5rem` leaves only 240px content at 320px and breaks script's `scrollWidth <= 320` check). Phone `.app-header h1 { flex: 1 1 auto; min-width: 3rem; overflow: hidden; text-overflow: ellipsis; font-size: 1rem; }` shrinks before ever pushing controls out.
2. **Header wrap override:** phone `.app-header .app-header-end { flex-wrap: nowrap; gap: 6px; flex: 0 0 auto; }` (beats existing `@media (max-width: 30rem) .app-header-end { flex-wrap: wrap }` via higher specificity and later source order).
3. **ThemeToggle coarse exact geometry:** `.app-header .theme-toggle { width: 58px; height: 44px; padding: 0 4px; }`, `.app-header .theme-toggle-knob { width: 32px; height: 32px; top: 4px; left: 4px; }`, and `.app-header .theme-toggle[aria-checked="true"] .theme-toggle-knob { transform: translateX(16px); }` (specificity `(0,3,0)`+ `.app-header` `(0,4,0)` beats `:6179`; inner padding box 56px wide: knob at 4px + travel 16px + knob 32px = 52px leaving 4px -> symmetric 4px inner margins on both ends, 5px from outer border). Keep all `.app-header ...` prefixes and append CSS at end of `styles.css`.
4. **Unread dot styling in bottom nav:** `.tab-unread` is only styled under `.tabs` in base CSS — add explicit `.app-bottom-nav .tab-unread { display: inline-block; width: 0.5rem; height: 0.5rem; border-radius: 50%; background: var(--accent, #5aa0e6); margin-left: 0.3rem; vertical-align: middle; flex: 0 0 auto; }` so the dot is actually visible.
5. **Tablet `.tabs` selectors:** use `.app-header .tabs` and `.app-header .tabs a` (specificity `(0,2,0)`/`(0,2,1)`, `font-size` after any shorthand) appended after base rules.
6. **Compact StatusBar total height ≤32px:** `.app-statusbar.app-statusbar-compact { padding: 0.15rem 0; }` and `.app-statusbar-compact .app-statusbar-inner { min-height: 24px; flex-wrap: nowrap; overflow: hidden; white-space: nowrap; gap: 0.5rem; font-size: 0.7rem; }` (`24 + 4.8 + 1px border ≈ 30px`). Give status message span `min-width: 0; overflow: hidden; text-overflow: ellipsis` and egress alert `flex: 0 0 auto` so long error text truncates instead of pushing warning out.
7. **More sheet dialog & focus rules:** set `box-sizing: border-box; max-width: 100%;` on `.mobile-more-sheet`; only `More` toggles open (native modal makes background `More` inert — close via close button, Escape, backdrop, or sheet link; unit tests and Chrome script must NOT try clicking `More` a second time to close). `onClose` passed to sheet is a stable `useCallback` so mount effect runs once. Close on `[view, openDocOpen]` change AND on plain left-click sheet item (so clicking current route also closes). Focus `More` trigger explicitly in close handler for deterministic return.
8. **Real-Chrome script patterns:** after viewport emulation changes use `waitFor` (React `matchMedia` updates async). Click sheet `Insights` via `.mobile-more-sheet a[href="#/insights"]` (it is an `<a>`, not a `<button>` so `clickButton` won't find it). Navigate to `#/chat` (`location.hash = '#/chat'`) and `waitFor` `.chat-ask-input` before checking chat composer geometry. New unit tests mock `window.matchMedia` with `vi.spyOn(window, "matchMedia").mockImplementation(...)` including `addEventListener`/`removeEventListener` (so `ThemeToggle` doesn't crash and `afterEach` `vi.restoreAllMocks()` restores default stub).
