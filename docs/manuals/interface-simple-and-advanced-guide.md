# Interface Guide — Simple & Advanced, Navigation and the Web App

DokTok NG's web interface is built around a spartan, low-clutter style: flat surfaces, thin 1px borders, real links and only the controls you need for the job at hand. This guide explains how to move around on laptop and phone, how **Simple** and **Advanced** differ, the rules behind badges, progress bars and toasts, themes, and how the installable web app and Back button behave.

Spec contracts: [`ui-shell-and-preferences`](../../openspec/specs/ui-shell-and-preferences/spec.md) and the Admin layout rules in [`admin-and-model-stack`](../../openspec/specs/admin-and-model-stack/spec.md). For the install prerequisites and phone-specific steps, also see [`../operations/install-mobile-app.md`](../operations/install-mobile-app.md).

## 1. Moving around: main menu on laptop and phone

### Laptop and desktop (wider than 640 px)

The top header bar contains, from left to right:

1. **DokTok NG** title.
2. **Nine top-level tabs**, in this exact order:
   - **Overview** (`#/overview`)
   - **Documents** (`#/documents`)
   - **Chat** (`#/chat`)
   - **Knowledge Graph** (`#/graph`)
   - **Memory** (`#/memory`)
   - **Tags** (`#/tags`)
   - **Insights** (`#/insights`)
   - **Activity** (`#/activity`)
   - **Admin** (`#/admin`, opens on Users)
3. **Favorites star icon** on the right side (opens `#/favorites`; star fills in and highlights when active).
4. **Backend status dot** (see §5 below).
5. **Simple / Advanced** toggle.
6. **Dark mode** sun/moon switch.

Other full pages that are reachable without their own tab in the laptop bar:

- **Favorites** — `#/favorites` (header star on laptop; Overview quick tile; phone **More** sheet).
- **History** — `#/history` (Overview **History** quick tile, quick search palette `Go to History`, or app-icon shortcut).
- **Search** — `#/search` (Overview **Search** quick tile, quick search palette `Go to Search`, or app-icon shortcut).

**URLs are real links.** Tabs are actual `<a href="#/...">` links, so you can middle-click, Cmd/Ctrl-click or right-click **Open in new tab**, copy a link, bookmark it, and use normal browser Back/Forward. An empty or unknown hash shows **Overview**. The URL fragment after `#` is matched on its first path segment, so sub-section links like `#/graph/duplicates` or `#/insights/map` keep the right tab selected.

**Old links still work:** legacy addresses are silently replaced in place (no extra history entry, query parameters kept):

| Old address | Redirects to |
| --- | --- |
| `#/settings` | `#/admin/model-stack` |
| `#/insights/tags` | `#/tags` |
| `#/insights/graph` | `#/graph` |
| `#/insights/duplicates` | `#/graph/duplicates` |
| `#/insights/family` | `#/graph/family` |
| `#/insights/memory` | `#/memory` |

**State that survives tab switches:**

- **Chat** and **Overview** stay mounted in the background when you switch tabs. A streaming chat answer keeps going while you read documents, and the loaded Overview state is not rebuilt from scratch.
- If a Chat answer finishes while you are on another tab, a small **unread dot** appears on **Chat** (and on the phone bottom Chat item). It clears when you open Chat. Visiting Chat also makes the Simple Overview **Chat** quick tile start a fresh conversation when clicked from Overview (that tile switches to Simple and starts a new thread).
- Opening a document (`?doc=<id>` in the hash) overlays **Document detail** on top of the current screen without unmounting it. Closing detail restores your previous scroll position in the list. A `#/kg-window` hash renders a standalone knowledge-graph pop-out window without the app shell.

### Quick search palette and shortcuts

Press **Cmd+K** (Mac) or **Ctrl+K** (Windows/Linux), or **`/`** to toggle the quick search palette. The `/` shortcut only fires when you are **not** typing in an input/text field and no modal dialog is open; Cmd/Ctrl+K works any time.

The palette has two tabs (**documents** search and command filtering), shows your recent own searches when opened, and offers the command options **Go to Search**, **Go to History** and **Open chat** (plus matching tab/command filtering). Selecting a command, document or recent search closes the palette and navigates. The palette itself is a tracked Back layer, so system Back closes it before changing screens.

### Phone (640 px wide or narrower)

On a phone the nine-tab header row and header Favorites star are hidden. The header keeps the compact title, status dot (without its text label), Simple/Advanced toggle and Dark mode switch.

At the bottom you get the **bottom navigation bar** with four items:

1. **Overview**
2. **Documents**
3. **Chat** (shows the unread dot when a background answer finishes off-tab)
4. **More** (three dots icon)

Tapping **More** opens a modal bottom-sheet dialog titled **Sections** with seven links, in order:

**Favorites · Tags · Knowledge Graph · Memory · Insights · Activity · Admin**

- Tapping a section goes straight there and closes the sheet.
- The **More** button itself is highlighted whenever the current page lives inside More, and the current section's link inside the sheet is marked active.
- The sheet closes on Escape, tapping outside it, or picking a destination, and puts keyboard focus back on **More**. Picking a new tab or opening a document also closes it.

**Inside Knowledge Graph on phone** (and only when no document is open), the global bottom bar is replaced by a contextual bar:

**Back · Graph · Duplicates · Family**

`Back` returns to the last non-graph section you were on (or Overview if you opened Graph directly). `Duplicates` opens `#/graph/duplicates` and `Family` opens `#/graph/family`.

### Bottom status line

Above the bottom edge (and above the bottom nav on phones) is a thin status bar:

- On laptop it shows service, version, environment and status (for example `doktok-api · v… · production · ok`), or `Backend unreachable: ...` in red, or `Connecting to backend…`.
- On phone (`compact`) it shows just `Connected`, `Connecting…` or a short red error.
- It polls every **10 seconds**. Whenever **no-egress is off**, a red warning appears: `⚠ No-egress is off — document data may be sent to external services` (shortened to `⚠ Egress off` on phone). Turn no-egress back on in **Admin → Model Stack → No-egress** if it should stay local.

## 2. Simple vs Advanced: the philosophy

Both modes talk to the **same backend and the same data**. Nothing in Simple is a restricted copy of your library — Simple just hides metrics, configuration and secondary controls so the daily workflow is fast and quiet:

- **Simple** = the essentials: one hero number or primary action, quiet status, minimal buttons. Alerts appear only when something actually needs attention (failed jobs or features needing attention). Simple is the default for new browsers.
- **Advanced** = depth on the same screens, not new hidden tabs: metrics, stage breakdowns, filter/sort/column controls, token usage, reasoning steps and model/diagnostic detail.

Use the **Simple | Advanced** segmented switch in the header (its accessible label is `UI detail level`; the active half is highlighted and marked pressed). Your choice applies instantly and is saved in the browser under `doktok-ui-mode` — a **shared visual key per browser profile**, not a per-user key — and mirrored to server preferences once preference sync is active (so it syncs across devices for your principal). Note that **theme** (`doktok-theme`) is likewise browser-local.

### Concrete examples

#### Overview

| In Simple | In Advanced |
| --- | --- |
| One hero line: big **documents** count (clickable to open all documents) and a small `X entities · Y categories` line. | Top tab bar with **Summary**, **In flight** (shows a count badge when files are in flight), **Activity**, a `(?)` status-color legend and a **↻ Refresh** button. |
| **Warning line only when needed** — shown when failed documents or features needing attention exist (red or amber dot, text and `›`), clicking opens Documents pre-filtered to failed items or `needsAttention`. | **Summary** tab shows the hero document count plus KPI cells for **Entities**, **Categories**, **Failed** and **Needs attention** (both clickable to filtered Documents), a freshness/meta row, and **Stage queues** bars with per-feature running/queued/failed/upstream-blocked ticks when queues are non-empty. |
| Quiet processing status line with a dot: `All caught up` (green dot) when idle, or `Processing N file(s)` (accent dot) while work is running; upload progress replaces it during your own upload. | **In flight** tab shows in-flight and broken jobs (including `needs a decision` intake jobs) and **Activity** tab shows **Recent activity** rows that jump to Activity with the event highlighted. |
| Decision link (`N intake job(s) need a decision`) opening a bottom-sheet list of broken intake jobs. | Sticky bottom bar fixed at the bottom of the viewport with Upload/Scan buttons (and upload progress/toast). |
| Four quick tiles: **Search · Chat · Favorites · History**. | **Summary** also includes the same four quick tiles. |
| Two bottom buttons: **Upload files** (tooltip shows shortcut `U`) and **Scan pages** (opens the phone page scanner). | Same Upload/Scan actions in the sticky bottom slot. |

Clicking **Chat** from the Simple Overview quick tiles switches the UI to **Simple** mode, starts a **new** chat thread and opens Chat. The other quick tiles navigate to Favorites, Search or History.

**Overview keyboard and drop helpers (Simple mode):** while Overview is the active tab and focus is not in a text input or the scanner is closed, `U` opens the file picker and `R` refreshes Overview (`Esc` closes the decision sheet). Dragging files anywhere over the window shows the global **GlobalDropOverlay** drop overlay in either mode; dropping hands the files to the same upload controller (default cap of **101 files per batch** — a drop above `max_upload_files` / `DOKTOK_MAX_UPLOAD_FILES` is refused with a hint to split into smaller batches) so drops never trigger two uploads.

#### Chat

| In Simple | In Advanced |
| --- | --- |
| Title line with the conversation title (or `New conversation`) and a **+ New** link. | Thread sidebar/topbar with **Quick / Deep / Agentic** level selector and its hint (`Quick · index, KG & memory`, `Deep · RAG rerank + retries`, `Agentic · tools, web & judge`) and a chat-levels explanation hint. |
| Progress while answering uses the compact **Spine Ladder** steps rather than the long narration/reasoning stream. | Full narration/reasoning stream (`ChatNarrationStream`), rewritten query and filters, reasoning toggle, and optional token/thread totals (`N tok · time`) and **InlineContextDisclosure** context details. |
| Answer text with Copy button. Ungrounded answers still carry a warning banner (`This answer isn't grounded in your documents...`). | Answer text plus the **DokTok** assistant avatar header. |
| Citations render as a **document bucket** (sources grouped for your question). If there are no citations but memories were recalled, a quiet `Answered from memory` note appears. Sources & Activity side panels are not shown. | **Memory sources strip**, **inline sources** row, **favorite-answer** selector, **Sources** button and **Activity** panel toggle on the right rail. |
| Simple composer (with voice/narration controls) and mobile Conversations sheet. | Full composer with options popover (reasoning detail options) and Deep dive shortcut (`⌘/Ctrl+Shift+Enter` when shown). Both modes support voice input (needs HTTPS or localhost in Chrome). |

#### Documents

Simple Documents keeps the filter bar inline, a simple column set and simple count line (`N of M documents`). Advanced Documents exposes full filter/sort controls, column visibility/sizing persistence (`documents-table-v2` vs `documents-table-simple` — separate column layouts per mode), and feature health badges.

When you select documents in **Simple** mode, a slim selection banner appears with **Unselect** and four buttons:

- **Tag** (bulk tag dialog)
- **Favorite** — toggles favorite for the selection: if every selected doc is already favorited it removes favorites, otherwise it adds favorites (e.g. `Favorited N documents` toast)
- **Delete** — browser confirm `Delete N document(s)? This cannot be undone.`
- **Download** — downloads the selected loaded documents

Plus selection-scope links: **Select all on this page**, **Select all N matching** (or a capped `First N matching selected` note), and a live progress counter during the operation (`Deleting: done/total…`). There are **no reprocess or reingest buttons in Simple bulk actions**.

In **Advanced** mode, the bulk toolbar adds:

- **Tags…**, **Reingest selected** (browser confirm warning that it clears current data and reprocesses originals) and a **Reprocess feature...** dropdown of feature groups and individual features (failing groups highlighted; reprocessing requires `editor` or `admin` role, with an inline hint when your role is `viewer`).
- On each failed document card, a **Reprocess** button (or **Re-upload** when the original source file is missing).
- Clicking **feature badges/groups** on document rows directly re-queues that feature/group for reprocessing (editor/admin only).

## 3. The Admin exception

Admin is deliberately **not** part of Simple/Advanced splitting:

- **Users**, **DRP** and **Model Stack** always render **one fixed layout**. Flipping the header Simple/Advanced switch while on an Admin page changes the stored mode for your other tabs, but does not change Admin screens.
- **DRP** is always mounted in `advanced` mode inside Admin, and its internal Simple/Advanced mode switch is hidden by CSS.
- On phones (≤640 px), Admin breaks out of the usual narrow centered content column: the outer main wrapper and Admin container span **100% width** with no side padding or max-width cap, and the **Users | DRP | Model Stack** pill bar becomes a three-equal-column grid. (Inner panels keep a modest ~10–12 px inset so text does not touch the glass.)
- The global header **Simple/Advanced** toggle itself is still visible in the header on Admin — it just governs non-Admin pages.

## 4. Look & feel rules (in user terms)

### Badges: small, square-cornered tags

- Status badges (like document processing status) use **near-square corners (2px radius)** and very small type on a soft tinted background — never large pill banners with heavy shadows:
  - **Green tint**: `active` / `normalizing` (healthy/working states)
  - **Red tint**: `failed`
  - **Amber/yellow tint**: `quarantined` (and warning/attention tags)
  - **Neutral gray**: default/unclassified badges
- Secondary tags (`default`/`override` on Model Stack tiles, `global` on Embedding/OCR) are small bordered tags with short words so you can tell inheritance apart at a glance.

### Progress: thin hairlines, numbers in the tooltip

- Progress bars are **pure thin lines**: a 1px track line with a **2px fill line** on top. **No text, numbers or icons sit inside the bar.**
- The bar's fill is clamped to **0–100%**. Hover or keyboard-focus a bar to read the exact numbers (stage summary or percentage) in its **tooltip** — the same numbers are exposed to screen readers via the accessible label (`role="progressbar"` with min/max/now values).
- Where a countdown is specified, bars drain full → empty (for example the right-to-left header edge treatment on Knowledge Graph Duplicates).
- The **header bottom edge progress line** appears **only** on **Knowledge Graph → Duplicates** (right-aligned, updating every second while a schedule is running). Overview never shows a header-top progress bar.

### Status dots: small colored circles with a text cue nearby

- **Backend connection dot** in the header: **green** = connected, **amber** = connecting, **red** = unreachable. On laptop the text label (`Backend connected` / `Connecting...` / `Backend unreachable`) sits beside it; on phone the label is hidden but remains the tooltip and screen-reader label.
- **Member status dots**: **green** = active, **amber** = invited, **gray/muted** = deactivated — always paired with `role · status` text on member tiles or in the member sheet.
- **Overview status dots**: green `All caught up` dot, accent processing dot, or amber/red warning dots on action-needed lines.

### Toasts: 5 seconds, Undo, pause on hover, one close button

The standard snackbar (`ActionToast`) is used for confirmations, bulk actions and undoable actions:

- **Placement:** bottom-center on laptop (`max-width` capped at 560 px or viewport minus 24 px). On phones it stretches between 12 px side margins above the bottom nav (and respects `safe-area-inset-bottom`), and shifts higher above Model Stack's bottom save bar when that bar is on screen.
- **Default auto-dismiss: 5 seconds** (5,000 ms). A **2 px colored drain bar** runs along its bottom edge from full width down to empty to show the remaining time (accent color by default, green on success toasts, red on danger toasts).
- **Pause on hover and focus:** hovering with the mouse or tabbing focus into the toast pauses both the countdown and the drain bar until you leave. It also pauses while its action button is running.
- **Undo and action labels:** when an action handler is attached, the action button defaults to **Undo** (or an explicit label such as **Retry**). While running it shows a busy label (`Undoing…` for Undo, `Retrying…` for Retry, or `Working…` otherwise) and is disabled against double clicks.
  - **Success:** the toast closes immediately.
  - **Failure:** the toast **stays open** so you can retry the action.
- **Close:** an `✕` button on the right (default accessible label `Dismiss notification`) dismisses immediately. Toasts are announced politely to screen readers (`role="status"`, `aria-live="polite"`). Non-positive durations disable auto-dismiss.

## 5. Themes: dark and light

- Use the sun/moon **Dark mode** switch in the header (a sliding switch with `role="switch"`). It toggles between **dark** and **light** and stores your explicit choice locally under `doktok-theme`.
- **Default behavior:** before first paint, an inline script sets the theme from a stored choice or your operating system's light/dark setting (`prefers-color-scheme`), falling back to **dark** (`#14171c`) if nothing is set.
- **Following the system:** until you click the switch yourself, DokTok NG follows live OS theme changes in real time. Once you make an explicit choice, that stored choice always wins over OS changes.
- Switching themes updates both the page theme tokens and the browser's title-bar/theme-color meta tag: **`#14171c` in dark mode** and **`#fbfbfc` in light mode**.
- Theme is **local to the browser profile** (intentionally shared across users on the same browser) and is **not** synced to the server. Light/dark tokens are applied consistently across laptop and phone layouts, including sheets and Admin panels.

## 6. Installable web app (PWA) and Back navigation

### What is already implemented

DokTok NG is an installable Progressive Web App (PWA) — no app-store download needed:

- **Manifest:** `/manifest.webmanifest` declares `name: "DokTok NG"`, `short_name: "DokTok"`, `id`/`start_url`/`scope` at `/`, **`display: "standalone"`**, dark `background_color` and `theme_color` (`#14171c`), SVG icon, 192px and 512px PNG icons, a **512px maskable icon** and an Apple touch icon.
- **App-icon shortcuts:** two manifest shortcuts appear when you long-press the installed icon on Android Chrome: **Search** (opens `/#/search`) and **History** (opens `/#/history`), landing directly inside the standalone app window. (iOS/iPadOS Safari does not surface manifest shortcuts; iPhone/iPad users open Search/History from the Overview tiles — documented in [`../operations/install-mobile-app.md`](../operations/install-mobile-app.md).)
- **Standalone window and safe areas:** launched from the installed home-screen/launcher icon, the app opens in its own window **without the browser address bar or tab bar**. For iPhone Safari it sets `apple-mobile-web-app-capable=yes` and `apple-mobile-web-app-status-bar-style=black-translucent` with `viewport-fit=cover`, and uses safe-area insets so headers and bottom toasts/bars clear the notch and home indicator.
- **Install button in the header? Not yet.** Chrome's own menu shows **Install app** when installability criteria are met (there is an optional, still-open item in issue #848 for a custom `beforeinstallprompt` header button — that button is **not** implemented). Install requires a **secure context**: **HTTPS with a certificate your device trusts** (or `localhost`), not plain LAN `http://192.168.x.x` or a certificate-warning bypass — otherwise browsers create a plain URL bookmark shortcut that opens inside a browser tab instead of standalone.

### What the service worker caches (and what it never caches)

A small app-shell **service worker** registers **only in production builds** (never during the Vite dev server, so development code is never served stale). It precaches `/`, the manifest and icons on install and cleans up old cache versions on activation:

- **Page navigations (`mode: navigate`): network-first.** Online loads go straight to the network and refresh the cached shell copy. Only if the network fails does it fall back to the cached app shell.
- **Hashed asset bundles (`/assets/...`): cache-first.** Because production asset filenames are content-hashed, they are served from cache first and cached on first fetch.
- **Never intercepted or cached by the service worker:**
  - All **API calls** (`/api/...`)
  - **`/health`** and **`/ready`** and its own worker script URL
  - **Non-GET requests** (POST/PUT/DELETE, etc.)
  - **Cross-origin requests** (such as calling an external API directly)

**What this means offline:** if you lose connection, a page refresh or reopening a deep link can still load the **app shell** from cache, but **your documents, chats and API data will not load offline** because API responses are deliberately never cached (they are tenant- and user-scoped, and bearer auth should not be bypassed by cached API payloads). Your last preferences stay readable locally, and preference writes are best-effort local-first.

### Back navigation (browser Back, Android system Back, iPhone swipe-back)

The app is hash-routed inside one page, and it manages its own **Back layer stack** on top of normal browser history — this is standard web history/popstate behavior that works in Chrome standalone windows, browser tabs and installed PWAs (there is no native Android bridge). Behavior as implemented today:

1. **Browser/hash history for screens:** moving between sections changes `#/...`, creating normal history entries, so **Back** and **Forward** step between sections you visited.
2. **Layers push history entries:** opening a tracked layer pushes a same-URL history entry tagged with a unique layer token. Tracked layers in the code are:
   - Document detail (`?doc=...`) and its full-screen document preview modal, plus document hover preview and the document tags editor
   - Admin Users sheets/dialogs (invite, member details, reset password, history, purge, deactivate, role guard, token revoke, revoke-sessions and own change-password modals share one Admin Users back layer), DRP closable dialogs and Model Stack sheets
   - Phone chat Conversations view and phone chat right-rail/source bottom sheet
   - Quick search palette

   Not every overlay uses a history entry: the phone **More** sheet is a native modal `<dialog>` that closes on Escape/cancel or outside tap (and closes on view change), and Overview's `Needs a decision` sheet closes on Escape or its close button without registering a back layer.
3. **Back closes only what is open on top (LIFO):** pressing hardware **Back**, browser **Back** or swipe-back fires `popstate`, which closes **only the layer(s) above the history entry you landed on**, in last-in-first-out order — instead of exiting the app or skipping past an open dialog. From the install guide's table:
   - Open document detail → Back returns to the screen underneath (Documents list, Favorites, KG, Overview…), keeping loaded pages and scroll position (no list refetch).
   - Open full-screen preview on top of document detail → Back closes the preview first, returning to document detail; another Back closes detail.
   - Open phone Conversations list or chat bottom sheet → Back closes the sheet/drawer and returns to the chat transcript.
4. **Close buttons share the same path:** closing the **topmost** back-layer via its UI close button calls `history.back()` when its history entry is on top, so UI buttons and hardware Back behave identically and do not leave dead entries behind. If you click a top-level tab link while a layer is open, `hashchange` releases open layers so you are not trapped in stale history.
5. **At the root with nothing open:** Back moves to the previous section in your hash history. When you are at the root entry (e.g. launched straight into standalone and opened no other screens), the OS closes or minimizes the standalone window — Back does not trap you in a blank screen.

## Related pages

- Admin walkthrough: [`users-and-model-stack.md`](users-and-model-stack.md)
- Install certificate and phone app guide: [`../operations/install-mobile-app.md`](../operations/install-mobile-app.md)
- Security and privacy runbook: [`../operations/security-runbook.md`](../operations/security-runbook.md)
