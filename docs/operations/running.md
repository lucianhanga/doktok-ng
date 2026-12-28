# Running locally and restarting after a reboot

DokTok NG runs as a set of **manual foreground processes**, each in its own terminal. There is no
daemon, no LaunchAgent, and no aggregate "start everything" target: you start the database, then the
backend, worker, and UI by hand. This keeps each process's logs in front of you and matches the
local-first, single-developer model.

Do NOT also start `docker-compose.prod.yml` on your dev box: it is the SERVER deployment (full
container stack), and a container publishing `localhost:8000` shadows the host-run backend - the
UI then talks to the stale container instead of your code. For local development, only
`docker-compose.yml` (Postgres + Gotenberg) runs in Docker; backend/worker/UI stay host processes.
On the server, use `docker-compose.prod.yml` exclusively (only Caddy publishes 80/443).

After a machine reboot (or a fresh shell), nothing in this list auto-starts on its own except what
you have separately configured to launch at login (Docker Desktop, the Ollama menu-bar app). The rest
you start in the order below.

## Prerequisites

These must be installed once (see the README Quickstart for details):

- [`uv`](https://docs.astral.sh/uv/) (Python workspace) and [`pnpm`](https://pnpm.io/) (JS workspace)
- Docker (Docker Desktop on macOS) for the Postgres and Gotenberg containers
- `libmagic` (macOS: `brew install libmagic`)
- [Ollama](https://ollama.com/) with the default models pulled (see `.env` / ADR-0003)

A populated `.env` (copied from `.env.example`). `make` and the app load it automatically. `.env` is
gitignored, so it lives only on this machine.

## Startup order after a reboot

Run these in order. Steps 4-6 each stay in the foreground in their **own terminal**.

```bash
# 1. Start Docker Desktop (the app). The containers do NOT auto-start with it.

# 2. Start the Docker services (PostgreSQL 17 + pgvector, and Gotenberg for office conversion).
#    `make db` runs `docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d`,
#    which brings up doktok-db (with the prod pgBackRest backup wiring, #745) and
#    doktok-gotenberg. Never start the db with a plain `docker compose up -d`: that recreates
#    doktok-db from the stock pgvector image (no pgbackrest) and silently breaks pg backups.
make db

# 3. Make sure Ollama is running (the Ollama menu-bar app, or `ollama serve`).
#    Confirm the model server is up:
curl -s http://localhost:11434/api/tags >/dev/null && echo "ollama up"

# 4. Terminal A - FastAPI backend (http://localhost:8000)
make run-backend

# 5. Terminal B - ingestion worker (auto-resumes; see below)
make run-worker

# 6. Terminal C - UI dev server (http://localhost:5174)
make run-ui
```

Quick health check once the backend is up:

```bash
curl http://localhost:8000/health
```

### Reaching the dev stack from other LAN devices

By default both dev servers bind loopback only. To open them to the local network (e.g. to try the
UI from a phone or another machine on the same network):

1. Set `DOKTOK_BIND_HOST=0.0.0.0` in `.env` and restart the backend (or pass it as a make variable:
   `make run-backend DOKTOK_BIND_HOST=0.0.0.0`; an env-prefix like `DOKTOK_BIND_HOST=0.0.0.0 make
   run-backend` does NOT work because the Makefile includes `.env`, and file values beat environment
   values in make). The vite dev server already listens on all interfaces (`server.host: "0.0.0.0"`
   in `apps/ui/vite.config.ts`); only the backend needs the opt-in.
2. From the other device, open `http://<host-ip>:5174` (get the host IP with
   `ipconfig getifaddr en0` on macOS). The UI talks to the API same-origin through the dev proxy,
   so no CORS or extra backend config is needed.

Every API endpoint still requires a bearer token, so exposing the port does not open the data. Both
surfaces are dev-only (uvicorn `--reload` server and the vite dev server) - do not use this setup as
a production deployment.

### What each command does

| Command | Process | Notes |
|---|---|---|
| `make db` | `docker compose -f docker-compose.yml -f docker-compose.dev.yml up -d` (containers `doktok-db`, `doktok-gotenberg`) | Detached. Postgres 17 + pgvector on `DOKTOK_DB_PORT` (default `5433`, so another local Postgres keeps `5432`); the dev override gives the db the prod pgBackRest wiring (#745); Gotenberg (office -> PDF) on `DOKTOK_GOTENBERG_PORT` (default `3000`). |
| `make run-backend` | `uvicorn doktok_api.main:app --reload --port 8000 --host ${DOKTOK_BIND_HOST:-127.0.0.1}` | Foreground. Runs the backend model-stack preflight first (see below), then serves `/api/v1` (token-protected) and public `/health`. Binds loopback unless `DOKTOK_BIND_HOST` says otherwise (see the LAN note above). |
| `make run-worker` | `uv run doktok-worker` | Foreground. Runs the worker model-stack preflight first (see below), then watches each tenant's `ingest/` folder and runs the pipeline. |
| `make run-ui` | `pnpm --filter @doktok/ui dev` | Foreground. Vite dev server; the dev proxy injects the bearer token. |

Stop any foreground process with `Ctrl+C`. Stop the database with `make db-down` (this keeps the
volume; see below).

## Model-stack preflight

`make run-backend` and `make run-worker` each run a **preflight** step first (the Make targets
`preflight-backend` / `preflight-worker`, which call `scripts/preflight.sh`). The preflight
provisions every *local* model-stack resource that service could select **before** the service
starts, so a freshly synced checkout is ready to ingest and answer without a first-request stall.

- **Per-service scope.** Each service provisions only the runtimes and models it actually uses.
  The **worker** installs the OCR (Paddle + Rapid), GLiNER NER/Relex, and projection-engine
  runtimes, pulls the local chat/enrich model, the embedding model, and the `glm-ocr` vision model,
  and prefetches the GLiNER NER + Relex weights. The **backend** installs the Qwen3-Reranker
  runtime, pulls the chat/RAG model and the embedding model, and prefetches both Qwen3-Reranker
  weight sets. The exact list is derived from `MODEL_CATALOG` (`core/doktok_core/settings/catalog.py`)
  plus the configured defaults in `core/doktok_core/config.py`, so it stays correct as those change.
  Remote OpenAI options are egress-gated and are never pulled.
- **Idempotent.** `uv pip install` and `ollama pull` both skip work already present, so a warm run
  is quick with no re-downloads; a cold run does the one-time installs and pulls.
- **Tolerant of a missing Ollama / offline HF.** If the `ollama` CLI is absent or the daemon is
  unreachable, or a Hugging Face prefetch fails, the preflight prints a yellow warning and
  **continues** - those artifacts download on first use later. Only a genuine `pip` install failure
  stops the run target.
- **Escape hatch.** Set `DOKTOK_SKIP_PREFLIGHT=1` to skip the preflight entirely (for example when
  you are offline and manage the models yourself): `DOKTOK_SKIP_PREFLIGHT=1 make run-worker`.

You can also run a provisioning pass on its own without starting the service, e.g. `make
preflight-worker` or `make preflight-backend`.

## What persists vs. what you restart

Across a reboot, **state persists; processes do not.** You restart the four processes (db container,
backend, worker, UI), but you do not lose data.

### Persists across a reboot

- **All Postgres data** lives in the named Docker volume `doktok-pgdata` (see `docker-compose.yml`).
  That includes documents, chunks and embeddings, extracted entities, chat threads
  (`chat_threads` / `chat_messages`), categories, the audit log, and application settings in
  `app_settings` (the runtime AI model selection `ai_settings` and OCR settings `ocr_settings`).
  `make db-down` stops the container **but keeps this volume**, so data survives both reboots and a
  normal stop. (Running `docker compose down -v` would delete the volume - do not do that unless you
  intend to wipe the database.)
- **The local file tree** under `storage/files/{tenant}/...`: originals and OCR/normalized output in
  `docs.active/`, plus anything still sitting in `ingest/`, `in.process/`, `docs.failed/`,
  `duplicates/`, and `quarantine/`. This tree is gitignored and lives only on this machine.
- **Ollama models** on disk, and the **code / git working tree**.

### Does not auto-start (you restart it)

- **Docker Desktop** - unless you have set it to launch at login.
- **The `doktok-db` container** - `docker-compose.yml` sets **no `restart:` policy**, so the
  container does not come back when Docker starts. You run `make db`.
- **The `doktok-gotenberg` container** - converts office documents (`.docx`/`.xlsx`/`.pptx`) to PDF
  on ingest. It has `restart: unless-stopped`, so once started it returns with the Docker daemon, but
  `make db` starts it the first time. If it is unreachable, office ingestion fails with `needs_ocr`.
- **Ollama** - unless the menu-bar app is a login item.
- **The backend, worker, and UI** - always started by hand with the Make targets above.

## Scheduled backups in dev (cron)

Dev has no systemd, so the backup schedule lives in the user crontab (`crontab -e`). The dev
crontab should hold four lines (all append to `backups/cron.log`):

```cron
* * * * *    cd <repo> && make dev-pg-wal-freshness >> backups/cron.log 2>&1
*/15 * * * * cd <repo> && make dev-backup TYPE=incr >> backups/cron.log 2>&1
17 3 * * 0   cd <repo> && make dev-backup TYPE=full >> backups/cron.log 2>&1
7 * * * *    cd <repo> && make dev-azure-sync >> backups/cron.log 2>&1
```

- The `*/15` line runs an **incremental** backup (`TYPE=incr`; fulls are weekly, Sun 03:17). It
  ran `TYPE=full` before 2026-08-18 - that misconfiguration is what bloated the local pgBackRest
  repo in the incident behind #827.
- Switch the `dev-azure-sync` line from the old daily 03:47 run (`47 3 * * *`) to **hourly** when
  adopting the incremental restic transport (#827, [ADR-0026](../adr/ADR-0026-incremental-offsite-restic-transport.md)):
  hourly uploads carry only the churn, so the 1 h offsite RPO is cheap. On prod the equivalent is
  `doktok-azure-sync.timer` (`OnCalendar=hourly`).

## The worker auto-resumes where it left off

When you start `make run-worker` after a reboot (or any restart), it picks ingestion back up without
manual intervention. Two recovery mechanisms run before it processes the live queue:

1. **Stale-job recovery.** A job that a previous worker was killed in the middle of (for example,
   during OCR) is left in a non-terminal state with its source file stranded under `in.process/`,
   where it would otherwise be invisible and never become a document. On startup (and periodically),
   the worker moves each such stranded file back into that tenant's `ingest/` folder and keeps the
   stale job row as a `failed` tombstone (`worker_crash_recovered`), so the normal scan reprocesses
   it cleanly. If the same content has already crashed the worker twice, the file is quarantined
   instead of re-queued (crash tripwire, error code `crash_loop`). See
   `recover_stale_jobs` in `core/doktok_core/ingestion/pipeline.py`
   (driven by `IngestionWorker.recover_stale` in `apps/worker/doktok_worker/worker.py`).
2. **Ingest-folder rescan.** Any file still sitting in a tenant's `ingest/` folder (anything that had
   not finished when the worker stopped) is detected once it is stable and ingested. So a backlog
   left in `ingest/` is simply processed on the next run.

A parallel reconciliation stream similarly re-queues per-document features that a prior worker left
mid-flight, so partially processed documents are completed rather than stuck.

### Failed extract, staged-source retention and Reprocess (#964, #978)

Extraction (`ExtractStage`, `core/doktok_core/ingestion/extract_stage.py`) works on the staged file
under `storage/files/<tenant>/in.process/<job_id>/` and **keeps that staged original on disk until
database activation commits** (`write_document_artifacts` copies the bytes into `docs.active`, it
does not move them out of staging). Consequences:

- **Failures never delete the source original.** On an extraction error, activation race or skipped
  activation, only uncommitted `docs.active` artifacts are removed; the staged copy stays in
  `in.process/` so the document can be retried or **Reprocess**ed. Staged workdirs are cleaned only
  after a successful activation. (The duplicate-content path that loses activation to another worker
  drops its uncommitted artifacts; the winner already holds identical bytes.)
- **The interrupted-processing sweep does not kill live or queued work.**
  `fail_interrupted_processing` (`core/doktok_core/ingestion/pipeline.py`) skips any document whose
  `extract` feature row is `RUNNING` — a long OCR pass may transiently move staged files, and
  `doc.created_at` includes queue wait time — and skips `PENDING` rows with an intact staged file.
  It marks a `processing` document `failed` only with `source_missing` (staged file gone and no
  surviving `docs.active/original.*` — checked via `_resolve_source` which copies a surviving
  `original.*` back to staging first), `intake_interrupted` (no `extract` ledger row after the
  cutoff), or `extract_interrupted` (terminal `FAILED` after `max_attempts`).
- **Reprocess works for documents that failed before activation.** `_read_original`
  (`apps/backend/doktok_api/routers/documents.py`) reads bytes in order of preference: canonical
  `storage_path` original → surviving staged file in `metadata.staged_source` (validated to live
  inside that tenant's `in.process/` tree) → uncommitted `docs.active/<id>/original.*`. It then
  purges the failed row and drops the bytes back into `ingest/` (or `ingest.enhanced/` for Enhanced
  re-OCR). Only when none of those files exist does Reprocess return **404** asking to re-upload.
- **Failed documents still show their known metadata** (filename, size and whatever features were
  already derived) in the Documents List and Thumbnail views instead of looking blank.

### Voice dictation in Chat (Chrome Web Speech API)

Chat's microphone button and `DE / EN / RO` selector use the browser's **Web Speech API**
(`SpeechRecognition` / `webkitSpeechRecognition`) in Chrome. Transcription runs in the browser; only
the resulting text goes to DokTok's normal `/api/v1/chat/stream` pipeline, with `query_language`
pinning the answer to German, English or Romanian (including localized refusal wording).

- **HTTPS / secure context:** Chrome's speech recognition works reliably on `https://...` or
  `http://localhost`. On a plain HTTP LAN address (e.g. `http://192.168.1.90`) Chrome may deny
  microphone start (`not-allowed`) and the UI shows an actionable message. Options:
  1. Zero-config test via SSH tunnel to localhost: `ssh -N -L 18080:localhost:80 cloudadmin@<host>`
     then open `http://localhost:18080` (considered a secure context by Chrome).
  2. Enable LAN self-signed HTTPS on `:443` (served alongside HTTP): run
     `deploy/generate-selfsigned-certs.sh` and rebuild `caddy` in `docker-compose.prod.yml`, then open
     `https://<lan-ip>` and download `http://<lan-ip>/doktok-root-ca.crt` to install/trust `DokTok NG
     Local Root CA` on client devices (on iPhone also toggle full trust under Settings → General →
     About → Certificate Trust Settings). Because `:80` is plain HTTP and a LAN MITM can swap the
     download, compare the root CA SHA-256 fingerprint on the phone BEFORE trusting against the
     out-of-band fingerprint printed by `deploy/generate-selfsigned-certs.sh` (or via
     `ssh <host> openssl x509 -in <CERT_DIR>/rootCA.crt -noout -fingerprint -sha256`).
  3. For testing in Chrome: `chrome://flags/#unsafely-treat-insecure-origin-as-secure` → add the exact
     origin (e.g. `http://192.168.1.90`) → Relaunch Chrome, then allow microphone permission.
- **Permissions-Policy:** `apps/ui/Caddyfile` explicitly sends `Permissions-Policy: microphone=(self)`.
- **Audio egress & on-device mode:** browser speech recognition is separate from backend `no_egress`.
  By default Chrome may use Google's speech servers. **On-device voice only (`processLocally`)** in
  Chat's `+` options requests local Chrome 139+ recognition and can download/install language packs
  via `SpeechRecognition.install` when `downloadable`. Romanian (`ro-RO`) on-device availability is
  browser-dependent — the options menu checks `SpeechRecognition.available` and displays the real
  status.

### Long-term chat memory (Mem0 + PostgreSQL, ADR-0027)

Long-term memory for Chat uses the **Mem0 OSS** engine (`mem0ai`) with our own Postgres store — all
memory rows, vectors, revision history and extraction session context live in PostgreSQL tables
`mem0_memories`, `mem0_memory_history` and `mem0_session_messages` (migration `0063`, applied
automatically on backend startup). The legacy `chat_memories` table is retained for rollback and is
no longer written by chat.

- **Backups:** memory data is plain Postgres data — covered by the normal pgBackRest / logical dumps
  and DRP restore procedures (no separate SQLite file to back up).
- **Tuning env vars:** `DOKTOK_CHAT_MEMORY_RECALL_LIMIT` (default **5** memories per answer) and
  `DOKTOK_CHAT_MEMORY_MIN_SIMILARITY` (default **0.35** semantic cosine gate before Mem0's hybrid
  score fusion).
- **Aggregate chat query budgets:** `DOKTOK_CHAT_AGGREGATE_CANDIDATE_CAP` (default **400** wide SQL
candidates for Tier B semantic verification), `DOKTOK_CHAT_AGGREGATE_JUDGE_BATCH_SIZE` (default **20**
candidates per judge batch) and `DOKTOK_CHAT_AGGREGATE_JUDGE_MAX_CALLS` (default **12** judge calls max;
unchecked candidates are always reported in the answer scope, never silently dropped).
- **Privacy / egress:** Mem0 telemetry (`MEM0_TELEMETRY=false`) and its spaCy model downloader are
  hard-disabled in code. Embedding calls and extraction LLM calls go through the same providers as
  Chat (Settings → AI model selection and `DOKTOK_NO_EGRESS` apply). `vector` columns are
  dimensionless with dimension guards, so switching embedding models does not break SQL — old
  vectors of a different dimension are skipped in recall until re-learned.
- **Scoping & cleanup:** memories are scoped per authenticated `user_id` (static tenant tokens
  without a user share a token scope). Users manage their own memories at `Insights → Memory` (Add,
  Edit, History, Delete, `Forget everything` — deletes their own memories and their revision
  history, never chat threads). Users can also open it from Chat options → *Manage memories*.

### Upload size limits (defaults)

- **Per-file limit:** `DOKTOK_MAX_REQUEST_MB` = **40 MB** (raised from 25 MB in #959). A single file
  above this is rejected on its own; larger non-upload bodies share this JSON body cap.
- **Batch limits:** `DOKTOK_MAX_UPLOAD_FILES` = **101** files per request (rejects the whole batch
  above that) and `DOKTOK_MAX_UPLOAD_MB` = **4040 MB** total request body, so a full batch of
  max-size files always fits through the upload route.

Practically: after a reboot you start the worker and ingestion continues from where it stopped. You
do not need to re-drop files that were already in `ingest/`.

## Default models

The worker and backend call a local Ollama server. The defaults (from `.env`; see ADR-0003 for chat
and ADR-0010 for OCR) are:

```env
DOKTOK_DEFAULT_MODEL=qwen3.6:35b-a3b          # RAG chat / reranker
DOKTOK_EMBEDDING_MODEL=qwen3-embedding:0.6b    # 1024-dim embeddings
DOKTOK_EMBEDDING_NUM_CTX=1024                  # cap embedding context (chunks ~300 tok); frees KV-cache
# Enrichment + OCR-quality judge follow the Data Pipeline model selected in the UI (no hardcoded model)
DOKTOK_OCR_ENGINE=paddleocr                    # PP-OCRv5, CPU-only (no Ollama call for default OCR)
```

Make sure these models are pulled in Ollama before ingesting. PaddleOCR runs locally and needs its
extra installed on the worker host (`make ocr-paddle`); the default OCR engine does not call Ollama.
For throughput tuning see [performance-and-ollama.md](performance-and-ollama.md).

## Troubleshooting startup

| Symptom | Likely cause | Fix |
|---|---|---|
| `make db` fails / port already in use | Another local Postgres on `DOKTOK_DB_PORT` | Set `DOKTOK_DB_PORT=5433` (or another free port) in `.env`, then `make db`. |
| Backend or worker can't reach the database | `doktok-db` container not running | Run `make db`; confirm with `docker ps` (container `doktok-db`). |
| Worker or chat errors mentioning the model server | Ollama not running, or model not pulled | Start Ollama; `ollama list` to confirm the models in `.env` are present. |
| OCR ingestion fails with `ModuleNotFoundError` (`paddleocr`/`rapidocr`) after a dependency change | The OCR runtime extra was pruned by `uv sync` — these extras are intentionally **not** in the lockfile, so any `uv sync`/`uv run --frozen` removes them | Normally the model-stack preflight (above) restores these automatically the next time you `make run-worker` / `make run-backend`, since it re-runs `make ocr-paddle`, `make ocr-rapid`, `make ner-models`, `make projection-engine` (worker) and `make reranker-models` (backend) idempotently. If you skipped it with `DOKTOK_SKIP_PREFLIGHT=1`, re-run the matching target on the worker host by hand (`make ocr-paddle`, `make ocr-rapid`, or `make ocr-rapid-openvino`), then **restart the worker** (an engine/runtime change applies only on restart). The engine the worker uses is the stored `ocr_settings.engine`, falling back to `DOKTOK_OCR_ENGINE` (default `paddleocr`) when unset — the value shown in Settings may be a device *recommendation*, not the applied engine. |
| Office (`.docx`/`.xlsx`/`.pptx`) ingestion fails with `needs_ocr` | Gotenberg container not running or unreachable | Run `make db` (starts `doktok-gotenberg`); confirm with `docker ps`. Check `DOKTOK_GOTENBERG_URL` / `DOKTOK_GOTENBERG_PORT`. |
| UI loads but API calls are unauthorized | UI started without the dev proxy | Start the UI via `make run-ui` so the proxy injects the bearer token. |

## Tenant and user management in your dev environment

The tenant/user/login stack (EPIC #523,
[ADR-0024](../adr/ADR-0024-tenant-user-management-and-rbac.md)) needs no setup to try locally:
pull, then start the stack as above (`make db`, `make run-backend`, `make run-worker`,
`make run-ui`). The registry migrations (`0043`-`0049`: tenants, users, api_tokens, credentials,
roles, preferences, invitations) auto-apply the first time the backend or worker touches the
database - there is no separate migration step.

### Creating a tenant

`make create-tenant NAME="Staging"` provisions a *usable* tenant in one idempotent step, and is the
canonical way to add one: the DB `tenants` registry - not the static `DOKTOK_TENANT_TOKENS` map - is
the source of truth. Each run:

- inserts the DB `tenants` row (an opaque, server-generated UUID id),
- creates the tenant's filesystem lifecycle folders (`ingest`, `ingest.enhanced`, ...),
- mints a one-time **bootstrap admin token** (tenant-scoped, so it resolves to admin), printed once.

Then **restart the worker** (`make run-worker`) so it starts watching the new tenant. The worker's
watched set is the token map unioned with the *active* DB tenants, so no `.env` edit is required (a
tenant marked `suspended` in the DB is dropped even if it is still in the map). Creating a tenant
from the **Admin tab** does the same provisioning and reveals the bootstrap token in its one-time
secret box.

There are two ways to reach the new tenant:

| Goal | Do | Result |
|---|---|---|
| Operate token-free (no login) | set `DOKTOK_DEV_TOKEN=<bootstrap token>` in `.env`, then `make run-ui` | the UI acts as that tenant's admin, no login screen |
| Log in with email + password | pass `--admin-email` / `--admin-password` at create time (or add a user later) | sign in with the tenant id + those credentials |

```bash
# token only (add a login user later):
make create-tenant NAME="Staging"

# or create a login admin in the same step:
make create-tenant NAME="Staging" \
  ARGS="--admin-email admin@staging.local --admin-password <at-least-12-chars>"
```

`DOKTOK_DEV_TOKEN` selects **which tenant the token-free UI acts as** (the dev proxy injects it as
the bearer token). `make run-ui` reads it from `.env` (the Makefile does `-include .env`), so set it
there - or `make run-ui DOKTOK_DEV_TOKEN=<token>`; a plain shell `export` is overridden by the
`.env` value. While a user is logged in the proxy does not inject it (the session JWT is used
instead). The CLI prints an `export DOKTOK_DEV_TOKEN=...` line as a copy-paste hint, but `.env` is
the durable place for it.

**Adding an admin later.** Creating a tenant without `--admin-email` is fine - the bootstrap token
is itself a tenant-scoped admin credential, so you can add users at any time (you are never locked
out):

```bash
curl -s -X POST http://localhost:8000/api/v1/admin/users \
  -H "Authorization: Bearer <bootstrap-token>" -H "Content-Type: application/json" \
  -d '{"email": "admin@staging.local", "role": "admin", "password": "<at-least-12-chars>"}'
```

or point `DOKTOK_DEV_TOKEN` at the bootstrap token and use the **Admin tab** (Members -> Invite /
Add). Deprovision a tenant's content with `make clean-tenant TENANT=<id>` (wipes its documents +
files; the registry row and its users remain).

### Token-free mode (the default)

With no signing secret configured, `/auth/login` answers 503, the UI shows **no login screen**, and
everything works exactly as before:

- **The Admin tab works immediately.** The UI dev proxy injects `DOKTOK_DEV_TOKEN`
  (`dev-token-default` from `.env`), and a tenant-scoped token with no user identity resolves to
  **admin**, so the Admin tab (members, roles, invitations, API tokens) is fully usable with no
  login. One-time secrets (invite tokens, issued API tokens) are shown exactly once - copy them
  when displayed.
- **Preference sync is automatic.** UI preferences (table layouts, thumbnail size, chat mode, ...)
  mirror transparently to the server per identity (`/api/v1/preferences`); with the dev token that
  is one per-tenant bucket. Nothing to configure; offline it degrades to localStorage.

### Enabling login and seeing RBAC in action

1. Set a signing secret in `.env` and restart the backend (mint a dedicated one; do not lean on
   the `DOKTOK_SECRETS_KEY` fallback - the backend warns about it at startup):

   ```env
   DOKTOK_AUTH_JWT_SECRET=<paste output of: openssl rand -base64 48>  # pragma: allowlist secret
   ```

2. Seed a `dev` tenant with one user per role (idempotent; refuses outside a local/dev environment
   with a loopback database; see [ADR-0024](../adr/ADR-0024-tenant-user-management-and-rbac.md)):

   ```bash
   make seed-dev
   ```

   This creates `dev-admin@doktok.local` (admin), `dev-manager@doktok.local` (admin),
   `dev-editor@doktok.local` (editor), and `dev-viewer@doktok.local` (viewer) - all plain tenant
   users (there is no platform-admin persona; the static `DOKTOK_TENANT_TOKENS` entry is the
   console credential for platform operations). Passwords come from `DOKTOK_DEV_SEED_PASSWORD` in
   `.env` (min 12 chars, reproducible logins) or are generated and printed **once** - save them.
   `make seed-dev ARGS=--reset` rotates the passwords.

3. `make run-ui`, open http://localhost:5174 - the SPA sees login enabled (`GET /auth/config`) and
   shows the login screen. Sign in with tenant `dev` and one of the emails above. A signed-in bar
   shows your identity and role. Try the viewer (read-only: content writes are 403, no Admin tab
   access), the editor (can ingest/edit, still no admin), then the admin. Log out (or close the
   tab - the session is per-tab) to switch users. The dev proxy still injects the dev token, but
   **only for requests without an Authorization header**, so your logged-in session is never
   silently overridden.

Login attempts are throttled per account (default 5/min) and per IP (default 20/min) with
429 + `Retry-After`, and every attempt lands in the Activity tab (`auth.login.succeeded` /
`auth.login.failed`).

### The same flows over curl

Create a member with a password (admin API; the dev token acts as admin). Prompt for the password
so no literal ends up in your shell history:

```bash
read -r -s -p "New member password (min 12 chars): " DOKTOK_PW && echo

# 1. Create a member (role: viewer | editor | admin)
curl -s -X POST http://localhost:8000/api/v1/admin/users \
  -H "Authorization: Bearer <dev-token>" -H "Content-Type: application/json" \
  -d "{\"email\": \"me@example.com\", \"display_name\": \"Me\", \"role\": \"editor\", \"password\": \"$DOKTOK_PW\"}"

# 2. Log in -> a short-lived session JWT (default TTL 3600 s)
TOKEN=$(curl -s -X POST http://localhost:8000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d "{\"tenant_id\": \"default\", \"email\": \"me@example.com\", \"password\": \"$DOKTOK_PW\"}" \
  | python3 -c 'import sys, json; print(json.load(sys.stdin)["access_token"])')

# 3. The JWT works everywhere a token does; /auth/me shows who you are
curl -s http://localhost:8000/api/v1/auth/me -H "Authorization: Bearer $TOKEN"
```

**Invite flow.** An admin invites an email; the invitee sets their own password via the public
accept endpoint (the one-time token is the credential; default validity 168 h,
`DOKTOK_AUTH_INVITE_TTL_HOURS`):

```bash
# Admin: invite (the response contains "token" - shown ONCE)
curl -s -X POST http://localhost:8000/api/v1/admin/invitations \
  -H "Authorization: Bearer <dev-token>" -H "Content-Type: application/json" \
  -d '{"email": "friend@example.com", "role": "viewer"}'

# Invitee: accept (no auth header - the invite token is the credential)
read -r -s -p "Choose a password (min 12 chars): " DOKTOK_PW && echo
curl -s -X POST http://localhost:8000/api/v1/auth/accept-invite \
  -H "Content-Type: application/json" \
  -d "{\"token\": \"<the-one-time-invite-token>\", \"password\": \"$DOKTOK_PW\"}"
```

(Replace `<dev-token>` with your `DOKTOK_DEV_TOKEN` value from `.env`.)

Deactivating a member (`POST /api/v1/admin/users/{id}/deactivate`, or the Admin tab) blocks their
session JWTs and API tokens on their next request. Role changes, invites, token issue/revoke,
logins, and deactivations are all in the Activity tab, attributed to the acting identity.

## Deploying to a small server (hybrid)

This page covers the local single-machine workflow. To deploy DokTok NG to small hardware (a TRIGKEY
N95: 4 cores, 8 GB, no GPU) for staging and limited production — where the local LLMs do not fit, so
enrichment and chat run on OpenAI while OCR and embeddings stay local — see the operator guide
[deployment-trigkey-n95.md](deployment-trigkey-n95.md) and its founding decision
[ADR-0020](../adr/ADR-0020-hybrid-deployment-topology.md). That guide also flags which deployment
pieces are shipped today versus planned in the M11 epic.

## Future option

Nothing here requires a single start command. If the per-terminal flow ever becomes tedious, a thin
wrapper (a script or a `make up`-style target that launches the processes) could be added later, but
the project deliberately keeps each process in its own terminal for now so logs stay visible and any
one stream can be restarted independently.
