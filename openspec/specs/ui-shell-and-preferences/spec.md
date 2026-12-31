# UI Shell, Navigation and Preferences Specification

## Purpose

Defines DokTok NG's hash navigation, laptop and phone menus, Back behavior, Simple versus Advanced detail modes, per-principal preference sync, feedback and badge conventions, theme handling and installable web app behavior.

## Requirements

### Requirement: Hash routing, laptop tab bar and legacy redirects
Navigation MUST use real `#/<view>` links supporting deep links, new-tab modified clicks and back/forward. On viewports wider than 640px, the header tab list MUST show the nine tabs in order (`Overview`, `Documents`, `Chat`, `Knowledge Graph`, `Memory`, `Tags`, `Insights`, `Activity`, `Admin`). Unknown or empty hashes SHALL show Overview. Legacy hashes MUST redirect in place preserving query strings, including `#/settings` to `#/admin/model-stack`.

#### Scenario: Deep link and modified click use hash URLs
- **GIVEN** a laptop viewport wider than 640px
- **WHEN** a user plain-clicks `Chat` or middle-clicks `Tags`
- **THEN** plain click navigates in-page to `#/chat` and middle click opens `#/tags` in a new browser context rather than being blocked

#### Scenario: Legacy hashes normalize without extra history entry
- **WHEN** the URL opens at `#/settings` or `#/insights/graph` (or another legacy `#/insights/*` sub-route)
- **THEN** each is replaced via history replacement with its mapped top-level target (`#/tags`, `#/graph`, `#/graph/duplicates`, `#/graph/family`, `#/memory` for Insights sub-routes) without adding a history entry

#### Scenario: Unknown hash falls back and non-menu views resolve
- **WHEN** the hash is empty or unrecognized, or is `#/favorites`, `#/history` or `#/search`
- **THEN** empty or unknown hashes render Overview while favorites, history and search render their dedicated views

#### Scenario: Off-tab chat completion sets and clears unread dot
- **GIVEN** a Chat answer streaming while the user switches to Documents (Chat stays mounted hidden)
- **WHEN** the answer finishes off-tab and the user later clicks Chat
- **THEN** the Chat tab and phone bottom item show a new-answer dot until Chat is opened, at which point it clears

### Requirement: Back-layer history for overlays and document detail
Opening an overlay (document detail, preview modal, admin/model sheets, quick search or mobile sheets) MUST push a tagged same-URL history entry. Browser, swipe or hardware Back SHALL close layers above the landed entry in last-in-first-out order. UI close of the top layer SHALL use history back; tab hash changes MUST release layers cleanly. Closing document detail SHALL restore prior list scroll.

#### Scenario: Hardware or browser Back closes stacked layers LIFO
- **GIVEN** a document detail and then a full-screen preview opened above it
- **WHEN** Back is triggered twice
- **THEN** the first Back closes only the preview and the second closes only the document detail, returning to the underlying screen without leaving the app

#### Scenario: Tab link click releases open layer cleanly
- **GIVEN** a dialog or document detail layer open in browser history
- **WHEN** the user clicks another top-level section link
- **THEN** the layer closes without re-pushing stale history entries that trap Back

#### Scenario: Document detail close restores list scroll
- **GIVEN** a scrolled document list where a row is opened into document detail via a `doc` query parameter (list stays mounted)
- **WHEN** the detail is closed
- **THEN** the underlying list returns to its saved scroll offset with its loaded filters and pages preserved

#### Scenario: Hardware or browser Back closes stacked layers LIFO
- **GIVEN** a document detail and then a full-screen preview opened above it
- **WHEN** Back is triggered twice
- **THEN** the first Back closes only the preview and the second closes only the document detail, returning to the underlying screen without leaving the app

#### Scenario: Tab link click releases open layer cleanly
- **GIVEN** a dialog or document detail layer open in browser history
- **WHEN** the user clicks another top-level section link
- **THEN** the layer closes without re-pushing stale history entries that trap Back

### Requirement: Phone bottom navigation, More sheet and graph contextual bar
At phone width (≤640px) the bottom bar MUST replace the header tabs with Overview, Documents, Chat and `More`. `More` opens a modal listing in order: Favorites, Tags, Knowledge Graph, Memory, Insights, Activity, Admin, closing on item selection, Escape or outside click and returning focus to `More`. On phone Knowledge Graph without an open document, a contextual bar MUST replace it with Back, Graph, Duplicates and Family.

#### Scenario: More sheet opens, highlights current section and closes outside
- **GIVEN** a phone-width viewport on the Tags section (listed inside More)
- **WHEN** the user opens `More`, taps outside the sheet, and later selects Activity inside it
- **THEN** `More` is highlighted while Tags is current, outside tap closes the sheet and focuses the More button, and selecting Activity navigates to `#/activity` and closes the sheet

#### Scenario: Knowledge Graph contextual bar Back target
- **GIVEN** the user navigated to Knowledge Graph from Overview on phone and later to Duplicates
- **WHEN** the contextual bottom bar renders and `Back` is clicked
- **THEN** items are `Back`, `Graph` (`#/graph`), `Duplicates` (`#/graph/duplicates`) and `Family` (`#/graph/family`), and Back returns to Overview (or Overview if graph was entered directly)

### Requirement: Header controls, Favorites link and quick search palette
The header MUST always show the title `DokTok NG`, a backend status dot (polled every 10s), the Simple/Advanced control and Dark mode switch, plus a Favorites star link on widths above 640px. A quick search palette MUST toggle on Cmd/Ctrl+K, and on `/` only outside text inputs and when no modal dialog is open. The palette MUST search documents, show recent own searches and include `Go to Search` and `Go to History` navigation options.

#### Scenario: Header shortcuts by viewport
- **GIVEN** a laptop viewport then a phone viewport at 640px
- **WHEN** the header renders
- **THEN** Favorites star link is present on laptop and hidden on phone, while status dot, mode toggle and theme switch stay visible

#### Scenario: Quick palette shortcut respects modal and input guards
- **WHEN** the user presses `/` while focused in a text input or while a modal dialog is open, or presses Cmd/Ctrl+K
- **THEN** `/` does not open the palette in either guarded case, and Cmd/Ctrl+K toggles the palette regardless

#### Scenario: Quick palette navigates to Search or History
- **GIVEN** the quick search palette open
- **WHEN** the user picks `Go to Search` or `Go to History`
- **THEN** navigation opens `#/search` or `#/history` inside the current window

### Requirement: Global Simple and Advanced detail toggle
A header segmented group with accessible label `UI detail level` MUST offer `Simple` and `Advanced` buttons with pressed state on the active one, defaulting to `Simple` when unset. Changing mode MUST update immediately, persist in browser storage under a shared visual key (not user-namespaced) and be mirrored to server preferences once preference sync is enabled. Admin pages are exempt and keep their single fixed layout.

#### Scenario: Default Simple persists explicit choice
- **GIVEN** no stored UI mode in the browser
- **WHEN** the app loads and the user clicks `Advanced` then reloads
- **THEN** the initial mode is `simple`, the click updates active state immediately and `Advanced` remains active after reload

#### Scenario: Admin layout ignores global mode
- **WHEN** the user switches Simple or Advanced while on an Admin page
- **THEN** the Admin Users, DRP and Model Stack layouts do not change to a Simple variant

### Requirement: Simple versus Advanced daily views
Simple MUST keep primary daily controls only: Overview shows hero document count, conditional warning line, quiet status line, four quick tiles (Search, Chat, Favorites, History) and Upload/Scan buttons; Chat hides level selector and token metrics; Documents bulk actions offer Tag, Favorite, Delete and Download. Advanced MUST add Chat levels (Quick, Deep, Agentic), reasoning/metrics/source panels, and document Reingest and feature Reprocess controls.

#### Scenario: Simple Overview tiles and attention link
- **GIVEN** Simple mode Overview with failed or pending-attention documents
- **WHEN** the overview renders and the user clicks the warning line
- **THEN** the quick tiles are Search, Chat, Favorites and History, the status line reads `All caught up` when idle, and the warning opens Documents pre-filtered to the failing/attention items

#### Scenario: Chat answer presentation by mode
- **GIVEN** a completed chat answer with citations, memory recall and usage metrics
- **WHEN** Simple and then Advanced modes are compared
- **THEN** Simple shows compact step progress and a document citation bucket (or `Answered from memory` note when only memory was used) without token metrics, while Advanced shows reasoning/narration stream, inline sources, memory strip, token/time usage, level selector and Activity panel toggle

#### Scenario: Documents bulk actions by mode
- **GIVEN** selected documents in Documents and a failed document
- **WHEN** bulk bars are compared in Simple and Advanced
- **THEN** Simple offers Tag, Favorite, Delete and Download plus select-all-page/matching; Advanced adds Tags…, confirmed `Reingest selected` and a `Reprocess feature...` selector, and failed cards show `Reprocess` (or `Re-upload` when source is missing) only in Advanced, with editor/admin role required for reprocessing

### Requirement: Principal-scoped server preferences and write limits
Server preferences MUST be scoped by tenant and principal: user ID for named users/user-bound tokens, a per-token bucket for user-less stored tokens, or tenant ID for static tokens. Any role (even viewer) MAY merge-write only its own bucket. The API MUST reject with 400: over 50 keys per PUT, over 300 total keys, keys outside 1–120 chars, `__` prefix, values over 64 KB, batches over 256 KB, or nesting deeper than 8.

#### Scenario: Isolation between users and machine tokens
- **GIVEN** user A, user B in the same tenant and two user-less API tokens
- **WHEN** each writes a preference under the same key name and reads it back
- **THEN** each principal reads only its own value and two machine tokens never share a bucket

#### Scenario: Reserved keys and oversized writes rejected
- **WHEN** a write includes a key starting with `__`, a 121-character key, a value larger than 64 KB, 51 keys at once, or would exceed 300 total keys
- **THEN** the PUT returns HTTP 400 without partially storing the batch, and reads omit any stored reserved-prefixed keys

#### Scenario: Partial merge and delete semantics
- **GIVEN** a bucket containing keys `a` and `b`
- **WHEN** the caller PUTs only `{"a": "new"}` and later DELETEs `b`
- **THEN** PUT leaves `b` unchanged and returns the full stored map, and DELETE removes `b` returning 204 idempotently

### Requirement: Preference hydration, batching and failure safety
Startup MUST load server preferences (4s timeout race) before enabling write-through, skipping locally pending or in-flight keys. Sync MUST turn on only after a successful hydration; failure or timeout MUST leave push sync off so local defaults never overwrite server values. Once enabled, writes cache locally immediately, batch one PUT after 500ms idle, re-queue failed batches, and flush serialized writes on page/tab hide.

#### Scenario: Unhydrated writes never push to server
- **GIVEN** a preference written locally before server hydration finishes
- **WHEN** hydration is still pending, fails or times out
- **THEN** no preference PUT is sent to the server for it and failed/timed-out hydration leaves server sync off for that session

#### Scenario: Rapid edits batch and failed PUT retries
- **GIVEN** successful hydration with write sync enabled
- **WHEN** three preference changes occur within 500ms, or a PUT fails and a later change triggers retry
- **THEN** the rapid edits are sent in one batched PUT, and a failed PUT keeps its keys queued so the next flush retries them

#### Scenario: Pending keys are not clobbered by hydration response
- **GIVEN** a local edit already pending for key `k` before server preferences return with an older value for `k`
- **WHEN** hydration applies server values into browser cache
- **THEN** the pending local value for `k` is preserved rather than overwritten

### Requirement: Principal-namespaced browser storage and tab-scoped sessions
Personal browser keys (chat drafts, last thread, favorite buckets) MUST be namespaced by encoded tenant ID and principal ID. Session tokens MUST stay in memory and tab-scoped storage (surviving reload, gone on tab close, never persistent storage or cookies). Switching users/tenants or logout MUST clear tab-local drafts; refreshing the same user's token MUST keep them.

#### Scenario: Account switch and logout clear drafts only
- **GIVEN** user A has unsent drafts in tab storage under A's scoped key
- **WHEN** A's session is replaced by user B's session and then by a fresh session for user A
- **THEN** switching A→B clears A's drafts (and legacy unscoped draft keys), whereas refreshing the same user's token without identity change preserves drafts

#### Scenario: Two tenants with colliding user IDs do not share keys
- **WHEN** scoped keys are built for the same base key and user ID across two different tenants
- **THEN** the resulting storage keys differ

#### Scenario: Session expiry clears token and returns to login
- **GIVEN** password login is required and an active session token stored in tab storage
- **WHEN** an API request returns HTTP 401
- **THEN** the session is cleared and the login screen is shown (when login is disabled or unreachable the app runs in token-free/proxy mode without forcing login)

### Requirement: Standard action toast with timed Undo
Action toasts MUST be bottom-positioned polite status regions (inset 12px on phones above the bottom bar, raised above Model Stack's save bar) with message, optional detail, close button and optional action button. Auto-dismiss SHALL default to 5000ms with a 2px bottom drain bar and pause on hover, focus or busy action. Action click MUST disable the button, close on success and stay open on failure.

#### Scenario: Five-second auto-dismiss with drain and pause
- **GIVEN** an action toast opened with default settings
- **WHEN** it is left untouched, or hovered for 3 seconds and then left idle
- **THEN** untouched it dismisses after about 5s as its drain bar shrinks to zero width; hovering pauses both timer and drain until pointer/focus leaves

#### Scenario: Undo default label and failure retry behavior
- **GIVEN** a toast configured with an action handler and no explicit action label
- **WHEN** the toast renders, the action fails once, then succeeds on retry
- **THEN** the button defaults to `Undo` (showing `Undoing…` while busy), a failed action keeps the toast open for retry, and a successful retry closes it immediately; the close button dismisses at once

### Requirement: Hairline progress indicator rules
Determinate progress indicators MUST be pure thin hairlines (a 1px track line with a 2px fill bar) with no text, icons or numbers drawn inside the bar. Fill width MUST be clamped between 0% and 100%, and the rounded percentage MUST be exposed via progressbar accessibility attributes while the exact human-readable numbers appear only in hover/focus tooltips and the accessible label. Header-edge progress SHALL appear only on Knowledge Graph Duplicates, never on Overview.

#### Scenario: Progress value clamped and numbers in tooltip only
- **GIVEN** a hairline progress indicator receiving a fraction above 1 (or below 0) and a detailed tooltip string
- **WHEN** it renders
- **THEN** fill width is capped at 100% (or 0%), accessible value stays within 0–100, and the exact figures appear in tooltip and accessible label rather than visible bar text

#### Scenario: Header edge progress placement
- **WHEN** the user views Knowledge Graph Duplicates versus Overview
- **THEN** the header bottom hairline progress renders on Duplicates (right-aligned) and is absent on Overview

### Requirement: Tag badges and dot status indicators
Status and tag badges MUST use compact rectangular styling with square-like 2px corners and small text, tinted by meaning (green for active/normalizing, red for failed, amber for quarantined, neutral gray default). Status indicators SHALL be small colored dots paired with accessible labels or tooltips (and adjacent text labels in lists) rather than large badges, using green/amber/red for connection states and green/amber/muted for member active/invited/deactivated states.

#### Scenario: Document status badge tint classes
- **GIVEN** documents with active, failed and quarantined processing status
- **WHEN** their compact status badges render
- **THEN** active uses the green status treatment, failed red and quarantined amber on a near-square tag shape

#### Scenario: Connection dot communicates state by color and label
- **WHEN** backend health checks report reachable, initial connecting, or unreachable states
- **THEN** the header dot shows green, amber or red respectively with accessible label and tooltip `Backend connected`, `Connecting...` or `Backend unreachable`

### Requirement: Light and dark theme persistence and browser color sync
The header `Dark mode` switch MUST toggle dark/light themes, updating the root theme attribute and theme-color meta (`#14171c` dark, `#fbfbfc` light). Theme SHALL apply before first paint from stored choice or system scheme (dark fallback). It MUST follow live system scheme changes until an explicit choice is stored (which then wins) and MUST be browser-local, not server-synced.

#### Scenario: System theme followed until explicit override
- **GIVEN** no stored theme key
- **WHEN** the OS color scheme switches to light and the user then toggles Dark mode manually and changes OS scheme again
- **THEN** the OS switch applies light initially, the manual toggle persists the user's choice and later OS changes are ignored

#### Scenario: Theme color meta matches selected theme
- **WHEN** the user switches between dark and light
- **THEN** the document theme attribute and `theme-color` meta update to dark `#14171c` or light `#fbfbfc` respectively

### Requirement: Installable web app manifest and app-shell service worker
The web app manifest MUST declare name `DokTok NG`, short name `DokTok`, `display: standalone`, start/scope `/`, theme/background `#14171c`, SVG, 192px, 512px and maskable icons, and `Search` (`/#/search`) and `History` (`/#/history`) shortcuts. A production-only service worker MUST precache the shell, never intercept non-GET, cross-origin, API, health or worker-script requests, serve navigations network-first with cached offline fallback, and cache hashed assets cache-first.

#### Scenario: Standalone launch and app-icon shortcuts
- **GIVEN** the site installed from a trusted HTTPS origin and launched from its home-screen/launcher icon
- **WHEN** it starts via `start_url` or a long-press shortcut for Search or History
- **THEN** it opens in a standalone window without browser tab/address bars and lands on `/`, `/#/search` or `/#/history` inside that app window

#### Scenario: Service worker never caches API or auth traffic
- **GIVEN** an active service worker controlling the app scope
- **WHEN** the client makes GET `/api/v1/documents`, POST requests or cross-origin requests, or navigates offline
- **THEN** API and non-GET requests bypass the cache entirely to the network (offline API calls are not answered from cache), while offline page navigation serves the cached app shell

#### Scenario: Service worker stays out of development
- **WHEN** the app runs under the development server or browser lacks service worker support
- **THEN** no service worker registration is attempted (registration failures are ignored without breaking startup)
