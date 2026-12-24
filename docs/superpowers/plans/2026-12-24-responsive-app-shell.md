# Responsive App Shell (#910, Option A) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement Option A responsive shell (slim 1-row phone header + 5-slot bottom tab bar with More bottom sheet, tablet single-row condensed header, compact phone StatusBar, ≥44px coarse touch targets, `100dvh` + safe-area insets).

**Architecture:** Single `isPhone = useMediaQuery("(max-width: 640px)")` boolean in `App.tsx` switches between the existing `nav.tabs` (`role="tablist"`/`<a role="tab">`) and new `MobileBottomNav` (`<nav aria-label="Mobile sections">` plain anchors + native `<dialog>` More sheet). `StatusBar` gets optional `compact?: boolean` (default false = unchanged JSX). CSS appended at end of `styles.css` uses `.app-header` prefixes and media queries per resolved specificity rules in spec.

**Tech Stack:** React 18 + TypeScript, Vitest + @testing-library/react, native `<dialog>`, CSS media/container rules, real-Chrome CDP script `apps/ui/scripts/check-documents-layout.mjs`.

**Spec:** `docs/superpowers/specs/2026-12-24-responsive-app-shell-design.md` (including "Builder-check resolutions" section — every exact selector/value there is part of this plan).

## Global Constraints

- Work only in `/Users/lucian.hanga/private/lgit/doktok-ng/.kimi/worktrees/shell-910` on branch `feat/responsive-shell-910`.
- Breakpoints: phone `max-width: 640px`, tablet `641–1024px`, desktop `>1024px`. Touch targets ≥44px on `@media (pointer: coarse)`.
- Keep `ModeToggle` visible labels `"Simple"`/`"Advanced"` unchanged at all widths; keep `ThemeToggle` `aria-label="Dark mode"` unchanged.
- Bottom-nav and More-sheet items are `<a>` links with **no `role="tab"`** (active via `aria-current="page"` and `.active` class); desktop/tablet top nav keeps `role="tablist"` + `<a role="tab">` with `aria-selected`.
- Preserve unread span `<span className="tab-unread" aria-label="new answer" title="New answer ready" />` on Chat when `chatUnread && view !== "chat"`.
- `StatusBar` `compact` defaults to `false` (exact existing JSX/markup preserved when omitted).
- `apps/ui/index.html` viewport meta becomes `content="width=device-width, initial-scale=1.0, viewport-fit=cover"`.

## Review Focus

1. `window.matchMedia` listener teardown / older Safari `addListener` fallback — hook unsubscribes on unmount without throwing (test in Task 1).
2. Modal More sheet closes on Escape (`cancel` event), close button, outside pointerdown+pointerup, view change, and plain item click on already-active route — and never leaves a hidden `<dialog open>` in DOM (tests in Task 2).
3. `More` bottom slot highlights when current `view` is `insights`/`settings`/`admin` with sheet closed (test in Task 2).
4. Phone switch when navigating to/from `openDoc` (DocumentDetail open on phone then back) must keep bottom nav working and return state intact (`openDocOpen` passed to `MobileBottomNav` so active `aria-current` clears while detail open, matching desktop `aria-selected`).
5. Real Chrome: phone header at 320px/360px causes zero page horizontal overflow (`document.documentElement.scrollWidth <= width`), compact StatusBar ≤32px total height, bottom nav sits below StatusBar and inside viewport, coarse targets ≥44px, chat `.chat-ask-input` visible above StatusBar (script checks in Task 3).

---

### Task 1: `useMediaQuery` hook and `StatusBar` `compact` mode

**Files:**
- Modify: `apps/ui/src/hooks.ts`
- Modify: `apps/ui/src/StatusBar.tsx`
- Test: `apps/ui/src/hooks.test.tsx` (new), `apps/ui/src/StatusBar.test.tsx` (new)

**Interfaces:**
- Produces:
  - `export function useMediaQuery(query: string): boolean` in `hooks.ts`.
  - `export function StatusBar({ compact = false }: { compact?: boolean })` in `StatusBar.tsx`.

- [ ] **Step 1: Write failing tests**
  - `hooks.test.tsx`: using `renderHook` from `@testing-library/react` and mocked `window.matchMedia` returning controllable `matches` + recording `addEventListener`/`removeEventListener` (also test `addListener` fallback object without `addEventListener`): initial value equals `matches`; dispatching change updates hook result; unmount removes listener without throw.
  - `StatusBar.test.tsx` (stub `fetch` returning `/health` `{status:"ok",service:"doktok-ng-backend",version:"0.3.0",environment:"production",status:"ok"}` and `/settings/ai` `{no_egress: false}`; `afterEach` `vi.unstubAllGlobals(); vi.restoreAllMocks()`):
    - `test("compact StatusBar shows Connected and compact egress alert with full label")`: render `<StatusBar compact />` -> `await screen.findByText("Connected")`; `expect(screen.queryByText(/doktok-ng-backend/)).not.toBeInTheDocument()`; alert = `screen.getByRole("alert", { name: "No-egress is off — document data may be sent to external services" })` exists; footer has class `app-statusbar-compact`.
    - `test("default StatusBar unchanged with full health string")`: render `<StatusBar />` -> `await screen.findByText(/doktok-ng-backend/)`; footer does NOT have `app-statusbar-compact`.
    - `test("compact StatusBar shows alert role when backend unreachable")`: stub `/health` reject -> `await screen.findByRole("alert")` text matches `/Backend unreachable/`; also egress alert present (two alerts allowed — use `findAllByRole("alert")`).

- [ ] **Step 2: Run tests, verify FAIL**
  Run from `apps/ui`: `./node_modules/.bin/vitest run src/hooks.test.tsx src/StatusBar.test.tsx`
  Expected: new exports/props missing (`useMediaQuery` not exported, `compact` prop TS/type or render fails).

- [ ] **Step 3: Implement minimal `useMediaQuery` and `StatusBar` `compact`**
  - `useMediaQuery` per spec (initial lazy `mql.matches`, effect subscribes `change` and updates `setMatches(e.matches)` on event and `mql.matches` on query change, cleanup `removeEventListener` / `removeListener`).
  - `StatusBar({ compact = false })`: if `compact` returns compact JSX per spec (footer `app-statusbar app-statusbar-compact`, connection `<span role="status">Connected</span>` or loading `Connecting…` or `<span className="status-error" role="alert">Backend unreachable: ...</span>`, and when `noEgress === false` compact egress `<span className="status-error statusbar-egress-compact" role="alert" title="No-egress is off — document data may be sent to external services" aria-label="No-egress is off — document data may be sent to external services">⚠ Egress off</span>`). Non-compact branch returns current exact JSX.

- [ ] **Step 4: Run tests, verify PASS**
  Run: `./node_modules/.bin/vitest run src/hooks.test.tsx src/StatusBar.test.tsx` -> all pass. Commit.

---

### Task 2: `MobileBottomNav` + More sheet, `App.tsx` wiring, `index.html` viewport

**Files:**
- Create: `apps/ui/src/MobileBottomNav.tsx`
- Modify: `apps/ui/src/App.tsx` (imports `useMediaQuery` from `./hooks`, `MobileBottomNav` from `./MobileBottomNav`; compute `isPhone`; wrap `<nav className="tabs"...>` in `{!isPhone && ...}`; render `{isPhone && <MobileBottomNav ... />}` after `<StatusBar compact={isPhone} />`)
- Modify: `apps/ui/src/App.test.tsx` (add phone integration tests; keep all existing tests untouched)
- Modify: `apps/ui/index.html` (viewport meta `viewport-fit=cover`)
- Test: `apps/ui/src/MobileBottomNav.test.tsx` (new), `apps/ui/src/App.test.tsx`

**Interfaces:**
- Produces:
  ```ts
  export type SectionId = "overview" | "documents" | "insights" | "chat" | "activity" | "settings" | "admin";
  export function MobileBottomNav(props: {
    view: SectionId;
    openDocOpen: boolean;
    chatUnread: boolean;
    onNavClick: (e: React.MouseEvent, id: SectionId) => void;
  }): JSX.Element
  ```
  - Nav root `<nav className="app-bottom-nav" aria-label="Mobile sections">` with 4 anchors (`Overview`, `Documents`, `Chat`, `Activity` — visible label text includes these exact names; hrefs `#/overview` etc.; `aria-current={active ? "page" : undefined}` with `active = view === id && !openDocOpen`; `.active` class on active) + `More` `<button type="button" aria-expanded={moreOpen} aria-controls="mobile-more-sheet" aria-label="More sections" className={moreOpen || moreActive ? "active" : ""}>` containing visible `<span>More</span>` (`moreActive = ["insights","settings","admin"].includes(view)`).
  - More sheet: conditional `<dialog ref={ref} id="mobile-more-sheet" className="mobile-more-sheet" aria-label="More sections">` with `<button type="button" aria-label="Close sections menu">✕</button>` and 3 anchors (`Insights` href `#/insights`, `Settings` href `#/settings`, `Admin` href `#/admin`, plain links with `aria-current` when active). Close behavior: native `cancel` (`e.preventDefault(); closeSheet()`), close button, outside pointerdown+pointerup outside dialog rect, sheet link plain left click (in addition to calling `onNavClick(e, id)`), `[view, openDocOpen]` effect in `MobileBottomNav` setting `moreOpen` false. `closeSheet` calls native `dialog.close()` if `dialog.open` and `typeof dialog.close === "function"` else `dialog.removeAttribute("open")`, then `onClose()` callback (which sets `moreOpen` false AND focuses `moreBtnRef.current`). Mount effect `showModal()` try/catch fallback `setAttribute("open","")` with deps `[onClose]` and `onClose` memoized `useCallback` in parent.

- [ ] **Step 1: Write failing tests**
  - `MobileBottomNav.test.tsx`:
    - 4 links with hrefs, active `aria-current="page"` on `Documents` when `view="documents"`; `More sections` button `aria-expanded="false"`; no `role="tab"` in component (`queryAllByRole("tab")` length 0).
    - `chatUnread: true` and `view="documents"` -> `getByLabelText("new answer")` present; when `view="chat"` -> null.
    - Click `More sections` -> `<dialog>` in document with `open` attribute and links `Insights`, `Settings`, `Admin` (`within(dialog).getByRole("link", { name: "Insights" })` etc. — anchor role `link` in jsdom even without CSS). Click `Insights` calls `onNavClick` with `"insights"` AND sheet unmounted (`queryByLabelText("More sections")` dialog absent: query `container.querySelector("dialog.mobile-more-sheet")` null).
    - Open sheet -> fireEvent.click close button -> sheet gone and `document.activeElement` is `More sections` button.
    - Open sheet -> fire `cancel` event on dialog (`fireEvent(dialog, new Event("cancel", { cancelable: true }))`) -> sheet gone.
    - `view="settings"`, `moreOpen` false -> `More sections` button has class `active`.
  - `App.test.tsx` phone tests (helper `mockPhoneMatchMedia(isPhone: boolean)` using `vi.spyOn(window, "matchMedia").mockImplementation((query) => ({ matches: isPhone && query === "(max-width: 640px)", media: query, onchange: null, addListener: () => {}, removeListener: () => {}, addEventListener: () => {}, removeEventListener: () => {}, dispatchEvent: () => false }) as MediaQueryList)`):
    - `test("phone renders bottom tab bar instead of tablist and navigates via More sheet")`:
      `mockPhoneMatchMedia(true); mockRoutes(); render(<App />);`
      `await screen.findByRole("navigation", { name: "Mobile sections" })` (or `.app-bottom-nav` query); `expect(screen.queryByRole("tablist")).toBeNull()`; header `getByRole("button", { name: "Simple" })`, `"Advanced"`, `getByRole("switch", { name: "Dark mode" })` present. Click `More sections` -> click sheet `Settings` link (`fireEvent.click(screen.getByRole("dialog", ...)?` use `within(dialog).getByRole("link", { name: "Settings" })` or query `.mobile-more-sheet a[href="#/settings"]` fireEvent.click) -> `waitFor` hash `#/settings` and sheet removed and `More sections` has class `active`. Note App.test `mockRoutes()` — check existing `mockRoutes()` helper handles `/api/v1/settings/ai` for SettingsPanel; navigate to `Insights` instead if Settings fetches extra endpoints that break `mockRoutes` — use `Insights` (`#/insights`) and mockRoutes handles Insights or choose `Activity`? Check `App.test.tsx` existing deep-link tests for which routes work with `mockRoutes()` and use one that works cleanly (`overview` is default; `chat` works with mockRoutes — `More` only holds insights/settings/admin; pick `insights` and verify test passes with `mockRoutes`, extending `mockRoutes` minimal fallback only if needed without breaking existing tests).
    - `test("desktop default keeps tablist and renders no bottom nav")`: existing tests already assert tabs; add `expect(document.querySelector(".app-bottom-nav")).toBeNull()`.
    - `test("index.html viewport includes viewport-fit=cover")`: read via fs `index.html` string in vitest (`import { readFileSync } from "node:fs"` path relative `process.cwd()` `index.html` since vitest cwd is `apps/ui`) — small pwa-style check or add to `pwa.test.ts` (`apps/ui/src/pwa.test.ts` already reads manifest/index — put viewport assertion in `pwa.test.ts` matching its existing style!).

- [ ] **Step 2: Run tests, verify FAIL** (`./node_modules/.bin/vitest run src/MobileBottomNav.test.tsx src/App.test.tsx src/pwa.test.ts` -> new tests fail on missing component/prop/meta).
- [ ] **Step 3: Implement `MobileBottomNav.tsx`, wire `App.tsx`, update `index.html`** per exact interfaces above (SVG icons simple stroke `aria-hidden="true"`; inline `tab-unread` span on Chat).
- [ ] **Step 4: Run tests, verify PASS** (same command + full `vitest run src/App.test.tsx`). Commit.

---

### Task 3: Shell CSS matching mockup A + real-Chrome verification + full suites

**Files:**
- Modify: `apps/ui/src/styles.css` (append `#910 responsive shell` block at end of file with exact rules/selectors from spec + builder resolutions; also `.app-shell` `height: 100dvh` rule in appended block after `100vh` so wins by order)
- Modify: `apps/ui/scripts/check-documents-layout.mjs` (append shell checks at very end before summary `console.log`, with `capture` calls when screenshot dir set)

**Interfaces / exact CSS requirements:**
- Base/desktop: `.app-shell { height: 100vh; height: 100dvh; }`; `.app-header { padding-top: env(safe-area-inset-top, 0px); padding-left: env(safe-area-inset-left, 0px); padding-right: env(safe-area-inset-right, 0px); }`.
- Tablet `@media (min-width: 641px) and (max-width: 1024px)`:
  `.app-header .app-header-bar { flex-wrap: nowrap; gap: 0.5rem; padding: 0.4rem 0; }`
  `.app-header h1 { font-size: 1rem; white-space: nowrap; flex: 0 0 auto; min-width: 0; }`
  `.app-header .tabs { flex-wrap: nowrap; overflow-x: auto; min-width: 0; flex: 1 1 auto; scrollbar-width: none; }`
  `.app-header .tabs a { padding: 0.35rem 0.5rem; font-size: 0.82rem; white-space: nowrap; flex: 0 0 auto; min-height: 36px; box-sizing: border-box; display: inline-flex; align-items: center; }` (`.app-header .tabs a { font-size: 0.82rem; }` placed after any font shorthand — don't use `font` shorthand at all)
  `.app-header .app-header-end { gap: 0.5rem; flex-wrap: nowrap; flex: 0 0 auto; }`
  `.app-header .app-backend-dot-label { display: none; }`
  `.app-header .mode-toggle-btn { padding: 4px 7px; font-size: 11.5px; }`
  Tablet StatusBar nowrap: `.app-header` sibling rule `@media (min-width: 641px) and (max-width: 1024px) { .app-statusbar-inner { flex-wrap: nowrap; overflow: hidden; white-space: nowrap; } }`.
- Phone `@media (max-width: 640px)` (with `.app-header` prefixes as resolved):
  `.app-header > .app-inner { width: 100%; max-width: none; padding: 0; }`
  `.app-header .app-header-bar { flex-wrap: nowrap; gap: 6px; padding: 6px 8px; min-height: 48px; box-sizing: border-box; }`
  `.app-header h1 { flex: 1 1 auto; min-width: 3rem; font-size: 1rem; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }`
  `.app-header .app-header-end { flex-wrap: nowrap; gap: 6px; flex: 0 0 auto; margin-left: auto; }`
  `.app-header .app-backend-dot-label { display: none; }`
  `.app-header .mode-toggle-btn { padding: 4px 6px; font-size: 11px; }`
  `.app-statusbar.app-statusbar-compact { padding: 0.15rem 0; }`
  `.app-statusbar-compact .app-statusbar-inner { min-height: 24px; flex-wrap: nowrap; overflow: hidden; white-space: nowrap; gap: 0.5rem; font-size: 0.7rem; }`
  `.app-statusbar-compact .app-statusbar-inner > span:first-child { min-width: 0; overflow: hidden; text-overflow: ellipsis; }`
  `.statusbar-egress-compact { flex: 0 0 auto; }`
- Bottom nav & More sheet (outside media query but only rendered on phone; still fine globally):
  `.app-bottom-nav { flex: 0 0 auto; display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 2px; padding: 3px 4px calc(3px + env(safe-area-inset-bottom, 0px)); background: var(--surface); border-top: 1px solid var(--border); z-index: 10; }`
  `.app-bottom-nav a, .app-bottom-nav button { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 2px; min-height: 48px; padding: 4px 2px; border: 0; border-radius: 7px; background: transparent; color: var(--muted); font-size: 0.7rem; font-family: inherit; text-decoration: none; cursor: pointer; position: relative; box-sizing: border-box; }`
  `.app-bottom-nav a.active, .app-bottom-nav button.active { color: var(--accent); background: var(--selected-fill); font-weight: 600; }`
  `.app-bottom-nav svg { width: 19px; height: 19px; flex: 0 0 auto; }` and `.app-bottom-nav .tab-unread` per resolution #4 (position inline or absolute corner: choose absolute `.app-bottom-nav .tab-unread { position: absolute; top: 5px; left: calc(50% + 8px); margin-left: 0; width: 7px; height: 7px; border-radius: 50%; background: var(--accent); }` — clean corner dot without shifting label).
  `.mobile-more-sheet { box-sizing: border-box; position: fixed; inset: auto 0 0 0; margin: 0 auto; width: min(480px, 100%); max-width: 100%; max-height: 70dvh; padding: 0.5rem 0.75rem calc(0.75rem + env(safe-area-inset-bottom, 0px)); border: 1px solid var(--border-strong); border-radius: 12px 12px 0 0; background: var(--surface); color: var(--text); box-shadow: 0 -12px 30px rgba(0,0,0,.3); }`
  `.mobile-more-sheet[open] { display: flex; flex-direction: column; }`
  `.mobile-more-sheet::backdrop { background: rgba(0,0,0,.45); }`
  `.mobile-more-sheet a { display: flex; align-items: center; gap: 10px; min-height: 48px; padding: 0 10px; border-radius: 8px; color: var(--text); text-decoration: none; font-size: 0.9rem; }`
  `.mobile-more-sheet a.active { background: var(--selected-fill); color: var(--accent); font-weight: 600; }`
  `.mobile-more-sheet-head` flex space-between row styling.
- `@media (pointer: coarse)`:
  `.app-bottom-nav a, .app-bottom-nav button { min-height: 44px; min-width: 44px; }` (already 48px on phone)
  `.app-header .mode-toggle-btn { min-height: 44px; }`
  `.app-header .theme-toggle { width: 58px; height: 44px; padding: 0 4px; }`
  `.app-header .theme-toggle-knob { width: 32px; height: 32px; top: 4px; left: 4px; }`
  `.app-header .theme-toggle[aria-checked="true"] .theme-toggle-knob { transform: translateX(16px); }`
  `.mobile-more-sheet a, .mobile-more-sheet button { min-height: 44px; min-width: 44px; }`

- Real-Chrome script block (at end, before summary `console.log`; store current `e2eChecks` entries):
  1. Viewport 1280x900 non-touch -> `location.hash = '#/documents'` (or reload hash `#/overview` via `location.hash = '#/overview'` and `waitFor` shell) -> `waitFor("document.querySelector('.app-header nav.tabs')")` -> assert `!document.querySelector('.app-bottom-nav')`, `.app-header` rect height < 80px, meta viewport contains `viewport-fit=cover`.
  2. Viewport 834x1112 `mobile: true` touch enabled -> `waitFor` top nav present -> assert `.app-bottom-nav` null, header bar rect height <= 62px, all `.app-header-bar` child rects right <= 834 + 1, `document.documentElement.scrollWidth <= 834`. `capture("shell-tablet-834")`.
  3. Viewport 360x800 `mobile: true` touch enabled -> `waitFor("document.querySelector('.app-bottom-nav') && !document.querySelector('.app-header nav.tabs')")` -> assert header height <= 90px, nav inside viewport (`nav.bottom <= innerHeight + 1`), StatusBar `.app-statusbar-compact` height <= 32 and `sb.bottom <= nav.top + 1`, `document.documentElement.scrollWidth <= 360`, bottom nav anchors/buttons all >=44x44, coarse header buttons (`Simple`, `Advanced`, theme switch) heights >=44. `capture("shell-phone-360")`.
     - Click `More sections` via real DOM `.focus(); .click()` -> `waitFor("document.querySelector('.mobile-more-sheet[open]')")` -> click `.mobile-more-sheet a[href="#/insights"]` -> `waitFor("location.hash.includes('insights') && !document.querySelector('.mobile-more-sheet')")` -> back to `#/overview` via hash & `waitFor` bottom nav active on Overview.
     - At **320x740** touch: `waitFor` bottom nav -> assert `document.documentElement.scrollWidth <= 320` and header rect height <= 90px. `capture("shell-phone-320")`.
     - Back to 360px then `location.hash = '#/chat'` + `waitFor("document.querySelector('.chat-ask-input')")` -> assert chat composer rect `bottom <= navRect.top + 1` and `top >= headerRect.bottom - 1`. `capture("shell-phone-chat-360")`.
  4. Restore 1280x900 `mobile: false`, `setTouchEmulationEnabled({ enabled: false })`, `location.hash = '#/documents'`, `waitFor('.datatable, .docs-grid')` so script leaves clean state.

- [ ] Steps: write/append script checks -> run full vitest (`./node_modules/.bin/vitest run`), `tsc -b`, `eslint .`, `vite build`, then run `DOKTOK_LAYOUT_SCREENSHOT_DIR=/tmp/doktok-shell-shots node scripts/check-documents-layout.mjs` -> all pass (existing + new shell checks) and visually review screenshots with ReadMediaFile. Commit.

## Execution note

User explicitly instructed: implement to completion, merge all PRs and clean up, then tell them to update production manually. Native inline execution with TDD in this session, whole-branch review before PR merge.
