# Memory and Conversational Search — User Manual

Two companion features:

1. **Long-term memory** lets DokTok remember durable facts, preferences, and standing instructions about *you* across conversations.
2. **Conversational search** (`#/search`) lets you build a precise document filter by speaking or typing refinements, while keeping every condition visible and editable as chips on screen.

OpenSpec contracts: [Long-Term Memory specification](../../openspec/specs/long-term-memory/spec.md) and [Conversational Search specification](../../openspec/specs/conversational-search/spec.md). Chat controls are covered in the [Chat and Voice manual](chat-and-voice.md).

---

## Part 1 — Long-term memory

### Recall vs. learning: two different switches

Memory has two independent toggles, both **on by default**, saved in your browser and shared between the Memory page and Advanced chat options:

| Toggle on Memory page | Matching chat option (Advanced `+` menu) | What it controls |
| --- | --- | --- |
| **Reference saved memories** | **Use memories** | **Recall (reading):** looks up memories related to your question and adds them to the prompt as personal background. |
| **Save new memories** | **Learn memories** | **Learning (writing):** after an answer finishes, automatically extracts lasting facts about you in the background and saves them. |

- **Turning recall off** means answers don't use your saved memories (and you won't see memory-used chips). Auto-learning still runs if its own switch is on.
- **Turning auto-learn off** stops background learning, **but you can still save things deliberately** by saying "Remember this: …" (see below).
- Recall looks for close matches (similarity threshold 0.35, up to **5 memories** per question by default) and removes duplicate copies of the same fact. Used memories bump a usage counter so cards can show **Used in N answers**.
- Recalled memories are labeled to the model as **personal context, not document evidence** — they never get `[n]` citation numbers and are never treated as proof from a document.
- If memory lookup fails for any reason, DokTok keeps answering your question (just without memory that turn) and records the error in memory status instead of crashing.

### "Remember this: …" — saving something on purpose

Start your chat message with one of these prefixes (case doesn't matter):

- **English:** `remember:`, `remember this:`, `remember that:` (and `please remember…` versions)
- **German:** `merke dir:`, `merke dir bitte:`, `merke dir dass`, `merke dir bitte dass`, `bitte merke dir:`
- **Romanian:** `retine ca:` or `reține că:`

Example: `Remember this: Always give me totals in EUR, not RON.`

What happens:
- The text after the prefix is saved **immediately and word-for-word** (whitespace tidied, up to **2,000 characters**) **without** running an AI extraction step.
- It is stored with the **Explicit** category and linked to the conversation you said it in (if saved).
- It saves **even if Learn memories / Save new memories is turned off**. Only **Incognito** mode prevents it.
- It is skipped when you manually retry an older question (so rerunning a Deep dive doesn't create duplicate memories), and when an explicit command is used, background auto-learning is skipped for that turn so it doesn't save duplicates.
- If saving fails (for example text over 2,000 characters), your chat question still gets answered and the error shows up in memory status.

### Memory chips in chat (seeing what was used or saved)

- **In Advanced mode**, under the answer you see:
  - **Memory used (N)** — memories recalled into that turn.
  - **Saved to memory (M)** — explicit memories saved during that turn (for example from a "Remember this:" prefix).
  - Click either chip to expand a panel listing the **exact memory texts** under *Memories used as personal context* and *Saved to memory this turn*, plus a **Manage memories** link to `#/memory`.
- **In Simple mode**, the chips strip is not shown under the answer. Instead:
  - A memory-only answer with no document citations shows a small **Answered from memory** note.
  - The Document Bucket shows a **Saved to memory (N)** chip once background auto-learning saves items, expandable to see texts, with Undo on the notification toast (see [Chat and Voice manual](chat-and-voice.md#7-source-documents-good--not-good-ratings-and-favorites)).

### Managing, editing, and deleting your memories (`#/memory`)

Click **Memory** in the main menu (or open `#/memory`; old `#/insights/memory` links redirect there). The page shows **What DokTok remembers** and how many items are saved.

#### Simple vs Advanced on the Memory page
- **Simple mode** shows the cards right away and puts the two behavior toggles plus **Forget everything** inside a collapsible **Memory controls** section. You can still Add, Edit, Pin, and Forget individual items here, but the **History** button and confidence percentages are hidden.
- **Advanced mode** shows the scope note, toggles, and **Forget everything** directly, shows extraction confidence percentages, and shows a **History** button on every card.

#### Finding and organizing cards
- **+ Add memory** opens a small form where you type text (up to 2,000 characters) and pick a category: **Preference** (preselected), **Profile**, **Instruction**, or **Explicit note**. It saves immediately without an AI call.
- **Search memories…** filters by text as you type (after a short 250 ms pause), and category chips filter by **All, Preference, Profile, Instruction, Explicit, General**.
- When browsing **All** with no search text, cards are **grouped under category headings** (with **Pinned** first if you have pinned cards). When searching or filtering by category, you get one flat list.
- Cards load **100 at a time**, newest first, with a **Load more** button showing `Showing X of Y`.
- Each card shows its creation date (and an `edited …` date once changed), **Used in N answers** if it has been recalled, and a **Source chat ↗** link when it came from a conversation — clicking it opens `#/chat?thread=<id>`.

#### Pin is just a display bookmark (important)
The **Pin** button moves a card into a **Pinned** group at the top of your list **on this browser**. It is stored in browser local storage, is **not** a model-level "always inject into every prompt" setting, and does **not** guarantee a pinned memory appears in every chat answer. Recall still uses similarity matching.

#### Edit and version history
- Click **Edit** on a card, change the text, and click **Save** (or Cancel). Text is trimmed and tidied to 1–2,000 characters.
- After an edit, DokTok re-checks keywords in the new text and re-assigns its category automatically (instruction words like *always / never / antworte* → Instruction; preference words like *prefer / lieber* → Preference; otherwise Profile by default on edit). So changing a card's wording can also change its category chip.
- **History** (Advanced mode) opens the version log for that item:
  - `ADD` — the original text,
  - `UPDATE` — old text → new text,
  - `DELETE` — marked as deleted without keeping deleted content in history.

#### Deleting one, forgetting a turn, or wiping all
- **Forget** on a single card deletes that one memory immediately (no extra popup) and removes it from the list. Deleting another user's memory ID is never possible — the server answers 404 as if it doesn't exist.
- **Not good on a chat bucket** (see the Chat manual) deletes memories from that one turn and blocks pending auto-learning for it, with a 5-second Undo. Handy when a whole answer went wrong without wiping unrelated memories.
- **Forget everything** (shown when you have saved memories) asks for confirmation and warns clearly: it permanently deletes **all of your memories, their version history, and the memory engine's session message history**. It **cannot be undone** — there is no Undo toast for this one.
  - It does **not** delete your chat conversations, your chat messages, or your documents.

#### Per-user scope and privacy
- Memories belong to your **principal** (your user account ID for named users and user-bound tokens; a token-specific identity for standalone API tokens — two separate machine tokens do **not** share memory). The Memory page tells you under its title whether it's *"Scoped to your user account"* or *"Stored under your API token's scope."*
- In the status check, the reported scope kind is `user` for named users and `tenant_token` otherwise.
- **Admins cannot read your memory texts.** There is no endpoint that lets an admin read or view another user's memory items; even asking by ID returns 404.

#### Admin "Purge memories" (content-free)
Admins have exactly one cross-user memory control, under **Admin → Users**:

1. Open a user's row and click **Purge memories**.
2. A confirmation dialog explains it will permanently delete all long-term memories for that user in this workspace. Confirming sends one delete request.
3. The server deletes that user's entire memory pool (plus version and session history) and replies with **only a count** — e.g. the UI shows `Deleted 4 memories for alice@…`. No memory text is ever returned or displayed.

Purging a user ID that doesn't belong to the admin's tenant returns 404.

#### Audit trail and background error banner
- Deleting a memory, forgetting everything, forgetting a turn (`Not good`), and admin purges all write audit log entries — but those entries record **only IDs, turn keys, reasons, and deleted counts**, never the memory text itself.
- If background consolidation recently failed, the Memory page shows a warning banner: `Recent memory background issue: …`. A later successful save clears that error from the status snapshot.

#### Not in memory yet (open issue #464)
Today's memory store uses one general fact model with the five categories listed above (`preference`, `profile`, `instruction`, `explicit`, `general`) plus direct add/edit/delete/history. Still **not implemented** from #464:

- The closed four-kind taxonomy (`profile`, `instruction`, `fact`, `episode`) — there is no `fact` or `episode` category today.
- An always-injected pinned memory tier (the UI Pin button is display-order only, as described above).
- Chat recognition of `"forget that …"` commands — only remember prefixes are recognized in chat; deleting is done via the Memory page or the bucket's Not good button.
- Expiry dates (TTL) and non-destructive superseding of outdated memories.

---

## Part 2 — Conversational Search (`#/search`)

Conversational Search lets you combine filters like *"title contains Lucian, but not Daniel, and tag Versicherung"* by talking or typing one small change at a time. Under the hood, your words are translated into a **Boolean query tree** and run as a safe, parameterized database query over **active** documents in your tenant.

### How to open it and who can use it

- **URL:** `#/search` (type it directly or use back/forward browser navigation).
- **From Overview:** click the **Search** tile on the Overview screen (not the Documents tab).
- **From History or Quick Search:** re-running a saved conversational query from the **History** page or the **Quick Search** palette (opened with `Cmd/Ctrl+K` or `/` outside text inputs) opens `#/search` with that exact saved query tree loaded.
- **Permissions:** any signed-in tenant member — **including viewers** — can run searches and refinements. It only reads documents in `active` status within your tenant; deleted, archived, or other tenants' documents never appear.

### The layout at a glance

From top to bottom:

1. **Title and composer bar** (`Search` — *Speak or type filters · edit chips directly for instant results*).
2. **Status strip** — a colored badge plus a short message (and sometimes a small grey detail on the right) telling you what just happened.
3. **Query tree** — visual nested groups and chips. The hint says it best: *Click badges or values to edit locally (0 LLM calls)*.
4. **Formula bar** — a live text formula like `title:"Lucian" AND NOT (title:"daniel" OR title:"viviana")` that updates on every change. When there are no active filters it shows `*`.
5. **JSON AST panel** *(Advanced mode only)* — a collapsible view of the raw tree data.
6. **Starter view or Results** — preset cards and recent searches before your first run, or matching documents and action buttons once a search has run.

---

### Building and refining the tree with LLM help

**Typing a refinement:**
Type into the top box and press **Enter** or click **→**. Examples you can say or type:

- `"title contains Lucian"` (also works in German/Romanian, e.g. *Titel enthält Lucian* or *eticheta Versicherung*)
- `"but does not contain daniel or viviana"` — adds a `NOT (… OR …)` exclusion and keeps your earlier filters. On short follow-ups like this that omit the field name, it inherits the field of the text condition you were just talking about (e.g. `title`).
- `"and KFZ or PKW"` — adds an `OR` group.
- `"change KFZ to LKW"` — changes the matching chip's value in place without creating a duplicate chip.
- `"remove the tag filter"` — removes tag conditions.
- `"only documents from 2026"` — adds a document-date range from `2026-01-01` to `2026-12-31`.

**What the model is instructed to do (and how it stays safe):**
- It receives your current tree, your new sentence, an optional language hint (`en`, `de`, or `ro`), and your last **4** utterances for context only (so it doesn't re-apply old phrases twice).
- It must return a **complete updated tree** preserving existing filters and node IDs, plus a one-line summary of what changed (capped at 100 characters, shown in the status strip).
- **Pure chatter is ignored:** acknowledgements or filler like *"ok"*, *"ja"*, *"mhm"*, *"danke"*, *"multumesc"* are meant to return `no_change=true`, and the panel shows a **No change** badge without re-running the search. If the returned tree turns out to be identical to your current tree, the panel also treats it as **No change** and does nothing.
- **Model failures never break your query:** if the model times out, returns garbage/non-JSON, or returns a tree that fails validation, the server still answers **HTTP 200** with your **exact unchanged tree** and `no_change=true` and summary *"Couldn't apply refinement — kept previous query"*.
- **If a bad regex slips past structural checks:** when an LLM-applied tree fails execution with HTTP 400 (for example a regex pattern the database can't compile), the UI automatically **reverts to your previous tree**, shows **Reverted / Previous query kept**, and leaves your old results untouched. (Note: a *manual* edit that produces an invalid query shows an error notice and keeps your edited tree on screen so you can fix it yourself.)

**Status strip badges you'll see:**

| Badge | When you see it |
| --- | --- |
| **Ready** | Initial state, or after finishing a listening cycle with nothing pending |
| **LLM interpreting…** | Your typed/spoken phrase is with the model |
| **LLM applied** | Model changed the tree; detail text says *Refetching results…* then *Recorded in search history* |
| **No change** | Nothing was added or changed (e.g. filler word) |
| **Local edit** | You clicked a chip, connector, or NOT badge — *Refetched immediately — 0 LLM calls* |
| **Preset** / **Saved search** | A starter card or saved/history search loaded and ran locally |
| **Reverted** | An LLM-applied query failed with 400 and your previous tree was restored |
| **Refine failed** | The refine HTTP request itself failed (e.g. overlong text > 500 characters) — previous tree kept |

---

### Speaking refinements with the microphone

- Click the **microphone button** (shows the current language code like `DE` inside it) to start or stop listening.
- Click the **▾ dropdown** next to the mic to open the **EN 🇬🇧 / DE 🇩🇪 / RO 🇷🇴** flag menu. Choosing a flag **saves that voice language** and starts dictation immediately.
- **Pause behavior — faster than Chat:** here the pause timer is **1.2 seconds** (not the 5 seconds in Chat).
  - With speech recognized, the phase pill says **Listening… pause to apply** and a thin hairline bar counts down.
  - When recognized words stay unchanged for **1.2 seconds** (or you click the mic to stop), your spoken phrase is **automatically sent to the LLM refinement** and applied.
  - Unlike Chat dictation, search dictation **does not auto-restart** if the browser ends a recognition session early — what you said so far is applied once at the end.
- **Typing mid-dictation:** start typing in the text box and dictation immediately stops *without* submitting what was spoken; your typed words take over the box.
- If nothing was heard, you see a **Nothing heard** status and no model call is made. If the browser doesn't support speech recognition (or isn't on HTTPS/localhost), a notice tells you to use Chrome over HTTPS/localhost or type below.

---

### Editing the visual query tree (instant, zero LLM calls)

Your tree is built from two things:

- **Condition chips (leaf rules):** colored field dot + field name, operator text, value button, and a `×` remove button.
  - Field labels: **Title** (`title`), **Text** (`any` — searches title, summary, entities, and body text), **Entity** (`entity` — indexed entities), **Tag** (`tag`), **Summary** (`summary`), **Ingested** (`ingestion_date` — when uploaded/imported), **Doc date** (`document_date` — paper/document date).
  - Operator text on chips is `contains`, `not_contains`, `regex`, or `has tag` (for exact tag match).
- **Groups (boxes around chips):** a **Root** tag on the outer group, an **AND**/**OR** badge, a **NOT** badge, an item count (and `inverted` note when NOT is on), and a `×` button.

**Things you can click to edit locally (no LLM, instant refetch, not re-recorded to history):**

- **Edit a value:** click the value button on any chip to edit inline.
  - Press **Enter** or click outside (**blur**) to commit and immediately re-fetch results. Press **Escape** to cancel without changing anything.
  - Date rules show date input boxes (`YYYY-MM-DD`); for `between` rules both start and end bounds are saved (either bound can be left blank to mean an open range).
  - You cannot click to change a chip's **field or operator** directly — to change those, remove the chip (`×`) and add a new phrase like `"summary contains …"`.
- **AND ↔ OR:** click the group's `AND`/`OR` badge **or any connector** between its children to flip them all for that group.
- **NOT on/off:** click the **NOT** badge on a group to invert that whole group (it highlights and shows `aria-pressed` active state). Individual `not_contains` chips already mean "without".
- **Remove (`×`):** click a chip's `×` to remove just that condition, a group's `×` to remove the whole nested group, or the **Root** group's `×` to **clear all conditions**.

Every local edit immediately updates the **Formula bar** and fetches fresh results, aborting any older search or pending LLM request still in flight so an old reply can never overwrite your newer edit.

#### Undo, glow, and Reset

- **Removal Undo toast:** removing anything pops up a 5-second toast (**Condition removed**, **Group removed**, or **Cleared conditions**) with an **Undo** button. Click Undo to put the removed node back in its **original position** (even if you removed several things meanwhile) and refetch.
- **Undo last AI change:** button above the results (greyed out when there is nothing to undo). It steps back through up to **10** previous LLM-applied trees one click at a time, refetching locally without using the model.
- **Glow highlight:** nodes that were just added or changed by an LLM refinement briefly glow for **1.5 seconds** so you can spot what changed.
- **Reset:** clears the tree to empty, aborts any running search, LLM refinement, or microphone recording, empties the AI-undo stack and utterance memory, clears results, and brings back the starter cards **without** running a search.

---

### Fields, operators, and rules cheat sheet

| Field (label on chip) | Operators | What it matches |
| --- | --- | --- |
| **Text** (`any`) | `contains`, `not_contains`, `regex` | Title, summary, or indexed entity values, plus **body text** (for `contains`, up to 8 folded prefix words; for `regex`, regex across title, summary, entities, and chunk text) |
| **Title** (`title`) | `contains`, `not_contains`, `regex` | Document title |
| **Summary** (`summary`) | `contains`, `not_contains`, `regex` | Document summary/description |
| **Entity** (`entity`) | `contains`, `not_contains`, `regex` | Indexed entity values (people, organizations, places, IDs) |
| **Tag** (`tag`) | `has`, `contains`, `not_contains` | `has` = exact tag name; `contains` / `not_contains` = tag substring |
| **Doc date** (`document_date`) | `between`, `on`, `before`, `after` | The calendar document date |
| **Ingested** (`ingestion_date`) | `between`, `on`, `before`, `after` | Day the document was ingested/uploaded (uses ingest time or creation time if ingest time missing) |

**Matching rules worth knowing:**

- **Case- and diacritic-insensitive:** German umlauts and Romanian diacritics are folded so `fuhrer` finds `Führer`-style text variants and accents don't block matches. Literal `%` or `_` in your value are treated as normal characters, not wildcards.
- **Tag exact vs substring:** `tag has` uses the normalized exact tag name (the human-readable formula writes `tag:Name`); `tag contains` is a substring match (formula writes `tag~"part"`).
- **Dates:**
  - `before` and `after` are **strict**: `after 2026-01-01` means January 2 onward, not January 1. For ingestion timestamps, `before` is strictly before 00:00 on that day and `after` starts at 00:00 the next day.
  - `between` is **inclusive** on both ends, and leaving one bound blank makes it an open-ended range (formula writes `doc_date:2026-01-01..2026-12-31` or `doc_date:..2026-12-31`).
  - `on` matches that exact calendar day.
  - Documents with **no document date** do not match positive date conditions. Date conditions do not take `not_contains` — use a `NOT` group if you need exclusion logic.
- **Regex:** case-insensitive, allowed only on `title`, `summary`, `any`, and `entity`, and must compile cleanly (checked by the database before running). Invalid patterns return HTTP 400 and never return partial results.
- **Limits:** max **5** levels deep, max **60** nodes total, max **10** regex rules, regex max **160** characters, text values max **200** characters, second date bound max **20** characters, dates must be real `YYYY-MM-DD` calendar dates. Utterances to refine are max **500** characters. Empty-value rules are pruned out automatically so half-finished blank chips never break execution.
- **Timeouts and speed:** queries run with a **5-second** database statement timeout and return a 400 *"Query timed out — simplify the search conditions"* message if they run too long. Execution time in milliseconds is displayed on the results header.

---

### Starter presets, recent searches, and results

**Starter view (empty query before first run):**
- **Preset cards:** two are always shown (*Lucian NOT (daniel OR viviana) + KFZ/PKW* and *Tag & date ranges*); Advanced mode also shows *Regex in entities (Advanced)*. Clicking one loads that tree and runs it immediately with **0 LLM calls** (and records it in search history).
- **Recent chips:** up to **6** of your recent searches (fetched from your own search history; if loading fails, they're simply omitted). Clicking a saved Boolean-query chip restores its **exact tree** and runs it without calling the LLM and without adding a duplicate history entry. Clicking an older plain-text search chip turns it into a single `any` `contains` rule (up to 200 characters) and runs it locally.

**Results:**
- Header shows **Matching N documents** (total across *all* matching documents, not just the page), a `fetched in X ms · local SQL` badge, and while fetching a `Searching…` badge.
- Actions in the results header:
  - **Undo last AI change** (described above).
  - **Reset** (clears everything back to starter view).
- **Which rows you get:** ordered by **document date descending** (documents without a date go last), then newest creation date. The screen fetches the **first 30 rows** at a time — there are currently **no page-next buttons** in the panel (the API itself supports `limit` up to 100 and an offset up to 10,000 if another caller uses it).
- **Each result row** shows a file-type thumbnail badge, title (or filename if untitled) with your positive search words **highlighted** (terms of 2+ characters from `contains` rules, ignoring tag rules), filename, **Doc date** and **Ingested** dates, and tag chips.
  - In **Advanced** mode rows also show the summary (with highlights) and **matched-field badges** (`Title`, `Summary`, `Entity`, `Tag`, `Date`) showing where positive conditions matched. Negated/excluded branches never add match badges.
- **Opening a document:** click any result row to open its full **Document Detail** view. Your search tree and results stay mounted underneath — closing the detail view (including with browser Back) brings you right back to your search.
- **Zero results:** you see *No documents matched this query*, a tip to try removing a NOT condition or widening the date range, and a **Remove last condition** button that drops the last leaf condition (with the usual 5-second Undo toast) and searches again.

### Search history and privacy

- **What gets recorded:** searches run with `record=true` (LLM-applied refinements and starter preset clicks in the UI) are saved to your personal search history **only if**:
  - Incognito is **not** set (the API also has an `incognito` flag that skips recording), and
  - you have a personal history identity — a user ID or an API token ID (`token:<id>`). Static operator tokens without either are **never** recorded in history, and
  - the formula isn't empty or just match-all `*`.
- **What is stored:** the compact formula string (up to **300** characters), the **full normalized query tree** (so re-running restores the exact structure, NOT flags, and values), and the result count at the time. If writing history fails for any reason, your search still succeeds and returns results normally.
- **Never double-recorded:** local chip edits, toggling AND/OR or NOT, removal Undo, AI Undo, recent-search clicks, and History re-runs all pass `record: false` — they never create duplicate entries.
- **Where to review:** History (`#/history`) lists your searches and has a re-run action that sends saved Boolean trees back to `#/search` to run directly.

---

## Known limitations and related deep dives

- Conversational search displays only the first 30 matches in its list (with no pagination controls yet), although the total match count is always exact and the underlying API supports paging up to 100 per page.
- Individual chip inline editing changes values (plus group AND/OR and NOT) — not field names or operators directly; use a new voice/typed phrase to change a field or operator.
- For how full-text indexing, entity extraction, and hybrid retrieval work more broadly, see:
  - [Search and extraction architecture](../architecture/search-and-extraction.md)
  - [Interactive search and extraction overview](../architecture/search-and-extraction.html)
  - [Knowledge graph entities](../architecture/knowledge-graph-entities.md)
- For architecture connecting memory, chat, and conversational search:
  - [Architecture overview: chat, memory & conversational search](../architecture/chat-memory-and-conversational-search.md)
  - [Long-term memory ADR (ADR-0027)](../adr/ADR-0027-mem0-long-term-memory.md)
