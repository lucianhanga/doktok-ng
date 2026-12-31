# Chat and Voice — User Manual

Ask questions about the documents in your workspace, by typing or speaking, and get answers that cite the exact documents they came from.

- Open Chat from the top menu (`Chat`) or click the **Chat** tile on Overview (that tile also starts a fresh Simple conversation).
- The chat screen lives at `#/chat`. To link straight to one conversation, use `#/chat?thread=<id>`.
- Chat answers require an **editor** or **admin** account (or a token with editor rights). Viewers can read their own saved conversation history and manage their own memories, but cannot ask new chat questions.

For engineers, see the deep dives linked at the end of this page.

---

## 1. Simple mode vs Advanced mode

Use the **Simple / Advanced** toggle in the top-right header to switch anytime. Switching modes re-formats existing answers on screen; it does not re-ask them.

### Simple mode (default)
Simple does the thinking for you and keeps the screen quiet.

- **No level buttons and no `+` options menu.** Every question goes to the automatic pipeline.
- One slim input row: `☰` conversations button, microphone button (opens the language flags), the `Ask or speak…` box (`Enter` sends, `Shift+Enter` makes a new line), and an **↑** send button (or **Stop** while an answer is running).
- Answers show a **collapsed step ladder** (the pipeline stages) and a **source document bucket** underneath.

### Advanced mode
Advanced gives you manual control and diagnostics.

- **Level buttons:** choose **Quick**, **Deep**, or **Agentic** before you ask:
  - **Quick** — fastest option for simple lookups and follow-ups. Cleans up your query, searches keywords, meaning, graph relationships and memories, and streams a short (under 150 words) answer. No extra passage re-ranking step. If nothing relevant is found, it says so right away instead of inventing an answer.
  - **Deep** — best for complex questions over documents. Rewrites follow-ups to stand alone, searches a wider pool of passages, re-ranks them (keeping retrieval order if re-ranking is unavailable), and tries a broader search without inferred filters if the first matches are weak. Streams its reasoning (unless **Show reasoning** is turned off in `+` options) and answer.
  - **Agentic** — uses tools step by step (reading full pages, exact counts/lists, database totals, graph lookups, and memory search when memory recall is on). A separate **judge** check verifies the draft before you get the final answer. If the agent model is unavailable, Agentic automatically falls back to Deep.
- **`+` options menu** next to the input box:
  - **Show reasoning** — displays model reasoning inline.
  - **Use memories** — recall saved personal memories into answers.
  - **Learn memories** — automatically save lasting preferences in the background.
  - **Incognito** — private, unsaved conversation (only available when starting a **new** conversation; greyed out once a saved thread is open). See [Privacy and Incognito](#privacy-incognito-mode).
  - **Voice language**, **Auto-send after dictation**, **Read answers aloud**, **Hands-free continue listening**, and **On-device voice only** (with pack status and install button where supported).
- **Top-right controls:** a **Sources** button (opens the sources rail), an **Activity** button (timeline of steps and tools), token/time totals, and context diagnostics.
- Under Advanced answers you also see **Memory used / Saved to memory** chips (expandable), an **S1 Sources** list, and a **☆ Favorite** bar.

### Who is asking?
If two people use the same browser, sign in with your own account. Conversations, favorites, and memory pools are kept separate per user. Machine API tokens without a user share a tenant-wide thread pool, so personal use is best done under your user login.

---

## 2. What the automatic pipeline (Simple mode) does, in plain language

Before anything fancy happens, DokTok checks two shortcuts:

1. **Exact questions about counts, lists, or totals.** For "How many invoices did I get in 2026?", "List all passports", "Which was the first / latest contract?", or "How many documents per month?" — and for scoped money sums like "How much did I spend at Rewe?" — DokTok runs exact database queries over active documents instead of letting an AI count passages. It never asks a clarifying question; it states reasonable assumptions alongside the answer (for example "date filter relaxed"). For money totals, it refuses to sum if the request is too broad (needs a merchant, topic, or date range of at most 366 days) and excludes clearly corrupt outlier amounts with a note explaining what was left out. Exact answers show `grounded` even when the count is 0.
2. **Simple time/date questions.** Asking "What time is it?" (short, under 12 words) answers instantly with zero AI calls. Also, starting a question with **`!`** skips straight to heavy Agentic work.

If no shortcut answers the question, Simple runs its **7-stage pipeline**. It stops as soon as an answer is good enough:

1. **Understand, correct & translate** (preceded by a quick **Corpus name check**):
   - DokTok checks names in your question against real person and place names in your knowledge graph and document corpus. Known, frequently mentioned spellings are protected so the AI doesn't "fix" a correct name into a wrong one.
   - A fast model fixes typos and misheard words, turns follow-ups like "and last year?" into standalone questions, builds search phrases in German, English, and Romanian (including umlaut spellings like `fuenfte` / `fünfte`), and identifies entities and filters.
   - Negated names ("not Daniel") are kept out of positive search terms and used to exclude the wrong people.
   - This step has 1 AI call (plus simple post-checks for names).
2. **Check memory for a direct answer:**
   - Looks up saved memories relevant to your question. Only if memories were actually found, the question is not a count/list question, and it isn't asking for the "latest/newest" version, does an AI check whether memory alone answers it.
   - If memory alone suffices (and you weren't just correcting it), you get the answer immediately and stages 3–7 are skipped. A small **Answered from memory** note appears instead of source documents.
3. **Build context from memory:**
   - Packages any recalled memories as personal background for the answer writer. No AI call here. Memories are treated as personal context — never as citable document proof — and are never given `[n]` citation numbers.
4. **Gather Fast sources (index + KAG):**
   - Searches the keyword/meaning index and knowledge-graph relationships in parallel. Again, **no AI call** is needed for the gathering itself.
5. **Try answer & self-check:**
   - Writes a concise draft from those Fast sources plus your memories and checks its own work.
   - A separate rule-based gate also checks that long numbers/IDs in the draft (6+ digits), the right person's name, and the right document type (e.g. "passport") actually appear in the passages it cites, and that "latest" questions didn't cite an older document when a newer one was found. If that check fails, it is treated as *not sufficient* even if the model said "good".
   - If it passes: you get the clean answer and the run ends.
6. **Add Deep / RAG sources & try again:**
   - Searches a wider pool, filters out irrelevant documents before re-ranking, re-ranks passages, promotes newer documents for "latest" questions, and writes and checks a second draft.
   - If that passes, the cascade stops here.
7. **Agentic investigation (tools · web · judge):**
   - Only when earlier drafts weren't good enough does it hand the question to the tool-using Agentic pipeline.

**Automatic escalation and corrections**

- If the first understand step sees a complex multi-part question, Simple can skip straight to **Agentic** investigation (a `Complex multi-part question` route step appears).
- **If you push back** ("no, the German one", "belongs to Magdalena and not Viviana"):
  - **First correction:** DokTok skips the exact-count shortcut and the Fast draft, excludes the documents it just cited from the previous answer, and runs a corrective **Deep** search.
  - **Second or later correction in a row:** it skips the draft ladder and goes straight to **Agentic**.

**The Agentic judge & revise loop (in plain words)**

Agentic calls tools (like searching passages, reading pages, or running exact database queries) within limits (normally up to 4 tool rounds, 12 model calls, and 90 seconds total). Then a second model — the **judge** — reviews the draft:

- It checks that claims and numbers are backed by the retrieved evidence. For numeric claims, the judge must quote the exact supporting evidence text; if that quote isn't found word-for-word in the tool results, a "pass" is automatically turned into **revise**.
- If the verdict is **revise**, the agent gets one extra chance with the judge's feedback (at most **1 revision**, and only if time and model-call budgets still allow).
- Only after this review finishes does Agentic show you the **final verified answer**. Drafts you see flying by in step details earlier were never presented as your final answer.

---

## 3. The step ladder, badges, and collapsed-by-default trace

In Simple mode, each pipeline step appears as a numbered row in the **step ladder**:

- **Collapsed by default — always.** Rows stay closed while DokTok is working *and* after it finishes. Nothing pops open and pushes the text around on your screen.
- While a step is running, its row pulses and shows a live elapsed timer. Click any row to open its details (or close it again with `▸` / `▾`).
- Inside an open row you see plain trace lines (rewritten question, index hits, graph triples, live draft text, tool results) plus how long it took and token usage on finished rows. Live draft text is only shown *inside* the step body — it never leaks into the answer box above or below it.

**Badges on the rows** tell you at a glance what kind of work a step used (thin outline chips):

| Badge | Meaning |
| --- | --- |
| **Corpus** | Checked real names/entities from your corpus for spelling fixes |
| **Memory** | Used your long-term memory |
| **Index** | Keyword / full-text search |
| **KAG** | Knowledge graph relationships |
| **RAG** | Semantic (meaning/vector) retrieval |
| **Agent** | The tool-using agent or planner worked on this |
| **Tools** | Exact database query, count, list, or document-reading tools |
| **Judge** | A verification model checked the answer |
| **Web** | Internet search was involved |

Special status badges you'll notice:

- **Judge analyzing** — appears while the judge is still running (in place of the static Judge chip). When judging finishes, the **Judge** chip appears alongside a verdict badge.
- **Verdict badges: `pass`, `revise`, `fail`** — the small colored badge showing the judge or self-check result. **`revise`** means the draft failed verification and was sent back for improvement (or escalated to a stronger pipeline).

Only completed steps are saved with the conversation. If you close the browser mid-run and reopen the thread later, the finished steps and final answer are still there.

---

## 4. Voice input: microphone, pauses, and the EN / DE / RO flag picker

Voice dictation runs in your browser (Chrome or Edge recommended; Firefox and Safari do not support the same browser recognition API). **Audio is not uploaded to DokTok's server.** However, unless you use on-device recognition, Chrome's own speech service typically processes the audio with Google — DokTok's backend "no network egress" setting does not control Chrome's speech service.

**Important on local networks:** Chrome usually requires **HTTPS** or **`localhost`** for microphone access. If you open DokTok over plain `http://192.168.x.x`, voice may be blocked; use HTTPS, an SSH port-forward to `http://localhost:...`, or type instead. Errors are shown in a banner above the composer that you can dismiss.

### In Simple mode
1. Click the **microphone icon**. A small popover opens above it with three flags:
   - 🇬🇧 **EN** — Speak in English (`en-US`)
   - 🇩🇪 **DE** — Speak in Deutsch (`de-DE`)
   - 🇷🇴 **RO** — Speak in Română (`ro-RO`)
2. **Clicking a flag starts listening immediately in that language** and remembers your choice for next time. Clicking outside the popover or pressing **Escape** closes it without starting the microphone.
3. While listening, the mic turns red and a live status line (`Listening (English): …`) shows your words as you speak. If Chrome briefly pauses its recognition session, DokTok restarts it without losing or repeating words you already said.
4. **How pauses work:**
   - **Short thinking pauses are fine.** DokTok waits until your recognized text has not changed for **5 seconds** before stopping on silence. A 2-second breath won't cut you off.
   - Silence on a completely empty transcript does **not** auto-send an empty question.
5. **Stopping and sending:**
   - When dictation stops — whether from the 5-second pause or because you clicked the red **Stop mic** button — it uses your **Auto-send after dictation** setting (on by default, adjustable in Advanced `+` options):
     - **Auto-send on:** your spoken question is sent automatically with the chosen language, and the answer is read aloud (if **Read answers aloud** is on).
     - **Auto-send off:** the words are placed in the text box so you can edit or review them before pressing send.
   - If a previous answer is still streaming, dictation text won't auto-send over it — it is placed in the composer for you.

### In Advanced mode (Write / Speak)
- Click **Speak** to switch to the large microphone orb view with `DE` / `EN` / `RO` language chips. The status line tells you `Ready`, `Listening · <Language> · sends on pause`, `Searching & thinking…`, or `Answering…`.
- Use **Type instead** (or **Write**) to switch back to the keyboard.
- **Privacy option:** in `+` options turn on **On-device voice only (processLocally)** to ask Chrome (version 139+) to recognize speech locally on your computer. The panel shows whether a language pack is installed, downloadable (with an **Install pack** button), or unavailable — note Romanian on-device packs are not available everywhere.

### Spoken vs typed answer language
- **Spoken questions always win:** if you pick the German flag and speak, the answer comes back in **German** in every mode (Simple, Quick, Deep, Agentic), even if the documents are in English.
- **Typed questions in Simple mode:** DokTok detects whether you wrote in German, English, or Romanian (for confident matches on at least 6 characters) and answers in that language, falling back to **English** if it isn't sure.

---

## 5. Narration (reading answers aloud), Stop / replay toggle, and hands-free

- **Automatic read-aloud:** when you ask a question by voice and it completes normally, DokTok reads the answer aloud in your **spoken language** if **Read answers aloud** is enabled (it is **on** by default). Failed or manually stopped answers are never read aloud automatically.
- **Stop / replay toggle:** whenever there is a finished answer and nothing is streaming, you see a small button above the composer:
  - **🔊 Narrate again** — click to hear the most recent answer read aloud again.
  - **Stop** — while speaking, the same button becomes **Stop**; clicking it silences playback immediately.
- **Clean, natural reading:** before speaking, DokTok removes `[n]` citation markers, URLs, and markdown symbols, and caps very long answers at about 3,000 characters (ending at a sentence boundary). It picks a system voice matching German (`de-DE`), English (`en-US`), or Romanian (`ro-RO`).
- **If your device lacks that voice:** DokTok will not read a German answer with an English-only voice. It shows a short message in that language saying no matching voice is available and displays text only.
- **Barge-in (interrupting speech):** starting to speak with the microphone, switching to another conversation, or clicking **+ New** stops any ongoing narration right away. Turning **Read answers aloud** off in `+` options also stops speech immediately.
- **Hands-free loop (optional, off by default):** turn on **Hands-free continue listening** in Advanced `+` options to have DokTok automatically start listening again about a third of a second after it finishes speaking the answer (as long as the chat tab is open and visible).

---

## 6. Copying answers and working with turns

- **Copy answer button:** every finished answer (that didn't fail) has a **Copy** button below its text. Click it and it briefly changes to **✓ Copied** for 2 seconds. It copies just the clean answer text and works even on plain-HTTP LAN pages where modern clipboard permissions are restricted.
- **On your question row** (when no answer is streaming) you can also:
  - **Collapse/expand** (`▸` / `▾`) the turn.
  - **Copy question back to composer** (`↩`) to re-ask a tweaked version manually.
  - **Edit & resubmit** (`✎`) — after a confirmation dialog, replaces this answer and deletes any later turns below it.
  - **Delete from here** (`×`) — after confirming, deletes this question, its answer, and later turns from the saved conversation.

### Deep dive on demand (rerunning one question harder)
- Click **Deep dive** below an answer — or press **`Cmd/Ctrl + Shift + Enter`** — to re-run that question with the heavy **Agentic** settings (at least 6 tool rounds, 18 model calls, 150 seconds) without retyping it. With text in the composer, the shortcut sends that text as a forced-Agentic turn.
- Typing **`!`** at the start of a message does the same thing (a message that is only `!` is rejected as empty).
- The **Deep dive** button is hidden once a turn already has a successful Agentic answer.
- Each rerun keeps the earlier answers! Use the small **`‹ 1/2 ›`** switcher on the turn to flip between versions (up to the 9 most recent previous versions are kept). Later turns in the chat are never deleted by a version retry, and a failed or stopped retry never overwrites your good previous answer.

---

## 7. Source documents, Good / Not good ratings, and Favorites

### The Simple document bucket
When a Simple answer cites documents, a **Document Bucket** card appears under the answer. (If there are no citations but memories were used, you just see *Answered from memory*.)

- **Tabs:**
  - **Relevant (N)** — the default whenever the answer explicitly cited sources. Shows the documents actually cited in the answer (or the top 3 matches if none were individually cited). Documents already in your saved favorite have a small **★**.
  - **All sources (M)** — every document that was retrieved or consulted. Each item has a **checkbox** pre-ticked from your current selection so you can untick irrelevant context items. A `Relevant` tag marks the relevant ones, and **Reset to relevant** restores just the cited subset.
- **List | Thumbnails toggle:** switch between a big thumbnail grid (default) and a compact list. Your choice is remembered. Clicking a big thumbnail opens a full-size lightbox preview (press Escape to close); clicking a list row opens the document in the side preview pane.
- Inline **`[1]`, `[2]`** numbers inside the answer text are also clickable and open the matching document.

### Marking **Good** or **Not good**
These two buttons in the bucket header are mutually exclusive — marking one clears the other:

- **Good** — simply records your rating on the bucket (saved in your personal preferences). It does not create memories or change anything else.
- **Not good** — tells DokTok the answer shouldn't become personal memory. It:
  - **suppresses** any background auto-learning still running for this question-and-answer pair, and
  - **deletes** memories that were already learned or explicitly saved from that turn.
  - A **5-second toast with Undo** appears. Click **Undo** to lift the block and restore the removed memory texts. Clicking **Not good** again later just clears the rating badge.
- **Saved to memory chip:** when auto-learning saves new items from a turn (and it wasn't marked Not good), a purple **Saved to memory (N)** chip appears on the bucket after a short background check. Click it to see the exact texts. If items arrive *after* you were already viewing the bucket, you also get a **Saved to memory** toast whose **Undo** forgets them right away.

### How Favorites get into Favorites
There are **two kinds of favorites**, and both appear on the **Favorites** page (`#/favorites`, or the **★ Favorites star icon** in the header on desktop). Both are **personal to you** and stored per user (synced to your user preferences or favorite store, with a browser cache) — not shared across users on a shared computer.

1. **Saved answer/source buckets (from Chat):**
   - **In Simple mode:** every Document Bucket has an editable **Favorite name** box (pre-filled from your question) and one **Save favorite (N)** button (it changes to **Update favorite (N)** once saved). Pick documents in **All sources**, type a name, and save. Ticks are kept when you switch tabs. You can also expand **Description** to edit the saved summary (by default it is your answer's plain text) or click **Unstar** to remove it from Favorites. Save, Update, and Unstar all give you a **5-second Undo** toast.
   - **In Advanced mode:** answers with citations have a **☆ Favorite** bar ("Pick sources, name & answer"). Clicking it opens a source picker with quick-select links **Cited**, **Default**, **All**, **None**, a name box, and an optional **Preview / edit** for the saved answer text, plus **★ Save favorite (N)**. Once saved, you see the saved name, an **Answer** preview button, **Edit**, and **Unstar** (with Undo).
   - On the **Favorites** page you can filter and sort buckets (newest, name, most documents), rename them, edit descriptions, or remove them (with Undo). **Mark Good** and **+ Add docs** buttons are shown in **Advanced** mode.
2. **Single favorited documents (independent of chat):**
   - Click the **star** on a document in the Documents list (or use its bulk-favorite action on selected items) or click **Add to Favorites** on the document detail page.
   - These appear in the **Documents** section at the top of the Favorites page and show a **★** in the Documents list. Clicking the star again unstars them (an Undo toast is available on the Favorites page).

---

## 8. Conversations list, history, and per-user visibility

### Finding and managing your conversations
- **In Simple mode:** click **`☰`** next to the input box (or the thread title line on narrow screens). It opens a full-screen **Conversations** view with:
  - date groups (**Today**, **Yesterday**, **Last 7 days**, **Earlier**),
  - a search box that matches both **title and the first question**,
  - message counts and live running / unread markers,
  - inline **Rename** and **Delete**, plus **+ New** and a **‹** back button.
- **In Advanced mode:** a **Chats** sidebar sits on the left (collapsible with `‹`, expandable again with `›`). On smaller screens use **☰ Conversations** in the top bar to open a slide-in drawer.
  - Filter by title, click **+ New conversation** to start fresh, click a row to open it, **double-click a title or click ✎** to rename it, or click **×** to delete a saved conversation (deleting a thread removes it from your list).
  - On a first turn DokTok gives the thread a short automatic title; once you rename it manually your title is kept.
- **Unread and running badges:** answers keep generating in the background even if you switch to another conversation. A spinner marks running threads, and if a thread finishes while you are looking elsewhere it gets an **unread dot** — and the **Chat** top-menu item shows an unread dot if the whole Chat tab was in the background.

### Who can see your threads
- **Each named user sees only their own conversations.** Another normal user in your tenant cannot list, open, rename, delete, or continue your thread — trying to access its ID returns "not found" (404).
- **Admins do not read other named users' conversations** either; an admin additionally sees legacy threads that have no owner assigned (`user_id` empty), for example older unowned records.
- **User-less API tokens** share a tenant-wide conversation pool (they have no personal user ID), so treat those as service accounts.

### Context across turns
- DokTok keeps the last **8 messages** of a thread verbatim. Older messages are folded into a compact running summary (using the fast model for Quick and the main chat model for Deep/Agentic) so long conversations still remember earlier context instead of forgetting it.
- When you return to Chat, it reopens your **last active thread** (remembered per user). Memory cards with a source conversation have a **Source chat ↗** link that jumps straight to `#/chat?thread=<id>`.

### Privacy: Incognito mode
Turn on **Incognito** in Advanced `+` options **before** starting a question (you must click **+ New** first if a saved thread is open). While Incognito is on:

- No thread or message is saved on the server — the conversation exists only in that page's memory and disappears on reset or reload.
- Nothing is recalled from or written to long-term memory — even a "Remember this: …" prefix is not saved.
- The agent's memory-search and internet-search tools are disabled.
- A warning banner reminds you that Incognito is on.

---

## 9. Known limitations and work in progress

These are **not yet** part of the product (tracked in open GitHub issues):

- **Hard-to-find titles or names glued by OCR (#1240):** keyword search inside chat retrieval currently filters on passage body text rather than titles/summaries, and OCR field numbers glued to names (like `1.Hanga`) can hide names from keyword matching. If chat misses a document you know is there, open **Search** (`#/search`) with a `title contains …` filter (see the [Memory & Conversational Search manual](memory-and-conversational-search.md)).
- **No file/image/audio attachments in chat (#502):** you cannot attach photos, voice recordings, or PDF files into the chat composer today. Inputs are typed text or live microphone dictation.
- **Web search is off by default and has no chat UI toggle yet (#1174):** the Agentic web-search tool only turns on when explicitly requested via the API (`web_search: true`) and only when your tenant's network-egress policy allows external calls and the web provider is enabled. There is currently no Web search toggle in the chat UI, and the level hint mentioning web reflects the capability when enabled — not an always-on feature.
- **Multi-agent graph "multi" mode set aside (#445):** the UI offers only Quick, Deep, and Agentic. The old `"multi"` backend name normalizes to the single-agent Agentic pipeline.

For details on memory learning, recall chips, deleting memories, and conversational Boolean search, see [Memory & Conversational Search](memory-and-conversational-search.md).

## Further reading and specs

- [Chat with documents — deep user & architecture guide](../architecture/chat-with-documents.md)
- [Animated chat pipelines (open in browser)](../architecture/chat-pipelines-animated.html)
- [Interactive chat & pipeline reference (open in browser)](../architecture/chat-with-documents.html)
- [Architecture overview: chat, memory & conversational search](../architecture/chat-memory-and-conversational-search.md)
- OpenSpec contracts: [Chat and Voice specification](../../openspec/specs/chat-and-voice/spec.md) and [Long-Term Memory specification](../../openspec/specs/long-term-memory/spec.md)
