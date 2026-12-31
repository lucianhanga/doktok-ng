# Admin and Model Stack Specification

## Purpose

Defines the Admin console shell and sub-navigation, the Users and Model Stack administration screens, their role and egress guardrails, and the per-tenant model override behavior shown to operators.

## Requirements

### Requirement: Admin sub-navigation and section route normalization
The Admin shell MUST present three pill links with icons and labels `Users` (`#/admin/users`), `DRP` (`#/admin/drp`) and `Model Stack` (`#/admin/model-stack`), marking the active link with current-page semantics. Bare `#/admin` or an unknown admin subsection MUST be rewritten in place (without adding a browser history entry, preserving query parameters) to `#/admin/users`. Hashes outside `#/admin` MUST never be rewritten by the Admin shell.

#### Scenario: Bare and unknown admin hashes normalize to Users
- **GIVEN** query parameters are attached to `#/admin` or `#/admin/unknown`
- **WHEN** the Admin shell mounts
- **THEN** the hash is replaced via history replacement with `#/admin/users` plus the query without pushing a history entry and Users renders

#### Scenario: Subsection links switch active panel and preserve non-admin hashes
- **WHEN** a user clicks `Model Stack` and later navigates to `#/overview`
- **THEN** Model Stack renders with `aria-current="page"` on its pill and the later `#/overview` hash is left unchanged

### Requirement: Admin fixed layout and full phone width
Admin sections MUST render one fixed layout with no Simple/Advanced content split regardless of the global UI mode setting. DRP SHALL be mounted in advanced mode with its internal mode switch hidden. On phone viewports (640px wide or narrower), the Admin container and its main wrapper MUST use full available width with no narrow centered max-width wrapper or outer side padding, and the sub-navigation MUST lay out as three equal columns.

#### Scenario: Toggling global mode leaves Admin layout unchanged
- **GIVEN** the global UI detail toggle is switched between Simple and Advanced while viewing Users or Model Stack
- **THEN** the Admin panel layout and controls stay identical (no Simple variant replaces the Admin panels)

#### Scenario: Phone Admin spans full width in three-column subnav
- **GIVEN** a viewport at 640px width or less
- **WHEN** Admin opens on any section
- **THEN** the outer content wrapper has no side padding or narrow max-width cap and the three section pills form an equal three-column grid

### Requirement: Users tenant header and member grid
The Users view MUST show tenant name, a copyable 8-character ID chip, member count, `Change password` (own password) and `Refresh` buttons, plus `Members`/`API tokens` tabs. Member tiles SHALL show name (fallback email prefix), email, `role · status`, `(you)` on self and a status dot. Non-admins get a read-only view without management controls; load errors offer `Retry`.

#### Scenario: Header renders tenant context and copy chip
- **GIVEN** an admin viewing the Users section
- **WHEN** context and members load and the ID chip Copy button is clicked
- **THEN** tenant name, ID chip, member count and tabs appear with one `+ Invite member` button, and Copy switches to `Copied` briefly after copying the full tenant ID

#### Scenario: Member tile status dots and self marker
- **GIVEN** active, invited and deactivated members including the caller's own account
- **WHEN** member tiles render
- **THEN** status dots are green for active, amber for invited and muted for deactivated, and the caller's tile is marked `(you)`

#### Scenario: Non-admin role gets read-only presentation
- **GIVEN** admin context resolving with a role other than `admin`
- **WHEN** the Users view renders and a member tile is opened
- **THEN** a read-only banner explains administrator rights are needed, invite/token/management buttons are hidden and member History remains reachable

### Requirement: Invite member modes and one-time secret reveal
The invite sheet MUST offer role (default `viewer`), `Send an invite link` (default) or `Create directly with a password now`, and Cancel without API calls. Submit MUST require a valid email (length ≥3 with `@`) and non-empty password in direct mode (with Generate and Show/Hide). Success SHALL reveal the invite token (with expiry) or initial password once and refresh members when finished.

#### Scenario: Submit gating and Cancel behavior
- **GIVEN** an admin opening `+ Invite member`
- **WHEN** email is invalid or direct-mode password is empty, or Cancel is clicked
- **THEN** the primary submit button stays disabled and Cancel closes the sheet without any API call

#### Scenario: Done warns once before closing an uncopied secret
- **GIVEN** a newly created invitation or direct password shown in the reveal panel
- **WHEN** the user clicks `Done` without copying, and then clicks `Done` a second time
- **THEN** the first click shows the warning `Not copied. Press Done again to dismiss anyway.` and keeps the secret visible, while the second click dismisses and refreshes the member list

#### Scenario: Copy marks secret copied and link mode adds invited tile
- **GIVEN** a link-mode invitation revealed in the sheet with note to share it so the invitee sets a password
- **WHEN** `Copy` is clicked and then `Done`
- **THEN** the raw invitation token is written to the clipboard (`Copied` shown) and the refreshed member list includes the new user with `invited` status

### Requirement: Member password reset, session revoke and own password dialogs
Reset password MUST require non-empty input, allow generating/revealing a password, note sessions are revoked, and reveal generated passwords once after saving. Revoke sessions MUST default its `Also revoke user's API tokens` checkbox off and state the password stays unchanged. Own `Change password` MUST validate 12–128 chars and match inline, show wrong current password inline without logout, and keep this session signed in on success.

#### Scenario: Generated reset password is revealed once
- **GIVEN** an admin in a member's `Reset password` sheet clicking `Generate` and confirming
- **WHEN** the reset succeeds
- **THEN** the generated password is shown in a one-time reveal panel (manual typed passwords show a plain reset toast instead) and the member's active sessions are revoked

#### Scenario: Revoke sessions opt-in defaults to off
- **GIVEN** a member's Revoke sessions dialog open with Cancel initially focused
- **WHEN** the admin confirms without checking the checkbox, then repeats with it checked
- **THEN** the first call revokes sessions only and the second also revokes that user's API tokens, with success notices distinguishing the two

#### Scenario: Own password modal handles mismatch and wrong current password
- **GIVEN** the `Change password` modal open
- **WHEN** new passwords do not match, are outside 12–128 characters, or the current password is wrong, and finally valid values succeed
- **THEN** client checks block submit with inline messages; a wrong current password shows an inline error without signing out; success swaps the session token, clears fields and shows `Password changed. Your other sessions have been signed out.`

### Requirement: Per-user History sheet and memory purge confirmation
Member `History` MUST lazy-load only that user's sheet with summary counts, search entries (delete one and confirmed clear all), recent viewed documents and thread titles/counts — never chat bodies or memory text — plus a `View activity` link and deletion toasts. `Purge memories` MUST confirm permanent deletion of memories only (chats/documents kept, no undo) and report the deleted count.

#### Scenario: History sheet manages search entries without exposing content
- **GIVEN** a member with searches, viewed documents and chat threads
- **WHEN** an admin opens `History — <label>`, deletes one search and clears all searches, then clicks `View activity`
- **THEN** deleted rows disappear with toasts such as `Search entry deleted` and `Cleared N search entries`, no chat body or memory text appears, and View activity navigates to `#/activity?actor=<userId>`

#### Scenario: Memory purge confirms scope and reports deleted count
- **GIVEN** a member with stored memories
- **WHEN** an admin opens `Purge memories`, confirms, and the server returns a deleted count
- **THEN** the confirmation warns that memories are never displayed, chats and documents are not deleted and undo is impossible, and success shows a toast like `Deleted N memories for <email>`

### Requirement: Member deactivation, reactivation and sheet Back handling
Non-self `Deactivate` MUST confirm immediate blocking of all sessions and API tokens, adding a warning banner for the last active admin. Deactivated members MUST offer one-step `Reactivate` with a success toast. Dialogs MUST trap focus, close on Escape, close button or scrim click when not busy, restore focus on close, and close on browser or hardware Back without leaving Admin.

#### Scenario: Deactivation confirmation and reactivation flow
- **GIVEN** a non-self active member (who is also the last active admin) and a deactivated member
- **WHEN** the Deactivate confirmation opens and an admin confirms, then clicks Reactivate on the second
- **THEN** the confirmation warns all credentials are blocked plus an admin-left warning with confirm still enabled; after deactivation the status is `deactivated` and Reactivate returns `active` with `Reactivated <email>` notice

#### Scenario: Browser Back closes top dialog instead of leaving Admin
- **GIVEN** a member details, role-guard or model sheet open in Admin
- **WHEN** the user triggers browser or hardware Back
- **THEN** only the top open layer closes and the current Admin URL remains active

### Requirement: API tokens issuance form, guidance and revoke flow
API token issuance MUST provide optional Name, Scope (`Tenant-scoped` or a member, default tenant) and Role (default `viewer`). Tenant-scoped `admin` MUST warn it is a full-access machine credential; member-bound tokens MUST note they act with the user's own role. Rows SHALL show name, status, 8-character prefix, scope and role (`per user` when bound). Revocation MUST require confirmation and mark the row `revoked`.

#### Scenario: Role guidance notes follow token scope and role
- **GIVEN** the API tokens issuance form open by an admin
- **WHEN** Role is `admin` with Scope `Tenant-scoped`, then Scope is changed to a member email
- **THEN** tenant-scoped admin shows the warning to prefer viewer or editor unless administration is truly needed, and member scope shows that the role setting applies to tenant-scoped tokens only

#### Scenario: Revoke requires confirmation and keeps row marked revoked
- **GIVEN** an active token row and an unnamed token row
- **WHEN** the admin clicks `Revoke` on the active token and confirms in the `Revoke API token?` sheet
- **THEN** unnamed tokens display `(unnamed)` and role `per user` on member-bound rows, and after confirm the revoked row updates to `revoked` with notice `API token revoked` and no Revoke button on inactive rows

### Requirement: Model Stack summary, six stage tiles and global tiles
Model Stack SHALL show six purpose tiles (`Data pipeline`, `Document interrogation`, `Question understanding (quick)`, `Entity recognition (NER)`, `Knowledge graph (relations)`, `Reranker`) with model, default/override tag, reasoning, context and health indicator, filterable by `All stages` or `Overrides only (N)`. The summary MUST count overrides of 6 and state embedding and OCR are global. Embedding and OCR tiles MUST be labeled `global` and open read-only sheets.

#### Scenario: Summary and Overrides only filter track draft overrides
- **GIVEN** Model Stack with all stages at defaults
- **WHEN** the user edits one stage away from its tenant default in a sheet and selects `Overrides only`
- **THEN** the summary changes from `All 6 editable stages follow tenant defaults` to `1 of 6 stages have tenant overrides`, only that stage tile remains in the grid, and a `No tenant overrides right now` message appears if the filtered count is zero

#### Scenario: Embedding and OCR sheets are read-only global info
- **GIVEN** a tenant admin viewing the `System, keys & policy` grid
- **WHEN** Embedding and OCR tiles are opened
- **THEN** Embedding shows deployment-global model/context as read-only (change requires re-indexing) and OCR shows engine, parallelism, a ~15s live-apply / restart-for-engine note, and device recommendation as read-only deployment scope

### Requirement: Purpose editor model, reasoning, context and egress states
Purpose sheets MUST offer `Use default` and catalog models, disabling egress options as `(blocked by no-egress)` while no-egress is on, plus Reasoning (`off`/`low`/`medium`/`high` or default, disabled without reasoning support) and Context from model budgets. Model switches MUST reset unsupported context to the model's first option. Status notes MUST distinguish no-egress block, missing OpenAI key and active off-host use.

#### Scenario: Egress models disabled while no-egress on
- **GIVEN** tenant no-egress is on and the purpose's model options include OpenAI models
- **WHEN** the Model dropdown is opened in the purpose sheet
- **THEN** OpenAI options are disabled and display `(blocked by no-egress)` alongside their labels

#### Scenario: Model switch adjusts context and non-reasoning models lock reasoning
- **GIVEN** a purpose with context 32,768 selected
- **WHEN** the user switches to a model with budgets `[128000]` or a local span model with `supports_reasoning` false and context `[8192]`
- **THEN** unsupported 32,768 resets to the new model's first budget, and for the span model Reasoning dropdown is disabled with context limited to 8,192 tokens; `Use default` restores the default purpose values

#### Scenario: Status notes explain block or missing key or active egress
- **GIVEN** a saved purpose with OpenAI blocked by no-egress, or an OpenAI model with no key available, or usable remote egress
- **WHEN** purpose status is shown
- **THEN** the sheet displays respectively `Blocked by no-egress`, `Needs an OpenAI API key`, or the warning `Sends data off-host`, and the panel shows a privacy banner when remote egress is active

### Requirement: Model Stack diff save, dirty state and full reset
Save MUST enable only when a purpose, `no_egress` or key draft differs from saved values and MUST send `null` for purposes equal to tenant defaults and full settings for differing ones. Resolution SHALL be tenant override, then global saved, then environment default (`quick` inherits `rag` when never set). `Reset to defaults` MUST require an existing saved override and clear both tenant overrides and the tenant OpenAI key.

#### Scenario: Matching defaults are saved as inherited nulls
- **GIVEN** draft differs from saved settings on only one purpose and matches tenant defaults on the other five
- **WHEN** the user clicks `Save` and it succeeds
- **THEN** the override payload sends full settings for the changed purpose and `null` for the five matching ones, draft/saved state resync, save bar reads `Saved · 1 override`, and a 5s toast `Saved for your tenant.` appears

#### Scenario: Dirty flag tracks non-purpose changes and reset clears all
- **GIVEN** a tenant with saved overrides and a tenant OpenAI key
- **WHEN** the user toggles no-egress, edits then reverts all purposes, or clicks `Reset to defaults`
- **THEN** toggling no-egress shows `Unsaved model changes` while reverting purposes alone restores non-dirty state, and Reset to defaults deletes overrides plus the tenant key and toasts `Back to the deployment defaults.`

### Requirement: Tenant OpenAI key write-only lifecycle and probes
The tenant OpenAI key MUST be write-only (status text only, never the key, stored encrypted). Its password input and candidate Test MUST disable unless a draft stage uses OpenAI; candidate Test also needs non-empty input. `Remove tenant key` MUST only queue removal until Save and allow `Undo remove`. Key resolution SHALL use tenant key, then global saved key, then environment key; key probes under no-egress MUST return 422.

#### Scenario: Key input disabled for all-local draft and queued removal reversible
- **GIVEN** all six draft stages use non-OpenAI providers and a tenant key is already saved
- **WHEN** the OpenAI API key (tenant) sheet opens and `Remove tenant key` is clicked, then `Undo remove`
- **THEN** key input and Test are disabled with the `Only needed when a stage uses an OpenAI model` hint, and removal is queued (`remove queued` / `Will be removed on Save`) until `Undo remove` cancels it without a server call

#### Scenario: Key probes validate candidate or saved chain without exposing secret
- **GIVEN** at least one draft purpose set to OpenAI and tenant no-egress off
- **WHEN** the user tests a candidate key in the key sheet, or clicks Test on an OpenAI purpose's saved-chain row with no key stored anywhere
- **THEN** the candidate test reports `✓`/`✖` detail without echoing the key, and a probe with no key returns `ok: false` with `no API key provided or stored` and makes no network call

### Requirement: No-egress tenant policy, host lock, validation and runtime enforcement
Effective no-egress SHALL force on when host-locked, else follow tenant, global then environment settings (default true). Host lock disables the switch and rejects off with 422 `no_egress_locked`. Saves under no-egress MUST reject OpenAI or non-loopback Ollama URLs with 422 `egress_not_permitted` and per-purpose violations; invalid or link-local/unspecified URLs also return 422. Off-host chat/pipeline calls MUST fail closed and newly active egress MUST be audited as a warning.

#### Scenario: Saving OpenAI or remote Ollama under no-egress fails with 422
- **GIVEN** no-egress enabled for the tenant and a draft selecting OpenAI on Data pipeline and an off-host URL on Question understanding
- **WHEN** Save is clicked
- **THEN** the API responds 422 `egress_not_permitted` listing each violating purpose (`openai_selected` or `remote_ollama_url`), nothing is persisted, and per-purpose messages such as `OpenAI is not permitted while no-egress is on.` appear

#### Scenario: Host lock disables switch and forbids disabling posture
- **GIVEN** host no-egress lock enabled
- **WHEN** the no-egress sheet renders or an API request attempts `no_egress: false`
- **THEN** the switch is disabled with an `Enforced by the host` banner and any false value is rejected with 422 `no_egress_locked`

#### Scenario: Invalid or metadata Ollama URL rejected and runtime blocks off-host calls
- **WHEN** a purpose URL uses a non-http(s) scheme or link-local host, or a saved off-host purpose runs while no-egress is enforced
- **THEN** URL validation returns 422 (while localhost/127.x.x.x/::1 pass) and runtime calls fail closed with an egress-blocked error instead of sending document content off-host

### Requirement: Model health caching and Ollama URL test and warm-up probes
Model Stack MUST probe the six purposes and embedding on load or saved change unless results are under 60s old (then reuse cache and show check time), displaying `…` checking, `✓` or `✗` indicators. Ollama purposes SHALL offer `Test` (reachability and model presence, no load), `Warm up` (loads model) and `Reset to default` URL. Probes MUST require platform admin and reject remote targets under no-egress with 422.

#### Scenario: Health cache reused within 60 seconds
- **GIVEN** Model Stack completed health probes less than 60 seconds ago
- **WHEN** the panel remounts with the same saved AI settings
- **THEN** cached health results and the `Checked <time>` timestamp are shown without issuing new probe requests

#### Scenario: Ollama Test warns on missing model and Warm up loads it
- **GIVEN** an Ollama URL reachable with models installed but the selected model name absent
- **WHEN** the user clicks `Test` and then `Warm up` as platform admin
- **THEN** Test reports `Warning —` detail that the model is NOT installed (with pull hint) without loading it, and Warm up attempts to preload the model (20s load timeout) reporting `OK —` or a failure detail

#### Scenario: Probe permissions and egress SSRF guards enforced
- **GIVEN** a non-platform tenant admin token and a remote non-loopback Ollama URL under no-egress
- **WHEN** test-ollama or warmup-ollama endpoints are called, or an Ollama URL field Reset to default is used
- **THEN** the non-platform token receives 403, remote targets under no-egress receive 422, and Reset to default in the UI only clears the local draft URL to inherit default until Save
