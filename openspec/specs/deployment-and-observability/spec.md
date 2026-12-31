# Deployment and Observability Specification

## Purpose
Defines how DokTok NG runs in production containers and on a host, how network, TLS, egress and request boundaries are enforced, and how health, metrics, logs, worker queues, reconciliation and audit trails are exposed and operated.

## Requirements

### Requirement: Production container topology and network exposure

The production stack SHALL run database, local embedding runtime, office converter, backend API, worker, web proxy, SMB drop service and drop bridge with restart-unless-stopped policies and rotated log caps. Only the web proxy and SMB service SHALL publish host ports; database, embedding runtime, backend and converter ports MUST stay unpublished.

#### Scenario: Published host ports and service isolation
- **GIVEN** the production stack started with default port settings and a configured LAN SMB bind address
- **WHEN** an operator inspects host port bindings
- **THEN** only HTTP 80 (or configured `DOKTOK_HTTP_PORT`), HTTPS 443 (or configured `DOKTOK_HTTPS_PORT`) and TCP 445 on `DOKTOK_SMB_BIND_IP` are published on the host
- **AND** database, embedding runtime and backend are reachable only on internal container networks, and the office converter sits alone on an internal-only bridge network shared with the worker that has no NAT egress to LAN or internet

#### Scenario: Startup dependencies, healthchecks and resource caps
- **GIVEN** a cold start of the production compose stack
- **WHEN** containers are created
- **THEN** backend and worker wait for healthy database and healthy embedding-runtime healthchecks before starting, the proxy and drop bridge wait for backend and worker start respectively, and every long-running service carries memory/CPU limits, restart-unless-stopped policy and JSON container log rotation capped at 10 MB across 5 files
- **AND** a snapshot-runner helper service exists only under the `tools` profile (never started by normal `up -d`), mounting the files volume read-only and the host backup directory read-write

### Requirement: Unprivileged containers and persistent named volumes

The backend and worker containers SHALL run as non-root uid 10001 and persist state in named volumes. First-time initialization MUST make the document volume writable by uid 10001 and pre-pull the local embedding model, and startup MUST apply pending database migrations forward before serving or processing.

#### Scenario: Fresh named document volume ownership fix
- **GIVEN** a brand-new document named volume owned by root on first production start
- **WHEN** the documented initialization step runs (`chown -R 10001:10001` on the files mount from a root exec, then restarting worker and backend)
- **THEN** backend and worker running as uid 10001 can create per-tenant ingest trees and write uploaded and converted files

#### Scenario: Startup ordering and database migrations
- **GIVEN** a fresh database volume with zero applied migrations
- **WHEN** the backend container command starts the service and the worker initializes its composition
- **THEN** the backend container runs pending schema migrations to completion before exec'ing the API server and the worker also runs pending migrations at composition startup
- **AND** the ordered migration runner applies only unapplied additive migrations recorded in its migration ledger, in monotonic order and never rolls back applied ones (so an older restored backup upgrades forward on startup under equal-or-newer code)

### Requirement: Office converter isolation and SSRF hardening

The office-document converter SHALL run a version-and-digest-pinned image attached only to the internal-only converter network shared with the worker, with URL/IP conversion restrictions and no published host ports in production. In development compose its host port MUST bind to loopback only.

#### Scenario: Converter cannot be reached off worker or make arbitrary network requests
- **GIVEN** the production converter container running
- **WHEN** its command flags and network attachments are inspected
- **THEN** LibreOffice and Chromium conversions deny private and public IP targets, deny-list URL patterns and disable Chromium conversion routes
- **AND** the converter container is attached only to the dedicated internal converter network (not the default app network) so it has no NAT egress and cannot reach database, model runtime or backend networks laterally

#### Scenario: Development converter loopback binding
- **GIVEN** the development compose stack without the production overlay changing ports
- **WHEN** a developer or LAN machine connects to the converter host port
- **THEN** the host port (default 3000, overridable) is bound only to `127.0.0.1` on the host so remote LAN clients cannot invoke unauthenticated conversion endpoints

### Requirement: Liveness and two-level readiness probes

The backend SHALL expose an unauthenticated liveness endpoint, a public shallow database-only readiness endpoint and an authenticated deep readiness probe distinguishing hard from soft dependency checks. Probes SHALL be cached briefly and exempt from rate limiting.

#### Scenario: Public liveness and shallow readiness
- **GIVEN** an unauthenticated caller requesting `/health` or `/ready` (or `/ready?deep=0`)
- **WHEN** the database is reachable versus unreachable
- **THEN** `/health` always returns HTTP 200 with status `ok`, service name, version and environment and performs no outbound dependency checks
- **AND** shallow `/ready` returns 200 `ready` when a trivial database query succeeds or 503 `unavailable` when down, returning static check details with no exception text, internal URLs or outbound HTTP probes

#### Scenario: Deep readiness authentication and hard versus soft dependencies
- **GIVEN** a caller requesting `/ready?deep=1` without credentials, and separately an authenticated caller when only a soft check (converter, worker heartbeat older than 120 s, or selected remote provider) is down
- **WHEN** the deep probe runs
- **THEN** the unauthenticated deep request is rejected by the auth check before any cached deep response is served
- **AND** for the authenticated caller the deep probe checks database and effective embedding-runtime endpoint as hard checks (503 only if either fails) and converter, worker heartbeat (stale above 120 s) and remote model provider (3 s timeout, only when selected and egress-allowed) as soft checks reported in `checks` without causing 503
- **AND** both shallow and deep results are cached for 5 seconds to absorb probe floods, and `/health`, `/ready` and `/metrics` are exempt from per-token rate limiting

### Requirement: Admin-gated metrics endpoint

The `/metrics` endpoint SHALL require an admin role and be exempt from rate limiting. It SHALL return Prometheus text with request counts/latency, uptime, worker heartbeat age and backup freshness gauges, and MUST return metrics even if gauge collection fails.

#### Scenario: Prometheus metrics content
- **GIVEN** an authenticated admin caller with recorded requests and host backup sentinels
- **WHEN** the caller GETs `/metrics`
- **THEN** the response media type is Prometheus text (`text/plain; version=0.0.4`) containing `doktok_requests_total{method,status}`, `doktok_request_latency_seconds_sum` and `_count`, `doktok_uptime_seconds`, worker heartbeat age when known, backup-source availability and per-leg age gauges (`files`, `pg`, `offsite`, `drill`) plus database base-backup age and ok gauges

#### Scenario: Gauge read failure and edge proxy routing
- **GIVEN** a repository error while reading heartbeat or backup sentinels for gauges
- **WHEN** `/metrics` renders
- **THEN** it catches the error and still returns HTTP 200 Prometheus metrics with process/request metrics
- **AND** operators scrape `/metrics` directly from the backend service port (or container network) because the production reverse proxy routes only `/api/*`, `/health` and `/ready` to the API and serves SPA assets for other paths

### Requirement: No-egress policy enforcement and warning indicator

When egress is disabled (`DOKTOK_NO_EGRESS=true`, the settings default), startup MUST reject non-loopback model URLs and runtime settings/probes MUST block off-host model traffic. Effective posture honors the tenant setting and optional hard lock, and the status bar MUST warn whenever effective no-egress is off.

#### Scenario: Non-loopback embedding URL with no-egress fails startup
- **GIVEN** `DOKTOK_NO_EGRESS=true` and a non-loopback `DOKTOK_OLLAMA_BASE_URL` (such as a compose service hostname)
- **WHEN** settings validation runs at process startup
- **THEN** settings construction raises a validation error explaining that the embedding URL must be loopback or egress must be disabled explicitly, which is why the production compose sets `DOKTOK_NO_EGRESS=false` for its internal service hostname

#### Scenario: Runtime settings writes and probes blocked under no-egress
- **GIVEN** effective no-egress true for a tenant (or hard lock enabled) and remote model provider settings or a remote model base URL being probed
- **WHEN** saving AI settings or testing/probing a remote endpoint
- **THEN** AI settings save returns 422 listing the fields that would egress, and remote endpoint probes are refused with an egress-policy error rather than opening an outbound connection (preventing network probing via the server)
- **AND** policy-blocked runtime egress attempts emit an `egress.blocked` audit event, turning egress on emits `egress.enabled`, and the bottom status bar shows a red no-egress-off warning with tooltip when effective tenant `no_egress` is false (checked via the caller-info endpoint)

### Requirement: Reverse proxy routing, token injection and SPA security headers

The web edge SHALL serve the SPA with route fallback and proxy `/api/*`, `/health` and `/ready`. It SHALL inject its configured token into upstream `Authorization` only when the client sent none and the token is non-empty, never alter a client JWT or emit the token in responses, and set anti-framing and content-security headers on SPA pages.

#### Scenario: Token injection only for unauthenticated callers
- **GIVEN** `DOKTOK_API_TOKEN` set on the proxy and a platform backend reachable on the internal network
- **WHEN** an anonymous request without `Authorization` calls `/api/v1/...`, or a logged-in user sends `Authorization: Bearer <jwt>`
- **THEN** the anonymous upstream request receives `Authorization: Bearer <DOKTOK_API_TOKEN>` and the logged-in request forwards its own JWT unchanged
- **AND** when `DOKTOK_API_TOKEN` is empty (recommended when password login is enabled) no header is injected, so anonymous requests reach the API unauthenticated

#### Scenario: Edge trust warning and SPA cache/security headers
- **GIVEN** an operator configuring `DOKTOK_API_TOKEN` on an exposed port, or a browser fetching static assets
- **WHEN** edge configuration or HTTP responses are inspected
- **THEN** operators are warned that any injected token is a platform-level credential (so anonymous callers on a reachable port act as platform owner unless the token is unset)
- **AND** `/assets/*` responses carry `Cache-Control: public, max-age=31536000, immutable`, non-asset HTML carries `Cache-Control: no-cache`, zstd/gzip compression is enabled, and SPA responses include `X-Frame-Options: DENY`, CSP with `frame-ancestors 'none'` and `object-src 'none'` (without `unsafe-inline` scripts), `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, HSTS and `Permissions-Policy` restricting camera/microphone to self

#### Scenario: Backend API baseline headers and request id
- **GIVEN** any API response including early middleware rejections (401, 413, 429, 503)
- **WHEN** the response leaves the backend
- **THEN** it carries `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy: no-referrer`, CSP `default-src 'none'; frame-ancestors 'self'` (set via setdefault so endpoint-specific headers win), HSTS only when forwarded/request scheme is HTTPS, and an `X-Request-ID` header echoing a safe caller id (1–64 chars of alphanumerics, dot, underscore or hyphen) or a freshly minted 32-hex id

### Requirement: TLS modes and LAN root certificate distribution

For a domain site address the edge SHALL manage automatic HTTPS and skip static self-signed HTTPS while leaving HTTP un-redirected. For non-domain addresses with non-empty cert/key files it SHALL serve HTTPS on 443 alongside HTTP 80; missing cert/key files MUST start HTTP-only without crashing. Public CA routes MUST serve only the public certificate.

#### Scenario: Domain address enables managed HTTPS
- **GIVEN** `DOKTOK_SITE_ADDRESS` set to a domain such as `docs.example.com`
- **WHEN** the proxy entrypoint generates its runtime configuration and starts
- **THEN** no static self-signed `https://:443` block is appended and the server manages automatic domain certificates using its persisted data volume, with HTTP redirects disabled (`auto_https disable_redirects`) so HTTP still responds

#### Scenario: Self-signed HTTPS, HTTP-only fallback and root CA safety
- **GIVEN** a non-domain site address with valid non-empty server cert/key files in the mounted certificate directory, or with missing/empty files
- **WHEN** the proxy starts
- **THEN** with cert and key present it serves `https://:443` with those files alongside HTTP `:80`; with files missing it logs a warning and serves HTTP `:80` without crash-looping
- **AND** `/doktok-root-ca.crt` and `/doktok-root-ca.pem` serve only the public root certificate over HTTP for device trust setup (private keys are never served by any route), requiring operators to verify the root CA SHA-256 fingerprint out-of-band before trusting it on phones

### Requirement: Request size limits, chunked-body refusal and rate limiting

The backend SHALL reject non-read-only bodies exceeding route byte caps (40 MB default JSON cap, 4040 MB default upload batch cap) with 413, chunked bodies lacking Content-Length with 411 and malformed lengths with 400 before buffering. When rate limiting is enabled per token it MUST return 429 with `Retry-After`.

#### Scenario: Oversized and malformed bodies rejected pre-buffering
- **GIVEN** requests with `Transfer-Encoding: chunked` and no Content-Length, a malformed Content-Length header, or a Content-Length above the route's cap
- **WHEN** the limits middleware inspects them
- **THEN** they are rejected with 411, 400 and 413 respectively before body buffering (including pre-auth endpoints), and bodyless POST/DELETE requests with neither header are allowed through

#### Scenario: Upload batch count cap and rate limiting
- **GIVEN** an upload batch with more than `max_upload_files` (default 101) files, or a configured positive per-minute token limit with an over-limit bearer token on an API route
- **WHEN** ingestion or the limits middleware handles them
- **THEN** an over-count batch is rejected whole with a clear file-count error and rate-limited bearer requests receive 429 with `Retry-After` while `/health`, `/ready` and `/metrics` remain unthrottled
- **AND** limiter buckets key on the SHA-256 hash of the token (never retaining raw credentials) and only apply to requests carrying a Bearer token; with `DOKTOK_TRUSTED_PROXY=true` behind the edge proxy, per-IP login throttling and audit IP fields use the real client IP from forwarded headers (production default `DOKTOK_RATE_LIMIT_PER_MINUTE` is 0 unless explicitly enabled)

### Requirement: Worker ingestion loops, quiesce and stale recovery

The worker SHALL run independent ingestion, reconciliation and maintenance threads, ingest only files unchanged for the stability window (default 3 s) and pause new intake/reconcile during quiesce while in-flight work finishes. Startup and periodic sweeps MUST recover stale abandoned jobs and orphaned processing documents.

#### Scenario: Stable-file gating and concurrent intake
- **GIVEN** files still being written into a tenant `ingest` folder alongside a file whose size and mtime have not changed for at least the stability window
- **WHEN** an ingestion scan runs
- **THEN** the still-changing file is left for a later poll while stable non-hidden files are ingested per tenant (with thread-pool concurrency `DOKTOK_INGEST_CONCURRENCY`, 2 in production compose)
- **AND** watched tenants derive from the configured tenant token map, `DOKTOK_STAGED_INGESTION=true` (production compose default) makes intake create the document/hash/MIME record quickly and defer OCR to reconciler extract lanes, and files in `ingest.enhanced` route to the enhanced-intake folder layout

#### Scenario: Quiesce pauses new work without killing in-flight work
- **GIVEN** an operator or root restore helper enabling worker quiesce/maintenance
- **WHEN** the ingestion and reconciliation loops tick
- **THEN** new file intake and new reconcile claims return 0 immediately and log the maintenance transition, while already in-flight work finishes normally and resumes once quiesce turns off

#### Scenario: Stale recovery and worker heartbeat cadence
- **GIVEN** ingestion jobs stranded in non-terminal states with files left in `in.process` from a worker killed more than 10 minutes ago, plus documents orphaned after staged handoff
- **WHEN** startup and every-60-second recovery sweeps run (stale threshold `stale_job_minutes` default 10 minutes)
- **THEN** stale non-terminal jobs have their files re-queued back to `ingest` and post-handoff interrupted documents are marked failed rather than left invisible
- **AND** the main worker loop stamps a persistent heartbeat every 15 seconds (failures logged without crashing the loop) and checks live OCR concurrency and AI settings reloads every 15 seconds, with unexpected per-pass exceptions caught and logged so loops keep running

### Requirement: Feature reconciler claiming, lanes, leases and retries

The feature reconciler SHALL seed and advance active-document feature ledger rows via skip-locked claims gated on prerequisite stages and lane/group caps. It MUST renew leases during runs, discard results from lost leases, requeue only lease-expired running rows and retry failures with exponential backoff.

#### Scenario: Dependency order and lane budgets enforced
- **GIVEN** active documents missing features whose prerequisite stages are not yet done, and a worker pool with configured lane limits
- **WHEN** reconcile lanes claim rows via skip-locked database transactions
- **THEN** a feature row is never claimed before all prerequisite features are done and multiple concurrent workers never claim the same row
- **AND** lane limits cap `thumbnail` at 1, `entity_graph` at 1 (serialized to avoid graph row-lock deadlocks), `chunk_embed` at 2, `extract` at OCR concurrency, and the six model-backed features (`entities`, `ner`, `relations`, `doc_metadata`, `doc_classify`, `structured_records`) share one group budget (`DOKTOK_LLM_MAX_CONCURRENCY` default 10 for the remote pipeline, or reconcile concurrency for local pipeline)

#### Scenario: Lease heartbeat, lost-lease discard and stale claim guard
- **GIVEN** a claimed feature row with a 1800-second lease renewed every 60 seconds by a heartbeat thread
- **WHEN** the lease heartbeat detects the claim is no longer owned (reset or reclaimed by another worker) during processing, or a concurrent reset increments attempts before completion is recorded
- **THEN** the result is discarded with a warning instead of marking a stale row done, and completion of a feature row checks the expected attempt count so superseded updates are ignored
- **AND** startup and maintenance sweeps requeue only `running` rows whose lease is older than the lease duration, never resurrecting rows that already exhausted max attempts

#### Scenario: Exponential retry backoff and feature audits
- **GIVEN** a feature processor raising an exception on a document still in processing or active status
- **WHEN** failure handling runs with base backoff 30 seconds
- **THEN** the row is marked failed with error text and `next_attempt_at` set to now plus `30 × 2^(attempts-1)` seconds (when attempts remain) and the reconciler pass continues without crashing
- **AND** completed features record duration/model metrics and emit `feature.completed` activity audit records (or `feature.failed` on terminal failure) tenant-scoped, while AI settings changes atomically swap the processor instances in memory without restarting the worker

### Requirement: Structured logging with correlation and secret redaction

Services SHALL support JSON logs (production default) and text logs with level control. Both formatters MUST redact API keys, bearer tokens, DSN passwords and JWTs including in tracebacks, and JSON lines MUST carry request and tenant correlation ids when present in context.

#### Scenario: JSON log fields and secret masking
- **GIVEN** log messages and raised exceptions containing an OpenAI-style `sk-` key, `Bearer ...` credential, database URL carrying inline userinfo credentials or JWT-shaped string, emitted during an HTTP request
- **WHEN** formatted by JSON or text formatters
- **THEN** those secrets are replaced by `[REDACTED]` (preserving only the scheme and host shape for DSNs) and ordinary hex commit/snapshot hashes are not over-redacted
- **AND** JSON lines contain timestamp, level, logger name and redacted message plus `request_id` (from the echoed/minted correlation id context variable) and `tenant_id` when set, and format the exception info with the same redaction applied

### Requirement: Tenant audit trail and principal-scoped personal history

Audit events SHALL be tenant-scoped with controlled types and actor metadata. The activity feed MUST restrict non-admin callers to document, feature and entity event prefixes even with an actor filter. Personal history endpoints MUST scope reads, deletes and restores to the authenticated user principal within the tenant.

#### Scenario: Non-admin activity feed cannot read auth or user events
- **GIVEN** an audit log containing `document.*`, `feature.*`, `entity.*`, `auth.*`, `settings.changed` and user-administration events, queried by a viewer or editor
- **WHEN** `GET /api/v1/audit` is called with or without an `actor` filter (limit bounded 1–500 default 100 with offset)
- **THEN** non-admin callers receive only `document.`, `feature.` and `entity.` events (never auth, settings or other users' admin events), while admin-role callers receive the full unfiltered tenant feed

#### Scenario: Personal history scoped to user principal
- **GIVEN** two users in the same tenant with separate search, chat and viewed-document histories
- **WHEN** each user calls the self history endpoints (`limit` 1–200 default 30, `offset` >= 0) or deletes/restores their own search history entries
- **THEN** results, deletions, clears and restores apply only to rows matching both tenant id and that user's principal id (token-only callers without a user identity cannot use self-history routes that require a user principal)
- **AND** deleting a nonexistent or another user's search entry returns 404, while inspecting or clearing another user's history via the admin user-history endpoints requires an admin-role caller and resolves only users of the same tenant
