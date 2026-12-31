# Architecture: Users, Admin and Model Stack

This document describes how identity, authorization, personal per-user state and per-tenant AI model configuration fit together in DokTok NG today. It complements the code-level spec contracts (`openspec/specs/users-auth-rbac/spec.md`, `openspec/specs/admin-and-model-stack/spec.md`, `openspec/specs/ui-shell-and-preferences/spec.md`) and the operator manual (`docs/manuals/users-and-model-stack.md`).

Design sources:

- [ADR-0008 — Token Authentication](../adr/ADR-0008-token-authentication.md): bearer token → tenant resolution, fail-closed posture, constant-time static map comparison.
- [ADR-0024 — Tenant and user management with login, RBAC and per-user state](../adr/ADR-0024-tenant-user-management-and-rbac.md): user registry, password login, roles, invitations, preferences, audit attribution (extended by ADR-0025).
- [ADR-0025 — Platform-owner tier](../adr/ADR-0025-platform-owner-tier.md) (as revised): deployment-spanning surfaces belong to **host-provisioned static tokens only**; the earlier `users.is_platform_admin` flag was dropped in migration `0055_drop_user_platform_admin.sql`.
- [ADR-0014 — Runtime AI model selection](../adr/ADR-0014-runtime-ai-model-selection.md) (revised for epic #708): per-purpose models with opt-in OpenAI, now resolved per tenant. See also [ADR-0006 (local-first / no-egress)](../adr/ADR-0006-local-first-no-egress-security.md), [ADR-0007 (multi-tenancy)](../adr/ADR-0007-multi-tenancy-shared-db-tenant-id.md) and [ADR-0027 (long-term memory)](../adr/ADR-0027-mem0-long-term-memory.md).
- Operational controls, exposure checklist and incident response: [`security-runbook.md`](../operations/security-runbook.md).

## 1. Hexagonal placement

Following the repository's hexagonal layout:

- **Ports & schemas:** `contracts/doktok_contracts/` defines `TenantRegistry`, `AppSettingsRepository`, `UserPreferenceRepository`, `AuditLogRepository` and schemas such as `TenantContext`, `User`, `ApiToken`, `Invitation`, `AiSettings`, `TenantAiSettings`, `AiSettingsResponse` and `ModelCatalog`.
- **Domain logic:** `core/doktok_core/security/` (token/JWT resolution, password KDF, sessions, role enum/ranks, egress policy, HKDF key separation) and `core/doktok_core/settings/` (`catalog.py`, `effective.py`, `bootstrap.py`, `runtime.py`). Import-linter keeps HTTP and Postgres imports out of domain rules.
- **Storage adapters:** `storage/postgres/` with additive, monotonic SQL migrations (see table below) and repositories in `repositories.py`.
- **HTTP adapters:** `apps/backend/doktok_api/routers/` (`auth.py`, `admin.py`, `preferences.py`, `history.py`, `memory.py`, `settings.py`) plus `dependencies.py` and router wiring in `main.py`.
- **UI adapters:** `apps/ui/src/` (`AuthGate.tsx`, `session.ts`, `LoginScreen.tsx`, `AdminShell.tsx`, `AdminUsersPanel.tsx`, `ModelStackPanel.tsx`, `ModeToggle.tsx`, `mode.ts`, `persist.ts`, `ThemeToggle.tsx`).

### Data model migrations

| Migration | Tables / columns it introduced |
| --- | --- |
| `0002_tenant_scoping.sql` | `tenant_id` columns on core tenant tables |
| `0004_audit_events.sql` | `audit_events` activity trail |
| `0043_tenant_user_registry.sql` | `tenants`, `users`, `api_tokens` |
| `0046_user_credentials.sql` / `0047_user_roles.sql` | `users.password_hash` / `users.role` |
| `0048_user_preferences.sql` | `user_preferences` keyed by `(tenant_id, subject, key)` with `jsonb value` |
| `0049` (invitations) | `invitations` (token SHA-256, expiry, `accepted_at`) |
| `0053_api_token_role.sql` | `api_tokens.role` (least-privilege user-less token role) |
| `0055_drop_user_platform_admin.sql` | Removes `is_platform_admin` (platform tier is static-token only, ADR-0025) |
| `0056_tenant_ai_settings.sql` | `tenant_ai_settings` (`tenant_id` PK FK → `tenants` cascade delete, `jsonb value`) |
| `0075_user_search_history.sql` / `0077_user_document_favorites.sql` | Per-principal search history and document favorites |

Secret material stored in PostgreSQL is never stored as plaintext for API tokens or invite tokens (SHA-256 digests only). OpenAI API keys are **encrypted at rest with Fernet**, using an HKDF-SHA256 subkey derived from `DOKTOK_SECRETS_KEY` for the `fernet` purpose (`core/doktok_core/security/keys.py` `derive_key` with salt `doktok-ng-key-separation-v1`, purposes `fernet | jwt | manifest | fingerprint`). Passwords use stdlib `hashlib.scrypt` (`N=2^17`, `r=8`, `p=1`, 16-byte salt, self-describing `scrypt$N$r$p$salt$dk` strings, ~128 MiB memory hard per check; verification caps N≤2^18, r≤16, p≤8 and input ≤1024 chars).

## 2. Authentication

### The single resolution seam (`dependencies.py: require_tenant` → `security/auth.py: resolve_credential`)

All protected `/api/*` endpoints depend on `require_tenant`, which accepts only `Authorization: Bearer <credential>` (missing header → 401 with `WWW-Authenticate: Bearer`). If **neither** `DOKTOK_TENANT_TOKENS` nor a registered `TenantRegistry` exists, it fails closed with **503** (`authentication is not configured`).

`resolve_credential` dispatches by shape:

1. **Session JWT** (contains two `.` characters) → verified first with `decode_access_token` when a JWT secret is available. A bad or expired JWT does not short-circuit lookup — it falls through to the opaque token tiers (an opaque token never has two dots, so there is no ambiguity).
2. **Stored API tokens** (DB registry): SHA-256 digest of the presented token looked up against `api_tokens.token_sha256` (indexed UNIQUE), ignoring revoked rows. Only the 8-character prefix is kept for display.
3. **Static tenant map** (`DOKTOK_TENANT_TOKENS`): fallback for single-tenant/operator setups. Compared with `secrets.compare_digest` across all configured entries (no early short-circuit on mismatch) so timing does not leak which prefix matched. Resolves with `user_id=None` and `via="static"`.

Resolution produces `TenantContext(tenant_id, user_id, platform_admin, token_role, token_id, via)`:

- `platform_admin` is set to **True only when `via == "static"`**. Session JWTs and DB API tokens are never platform admins.
- Tenant identity comes **only** from the credential — never from a query parameter, body field or header chosen by the caller (one deliberate admin-only exception: platform admins creating a member with an explicit target `tenant_id`, checked against `require_platform_admin`-equivalent `caller.platform_admin` in `admin.py`).

### User-bound active and version checks

When a credential resolves with `user_id` (a session JWT or a user-bound API token) and a registry is present, `require_tenant` performs two per-request checks against the registry **on every call** (no caching of status):

1. `registry.get_user(tenant_id, user_id)` must exist with `status == "active"` — otherwise HTTP 401 `user is not active`. This immediately kills sessions and user-bound API tokens of **deactivated** users and prevents `invited` (not-yet-accepted) users' credentials from being used, regardless of token TTL.
2. For `via == "jwt"` only: the JWT claim `tv` (default 0 when absent) must equal `session_token_version(...)` from the registry — otherwise HTTP 401 `session is no longer valid`.

Changing a password, an admin password reset and admin **Revoke sessions** all bump the stored token version, immediately invalidating previously issued session JWTs without needing a server-side session store. Revoking static tokens requires changing env and restarting (documented trade-off in ADR-0008); DB tokens revoke instantly.

### Password login and sessions (`routers/auth.py`, `security/sessions.py`, `security/passwords.py`)

- **Opt-in secret:** `effective_jwt_secret(settings)` returns `DOKTOK_AUTH_JWT_SECRET` if set, otherwise a base64 HKDF-SHA256 `jwt` subkey of `DOKTOK_SECRETS_KEY` (purpose-separated so session signing never reuses the raw envelope-encryption key). With neither, login is disabled: public `GET /api/v1/auth/config` returns `{"login_enabled": false}` and `POST /auth/login` returns **503**.
- **Weak dedicated secret gate (F-35 / #647):** outside `env` in `{"local", "dev", "test"}`, a dedicated `DOKTOK_AUTH_JWT_SECRET` shorter than **32 bytes** is treated as empty by `effective_jwt_secret` — so neither login nor JWT verification uses a brute-forceable HS256 key. Derived `jwt` subkeys are always 32 bytes.
- **Tokens:** `issue_access_token` signs HS256 JWTs with `typ: "access"`, `sub` (user id), `tenant`, `iat`, `exp` and `tv` (token version). `decode_access_token` verifies signature with `algorithms=["HS256"]` (preventing algorithm confusion) and checks `exp` strictly (`<= now` rejected) and non-negative integer `tv`. Default `auth_access_ttl_seconds` is **3600** (1 hour).
- **Password policy:** `validate_password` enforces **12–128 characters**, no composition rules (NIST SP 800-63B). Applied at invite acceptance, admin create/reset and own password change; login only verifies (never rejects a legacy shorter password at schema level, but schema caps login password length at 256 chars → 422 before scrypt).
- **Non-enumeration:** failures for unknown email, wrong password or non-active user all return **401** `invalid email or password`. Unknown-email requests verify against a precomputed `_DECOY_HASH` so scrypt timing is spent in both paths.
- **Rate limits and capacity caps (before scrypt):**
  - Per-IP bucket (`login_ip_limiter`, default `DOKTOK_LOGIN_IP_RATE_PER_MINUTE = 20`) and per-account bucket (`login_acct_limiter`, default `DOKTOK_LOGIN_RATE_PER_MINUTE = 5`) keyed by `acct:<sha256(tenant:lower(email))>` (raw email never placed in bucket keys). Exceeded → **429** with `Retry-After`; setting either rate to 0 leaves that limiter `None` (disabled). These are throttle-only, never permanent account locks.
  - `_client_ip` uses `X-Forwarded-For` only when `trusted_proxy` is true, taking the **rightmost** (proxy-appended) hop — spoofed leftmost client values cannot dodge the bucket.
  - `login_verify_semaphore` (non-blocking `threading.Semaphore`, `login_max_concurrent_verifies` default **2**, floored at 1) bounds concurrent memory-hard checks; overflow gets immediate **429** with `Retry-After: 1`. This avoids exhausting Starlette's sync threadpool (~40 threads) under cross-IP floods.
- **Audit hygiene (#1212):** successful login audits tenant and actor from the verified user row. Failed login for a known user audits in `user.tenant_id`; failed login for an unknown user is written under fixed tenant key `"system"` with `actor="anonymous"` (never touching the caller-supplied `tenant_id`). Failure audit DB writes are token-bucket throttled per IP (**6/min**) and anonymous failures globally (**60/min**) with bounded map eviction. Passwords and raw tokens never appear in audit details.

### Invitation acceptance and own password change

- `POST /api/v1/admin/invitations` (admin only) creates an `invited` user and an `invitations` row with `token_sha256` and `expires_at` (`auth_invite_ttl_hours`, default **168h = 7 days**), returning plaintext once. Duplicate email in tenant → **409**.
- `POST /api/v1/auth/accept-invite` is public and unauthenticated (the invite token is the credential). It validates password length (422 otherwise) and checks token unused/unexpired and user `status == "invited"`. `registry.accept_invitation` performs the conditional claim, password-hash write and activation **as one atomic unit**, so concurrent accepts cannot both succeed and a deactivated user cannot be re-activated. Failures all return the same **400** `invalid or expired invitation`.
- `POST /api/v1/auth/change-password` requires `AuthenticatedUser` (`require_user` → user-bound credential; 403 for tenant-only tokens). It verifies the current password against the stored digest, returning **400** `current password is incorrect` on mismatch so the SPA's global 401 handler does not log the caller out. It applies its own throttle (10/user/min, 20/IP/min → 429 + `Retry-After`), validates new password (422), bumps `token_version` via `set_user_password` and returns a **fresh JWT at the new version** so the current session stays signed in while all other sessions die.
- `GET /api/v1/auth/me` requires a user-scoped credential and returns `PublicUser` (id, tenant_id, email, display_name, role) — never `password_hash`; 401 if the user row disappeared.

## 3. Roles and permission checks (`roles.py`, `dependencies.py`, `main.py`)

### Role model

Three ordered roles in `Role`: `viewer` (rank 0) < `editor` (rank 1) < `admin` (rank 2). `parse_role` fails closed to `viewer` on unknown or missing strings.

`resolve_caller_role` decides a caller's effective role:

- **User-less DB API token** (`user_id is None` and `token_role` set): its stored `token_role` (#645 least-privilege machine credentials). Invalid stored values still parse to `viewer`.
- **User-less static token** (no `token_role`): `admin` (local-first single-operator / platform tier, ADR-0025).
- **User-scoped caller** (`user_id` set): looks up the user row's current `role` in the registry (authoritative and revocable). No registry or missing user → `viewer` (fail closed). For user-bound API tokens this **ignores the role column stored on the token row** — the member's current role governs.

### Enforcement layers

1. **Router-level method-aware write guard (`make_write_guard(minimum)`):** wired at `app.include_router` in `main.py` so no handler can forget it.
   - Safe methods (`GET`, `HEAD`, `OPTIONS`) always pass for authenticated callers.
   - Unsafe methods (`POST`, `PUT`, `PATCH`, `DELETE`) require `role_at_least(role, minimum)` else **403** `this action requires the '<role>' role`.
   - Applied with `Role.EDITOR` on `ingestion`, `documents`, `audit`, `search`, `entities`, `stats`, `chat`, `tokens` (faceted token suggest/search — unrelated to API tokens), `tags`, `features`, `categories`, `aggregate`, `visualizations`.
   - `search_query` (conversational AST read-only POSTs) and `preferences`, own `memory`, `history`, `caller_info` are mounted **without** `editor_writes` (with per-handler guards as appropriate).
2. **`require_admin`:** requires `role >= admin` for **all** HTTP methods, including reads. Mounted on `admin.router` (administration) and `settings_router.router` (settings — because settings GET responses expose model topology, host URLs and DRP paths). It also self-gates the admin history handlers (`AdminUser` annotation in `history.py`) and the memory admin purge sub-router mounted at `/api/v1/admin`.
3. **`require_user`:** rejects `user_id is None` with **403** `user authentication required (log in via /api/v1/auth/login)` (used on `/auth/me`, `/auth/change-password` and `/me/history*`).
4. **`require_platform_admin`:** requires `tenant.platform_admin is True` (host static token) AND `role >= admin`. Used on:
   - `GET/POST /api/v1/admin/tenants` and cross-tenant `tenant_id` in `POST /admin/users` (via `caller.platform_admin` check)
   - `PUT /api/v1/settings/ai` (global AI settings and host no-egress toggle and console-global OpenAI key)
   - `PUT /api/v1/settings/ocr` (deployment-global OCR engine/concurrency)
   - `POST /api/v1/settings/ai/test-ollama` and `POST /api/v1/settings/ai/warmup-ollama` (SSRF guard from #1213 — caller-supplied URLs must never be probed by non-platform users)
5. **`require_drp_operator` (`caller_is_drp_operator`):** permits host static admin tokens; additionally permits `via == "jwt"` callers with `role >= admin` **only when** `settings.drp_allow_admin_jwt` is true (`DOKTOK_DRP_ALLOW_ADMIN_JWT`). Database API tokens are never DRP operators. Scoped only to DRP and portable-backup endpoints in `settings.py`.

### UI role surfaces vs server enforcement

The UI hides or disables controls for convenience (`AdminUsersPanel` checks `ctx.role === "admin"` from `/admin/context`, `DocumentsPanel` gates reprocess buttons on editor/admin role), but **the server is authoritative on every request**. Role changes and deactivations take effect on the very next API call. Note one visible UI consequence: Model Stack calls Ollama health probes (`test-ollama`) which are platform-only, so Ollama health dots and Test/Warm-up report failure/403 for session-JWT tenant admins — documented in the user manual.

## 4. Tenant vs principal scoping of personal resources

Every personal table and store is scoped by `tenant_id` **plus** a principal identifier so members inside one shared tenant never read or overwrite each other's state. The three helper functions in `dependencies.py`, `preferences.py` and `history.py` deliberately use slightly different principals depending on whether the resource must belong to a *named person* or also supports *machine tokens*:

| Helper | Named user / user-bound token | User-less DB token (`token_id`, `via != "static"`) | Static token (`via == "static"`, no user) | Used for |
| --- | --- | --- | --- | --- |
| `memory_principal(tenant)` | `user_id` | `token:<token_id>` | `tenant_id` | Long-term memory pool (`scope_user_id`), document favorites, principal memory trackers |
| `preference_subject(tenant)` | `user_id` | `token:<token_id>` | `tenant_id` | `user_preferences.subject` |
| `history_principal(tenant)` | `user_id` | `token:<token_id>` | `None` (search **not recorded**) | Automatic recording of GET `/search` queries |

Concrete resource rules:

- **Long-term memory (`routers/memory.py`):** self endpoints (`/api/v1/chat/memories...`) require only `require_tenant` (any role, including viewer) and pass `memory_principal(caller)` to `LongTermMemoryService` for recall, list, create, update, delete and self-clear. Cross-principal access by memory ID returns **404**. Memory status trackers are keyed per `(tenant_id, principal)` (#1141) via `_PrincipalTrackerView` so one user's background learn errors or turn-suppression flags never leak to another user. Admin purge (`DELETE /admin/users/{user_id}/memories`) verifies target user in caller's tenant, calls `forget_all(tenant_id, user.id)` without ever reading or returning memory text, and audits target ID and `deleted_count` only (`scope: "memory_purge"`, phase `admin`).
- **Document favorites (`routers/documents.py`):** keyed by `(tenant_id, memory_principal(tenant))` in `user_document_favorites` — user-bound tokens and users share their user ID bucket, while distinct machine tokens have separate buckets. Write route is `POST /documents/favorites:bulk` inside the `documents` router, so the router's `editor` write guard applies (and the UI caps bulk IDs at 500 per request).
- **Search history recording (`routers/search.py`):** `_should_record` skips recording when `record=false`, `incognito=true`, blank query or query longer than **300** chars, or `history_principal` is `None` (pure operator token with neither user nor token ID). Recorded filters pass an allowlist (`category`, `date_from`, `date_to` with bounded string/date values) rather than arbitrary JSON blobs.
- **Own history endpoints (`routers/history.py` `/me/history*`):** all use `AuthenticatedUser` (`require_user`), so they key by `caller.user_id` — tenant-only static tokens and user-less API tokens get **403**. They return `{searches, recent_documents, recent_threads}` (30 items default, `limit` 1–200, `offset >= 0`) and allow deleting one search, clearing own searches (with undo-style `/me/history/searches/restore` of 1–250 items, queries 1–300 chars) — always filtered by `(tenant_id, principal)`, returning 404 on unknown IDs.
- **Admin per-user history oversight:** `GET /api/v1/admin/users/{user_id}/history` uses `AdminUser` and `_target_user_id` (must exist in caller's tenant else 404), calling `_build_history` with the **target's** principal. `UserHistoryPanel.tsx` renders summary counts, search rows (delete one / confirmed clear all — purges audited with `phase="admin"`), recent viewed-document titles/times, and chat thread titles/message counts. **Chat message bodies and memory text are never selected or serialized** in these views. `View activity` deep-links to `#/activity?actor=<userId>`.
- **Chat threads (`routers/chat.py`):** threads store `user_id` for named users; `_thread_scope` returns `(user_id, is_admin)` — named users' threads are isolated by `user_id` in thread existence/listing checks, cross-user access returns **404** (`thread not found`) rather than 403 to avoid existence leaks, with `is_admin` only granted for user-bound admin callers. User-less tokens use tenant-wide thread scope (`user_id=None`).

### Browser-side isolation (`userScope.ts`, `session.ts`, `userIsolation.test.ts`)

- **Namespaced keys:** `scopedUserKey(base, tenantId, principalId)` produces `${base}.${encodeURIComponent(tenantId)}.${encodeURIComponent(principalId)}` — so identical user IDs across two tenants cannot collide, and `.` inside IDs is safely encoded.
  - Chat composer drafts (in `sessionStorage`): `doktok.chat.composerDraft.<tenant>.<principal>.<threadId|new>`
  - Last-open thread per user: `doktok.chat.lastThread.<tenant>.<principal>`
  - Favorite buckets in `localStorage` (`chatBucketPrefs.ts`) also namespace by tenant + principal (with one-time migration of per-user v2 buckets that never leaks into another account).
- **Deliberately unscoped visual keys:** `doktok-theme` and `doktok-ui-mode` stay plain `localStorage` keys per `persist.ts`'s design comment — visual appearance is shared by anyone using that browser profile (while `ui-mode` writes through to per-principal server preferences once sync is active).
- **Session storage (`session.ts`):** JWT kept in module memory and mirrored to `sessionStorage` under `doktok.session.token` and `doktok.session.user`. Tab-local: survives reload, gone when tab closes, invisible to other tabs, never in `localStorage` and never cookie-based (so CSRF is not added to a header-bearer API). `installAuthFetch` wraps `window.fetch` once at startup to add `Authorization: Bearer <token>` to same-origin (`/...`) requests that lack it, and on any `/api/` **401** response while holding a token calls `clearSession()` and fires `onSessionExpired` (AuthGate switches to the login screen).
- **Draft cleanup on identity change:** `setSession` clears tab-local composer drafts when `(user.id, user.tenant_id)` changes, and `clearSession` (logout or 401) always clears them — including legacy un-namespaced draft keys. Re-setting a session for the **same** user and tenant (e.g. new token after password change) preserves drafts.

## 5. User preferences: server store and UI sync

### Server API (`routers/preferences.py`, migration `0048`)

`user_preferences` rows have primary key `(tenant_id, subject, key)` where `subject = preference_subject(tenant)` and `value` is opaque JSON (UI owns key vocabulary and value shapes).

- `GET /api/v1/preferences` → full `{key: value}` map for the caller's bucket, omitting keys starting with `__` (reserved).
- `PUT /api/v1/preferences` → **partial merge** (only keys present in body change) returning the full stored map. Guarded limits (`_validate_preferences_update` and count check), all returning **400** with no partial commit:
  - At most **50** keys per PUT and **300** total stored keys after merge (new keys only counted against the delta).
  - Key length **1–120** characters; keys starting with `__` rejected.
  - Serialized JSON value ≤ **64 KB** (`64 * 1024` bytes); whole compact-JSON batch ≤ **256 KB**; container nesting depth ≤ **8** (scalars = 0, `{}` = 1).
- `DELETE /api/v1/preferences/{key}` → idempotent **204 No Content**.
- **Authorization:** any authenticated caller including `viewer` can read/write their own bucket (mounted without write guard). There is no way to pass another user's subject in the API.

### Browser cache and write-through (`persist.ts`, `AuthGate.tsx`, `main.tsx`)

`persist.ts` keeps components synchronous (`loadJSON` / `saveJSON` read/write `localStorage` immediately) and adds an invisible server mirror on top:

1. **Boot order (`AuthGate.tsx`):** `loadSession()` and `installAuthFetch()` run before first render. `AuthGate` fetches public `/auth/config`: if `login_enabled` is false (or config fetch fails, assuming proxy/dev token injection) and there is no session, it proceeds in token-free mode; if login is required without a session it shows `LoginScreen` (which remembers last tenant + email in `localStorage` for convenience, never the password, and focuses the password field when both are remembered).
2. **Hydration gate (`hydratePreferences`):** `becomeReady` races `hydratePreferences()` against a **4,000 ms** timeout. `hydratePreferences` GETs server preferences and writes each key into `localStorage` **except** keys currently in `pending` or `inFlightValues` (protecting local edits made while the GET was in flight). Only when it resolves `"ok"` within the window and the session was not lost mid-hydrate does AuthGate call `enablePrefSync()` (`syncEnabled = true`) and render the app. The module-level `hydrated` flag is only set after a successful fetch, and `saveJSON` / `flushPreferencesNow` push to the server **only when both** `syncEnabled` and `hydrated` are true — preventing a fresh browser's default values from overwriting unread server preferences (#522, #1202).
3. **Batching and retries:** after hydration, `saveJSON` queues `pending[key] = value` and schedules a **500 ms** debounce timer (`scheduleFlush`). `flushPreferencesNow` clears the timer and runs a serialized `pushBatchNow` loop (concurrent flushes chain onto `flushLoopPromise` so PUTs never overlap out of order). Failed PUTs put their batch back into `pending` (re-merged ahead of newer writes) so local storage wins and the next change retries. `main.tsx` hooks `pagehide` and `visibilitychange === "hidden"` to `flushPreferencesNow` so the last edit inside the 500 ms window is not lost on tab close/backgrounding.
4. **Logout and 401:** clearing session stops authenticated API calls via 401 handling; unsent composer drafts are wiped on logout/account switch as described above.

## 6. Model catalog, tenant overrides and `no_egress`

### Catalog and purposes (`core/doktok_core/settings/catalog.py`)

`MODEL_CATALOG` defines selectable `ModelOption(provider, model, label, contexts, supports_reasoning, requires_egress)` per purpose plus `reasoning_levels = ["off", "low", "medium", "high"]`. Every `openai` option is marked `requires_egress = True` once in one loop (no per-literal drift); local GLiNER, GLiNER-Relex and Qwen reranker options stay on-host.

- **Six tenant-overridable purposes:** `pipeline` (Data pipeline), `rag` (Document interrogation), `quick` (Question understanding — shares `quick` catalog list, falling back to `rag` options if empty in UI), `ner` (Entity recognition — GLiNER or OpenAI), `keg` (Knowledge graph relations — GLiNER-Relex or OpenAI), `rerank` (Reranker — Qwen3-Reranker 0.6B/4B local).
- **Deployment-global (not tenant-overridable):** `embedding` (model fixed by index dimension, exposed read-only in UI with `embedding_model` and `embedding_num_ctx` from server settings plus URL from global AI settings) and **OCR** (engine from `OCR_ENGINES` and `ocr_concurrency`, stored in global `app_settings`, plus `/ocr/recommendation` computed from CPU vendor/cores/RAM/GPU).
- Context budgets (`catalog.py`): local `qwen3.6:27b` offers `[8192, 16384, 32768]`; `gpt-6-luna` offers `GPT_6_LUNA_CONTEXTS = [256000, 128000, 200000, 512000, 900000]` (256k chosen below the 272k billing cliff); `gpt-5-nano`/`gpt-5-mini` offer `[128000]`. UI sorts dropdown options ascending but on model change picks `opt.contexts[0]` when the current context is unsupported — hence 256,000 for a fresh switch to `gpt-6-luna`.
- Reasoning mapping: `ollama_think_for` maps reasoning ≠ `"off"` to Ollama `think=true`, with `think` forced on for `"a3b"` MoE models under structured output where `think=false` breaks; `openai_reasoning_effort` applies reasoning effort only to models starting `gpt-5`, `gpt-6`, `o1`, `o3`, `o4`.

### Three-layer resolution (`settings/effective.py`, `routers/settings.py`, `0056` migration)

Storage layers:

- **Console-global AI settings:** stored via `repo.set_ai_settings` in `app_settings` (`PUT /settings/ai`, platform token only). Presence is tracked via `repo.has_ai_settings()`.
- **Tenant overrides:** one JSONB row per tenant in `tenant_ai_settings` (`TenantAiSettings` with all six purposes optional/`None` and `no_egress: bool | None`). `None` means inherit lower layers. Written via `PUT /settings/ai/override` (`AdminUser` — tenant admin role or user-less admin token in caller's own tenant, never cross-tenant).
- **Environment defaults:** `env_default_ai_settings(settings)` from env/config.

`effective_ai_settings(repo, tenant_id, env)` resolves each of the five core purposes by `override[purpose]` → `global_saved[purpose]` → `env_defaults[purpose]`, then `quick` by `override.quick` → (`global_saved.quick` if explicitly in `model_fields_set`) → effective `rag`, and sets `embedding` strictly from `(global_saved or env_defaults).embedding` (never tenant override).

`GET /settings/ai` (`_response`) returns to an admin caller:

- Top-level fields = caller's **tenant-effective** stack (`effective_ai_settings` result).
- `defaults` = pure environment defaults; `tenant_defaults` = global saved settings (or env if none saved, with legacy missing `quick` synced to `rag`) — the target of the UI's `Use default` and diff save.
- `override` = raw tenant override row (`null` if none).
- Key status booleans only: `openai_api_key_set` (host stored key set) and `tenant_openai_api_key_set` (tenant key set) — **plaintext keys are never serialized**.
- `purpose_status` per purpose plus `embedding` (`requires_egress`, `usable`, `blocked_reason` in `openai_selected | remote_ollama_url | openai_key_missing` — distinguishing policy blocks from a missing key), `no_egress`, `no_egress_locked` and `egress_active` (true when at least one purpose both requires egress and is usable). `egress_active` drives the Model Stack privacy banner.

### Save-diff semantics and resets

`ModelStackPanel.saveOverride` constructs `TenantAiSettingsUpdate`:

- `no_egress`: draft `no_egress`.
- Each of the six purposes: `null` if `samePurpose(draft[p], tenantDefaults[p])` (comparing provider, model, `num_ctx`, `reasoning` and normalized `ollama_base_url`) else the full purpose object.
- Key: `""` if `keyClear`, else typed `keyInput.trim()` when non-empty **and** at least one draft purpose is `openai` (`anyOpenAiDraft`). The key input is disabled unless `anyOpenAiDraft` is true, so removal via `Remove tenant key` works independently of key input.

`PUT /settings/ai/override` persists `TenantAiSettings(**update.model_dump(exclude={"openai_api_key"}))` and handles the tenant key separately (`None` unchanged, `""` clears, string sets encrypted). It validates the **merged resulting stack** against the **resulting tenant posture** before persisting.

`DELETE /settings/ai/override` (`delete_tenant_ai_override`) calls `repo.delete_tenant_ai_settings(tenant_id)`, which in both Postgres and in-memory adapters deletes the override row **and** the tenant OpenAI key row — a full reset to defaults (`Reset to defaults` button is disabled in UI when `ai.override` is null).

### Key resolution chain (`effective_openai_api_key`)

`repo.get_tenant_openai_api_key(tenant_id) or repo.get_openai_api_key() or env.openai_api_key` — tenant key → global stored key → environment variable. `_purpose_statuses` uses this effective key chain to decide `openai_key_missing` for the caller's tenant.

### `no_egress` policy layers, loopback definition and boundary checks

`no_egress` resolution has **two layers** plus a hard kill switch:

- **Global (console):** `effective_no_egress(stored, env_default, lock)` — host lock forces `True`; else stored boolean if set, else env `DOKTOK_NO_EGRESS` (default `True`).
- **Tenant (`effective_tenant_no_egress`):** host `no_egress_lock` forces `True`; else tenant override `no_egress` if non-null; else global resolution above.
- **Loopback test (`is_loopback_url`):** hostname `localhost` / `ip6-localhost` or an IP address that is loopback (`127.0.0.0/8`, `::1`). Everything else — including RFC1918 LAN IPs and compose DNS names like `ollama` — is treated as off-host.
- **Egress definition (`purpose_requires_egress`):** `provider == "openai"` OR effective Ollama URL (per-purpose URL or inherited default URL) is non-loopback. Embedding is checked on the URL vector only (`provider = "ollama"`).

**Boundary validation on writes (`PUT /settings/ai` and `PUT /settings/ai/override`):**

1. Ollama URL validation (`_validate_ollama_url`): must parse as `http` or `https` with non-empty netloc (blank/`None` means inherit default and is allowed); `_ollama_url_has_forbidden_host` resolves A/AAAA records (falling back to literal IP parse) and rejects link-local (e.g. `169.254.0.0/16`, `fe80::/10`), unspecified (`0.0.0.0`, `::`) or missing host with **422**. Unresolvable hostnames are deliberately left for the HTTP client to report (Docker service names not resolvable from the API process remain saveable). Upstream error bodies on failed probes are logged server-side only, never reflected (#1213).
2. Host lock guard: if `no_egress_lock` and submitted `no_egress is False` → **422** with detail `{"code": "no_egress_locked", "message": ...}`.
3. Resulting stack violation gate: `_egress_violations` checks `new_posture` against the merged purposes (`pipeline`, `ner`, `keg`, `quick`, `rerank`, `rag`, and `embedding` on global PUT) → **422** with detail `{"code": "egress_not_permitted", "message": ..., "violations": [{"purpose", "reason", "value"}]}` **before** any repository write. UI parses `ApiError.violations` and maps them per purpose (`purposeViolations` state) and displays clean messages via `violationMessage`.

**Probe egress gates (`_refuse_egress_probe`):** test/warmup Ollama refuse **non-loopback** targets under caller's effective no-egress with **422** (loopback probes allowed even under no-egress — these are local requests). `test-openai` requires `Tenant` (settings router `require_admin` applies, so admin role) and treats blank candidate key by falling back to `effective_openai_api_key` chain: with no key it returns `OpenAiTestResult(ok=False, detail="no API key provided or stored")` **without network I/O**; with a key it refuses under no-egress (probing OpenAI is itself an egress call) and otherwise queries `<openai_base_url>/models` with 10s timeout, never including the key in `detail`. Ollama test probes `/api/tags` (5s timeout) and checks exact or repo-tag model name presence; warm-up posts an empty `/api/generate` (connect 5s, read 20s timeout) and maps errors to actionable static strings. Health probes on the UI (`ModelStackPanel`) treat non-Ollama/non-OpenAI providers as healthy (`"ok"`) without probing and cache results module-wide for **60,000 ms**.

**Runtime defense in depth (`dependencies.py` model builders, `security/egress.py`):**

- Model providers and RAG answerers are built **per request for the caller's tenant** and are **not cached in the process registry** (caching would leak one tenant's URL, API key or egress posture into another tenant). `PUT /settings/ai` also unregisters cached `ChatModelProvider` / `RagAnswerer` bindings so global changes apply immediately.
- `_build_chat_model_for_purpose` computes `no_egress` for the tenant and `purpose_requires_egress(cfg)`: when `no_egress` and destination requires egress, it logs and returns **`EgressBlocked(label)`** — a stand-in object whose `extract`/`classify`/`complete`/`embed` methods raise `EgressBlockedError` immediately without making a connection. So chat/pipeline jobs fail loudly (error state) rather than silently routing content off-host.
- For OpenAI selection without effective egress block (or no key / egress disabled), `openai_egress_allowed(key, no_egress)` gates building `OpenAiChatModelProvider`; if provider is `openai` but key missing or egress off, chat falls back to local Ollama default model with a warning log.
- Reranker (`get_configured_reranker`) uses Cohere remote rerank only when key set and not `no_egress`, else RRF passthrough; explicit `llm`/`ollama` uses chat model via egress-guarded builder. Entity merge adjudicator returns `None` (falling back to deterministic suggestions) when pipeline destination requires egress under `no_egress`, and wraps remote clients in `EgressGuardedEntityMergeAdjudicator`. Web search tool in `get_tool_registry` is built with `no_egress` and disabled when no-egress applies.
- **Audit on egress opt-in:** both `PUT /settings/ai` and `PUT /settings/ai/override` compare `prior_active` vs `response.egress_active` and emit a `severity="warning"` `EGRESS_ENABLED` audit event listing sorted egress-active purpose names (plus `SETTINGS_CHANGED` summaries with model IDs only, never keys).
- **Known open follow-ups (not yet implemented, issue #1175):** loopback-equivalence of internal compose hostnames under `no_egress_lock` (today treated as non-loopback), explicit `no_egress` sink guards on embedding clients, and worker GLiNER/PaddleOCR offline weight flags (`HF_HUB_OFFLINE` etc.). Do not assume these are enforced until #1175 closes. The user-facing StatusBar warning (`fetchCallerInfo` no-egress flag polled every 10s) always tells users when effective no-egress is off.

## 7. Admin routes, sub-navigation and frontend architecture

### Routing layers

1. **Top-level `App.tsx` routing:** `TABS` holds the nine main tabs (`overview`, `documents`, `chat`, `graph`, `memory`, `tags`, `insights`, `activity`, `admin`); `TAB_IDS` adds `favorites`, `history`, `search`. `viewFromHash` reads `window.location.hash` first segment: `"settings"` maps to `"admin"` as a fallback, and `LEGACY_HASH_REDIRECTS` normalizes `#/settings` → `#/admin/model-stack` (and the five legacy `#/insights/*` routes) via `history.replaceState` preserving query strings. `App` renders `<AdminShell />` for `view === "admin"`. Chat and Overview mounts stay hidden-but-mounted; `useBackLayer(openDoc !== null, ...)` handles document detail `?doc=` history entries and scroll restoration.
2. **Admin shell (`AdminShell.tsx`):** `AdminSection = "users" | "drp" | "model-stack"`. `ADMIN_SECTIONS` defines three anchor links `#/admin/users`, `#/admin/drp`, `#/admin/model-stack` with inline SVG icons, active class and `aria-current="page"`. `sectionFromHash` splits the second segment after `admin/` and falls back to `"users"` for missing or unknown segments. `normalizeAdminHash` runs on mount and `hashchange`: for hashes starting with `admin` (after stripping `#/` and query) it rewrites non-canonical base strings to `#/admin/<section>` via `window.history.replaceState` preserving `location.search` and the hash query suffix. Non-admin hashes (`first !== "admin"`) return untouched.
   - `users` → `<AdminUsersPanel />`
   - `drp` → `<div className="adm-drp-host"><DrpPanel mode="advanced" /></div>` (no `onChangeUiMode` prop; `adminShell.css` forces `.drp-mode-toggle` / `[data-drp-mode-toggle]` inside `.adm-drp-host` to `display: none !important`, and forces `.drp-panel` `width: 100%; max-width: none`)
   - `model-stack` → `<ModelStackPanel />`
3. **Admin CSS layout (`adminShell.css`):**
   - Base: `.app-admin-mount { width: 100%; min-width: 0; }`, subnav flex-wrap with `32px` min-height pill links, body `padding: 12px 12px 16px`. DRP internal mode toggle hidden always.
   - Phone media query (`max-width: 640px`): `.app-main:has(> .app-inner > .app-content > .app-admin-mount) > .app-inner` sets `width: 100%; max-width: none; margin: 0; padding-left: 0; padding-right: 0` — escaping the usual centered narrow wrapper. `.adm-subnav` switches to `display: grid; grid-template-columns: repeat(3, minmax(0, 1fr))`. Toasts inside admin on phone shift above `.msp-savebar` (`bottom: 146px`).
   - Note: `AdminShell` itself takes no `mode` prop and reads none; the header `ModeToggle` in `App.tsx` still renders and changes global `uiMode` (`data-mode` on `.app-shell`), which non-Admin panels consume. DRP ignores it by being fixed to `advanced`.

### Users screen (`AdminUsersPanel.tsx` and companion components)

- **Data loading:** on mount `loadAll` (guarded by `loadSeqRef` against out-of-order responses) fetches `fetchAdminContext` (`/admin/context`), `fetchAdminUsers` (`/admin/users`) and `fetchAdminTokens` (`/admin/tokens`) independently so one failure does not wipe other sections. `mergeFetchedUsers` protects just-created rows from disappearing under eventual list lag. Member rows include `last_active` computed by `registry.last_active_by_user`.
- **Tabs and capabilities:** `usersTab` switches `"members"` vs `"tokens"`. `canManage = ctx?.role === "admin"` controls whether management controls render (non-admin fallback shows read-only banner and `Administrator role required...` text). All member/target operations use `AdminUser` on the server regardless of UI gating.
- **Dialog layering and accessibility:** `AuSheet` implements `role="dialog" aria-modal="true"`, focus trap on Tab/Shift+Tab, initial focus on `[data-au-focus]` or sheet, Escape and scrim click close suppressed while `busy`. `AdminUsersPanel` registers **one combined back layer** (`useBackLayer(layerOpen, closeBackState, "admin-users-layer")`) for all its sheets, invite reveals, revoke-session dialog and change-password modal, and uses `useLayoutEffect` to restore focus to the trigger element when the last layer closes. `ModelStackPanel` registers its own `useBackLayer` (`model-stack-sheet`) and `ModelSheet` restores focus to the previously focused element on unmount.
- **Secret reveal (`SecretReveal`):** internal to `AdminUsersPanel`, renders secret in a `<code>` block, `Copy` (navigator.clipboard, flips label to `Copied`), and `Done` guarded by `copied || warn` state (first uncopied Done sets `warn` → shows the retry notice). Password generator `randomPassword()` uses `crypto.getRandomValues` over an unambiguous 57-character alphabet (`ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789` — omits I, O, l, 0, 1) with 16 characters.
- **History and purge clients:** `UserHistoryPanel` calls `historyApi.ts` (`fetchAdminUserHistory` with `limit: 50`, `deleteAdminUserSearch`, `clearAdminUserSearches`); purge uses `memoryAdminApi.ts` (`purgeAdminUserMemories` → `DELETE /api/v1/admin/users/{user_id}/memories`) and own session revoke calls `accountApi.ts` (`revokeAdminUserSessions`).

### Model Stack screen (`ModelStackPanel.tsx`)

- **State separation:** `ai` = last server-loaded/saved `AiSettingsResponse`; `draft` = editable local copy (normalized via `withQuickFallback`); `tenantDefaults` = `ai.tenant_defaults` (fallback `defaults` or `ai`, with `quick` fallback). Tile `default`/`override` badges and `overrideCount` compare `draft` against `tenantDefaults`; dirty check in the bottom bar compares `draft` against saved `ai` (`PURPOSES.some(!samePurpose(draft, ai))` or `draft.no_egress !== ai.no_egress` or non-empty `keyInput` or `keyClear`).
- **Save and reset:** `saveOverride` PUTs to `/api/v1/settings/ai/override`; `ApiError` with `violations` array populates `purposeViolations` (cleared per purpose on edit via `clearPurposeViolation` or globally on save start). Success sets `notice` rendered by `ActionToast` (`variant="success"`, `durationMs={5000}`, keyed by message). `resetOverride` calls `DELETE /settings/ai/override` and updates `ai` and `draft` from the response.
- **Key input gating:** `anyOpenAiDraft` checks the six draft purpose providers only (`embedding` is Ollama and not checked); both key input and key-sheet Test button disable on `!anyOpenAiDraft`. `testKey` sends candidate `keyInput.trim()`; `OpenAiTestRow` (inside OpenAI purpose sheets) sends `null` to test the stored effective chain.
- **Health cache:** module-level `modelHealthCache` (`{at, iso, results}`) with `HEALTH_TTL_MS = 60_000` persists across component mounts (reset helper exported for tests). Probes run via `Promise.all` over 7 targets (`pipeline`, `rag`, `quick`, `ner`, `keg`, `rerank`, `embedding`) and commit results once all settle (never throws; individual probe errors become `"fail"`). Tile `HealthDot` renders `…` (`checking`), `✓` (`working`) or `✗` (`failing`) with descriptive tooltips and aria-labels.

## Related documents

- Operator walkthrough: [`../manuals/users-and-model-stack.md`](../manuals/users-and-model-stack.md)
- Interface / Simple-Advanced / PWA manual: [`../manuals/interface-simple-and-advanced-guide.md`](../manuals/interface-simple-and-advanced-guide.md)
- Specs: [`users-auth-rbac`](../../openspec/specs/users-auth-rbac/spec.md), [`admin-and-model-stack`](../../openspec/specs/admin-and-model-stack/spec.md), [`ui-shell-and-preferences`](../../openspec/specs/ui-shell-and-preferences/spec.md)
- Runbook: [`../operations/security-runbook.md`](../operations/security-runbook.md) (Identity and access management section, exposure checklist, incident response), [`../operations/install-mobile-app.md`](../operations/install-mobile-app.md)
