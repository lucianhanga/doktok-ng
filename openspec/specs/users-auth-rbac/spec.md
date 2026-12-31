# Users, Authentication and RBAC Specification

## Purpose

Defines how DokTok NG authenticates bearer credentials and password sessions, enforces role-based and tenant-level permissions, manages members and API tokens, and isolates personal data per user principal.

## Requirements

### Requirement: Bearer credential resolution and fail-closed authentication
Protected API endpoints MUST require an `Authorization: Bearer` credential, resolved in order: session JWT when JWT-shaped and a signing secret exists, then stored hashed API tokens, then the static token map compared in constant time. Tenant identity SHALL come only from the credential. With no tokens and no registry configured, requests MUST fail with 503; missing or invalid tokens return 401.

#### Scenario: Unconfigured authentication fails closed
- **GIVEN** a deployment with neither static tokens nor a token registry configured
- **WHEN** a caller requests a protected endpoint
- **THEN** the API responds with HTTP 503 rather than granting anonymous access

#### Scenario: Missing or invalid bearer token is rejected
- **WHEN** a request omits the Bearer header or presents an unresolvable token
- **THEN** the API responds with HTTP 401 and a `WWW-Authenticate: Bearer` challenge

#### Scenario: Static host token fallback still resolves
- **GIVEN** a valid static-map token with no matching stored API token in the database
- **WHEN** it is presented as a bearer credential
- **THEN** the request resolves to its mapped tenant without needing a database user row

### Requirement: Opt-in password login and session token issuance
Password login MUST require a JWT signing secret (dedicated secret or fallback secrets key), otherwise returning 503 while a public config endpoint reports login disabled. Outside local, dev and test environments, a dedicated secret under 32 bytes MUST be treated as absent. Valid login SHALL return a session token (default 3600s lifetime) and public user fields without password digests.

#### Scenario: Successful login returns a session token
- **GIVEN** password login is configured with an active member and valid credentials
- **WHEN** the member posts tenant, email and password to the login endpoint
- **THEN** the response contains a bearer token, `expires_in` (default 3600) and the public user profile with id, email, display name and role, never a password hash

#### Scenario: Missing signing secret disables password login
- **GIVEN** neither a JWT secret nor a fallback secrets key is configured
- **WHEN** the auth-config endpoint is read or a login is attempted
- **THEN** auth-config reports login disabled, login returns 503, and static token requests still succeed

#### Scenario: Weak dedicated secret refused outside dev environments
- **GIVEN** a non-dev/test environment and a dedicated JWT secret shorter than 32 bytes
- **WHEN** a login or JWT verification uses that secret
- **THEN** the secret is treated as absent so login returns 503 and JWT verification refuses it

### Requirement: Login throttling and non-enumeration
Login MUST apply per-email (default 5/min) and per-IP (default 20/min) token buckets before credential work, returning 429 with `Retry-After` (0 disables a limiter). Forwarded IP headers SHALL apply only behind a trusted proxy (rightmost hop). Passwords over 256 characters return 422; concurrent hash verifications are capped (default 2, overflow 429 with `Retry-After: 1`). Every credential failure SHALL return identical generic 401 and run verification work.

#### Scenario: Unknown account and wrong password are indistinguishable
- **WHEN** one attempt uses an unknown email and another uses a known email with a wrong password
- **THEN** both return HTTP 401 `invalid email or password` and both run password verification (against a decoy digest when the email is unknown)

#### Scenario: Rate limit exceeded returns Retry-After
- **GIVEN** a caller exceeding the per-email or per-IP login rate limit
- **WHEN** another attempt arrives before the window resets
- **THEN** the API returns 429 with `Retry-After` before checking the password hash

#### Scenario: Busy verifier and oversized input bounded
- **GIVEN** all concurrent password-verification slots are occupied
- **WHEN** a new login arrives, or a 300-character password is sent
- **THEN** the busy case returns 429 with `Retry-After: 1` immediately and the oversized password returns 422 before hashing

#### Scenario: Untrusted forwarded IP cannot dodge IP limit
- **GIVEN** a trusted proxy setting that is disabled
- **WHEN** requests carry spoofed `X-Forwarded-For` headers
- **THEN** the per-IP limiter keys on the direct connection address instead of the spoofed header

### Requirement: Password length policy and digest storage
Every password-setting path MUST require 12 to 128 characters with no composition rules, returning 422 on violation. Passwords SHALL be stored only as salted memory-hard digests embedding cost parameters, verified in constant time, and plaintext passwords MUST never be logged, audited or returned.

#### Scenario: Too-short password rejected on reset
- **WHEN** an admin sets a member password of 11 characters
- **THEN** the API returns HTTP 422 and leaves the existing password digest unchanged

#### Scenario: Password-free account cannot log in
- **GIVEN** a member record with no password digest set
- **WHEN** any password is presented for that account
- **THEN** verification returns false and login returns HTTP 401

### Requirement: Per-request active-user and session-version checks
Every request with a user-bound credential MUST verify that the user exists with `active` status (else 401) and that a session JWT's version matches the user's current token version (else 401). Password changes, admin resets and session revocations bump that version to revoke older session tokens immediately.

#### Scenario: Deactivation blocks existing credentials immediately
- **GIVEN** a member with an unexpired session token and an active API token
- **WHEN** an admin deactivates the member and either credential is presented next
- **THEN** both fail with 401 `user is not active` before expiry; reactivation restores access subject to token validity

#### Scenario: Password reset revokes older session tokens
- **GIVEN** a member holding a session token at version N
- **WHEN** an admin resets that member's password and the old session token is reused
- **THEN** the old token fails with 401 `session is no longer valid` while a newly minted token at the new version succeeds

### Requirement: Role hierarchy and method-aware permission guards
Roles SHALL be ordered `viewer` < `editor` < `admin`, failing closed to `viewer` on unknown values. Content routers MUST allow safe read methods to any authenticated caller and require at least `editor` for writes (403 otherwise). Admin and settings routers MUST require `admin` for all methods including reads. Self memory, preference and own-history routes are exempt from editor write guards.

#### Scenario: Viewer reads content but cannot mutate it
- **GIVEN** an authenticated member with role `viewer`
- **WHEN** the member reads documents (GET) and then submits content writes (POST/PUT/DELETE)
- **THEN** reads succeed and writes fail with 403 naming the required `editor` role

#### Scenario: Editor cannot read admin or settings endpoints
- **GIVEN** an authenticated member with role `editor`
- **WHEN** the member requests member lists, token lists or AI settings with GET
- **THEN** those endpoints return 403 `administrator role required`

#### Scenario: Viewer can update own preferences and memories
- **GIVEN** an authenticated viewer
- **WHEN** the viewer saves their own UI preferences or creates their own memory entry
- **THEN** those self-scoped routes succeed without requiring `editor`

### Requirement: Role resolution by credential type
User-bound session tokens and user-bound API tokens SHALL resolve role from the bound user's current stored role. User-less stored API tokens MUST use their own stored role (default `viewer`). Host static tokens SHALL resolve to `admin`. User-only endpoints MUST reject user-less tokens with 403.

#### Scenario: User-less machine token uses its own role
- **GIVEN** a user-less API token issued with role `viewer`
- **WHEN** a script calls a content write endpoint and then a named-user-only endpoint
- **THEN** the content write returns 403 and the user-only endpoint returns 403 `user authentication required`

#### Scenario: User-bound token follows current member role
- **GIVEN** an API token bound to a member whose role was lowered from `editor` to `viewer`
- **WHEN** that token calls a content write endpoint
- **THEN** the request fails with 403 because the member's current role governs over token metadata

### Requirement: Platform-owner and DRP-operator gates
Global tenant provisioning/listing, global AI and OCR writes, and Ollama test/warmup probes MUST require platform admin, satisfied only by host-provisioned static tokens (never session JWTs or database API tokens). DRP operator actions MUST allow host static admins, plus admin session JWTs only when explicitly enabled by the host DRP setting, never database API tokens.

#### Scenario: Tenant admin JWT cannot write global settings
- **GIVEN** a member with tenant role `admin` logged in with a session JWT
- **WHEN** the member submits global AI settings, global OCR settings or tenant provisioning
- **THEN** the API responds with 403 `platform administrator required`

#### Scenario: Admin session DRP access follows host opt-in
- **GIVEN** an admin session JWT and the host DRP JWT toggle initially off
- **WHEN** a DRP operator call is made before and after enabling the toggle, and with a database API token
- **THEN** the JWT call fails with 403 while off and succeeds when on, while the API token is refused in both states

### Requirement: Tenant-scoped member management guards
Member administration MUST be tenant-scoped (cross-tenant user IDs return 404); only platform admins may create a user in another existing tenant via explicit target tenant. Duplicate email in the target tenant MUST return 409; invalid roles return 422. Demoting the last active admin or self-deactivation MUST fail with 400. Member views MUST omit password digests and expose created/last-active timestamps.

#### Scenario: Last active admin demotion blocked in API and UI
- **GIVEN** a tenant with exactly one active admin
- **WHEN** an admin selects `editor` or `viewer` for that admin
- **THEN** the UI opens a guard dialog with a disabled confirm button and banner, and a direct API role change returns 400

#### Scenario: Non-last self-demotion warns but allows confirmation
- **GIVEN** two active admins in the tenant, one of whom is the caller
- **WHEN** the caller changes their own role to `editor`
- **THEN** a confirmation sheet warns about losing admin access and confirming updates the role with a success toast

#### Scenario: Cross-tenant member mutation returns 404
- **GIVEN** an admin of tenant A targeting a user belonging only to tenant B
- **WHEN** the admin requests a role, password, session-revoke or status change on that user ID
- **THEN** the API returns 404 and tenant B's user is untouched

#### Scenario: Self-deactivation refused
- **WHEN** an admin requests deactivation of their own user ID
- **THEN** the API returns 400 `you cannot deactivate yourself` and the UI button is disabled with an explanatory tooltip

### Requirement: Member invitations and one-time acceptance
Inviting a new email SHALL create an `invited` user (default role `viewer`) and return once a 256-bit token (hash-only storage) with default 168-hour expiry; duplicates return 409. Public acceptance MUST require a 12–128 char password (422 otherwise) and atomically activate only an `invited` user with an unused, unexpired token, else returning generic 400.

#### Scenario: Invitee accepts invitation and logs in
- **GIVEN** an unexpired invitation for an `invited` user
- **WHEN** the recipient posts the token and a 12-character password to accept-invite
- **THEN** the user becomes `active`, an audit event records acceptance, and login with the new password succeeds

#### Scenario: Invalid, expired or deactivated invites fail generically
- **GIVEN** a token that is expired, already accepted, or belongs to a user no longer in `invited` status
- **WHEN** it is presented with a valid-length password
- **THEN** the response is 400 `invalid or expired invitation` and no state changes

### Requirement: Session revocation and self-service password change
Admin session revocation MUST bump token version without changing the password, and revoke user-owned API tokens only when explicitly requested (reporting the count). Self-service password change MUST check the current password (mismatch 400, keeping session alive), enforce 12–128 chars (422), throttle per user (10/min) and per IP (20/min) with 429 and `Retry-After`, then bump version and return a fresh token keeping this session signed in.

#### Scenario: Default session revoke preserves password and API tokens
- **GIVEN** a member with active sessions and a user-bound API token
- **WHEN** an admin revokes sessions without opting into token revocation
- **THEN** old session tokens fail with 401 but password login works again and API tokens stay active

#### Scenario: Opt-in revoke also revokes user API tokens only
- **GIVEN** a member with two active API tokens plus an unrelated tenant-scoped token
- **WHEN** an admin revokes sessions with API token revocation enabled
- **THEN** the response reports 2 revoked tokens and only the member's tokens stop authenticating

#### Scenario: Wrong current password returns 400 without logout
- **GIVEN** a signed-in member entering an incorrect current password
- **WHEN** a valid new password is submitted
- **THEN** the API returns 400 (not 401), the password is unchanged and the current session remains valid

### Requirement: API token issuance, metadata and revocation
Issuing an API token SHALL return 256-bit plaintext once and persist only its hash plus first 8 characters as prefix. Tokens MAY bind to an existing tenant member (unknown user 404) or be tenant-scoped with role `viewer`/`editor`/`admin` (default `viewer`, invalid 422). Listings MUST expose metadata and prefix only. Tokens have no automatic expiry and stop working on revocation.

#### Scenario: Plaintext token shown once and stored hashed
- **WHEN** an admin issues a token and then lists tokens
- **THEN** creation returns the full plaintext once while listings contain only prefix, name, user ID, role and active flag

#### Scenario: Revoked token stops authenticating immediately
- **GIVEN** an active API token
- **WHEN** an admin revokes it after confirmation and the token is presented again
- **THEN** the listing marks it inactive/revoked and subsequent bearer use returns 401

### Requirement: Principal-scoped personal resources and admin oversight
Memory and document favorites MUST be scoped by tenant plus principal: user ID for named users/user-bound tokens, a dedicated token principal for user-less stored tokens, or tenant ID for static callers. Cross-principal ID access returns 404. Own-history endpoints require a named user (403 otherwise). Admin per-user history MUST omit chat bodies and memory text; admin memory purge deletes only target memories without reading text and audits count only.

#### Scenario: Members cannot cross-access personal data
- **GIVEN** two members in one tenant with separate memories, favorites and search history
- **WHEN** member B requests member A's memory by ID or deletes A's search via own-history routes
- **THEN** both return 404 and member A's data remains intact

#### Scenario: Static user-less token rejected on own-history routes
- **WHEN** a tenant-scoped token without a user calls the own-history endpoint
- **THEN** the API returns 403 requiring a named user login

#### Scenario: Admin history and memory purge respect privacy and tenancy
- **GIVEN** a member with history and memories, and an admin from another tenant
- **WHEN** a same-tenant admin views that member's history and purges memories, and the outside admin attempts either
- **THEN** same-tenant history shows searches, viewed-doc metadata and thread titles/counts only; purge returns and audits the count without returning memory text and leaves chats/documents intact; cross-tenant calls return 404
