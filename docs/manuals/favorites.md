# Favorites — User Manual

Favorites is your personal collection on the **Favorites page** (`#/favorites`). It holds **two kinds of things**, shown together on one page:

1. **Individually favorited documents** — single documents you starred (independent of any chat).
2. **Chat answer / document buckets** — groups of source documents saved from a chat answer, with a name, an optional description (by default your chat answer text), and a **Good** rating flag.

Individual document stars are shared by Documents tiles, Document view, and the Favorites page through one server-side per-user store. Chat buckets live in your personal UI preferences (browser cache plus server sync), separate from document stars. Neither kind is shared with other users in your tenant, and removing either kind from Favorites never deletes a document.

OpenSpec contract: [Favorites specification](../../openspec/specs/favorites/spec.md). Related reading: [Documents and Search manual](documents-and-search.md) (selection banner and tiles) and [Chat and Voice manual](chat-and-voice.md) (document buckets and Good/Not good ratings in chat).

---

## 1. Opening Favorites

- **Laptop:** click the **star icon** on the right side of the top header (tooltip and screen-reader name **Favorites**), next to the backend status dot. It fills in while Favorites is open.
- **Phone:** tap **More** in the bottom navigation and choose **Favorites** — it is the **first** item in the More sheet.
- **Direct link / bookmark:** `#/favorites`.
- Overview also has a shortcut tile wired to open Favorites.

### Permissions by role

- **Viewers and editors/admins** can open Favorites and read document favorites.
- **Document star writes** (starring, unstarring, bulk favorite) require **editor** role or higher on the server. If a viewer clicks a document star, the server rejects it with **403**: Document view rolls the star back and shows an error; Favorites restores the removed card on a failed unfavorite. Star buttons are not hidden from viewers in the current UI.
- **Chat bucket favorites** are stored as your own UI preferences, which **every authenticated user — including a viewer — may read and write for their own account**. Viewers can therefore save and manage chat bucket favorites normally.

---

## 2. Individual document favorites: where to star

Since the document-favorites unification (#1371), **all** document stars below use the **same server-side per-principal favorite store**. Starring in one place updates the others — there is no separate "chat document favorite" for single documents anymore.

### Star on a document tile (phone and laptop)

In **Documents** (`#/documents`) **Thumbnails** view:

- **Laptop:** each tile has a star button overlaid on its thumbnail (`Add <title> to favorites` / `Remove <title> from favorites`). Filled star = starred; outline = unstarred. Clicking it toggles the favorite on the server and shows a **5-second toast with Undo** (`Added to favorites` or `Removed from favorites`).
- **Phone:** each tile has a **square star button** at the bottom-left of the thumbnail (tooltip **Favorite**). Same toggle and same 5-second Undo toast.
- **List view:** starred documents show a small filled **★** marker next to their title. In list view, change a star by clicking a tile star in Thumbnails, opening the document, or using bulk Favorite.

### Bulk **Favorite** in the Documents selection bar

The **Favorite** bulk button sits in the **Simple-mode selection banner** (tick documents in Simple Documents view; Advanced has its own bulk toolbar for tags, reprocessing, reingest, and delete, not the Favorite bulk button):

1. Select documents with their checkboxes. The banner shows `N selected`, **Unselect**, and action buttons **Tag · Favorite · Delete · Download** plus **Select all on this page** / **Select all N matching**.
2. Click **Favorite**:
   - If **not all** selected documents are starred → **all** selected documents become starred.
   - If **all** selected documents are already starred → **all** of them are **unstarred** (this is how you bulk-remove).
3. While running, the banner label shows progress (`Adding favorites: x/y…` or `Removing favorites: x/y…`); internally selections are sent in batches of up to **500** documents.
4. A **5-second toast with Undo** appears (`Favorited N document(s)` or `Removed favorite from N document(s)`). Clicking **Undo** restores each document's **previous** state — so a mixed selection goes back to the exact documents that were starred before. If the server write fails, a `Favorite update failed: ...` notice is shown and the displayed favorites are not falsely updated.

### Star in Document view

When a document is open (Document view):

- The header has a star button showing **☆** when unstarred and **★** when starred, with tooltip/label **Add to Favorites** or **Remove from Favorites**.
- Clicking it updates the star **immediately** (and the shared browser favorite-id cache right away so tiles and Favorites subscribers hear about it) and saves to the server.
- If the server write fails, **both** the star and the local cache revert to the previous state and an error message is shown. A sequence counter prevents a slow initial star fetch from overwriting a click you already made.

### How sync and caching work for document stars

- The server is the source of truth, scoped to your **principal** (your named user id, including tokens bound to your user; a specific standalone API token without a user gets its own `token:<id>` principal; static operator callers fall back to the tenant principal). Favorites also cascade-delete automatically if a document is deleted from the library.
- Favorite ids are ordered **most recently favorited first** (ties broken by document id).
- A small in-browser cache of your favorite ids lasts **15 seconds**, is keyed by current tenant and user session, and resets immediately if you switch account. Simultaneous requests share one in-flight fetch, and responses arriving after you switched account are ignored.
- Open views subscribe to change events: Favorites reloads its Documents grid after star changes made in the same tab session. Across two different devices or browsers, stars match on the **server** and appear when a view loads or refetches its favorites (there is no live websocket push to already-open tabs).

---

## 3. What appears on the Favorites page

The page header reads **Favorites** with a total count (`N favorite` / `N favorites`), followed by a toolbar:

- **Filter favorites…** search box: filters the **Documents** cards by **title or original filename**, and filters chat **buckets** by **bucket title or any contained document's title**.
- **Sort favorites** dropdown: **Newest first** (default), **Name A–Z**, **Most documents**. This ordering applies to **chat buckets**; the Documents grid stays in server order (most recently starred first).
- **Expand all / Collapse all** link (shown in **Advanced** mode when at least one bucket exists): expands or collapses all bucket rows in the feed.

### Section 1 — Documents (individually starred documents)

Shown whenever at least one starred document matches the filter:

- A grid of cards, each with:
  - thumbnail (click to open the document),
  - a **filled star button** on the thumbnail (`Remove <title> from favorites`, tooltip *Remove from favorites*),
  - caption button with title and original filename (when different from title) — click to open the document.
- **Removal + 5-second Undo:**
  1. Click the filled star. The card disappears **immediately** and DokTok saves the unfavorite on the server.
  2. When the server confirms, a toast appears for **5 seconds**: `Removed <title> from favorites` with **Undo**.
  3. Click **Undo** within those 5 seconds to star it on the server again. (The shared favorite cache updates and notifies Favorites to reload; reopen or refresh if a network error interrupted the refetch.)
  4. If **removal itself fails**, the previous card list is restored, favorites refetch, and an error toast `Could not remove favorite: ...` appears.
- The Favorites page loads up to the **500 most recently favorited documents** for this grid (`limit=500`). If you have starred more than 500, the newest 500 are shown here (document list stars and ids endpoint cover all of them).
- If favorite documents fail to load with nothing loaded, an inline alert shows `Could not load favorite documents: ...` and a **Retry** link that fetches them again.

### Section 2 — Chat bucket favorites

**Laptop layout — master-detail split:**

- Left column (`Favorites (N)`): clickable bucket rows with an outline star icon, bucket title, and in Advanced a subtitle like `3 docs` (plus `· Good` when rated Good); in Simple the right side shows just the document count number. Selecting a row shows its details on the right.
- Right detail pane:
  - Title (or inline rename form), `N documents · <age>` (`just now`, `Nh ago`, `yesterday`, `Nd ago`).
  - **Thumbnails / List** view switch (**available in both Simple and Advanced**) and pencil **Rename favorite** button (both modes).
  - Actions by mode:
    - **Simple:** `Remove favorite` link (and the description editor below).
    - **Advanced:** **Mark Good** / **Good ✓** toggle, **+ Add docs** button, and **Remove favorite** link.
  - **Description block:** if empty, `+ Add description`; if present, text with **Edit description** and (for long text) **Show full answer / Show less** (clamped after ~140 characters here).
  - **Bucket documents:** shown as **Thumbnails** (2-column-style grid of thumbnails with filename captions) or **List** rows with **Open** links.
    - In **Advanced**, each item has an **×** remove-from-bucket button.
    - In **Simple**, per-item remove buttons are hidden — you can open documents, but removing individual items from a bucket is an Advanced action.

**Phone layout — collapsible feed:**

- Buckets are grouped under **Today**, **Yesterday**, **This week**, and **Earlier** headings with a count badge per group. (Grouping uses creation age: Today <20 hours, Yesterday <48 hours, This week <7 days, Earlier beyond that.)
- Each collapsed row has a chevron expand button, bucket title (click to expand/collapse), document count, and a **filled star** button (`Remove <title> from Favorites`) to unstar the bucket right away.
- Expanding a row shows:
  - an inline rename form when renaming,
  - the **description block** (`+ Add description` / **Edit description**, Show full answer clamp threshold ~200 characters),
  - a 2-column thumbnail grid (**Open** only, no per-document remove buttons here in either mode),
  - **Open full view** and **Rename** links.
- **Full bucket view** (`Open full view`):
  - `‹ Favorites` back button, title (or rename form) and `N documents · <age>` meta line, and a **filled star** button.
  - **Favorite description** block (clamped at ~200 characters), bucket documents (with per-item remove buttons in **Advanced**, without in Simple), bottom **Rename** and **Remove from Favorites** links.

**Empty state:**

`No favorites to show` (with a hint explaining how to star a document or save a chat bucket) appears only when **both** the filtered bucket list and the filtered document cards are empty **and** document favorites are finished loading without an error. If you only have document stars and zero buckets, just the Documents grid shows without an empty-buckets placeholder. If a bucket references a document that no longer exists or failed to load, its row still counts the id and falls back to showing the document id/filename caption.

### Removing a chat bucket and 5-second Undo

You can remove a bucket from any of these places:

- Laptop detail: **Remove favorite** (or phone full-page **Remove from Favorites** / star).
- Phone feed row: **filled star**.
- In chat: **Unstar** link on a saved Document Bucket (Simple) or saved favorite bar (Advanced).

In **Favorites**, removing immediately takes the bucket out of the list and shows a **5-second toast with Undo** (`Removed “<title>” from Favorites`). Clicking **Undo** puts back the **exact saved snapshot at its original position**, including creation time, title, description, Good flag, and exact document list. Removing a bucket **does not** unstar individual documents or delete documents.

(Unstarring from the **chat** page also shows a 5-second Undo; Undo there re-saves the bucket's title, kept ids, and description, with a fresh creation timestamp.)

### Simple vs Advanced cheat sheet for chat buckets in Favorites

| Feature | Simple | Advanced |
| --- | --- | --- |
| Filter and bucket sort (Newest / Name A–Z / Most documents) | Yes | Yes |
| Laptop **Thumbnails / List** view switch and **Rename** pencil | Yes | Yes |
| Add/edit **description** and Show full answer | Yes | Yes |
| Remove whole bucket (5s Undo) and Undo doc unfavorite (5s) | Yes | Yes |
| Expand all / Collapse all | No | Yes |
| **Mark Good / Good ✓** toggle on laptop detail (and `Good` subtitle) | Hidden | Yes |
| **+ Add docs** to a bucket | No | Yes |
| Remove individual document **from a bucket** (`×`) | Hidden (laptop & full page) | Yes on laptop detail & full bucket view (not phone feed rows) |

---

## 4. Saving and editing chat answer buckets

### Saving from Simple chat — Document Bucket

For a completed Simple chat answer with source documents, a **Document Bucket** card appears under the answer:

- Tabs **Relevant (N)** (default when citations exist) and **All sources (M)**, plus **List / Thumbnails** view toggle (remembered locally) and **Good / Not good** buttons.
- Open **All sources** to tick the documents to keep (`Tick sources to include`, **Reset to relevant** restores the relevant/cited subset). Already-saved favorite documents show a small **★** badge on cards.
- Bottom favorite bar:
  - **Favorite name** text input — pre-filled from a cleaned version of your question (or your saved title if this bucket is already a favorite).
  - **Save favorite (N)** button — becomes **Update favorite (N)** once saved; **disabled when N = 0** selected sources. Status text next to it shows either `selected of total sources selected` or `★ In Favorites (saved of total)`.
  - **Description / Hide description** toggle — reveals a 3-row textarea pre-filled with the saved description or the plain answer text.
  - **Unstar** link — shown once the bucket is saved.

What gets saved by default before you customize it:

- **Kept documents:** your previously saved kept ids if already saved; otherwise **explicitly cited** sources (either citation `cited` flag or `[n]` citation marker present in the answer text). If no sources are explicitly cited, the **top 3** source rows by relevance order (or all of them if fewer than 3 exist).
- **Name:** a deterministic short topic label built from the question (no LLM call). It strips polite question openings in English, German, and Romanian (`can you tell me`, `please`, `kannst du mir sagen`, etc.), cuts trailing `and what...` / `oder wie...` clauses, normalizes phrases like `became a German citizen` → `German citizenship`, removes punctuation and leading interrogative/filler words (`when`, `where`, `the`, `der`, etc.), keeps up to **7 words**, and trims to **56 characters** plus `…` on a word boundary when longer. If nothing meaningful remains it uses `Saved answer documents`. A blank name typed at save time falls back to the bucket's key.
- **Description:** the **full answer text** with markdown bold markers (`**`) removed and surrounding whitespace trimmed (in Simple Document Bucket it falls back to the best source snippet if answer text is empty).

Clicking **Save favorite / Update favorite** shows a **5-second Undo toast**:

- First save: `Saved to Favorites (N of M sources)` — **Undo** removes the new bucket.
- Update: `Updated “<name>” (N sources)` — **Undo** restores the previous title, kept document ids, and description.

### Saving from Advanced chat — inline Favorite selector

Advanced chat shows **Inline sources** and, when an answer has citation sources, a **`☆ Favorite`** link button with caption *Pick sources, name & answer* (or the saved summary bar if already saved).

1. Click **☆ Favorite** to open the selector:
   - Top bar: `N of M kept for Favorite` and quick picks **Select: Cited (C)**, **Default** (shown when cited sources exist), **All**, **None**.
     - **Cited** selects just cited documents.
     - **Default** (when citations exist) selects the default keep set (cited documents).
     - Initial selection on open is already the default keep set (cited documents, or top 3 when none cited), or the saved bucket's current kept ids when editing an existing favorite.
   - **Name** input (`Favorite bucket name`), pre-filled from saved title or cleaned question.
   - **Description = full answer saved automatically** with **Preview / edit** / **Hide preview** toggle and a 4-row `Favorite description (answer)` textarea.
   - Bottom buttons: **Cancel** and **★ Save favorite (N)** (disabled when `N = 0`). Each source row has a checkbox, thumbnail, title, match % if known, and a `cited` or `context` chip.
2. After saving, the bar collapses to `★ <title> · N of M sources` with:
   - **Answer / Hide answer** — toggles showing the saved answer description inline.
   - **Edit** — reopens the selector pre-filled with saved title, description (or current answer text), and kept ids.
   - **Unstar** — removes the bucket and offers 5-second Undo.
3. Save and Update both show the same **5-second Undo toast** behavior as Simple chat.

### Why re-saving sometimes updates the same bucket

A bucket's key is derived from **all** its full source-document ids sorted (not just the kept subset). That means:

- Re-saving the same chat answer with a different kept subset **updates the existing bucket in place** — it preserves its **creation date** and **Good** rating and replaces its kept ids, name, and description.
- Saving two answers that have the **exact same full source-document set** also targets the same bucket key.
- Separate buckets with **different** full source sets coexist independently. Inside `chatBucketPrefs`, adding documents by picker later changes only `docIds` (the key itself does not change until a fresh save/upsert by that new key — see below for key stability). Adding via **+ Add docs** in Favorites keeps the existing bucket key unchanged.

### Good and Not good ratings

- **Good** and **Not good** in chat's Document Bucket are **mutually exclusive** ratings for that bucket key, stored in your personal bucket preferences.
- Marking **Not good** is about memory hygiene: it suppresses background auto-learning for that question-and-answer pair, removes memories already learned or explicitly saved from that turn, and offers a 5-second Undo toast that restores them (see [Chat and Voice manual](chat-and-voice.md)).
- The **Good** flag is carried onto the favorite bucket record when saved and displayed on the Favorites bucket. In Favorites you can toggle **Mark Good / Good ✓** in the **laptop Advanced** detail pane.

### Editing titles and descriptions in Favorites

- **Rename:**
  - Click pencil (`Rename favorite`) on laptop detail, or **Rename** link on phone/full view.
  - Edit the `Favorite name` input and click **Save** or **Cancel** (or submit with Enter).
  - Names are trimmed on save. A **blank/whitespace-only rename is ignored**, keeping the old title. Renaming is **not** given its own Undo toast, so cancel before saving if unsure.
- **Description:**
  - Click **+ Add description** or **Edit description**.
  - Edit the `Favorite description` textarea (4 rows) and click **Save** or **Cancel**.
  - Saved text is trimmed; saving blank **clears** the description so `+ Add description` appears again. Descriptions sync with the bucket preferences.
- **Add docs** (`+ Add docs` in laptop Advanced detail):
  - Opens dialog `Add documents to “<title>”` with search field `Search documents by title or filename…` (auto-focused; 250 ms debounce) and **✕ Close** (or **Escape** or clicking the backdrop).
  - Lists **active** documents, **24 per page**, newest created first, with **Load more**.
  - Each card shows thumbnail, filename, and state: `In bucket` (already in bucket — button disabled), `✓ Selected`, or `Select`.
  - **Add selected (N)** is disabled at 0. Clicking adds only non-duplicate ids, closes the dialog, and shows a **5-second toast**: `Added N document(s) to “<title>”` with **Undo** that removes **only the newly added ids** (leaving anything else added meanwhile untouched).
- **Remove a document from inside a bucket** (`×` in Advanced):
  - Toast for **5 seconds**: `Removed document from “<title>”` with **Undo**, which restores the bucket's prior full document list.
  - Removing from a bucket never changes the document's individual star and never deletes the document.

---

## 5. Per-user separation and sync across devices

### Two storage mechanisms, two sync speeds

| | Individual document stars | Chat bucket favorites |
| --- | --- | --- |
| Where they live on the server | Dedicated per-principal document-favorite rows (`user_document_favorites`), shared with document list responses | One JSON value in your per-principal **UI preferences** store (`user_preferences`) under your principal-scoped v3 key |
| Principal key | Named user id (incl. user-bound tokens); `token:<token_id>` for standalone non-user API tokens; tenant id only for static operator callers | Exact same principal rule (`preference_subject` matches `memory_principal`) |
| Browser cache | Shared in-memory favorite-id set (15 s TTL) + `localStorage` never holds the authoritative star set | `localStorage` under `doktok.favorites.v3.<tenant>.<user>` (URL-encoded parts), read synchronously on render |
| How fast another device sees it | Immediately on next fetch/load of favorites, ids, document pages, or Favorites page | On page/app startup hydration and whenever **Favorites** opens (explicit flush-then-pull), plus cross-tab browser storage events on the same browser |
| Local-first behavior | Server write first (with optimistic UI + rollback on Document view and Favorites) | Local-first: browser cache updates synchronously, server PUT is batched after 500 ms idle or forced |

### What "per user" means on a shared browser

- Both kinds of favorites are scoped by **tenant id + principal id**. Two named users on the **same laptop browser profile** get different local storage keys, different preference subjects on the server, and different favorite rows — neither sees or overwrites the other's favorites or Good/Not good ratings.
- Non-user standalone database API tokens each get their own principal (`token:<token_id>`), so two service tokens in one tenant also keep separate favorites and preferences.
- Only **static operator callers** with no user id and no specific database token id fall back to a shared **tenant-level** principal. Treat operator/static credentials as shared service principals.
- Switching accounts on a browser clears/resets the in-memory favorite-id cache scope before serving ids so stale stars from the previous user are not applied.

### How race-safe chat bucket preference sync works (after #1371)

Chat buckets mirror through the general UI-preference persistence layer, which after #1371 guarantees the following order of operations:

1. **Startup hydration before rendering, with a 4-second timeout:**
   - During sign-in gate setup, DokTok tries to fetch your server preferences and write them into `localStorage`, racing a **4-second timeout**.
   - **Server sync (`enablePrefSync`) is turned ON only if that hydration succeeds within the timeout.** If it fails or times out, the app still works from browser-local data, and `hydrated` protection ensures local defaults are **never pushed up over server data you simply haven't read yet**.
2. **No writes before hydration:**
   - Even if components write settings before hydration finishes, `saveJSON` stores them in `localStorage` only — nothing is queued for upload while `hydrated` is false (or sync is disabled).
3. **Hydration never overwrites edits in flight:**
   - When server preferences arrive (at startup or when Favorites refreshes), DokTok **skips any key** currently sitting in `pending` (waiting to upload) or `inFlightValues` (currently in a PUT request). Your newer local edit wins instead of being rolled back by an older server response.
4. **500 ms batching and serialized flushes:**
   - Rapid edits (e.g. renaming, typing a description, toggling ratings) collapse into **one merged PUT** after **500 ms** of quiet.
   - `flushPreferencesNow()` returns a **Promise**. If a flush is already uploading, a second flush **chains behind it** and sends any newly accumulated pending keys afterwards — two PUT requests never race each other to overwrite the same key.
5. **Failed uploads stay queued without losing newer edits:**
   - If a PUT fails (offline, server restart, validation error), its keys are **merged back into `pending` with newer edits winning conflicts**, ready to retry on the next change or manual flush.
   - `flushPreferencesNow()` is also attached to the browser's **`pagehide`** event so closing or navigating away from a tab pushes pending batches immediately instead of losing edits inside the 500 ms debounce window.
6. **Opening Favorites flushes first, then pulls:**
   - Every time `FavoritesPanel` mounts, it runs **flush pending local uploads → fetch latest server preferences → notify bucket subscribers**. That way edits made on this browser reach the server before DokTok pulls cross-device changes from the server. View mode (`big`/`list`) in chat is local-only (`doktok.chat.bucketViewMode`); bucket content, descriptions, and ratings sync.
7. **Cross-tab and legacy migration:**
   - On the same browser, bucket components listen to both the app event and the browser `storage` event, so another open tab of the same account updates when keys change.
   - A one-time, per-principal migration merges older `v2` per-user favorites into the current `v3` store (existing `v3` items win on matching keys) and marks a `.migrated` flag scoped to that user only. Older tenant-wide `v1` favorites are imported only for an operator session with no user record and no prior `v2` state — preventing legacy tenant data from leaking into another user's account. Malformed or duplicate-key entries are dropped safely when read.

### Server preference size limits (good to know for huge bucket collections)

Chat buckets sync **as one whole JSON object** under one preference key (deletions sync by overwriting that whole object with the updated list). The server preference endpoint enforces:

- at most **50 keys** changed per PUT and **300** total keys per user (bucket favorites use just one key),
- key length **1–120** characters and keys starting with `__` are reserved/rejected,
- at most **64 KB** per value (this bounds total size of all chat bucket titles, descriptions, and ids in the bucket preference value — roughly a large list with long descriptions, well over typical usage),
- at most **256 KB** total JSON body per PUT and JSON nesting depth **8**.

Exceeding a limit returns **400**. Because chat bucket sync is local-first and keeps failed batches in `pending`, your favorites still stay visible in that browser's local storage and retry later.

---

## 6. Known limitations and current notes

- **No open GitHub issue is tracking missing core Favorites features.** Document favorite unification (#1317 store + #1371 unification/race fix) is merged, and the review bugs #1226 and #1227 are closed.
- **500-star display cap on Favorites page:** the Favorites Documents grid fetches the first 500 favorite documents without a pager. Star state elsewhere in Documents is unaffected.
- **Open-time refresh, not live push:** another device that is *already* open on Favorites does not update via websocket in real time; changes appear when that device reloads, reopens Favorites, or (for document stars on tile toggles) triggers a fresh fetch.
- **Undo windows expire after 5 seconds:** standard Undo toasts auto-dismiss after 5 seconds (hovering pauses timers that support pause-on-hover). If an Undo toast times out, you can simply star/unstar or re-save from chat again.
- **Description edits and renames do not have their own Undo button:** only save/removal operations attach Undo actions. Cancel leaves text unchanged; already-saved edits can be edited again.

## Further reading

- [Documents and Search manual](documents-and-search.md) — tile controls and Simple selection banner.
- [Chat and Voice manual](chat-and-voice.md) — source buckets, Good/Not good, and chat Favorites bar.
- [Architecture: Knowledge Graph, duplicates, and favorites](../architecture/knowledge-graph-duplicates-and-favorites.md) — stores, endpoints, cache and preference-sync internals.
- [Favorites specification](../../openspec/specs/favorites/spec.md)
