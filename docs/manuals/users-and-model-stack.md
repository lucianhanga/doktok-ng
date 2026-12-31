# Users and Model Stack — Admin Walkthrough

This guide covers two of the three Admin sections — **Users** and **Model Stack** — for tenant administrators and operators. The third section, **DRP** (backups, drills and recovery), is covered by its own capability specification and backup operations docs ([`../operations/backup-and-recovery.md`](../operations/backup-and-recovery.md)). For navigation, Simple/Advanced and phone layout basics, see [`interface-simple-and-advanced-guide.md`](interface-simple-and-advanced-guide.md). The system contracts behind this page are [`users-auth-rbac`](../../openspec/specs/users-auth-rbac/spec.md) and [`admin-and-model-stack`](../../openspec/specs/admin-and-model-stack/spec.md).

## Getting to Admin

Open **Admin** in the laptop header bar, or on a phone tap **More → Admin**.

Admin has three pill links at the top:

- **Users** — `#/admin/users` (the default)
- **DRP** — `#/admin/drp`
- **Model Stack** — `#/admin/model-stack`

Useful URL rules:

- `#/admin` or an unknown Admin sub-address (for example `#/admin/nope`) is rewritten in place to `#/admin/users`. Query parameters are kept, and no extra browser history entry is added.
- The old `#/settings` bookmark redirects to `#/admin/model-stack` (query kept).
- Admin pages use **one fixed layout** — switching the header **Simple / Advanced** toggle does not change Users or Model Stack. DRP always renders its advanced view with its own mode toggle hidden.
- On phones (640 px wide or narrower), Admin uses the **full screen width** rather than the narrow centered column used elsewhere, and the three pills sit in an equal three-column row.

Admin APIs require the **admin** role (or a host token) for every request, including reads. Signed-in members below admin cannot load the admin data and get 403 errors. The Users panel also has a built-in read-only banner for non-admin roles if context ever reports one.

### Roles at a glance

| Role | What it can do |
| --- | --- |
| `viewer` | Read content endpoints (GET/HEAD); manage only their own preferences, own long-term memories and own history. Cannot upload/edit/delete content, chat turns or toggle document favorites (403). |
| `editor` | Everything in `viewer`, plus content changes: upload, metadata/tag edits, reprocessing, chat turns and document favorites. Cannot read Admin member/token lists or Settings/AI endpoints (403). |
| `admin` | Everything in `editor`, plus Admin pages: members, invitations, API tokens, per-user history oversight, memory purge and Model Stack tenant settings. |

**Platform owner (host static token):** deployment-spanning actions require a host-provisioned static token from `DOKTOK_TENANT_TOKENS`, never a browser login session JWT or a stored API token. Those actions are listing/provisioning tenants, saving **global** AI and OCR settings, running Ollama URL test/warm-up probes, and (unless separately enabled for DRP) platform operations. DRP operator actions also allow admin session JWTs only when the host sets `DOKTOK_DRP_ALLOW_ADMIN_JWT`.

## Users

### Header and tenant context

At the top of **Users** you see:

- **Tenant name** (falls back to the tenant ID if the tenant has no name row).
- **ID chip** — `ID <first 8 characters>…` with a **Copy** button that copies the full tenant ID and briefly changes its label to **Copied**.
- **Member count** — for example `4 members`.
- **Change password** — changes your own password (below).
- **Refresh** — reloads tenant context, members and API tokens.
- **Members** / **API tokens** segmented switch — swaps between the member grid and API tokens. The **+ Invite member** button appears only on **Members** and only for admins.
- A **Retry** banner appears at the top if tenant context or members fail to load; token list errors show inside the API tokens tab.

### Members grid and member sheet

Each member tile shows the display name (or the part of the email before `@`), the email, a status dot, `role · status` and `(you)` on your own tile. Dots are **green = active**, **amber = invited** (invitation not accepted yet) and **gray/muted = deactivated**.

Click a tile to open **Member details**:

- Role selector (`viewer`, `editor`, `admin`), current status text, **Last active** (`never` if none) and **Joined** date.
- Account actions: **Reset password**, **Revoke sessions**, **History**, **Purge memories**, and **Deactivate** (or **Reactivate** when already deactivated).

Changing the role dropdown normally applies straight away and shows a success toast (`Role updated to <role> for <email>`). Two role changes open a guard dialog instead — see **Role and account guards** below.

### Change your own password

Click **Change password** in the Users header. Enter **Current password**, **New password** and **Confirm new password**:

- New password must be **12 to 128 characters**. There are no composition rules (uppercase/digit/symbol rules are intentionally not used).
- The form checks matching passwords and length inline before calling the server.
- A wrong current password shows an inline error (`current password is incorrect`, HTTP 400) — **it never signs you out** because the API deliberately returns 400 rather than 401 here.
- Attempts are rate-limited (10 per minute per user, 20 per minute per IP); exceeding either returns HTTP 429 with `Retry-After`.
- On success you see **"Password changed. Your other sessions have been signed out."** The modal swaps your browser session to a freshly issued token and clears the fields. All your other session tokens are revoked immediately because the password set bumps your session token version. Your password itself is stored only as a salted scrypt memory-hard digest.

### How signing in and sessions work

- Password login is **opt-in** on the server. The login screen appears only when `/api/v1/auth/config` reports `login_enabled` (a signing secret is configured and strong enough outside local/dev/test). Without it, the app runs in token-injected / proxy mode and static tokens keep working unchanged.
- Login takes **tenant**, **email** and **password**. Success returns a signed bearer token with a default lifetime of **3600 seconds (1 hour)**. Every response error for a wrong password, unknown email or non-active account is the same generic `invalid email or password` (HTTP 401), and verification runs against a decoy hash for unknown emails so response timing does not reveal whether an account exists.
- Brute-force throttling runs before password checks: default **5 attempts/minute per (tenant, email)** and **20 attempts/minute per source IP** (a limiter set to 0 is disabled). Exceeding a limit returns HTTP 429 with `Retry-After`. Concurrent scrypt checks are capped (default 2) so floods cannot exhaust memory; overflow gets an immediate 429 with `Retry-After: 1`. Passwords longer than 256 characters at login are rejected with 422 before hashing.
- In the browser, the session token is kept in memory and mirrored to **tab storage**: it survives a page reload in the same tab, disappears when the tab closes, is not shared with other tabs, and is never written to persistent local storage or cookies. Any HTTP 401 from `/api/` while holding a session token clears the session and returns to the login screen. The session bar shows `Signed in as <email> (<role>)` with **Log out**.

### Inviting a member: link token or direct password

Click **+ Invite member** and fill in **Email** and **Role** (default `viewer`), then choose one of two modes:

1. **Send an invite link** (default) — "Recipient sets their own password via the link."
   - Creates the member in **`invited`** status and generates a one-time invitation token (32 random bytes, stored only as a hash) valid for **7 days (168 hours)** by default (`DOKTOK_AUTH_INVITE_TTL_HOURS` on the server).
   - The success sheet shows the **raw token string** (not a full clickable URL) with an expiry timestamp and the note *"Share it with the invitee; they redeem it to set a password."*
   - **How it is redeemed today:** the web UI has no invite-code entry form on the login screen, so redeeming uses the API endpoint `POST /api/v1/auth/accept-invite` (no auth header needed) with `{"token": "<token>", "password": "<12–128 chars>", "display_name": "optional"}`. On success the account becomes `active` and can sign in normally.
   - Invalid, expired or already-used tokens — or an invite belonging to someone who is no longer `invited` (for example deactivated after being invited) — all return the same generic HTTP 400 `invalid or expired invitation`, and an already-deactivated user is never re-activated by an invite. Weak passwords (outside 12–128) return 422. Acceptance is atomic even if two people submit the same token at once.
2. **Create directly with a password now** — "Account becomes active immediately."
   - Shows **Initial password** with **Generate** (16 random characters from an unambiguous alphabet) and **Show/Hide**.
   - Creates an active member with that password and reveals the password once so you can share it. Password length rules (12–128) are enforced by the server (422 if too short/long).

Email must look valid (at least 3 characters and contain `@`); direct mode also needs a non-empty password, otherwise the submit button stays disabled. Adding an email that already exists in your tenant returns **409 Conflict**.

**One-time secret box (both modes, and tokens below):** shows the secret once with **Copy** and **Done**. Pressing **Done** before copying shows *"Not copied. Press Done again to dismiss anyway."* — press Done a second time if you really want to close without copying. After Done, the member list refreshes.

### Member actions in the sheet

- **Reset password** — Enter a new password (or click **Generate** to create a 16-character one), with Show/Hide. **Set password** stays disabled while the field is empty. The sheet reminds you: *"This also revokes their active sessions."* Resetting bumps the member's session token version, invalidating all their current login tokens. If you generated the password, it is revealed once in the secret box after saving; if you typed it yourself, you get a `Password reset for <email>` toast instead. Requires 12–128 characters (422 otherwise).
- **Revoke sessions** — Opens a confirmation dialog explaining that all active login sessions on other devices are logged out immediately, **their password stays unchanged** and they can sign back in. A checkbox **"Also revoke user's API tokens"** is **off by default**; Cancel is focused first. Confirming bumps the session token version (without touching password or invitations). With the box checked, all active user-bound API tokens for that member are also revoked and the toast notes `(user API tokens also revoked)`; the token list refreshes.
- **History** — Opens a wide **`History — <name>`** sheet loaded only for that member. It shows:
  - **Summary counts** and a **View activity** button that jumps to the Activity tab filtered to that person (`#/activity?actor=<userId>`).
  - Their **search history** with delete-one and confirmed **clear all** (with `Search entry deleted` / `Cleared N search entries` toasts).
  - **Recently viewed documents** and **recent chat threads** (titles, times and message counts).
  - It **never** shows chat message bodies or memory text. Cross-tenant or unknown targets return 404 and admins only (403 for non-admins).
- **Purge memories** — Opens a confirmation sheet stating all long-term memories of that user are permanently deleted **without ever displaying them**, their chats and documents are not deleted, and it cannot be undone. Confirming deletes only that user's memory pool, shows `Deleted N memories for <email>` in a 5-second toast, and writes an audit entry with actor ID, target user ID and count only. Their own browser-local state is untouched.
- **Deactivate / Reactivate** — Deactivating asks for confirmation that *"This immediately blocks all their sessions and API tokens."* It is true on the next request: both session JWTs and user-bound API tokens fail with HTTP 401 `user is not active`, regardless of expiry. A **deactivated** member can be brought back with **Reactivate** (one click, toast `Reactivated <email>`); their password and documents remain as before, but old pre-deactivation session tokens only work again if still within TTL and token version — they can always log in fresh with their password.

### Role guards, self-demotion and last-admin protection

- **Self-demotion** (removing your own `admin` role when at least one other active admin exists): opens *"Remove your own admin role?"* warning that you may lose access to the page. You can confirm with **Change my role**. Your role changes in the registry and subsequent requests immediately use the lower role.
- **Demoting the last active admin**: the confirm dialog titled **"Change role — guard check"** shows a red banner — *"This account is the last active admin. Demoting it is blocked — promote another admin first."* — and **Confirm role change is disabled**. Direct API calls also return HTTP 400.
- **Self-deactivation**: your own **Deactivate** button is disabled with tooltip *"You cannot deactivate your own account"*, and the server returns HTTP 400 `you cannot deactivate yourself`.
- **Deactivating another last active admin**: the confirmation sheet adds *"This tenant will have no active admin left."* and a banner suggesting you promote another admin first, but leaves **Deactivate** clickable (only self-deactivation and last-admin *demotion* are hard-blocked by the API).
- Member administration is **tenant-scoped**: targeting a user ID in another tenant returns 404, never touching that user. Only platform admins may pass a different `tenant_id` when creating a user via the API (unknown tenant returns 404); the Users UI deliberately has **no target-tenant picker**.

### API tokens

Switch to **API tokens** under Users. Non-admins see *"Administrator role required to issue or revoke API tokens."*

**Issuing a token:**

1. **Name** (optional label for the script/integration).
2. **Scope**: `Tenant-scoped` (default — a machine credential not tied to a person) or a specific **member's email** (user-bound).
3. **Role**: `viewer` (default), `editor` or `admin`.
4. Click **Issue token**.

Two inline notes help you choose the right combination:

- Tenant-scoped + `admin`: *"A tenant-scoped token with the admin role is a full-access machine credential - prefer viewer or editor unless the integration truly needs administration."*
- Member-bound scope: *"The role applies to tenant-scoped (machine) tokens only; a user-bound token acts with the user's own role."*

**Scope, role and expiry behavior in the backend:**

- **User-bound tokens** resolve to the bound user's ID and **always act with that user's current role** from the registry — the role dropdown value stored on the token row is ignored for them. They also inherit the user's status: deactivate the user and their user-bound tokens stop working immediately.
- **Tenant-scoped (user-less) tokens** use the **role stored on the token row** (`viewer` by default) for RBAC checks. They have no `user_id`, so they get HTTP 403 on endpoints that require a named user (such as `/auth/me` and `/me/history`), and fall back to a token-specific principal for personal buckets like memory and preferences.
- **Host static tokens** (`DOKTOK_TENANT_TOKENS`) resolve to tenant admin and platform tier. They are compared in constant time, and with no tokens and no registry configured the API fails closed with 503.
- **Expiry:** issued API tokens have **no automatic expiration**. They stay valid until revoked (or until their bound user is deactivated).
- **Storage:** the plaintext token (256 bits of randomness) is returned **exactly once** at creation in the secret box (`Store this token securely; it is shown only once.`). Only its SHA-256 hash and first 8 characters (`token_prefix`) are stored.

**Token list and revocation:**

Each row shows name (or `(unnamed)`), `active` or `revoked` badge, **Prefix** (`<8 chars>…`), **Scope** (member email or `tenant`) and **Role** (`per user` for member-bound tokens, otherwise the token's role). Plaintext secrets never appear in lists.

Click **Revoke** on an active token, then confirm **Revoke** in the **"Revoke API token?"** sheet (*"Revoking ... immediately stops it from authenticating."*). On the next request the token gets 401 `invalid token`, the row stays in the list marked `revoked` (with no further Revoke button), and an audit entry records the actor and token ID. Token issue, role change, invite, password, session and status events are all audited without secrets.

## Model Stack

Open **Admin → Model Stack** (`#/admin/model-stack`). It loads the model catalog, your tenant's effective AI settings and the global OCR settings (plus a best-effort hardware recommendation for OCR). Non-admin roles get an error banner with **Retry** because the Settings router requires admin.

### Layout, summary and filters

- **Summary line:** `All 6 editable stages follow tenant defaults · embedding & OCR are global` when nothing differs from tenant defaults, or `N of 6 stages have tenant overrides · embedding & OCR are global`. To the right, **Tenant key:** shows `set`, `using host key`, `none` or `remove queued`.
- **Filter chips:** **All stages** and **Overrides only (N)**. With `Overrides only` and no overrides, you see *"No tenant overrides right now — all stages follow defaults."*
- **Privacy banner:** when remote egress is actually usable (`egress_active`), an amber banner warns that a remote model is active so document content and chat context are sent off-host.
- **Tiles:** the six purpose tiles sit in the main grid, then a **"System, keys & policy"** section holds **Embedding**, **OCR**, **OpenAI API key** and **No-egress** tiles. At the bottom is a **Checked `<timestamp>`** line from the latest health run.

### How defaults and overrides are layered

Each stage resolves independently per request (no backend restart needed for chat/RAG model selection; worker pipeline models reconcile/restart on their side):

1. **Tenant override** — saved by your tenant admin on this page.
2. **Console-global saved settings** — saved by the host console (`PUT /settings/ai`, platform token only).
3. **Environment defaults** — server configuration defaults.

Special rules:

- **Question understanding (quick)** inherits the effective **Document interrogation** model at a layer where it was never explicitly set. Newer UI saves keep it explicit, and the server back-fills missing `quick` on legacy rows for display.
- **Embedding** and **OCR** are **deployment-global only** — tenants never override them. Embedding model choice is read-only because changing it would require re-indexing the entire corpus (vector dimension is fixed by the index). OCR settings (engine and parallel OCR processes) are global too; parallelism changes apply live (~15 s), an engine change applies on the next worker restart, and the OCR sheet shows a device recommendation (engine, concurrency and why) based on CPU vendor, core count, RAM and NVIDIA GPU presence.

### The six editable stages and tile sheets

Click any stage tile to open its editor sheet. Tiles show model name, `default` or `override` tag, `reasoning · <context> ctx` and `Default: <default model>`.

| Stage title (tile) | What it drives |
| --- | --- |
| **Data pipeline** | Feature extraction during ingestion: titles, dates, categories and structured records. |
| **Document interrogation** | RAG chat, agents, tools and structured answers over your documents. |
| **Question understanding (quick)** | Fast question rewriting/correction in chat, quick answers, counts, summaries and search refinement. |
| **Entity recognition (NER)** | Finding people, organizations and places in documents. Catalog includes local GLiNER span model (no egress) and remote OpenAI options. |
| **Knowledge graph (relations)** | Extracting relationships between entities. Catalog includes local GLiNER-Relex (no egress) and remote OpenAI options. |
| **Reranker** | Reordering retrieved passages by relevance before writing the answer (local Qwen3-Reranker 0.6B default or 4B; listwise LLM reranking for `llm`/`ollama`). |

Inside a purpose sheet:

- **Header** shows `Default: <provider> · <model>` and a `default` or `override` tag (comparing full settings against the tenant default layer, not just model name).
- **Model dropdown** — `Use default` plus the catalog options for that stage. Selecting a model keeps the current context size **only if the new model supports it**; otherwise context resets to the model's **first** catalog context entry (for `gpt-6-luna`, contexts are listed in the dropdown sorted ascending as 128,000 / 200,000 / 256,000 / 512,000 / 900,000, while switching to it picks its catalog first entry of **256,000** — safely below the 272k price cliff). For local Ollama Qwen3.6 27B options, budgets are 8,192 / 16,384 / 32,768.
- **Reasoning dropdown** — `Use default` plus `off`, `low`, `medium`, `high`. Disabled when the selected model has `supports_reasoning: false` (GLiNER, GLiNER-Relex and Qwen rerankers). `off` maps to Ollama thinking off (except specific MoE architectures that require thinking for structured output, where it stays on) and to OpenAI's lowest effort (`minimal` or `none` depending on model family).
- **Context dropdown** — token context budget options supported by the model, shown sorted ascending with thousands separators (`8,192 tokens` etc.). Chat prompt/history packing uses this effective RAG context budget for the caller's tenant.
- **Status messages:**
  - `✖ Blocked by no-egress` — explains OpenAI or a non-local Ollama server would send data off this host.
  - `⚠ Needs an OpenAI API key` — OpenAI selected but no key found in the tenant's effective key chain.
  - `⚠ Sends data off-host` — remote model is configured and usable; content leaves the host.
- **OpenAI Test row** — when the purpose uses `openai`, a **Test** button appears with the note `probes the saved key chain`. It tests the currently effective stored key (tenant → global → environment), not unsaved draft text, and reports `✓ key valid — ...` or `✖ ...`.

Closing a sheet (**Done**, **×**, Escape, clicking outside, or browser/phone **Back**) only closes the editor. Nothing is sent to the server until you click **Save** in the bottom bar. Back returns to the page underneath instead of leaving Admin.

### Ollama URL field: Test, Warm up and Reset to default

When a stage's selected provider is `ollama`, its sheet shows **Ollama server URL**:

- Leaving the field **blank** stores `null` (inherit the host's default Ollama URL, shown as the placeholder).
- **Test** — checks server reachability via its model-list endpoint (5-second timeout) **without loading any model**, and reports whether your selected model is installed (an untagged name like `qwen3` matches any tag of that repo). Results appear as:
  - `OK — reachable - N model(s) installed; model '...' is installed`
  - `Warning —` when the server is reachable but the model is **not** installed (includes the `ollama pull <model>` hint)
  - `Failed —` on connection failure, 5s timeout, non-2xx response or bad payload
- **Warm up** (shown when a model is set) — asks Ollama to preload the model into memory (empty prompt, 20-second total / 5-second connect timeout). Shows `Warming up…` while busy, then `OK — model '...' loaded` or a failure reason. Large cold models can exceed 20 s.
- **Reset to default** — clears the custom URL in the draft back to `null` (disabled when already blank). Still needs bottom **Save** to persist.

**Server-side probe restrictions (important):**

- URL validation rejects non-`http(s)` URLs and hosts resolving to link-local/cloud-metadata or unspecified IPs (e.g. `169.254.x.x`, `0.0.0.0`) with **422**. Unresolvable compose service names are allowed to pass settings validation so Docker networking can resolve them at call time.
- Because these endpoints connect to caller-supplied URLs (SSRF risk, hardened under closed issue #1213), the server restricts **test-ollama** and **warmup-ollama** to **platform admins (host static tokens)**. If you are signed in with a normal tenant-admin session JWT, clicking Test or Warm up returns a 403 permission message — and background health probes for Ollama purposes (see below) also report failing (`✗`) for that reason. Tenant model overrides themselves save fine for tenant admins.
- Remote (non-loopback) probe targets are also refused with **422** whenever the caller's effective no-egress is on, and upstream error response bodies are logged server-side only rather than reflected back to the caller.

### Global Embedding and OCR sheets

Both tiles carry a **`global`** tag and are **read-only** in the Model Stack UI:

- **Embedding (index)** — shows `deployment-global (read-only)`, context size and the current embedding model (also with its health indicator), plus the note that changing it requires re-indexing the whole corpus.
- **OCR** — shows engine, parallelism (and parallel OCR process count), scope `deployment-global (read-only)`, and **Recommended for this device:** `<engine> @ <N> parallel — <reason>` when the hardware recommendation loaded.

### Tenant OpenAI API key: write-only, test and remove

Open the **OpenAI API key** tile (`tenant` tag). The tile and sheet never show the saved key — only its status:

- Tile shows `tenant key set` (or `using host key` when falling back to host settings; `remove queued` while a removal is pending) and `host key configured` / `not configured`.
- **Tenant key status** in the sheet reads `configured (write-only)`, `using deployment key` or `Will be removed on Save`.
- **Key input** is a masked password box (autocomplete off). It is **disabled** unless at least one of the six draft stages is set to OpenAI, with the hint *"Only needed when a stage uses an OpenAI model."* Leaving it blank keeps the saved key unchanged.
- **Test** in this sheet is enabled only when the key input is non-empty and an OpenAI stage is in the draft. It probes your candidate key against the configured OpenAI-compatible base URL (10s timeout, listing models) and reports `✓ ...` or `✖ ...` without echoing the key. Under no-egress this remote probe is refused with **422** (testing a key contacts OpenAI off-host); with no candidate or stored key at all, the server returns `ok: false` with `no API key provided or stored` **without making any network call**.
- **Remove tenant key** (shown when a tenant key is set or queued) queues removal and turns into **Undo remove**. Clicking **Save** sends an empty string to clear the stored tenant key so requests fall back to the deployment key; **Undo remove** cancels the queue locally with no server call.
- **Storage and precedence:** keys are stored encrypted at rest (using `DOKTOK_SECRETS_KEY`) and decrypted only server-side. Effective key resolution is **tenant key → console-global saved key → environment OpenAI key**.
- Saving a new key happens via the bottom **Save** bar — typing a key is part of what marks the page dirty. Note that key input only saves automatically when a draft stage uses OpenAI (see save rules below).

### No-egress policy, host lock and 422 validation

Open the **No-egress** tile (`policy` tag). It shows `ON (local-only)` or `OFF`, with subtitle `tenant policy` or `locked by host (no_egress_lock)`.

Inside the sheet:

- Posture banner reads **Data stays on this host** or **Remote models permitted**.
- Switch label: **Keep data on this host (no-egress)** — *"Applies to your tenant on Save. Blocks OpenAI and off-host Ollama providers."*
- If the host sets `DOKTOK_NO_EGRESS_LOCK`, the switch is disabled and a warning banner explains it is enforced by the host and cannot be turned off here.
- If no-egress is on in the draft while one or more stages still select OpenAI, an amber warning tells you Save will reject those stages until switched to local models.

**How the policy is resolved and enforced:**

- Effective tenant no-egress: **host lock forces ON** → else tenant override → global stored value → environment `DOKTOK_NO_EGRESS` default (which defaults to `true`).
- A "egress" destination is either **provider = `openai`** (always remote) or an **Ollama URL whose host is not loopback**. Loopback means `localhost`, `ip6-localhost` or an IP in `127.0.0.0/8` / `::1`. LAN IPs and Docker service hostnames (like `http://ollama:11434`) are treated as off-host today (loopback/compose equivalence is an open follow-up, issue #1175).
- **On Save:** the server merges your submitted override onto the effective stack and validates it against the **resulting** tenant no-egress posture. If no-egress is on and any stage (or embedding URL on a global save) would egress, Save returns **422** with code `egress_not_permitted` and a list of per-purpose violations (`openai_selected` or `remote_ollama_url`). Nothing is saved. The UI displays a top error banner plus red per-stage lines such as `OpenAI is not permitted while no-egress is on.` and `That Ollama server is off this host and not permitted while no-egress is on. (http://...)`.
- Turning no-egress off while host lock is enabled returns **422** with code `no_egress_locked`.
- **At runtime (defense in depth):** chat and pipeline model clients whose destination would egress under no-egress are replaced with a fail-closed guard that raises an egress-blocked error instead of sending prompts off-host. (Open items around embedder/worker offline flags are tracked in #1175 — see below.)
- **Audit trail:** saving AI settings or tenant overrides logs a non-secret summary (provider/model names, key updated/cleared, no-egress change — never keys). When usable egress transitions from inactive to active, an extra **warning** severity audit event lists which purposes can now send data off-host.
- **Status bar warning:** when effective no-egress is off for the caller, the bottom status bar shows a red warning (`⚠ No-egress is off — document data may be sent to external services`, or compact `⚠ Egress off` on phone).

### Saving diffs, dirty state and Reset to defaults

Bottom save bar:

- Left text shows **Unsaved model changes** (highlighted) when any of the six draft purposes differs from last saved settings, `no_egress` changed, or a new key was typed / removal queued; otherwise **Saved · N overrides**.
- **Save** is disabled while clean or saving (`Saving…` while running). On Save, the UI builds a diff against the **tenant defaults** (`tenant_defaults`, i.e. console-global saved settings over environment defaults): stages matching tenant defaults are sent as `null` (inherit default) and differing stages are sent in full, along with the tenant `no_egress` flag and key changes (`""` to clear, new string to replace — note the UI only includes a typed new key when at least one draft stage uses OpenAI).
- After a successful save you get a green 5-second toast **"Saved for your tenant."** and the key input clears. On 422 egress errors, per-stage violation lines appear inside open sheets or in a summary block for other stages, and disappear as you edit the offending stage.
- **Reset to defaults** is enabled only when your tenant currently has a saved override (`override` non-null). It deletes the entire tenant override row **and your tenant's own OpenAI key**, then shows **"Back to the deployment defaults."** All six stages return to the console-global or environment defaults.

### Model health probes and caching

On load (and whenever saved effective settings change), Model Stack checks the six purposes plus embedding and shows a small status icon per tile (and on the embedding row):

- `…` (`checking`) while probes run
- `✓` (`working`) when healthy — Ollama URL reachable and model installed, OpenAI effective key chain valid, or a local non-HTTP model type (GLiNER, GLiNER-Relex, Qwen reranker) that needs no HTTP probe
- `✗` (`failing`) when unreachable, model missing, probe refused (403/422) or key invalid

Results are cached **in memory for 60 seconds**: leaving and re-entering Model Stack within a minute — or saving settings inside that same 60-second window — reuses the cached results and `Checked <timestamp>` line without re-probing. Once 60 seconds have passed, the next panel load or saved-settings update runs fresh probes. Remember the platform-token rule above: for browser sessions logged in as a tenant admin, Ollama probe endpoints return 403, whereas the OpenAI key test endpoint (`test-openai`) works for any admin role (it is not restricted to platform admins, though it still returns 422 under tenant no-egress).

## Related references

- Specs: [`users-auth-rbac`](../../openspec/specs/users-auth-rbac/spec.md), [`admin-and-model-stack`](../../openspec/specs/admin-and-model-stack/spec.md)
- Architecture overview: [`../architecture/users-admin-and-model-stack.md`](../architecture/users-admin-and-model-stack.md)
- ADRs: [ADR-0008 token auth](../adr/ADR-0008-token-authentication.md), [ADR-0014 runtime AI model selection](../adr/ADR-0014-runtime-ai-model-selection.md), [ADR-0024 tenant users and RBAC](../adr/ADR-0024-tenant-user-management-and-rbac.md), [ADR-0025 platform-owner tier](../adr/ADR-0025-platform-owner-tier.md)
- Operations: [`../operations/security-runbook.md`](../operations/security-runbook.md) (privacy posture, exposure checklist, IAM), [`../operations/install-mobile-app.md`](../operations/install-mobile-app.md)
