# DokTok NG

[![CI](https://github.com/lucianhanga/doktok-ng/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![React 18 · TypeScript](https://img.shields.io/badge/React_18-TypeScript-61DAFB?logo=react&logoColor=black)](apps/ui/package.json)
[![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi&logoColor=white)](apps/backend/pyproject.toml)
[![PostgreSQL 17 · pgvector](https://img.shields.io/badge/PostgreSQL_17-pgvector-336791?logo=postgresql&logoColor=white)](docs/adr/ADR-0002-postgresql-pgvector-storage-spine.md)
[![Pydantic AI · Mem0](https://img.shields.io/badge/Pydantic_AI-Mem0-7C3AED)](docs/architecture/chat-with-documents.md)
[![Docker Compose](https://img.shields.io/badge/Docker_Compose-Self--hosted-2496ED?logo=docker&logoColor=white)](docker-compose.prod.yml)
[![License: PolyForm NC](https://img.shields.io/badge/License-PolyForm_NC_1.0.0-2563EB)](LICENSE)

Local-first, self-hosted **document intelligence and conversational search over your own files**.
Ingests PDFs, scans, images and Office files, OCRs and enriches them into PostgreSQL + pgvector and a
knowledge graph, and lets you search and chat — **by text or voice (German, English, Romanian)** —
with cited answers. Closer to *Paperless-ngx + local RAG/KAG + voice + read-only MCP* than to a
general-purpose AI assistant.

Local-first by default: Ollama models locally, `no_egress` on unless explicitly relaxed, tenant-scoped
everywhere. Modular monolith with ports & adapters (hexagonal architecture, import-linter enforced),
inspired by [personal-ai](https://github.com/lucianhanga/personal-ai).

## What it does

| Area | What's in the code | Deep dive |
| --- | --- | --- |
| **Ingestion & OCR** | Folder & drag-and-drop upload (40 MB/file default), staged ledger with crash recovery and source preservation, PaddleOCR / RapidOCR / `glm-ocr`, Office → PDF via local Gotenberg, versioned re-derivable features | [ADR-0015](docs/adr/ADR-0015-staged-ingestion-pipeline.md) · [OCR ADR-0021](docs/adr/ADR-0021-pluggable-ocr-engines-and-device-aware-recommendation.md) · [Gotenberg ADR-0019](docs/adr/ADR-0019-office-documents-via-local-gotenberg.md) |
| **Search & library** | Hybrid vector + Postgres FTS (RRF k=60) + local reranker; diacritic/umlaut-insensitive body & title FTS and fuzzy entity search; keyset-paginated list with search, token/category/tag/status filters, bulk selection & reprocess, List/Thumbnails views | [Search & extraction](docs/architecture/search-and-extraction.md) · [Interactive HTML](docs/architecture/search-and-extraction.html) · [ADR-0005](docs/adr/ADR-0005-hybrid-retrieval-first-search-milestone.md) · [Query ADR-0013](docs/adr/ADR-0013-document-list-query-contract.md) |
| **Chat & voice** | **Simple auto-cascade** (`agent_mode="auto"`: 7-stage escalation with collapsed step ladder + outline source badges, R2 Document Bucket & Favorites) plus **Advanced** levels — **Quick** (multilingual DE/EN/RO plan), **Deep** (RAG + KAG + reranker + CRAG-lite), **Agentic** (Pydantic AI tools, budgets, web when egress allows, quote-grounded judge); exact SQL count/list/first-last/group shortcuts; **Chrome Web Speech dictation** with Simple voice flag picker & typed language auto-detect in EN/DE/RO + read-aloud | [Chat guide](docs/architecture/chat-with-documents.md) · [Simple animated steps](docs/architecture/chat-pipelines-animated.html) · [Interactive HTML](docs/architecture/chat-with-documents.html) · [ADR-0022](docs/adr/ADR-0022-agentic-chat-with-tools.md) |
| **Memory** | **Mem0 OSS** on PostgreSQL (no SQLite/Qdrant sidecars): separate recall vs learn toggles, `"Remember this:"` commands, version history, per-answer `Memory used` chips, user-scoped management | [ADR-0027](docs/adr/ADR-0027-mem0-long-term-memory.md) |
| **Knowledge graph** | Clean PERSON identities, OCR-aware cascade, **Duplicates inbox** (batch Unite, custom names, lineage-backed Undo), **Canvas / Flow** views, A→B Trace path, Full screen & New window, KAG linking into chat | [KG entities & UI](docs/architecture/knowledge-graph-entities.md) |
| **Interfaces** | Web UI (Overview, Documents, Insights, Chat, Activity, Settings, Admin), **Android app** (Expo), **read-only MCP** stdio server (`search_documents`, `list_documents`, `aggregate_records`) | [Mobile README](apps/mobile/README.md) · [MCP server](apps/mcp/doktok_mcp/server.py) |
| **Tenancy, security & DR** | Tenant isolation (`tenant_id` + per-tenant folders), viewer/editor/admin RBAC, opt-in JWT login, host console tier, local 4h restic backups + daily Azure versioned object/encrypted DB backups, DRP drills | [RBAC ADR-0024](docs/adr/ADR-0024-tenant-user-management-and-rbac.md) · [DRP overview](docs/operations/drp-overview.md) · [DRP runbook](docs/operations/backup-and-recovery.md) · [Interactive backup guide](docs/operations/backup-architecture.html) · [ADR-0026](docs/adr/ADR-0026-incremental-offsite-restic-transport.md) |

## Technology stack

| Layer | Stack | Reference |
| --- | --- | --- |
| **Backend** | Python 3.12 · FastAPI · `uv` workspace · Pydantic v2 · `uvicorn` | [Architecture doc](docs/architecture/doktok-ng-architecture.md) · [pyproject.toml](pyproject.toml) |
| **Frontend** | React 18 · TypeScript · Vite · Caddy (SPA hosting + API proxy) | [apps/ui/package.json](apps/ui/package.json) · [Caddyfile](apps/ui/Caddyfile) |
| **Storage & retrieval** | PostgreSQL 17 + pgvector (migrations in SQL) · local filesystem tree | [ADR-0002](docs/adr/ADR-0002-postgresql-pgvector-storage-spine.md) · [migrations](storage/postgres/migrations/) |
| **Local models** | Ollama: default chat `qwen3.6:27b`, embedding `qwen3-embedding:0.6b` (1024-dim) · local Qwen3 reranker · GLiNER / GLiNER-Relex | [ADR-0003](docs/adr/ADR-0003-ollama-default-local-model-runtime.md) · [Runtime models ADR-0014](docs/adr/ADR-0014-runtime-ai-model-selection.md) · [NER/relations ADR-0023](docs/adr/ADR-0023-pluggable-ner-and-relation-backends.md) |
| **AI frameworks** | Pydantic AI (agent loop) · Mem0 OSS (memory) · Chrome Web Speech API (STT + TTS) | [Chat guide](docs/architecture/chat-with-documents.md) · [ADR-0027](docs/adr/ADR-0027-mem0-long-term-memory.md) |
| **Tooling & CI** | Ruff · mypy · pytest · import-linter · Vitest · pnpm workspaces · GitHub Actions | [Testing doc](docs/operations/testing.md) · [Makefile](Makefile) · [CI workflow](.github/workflows/ci.yml) |

Models are selectable **per purpose and per tenant** at runtime under **Settings → Model stack**
(local Ollama or opt-in OpenAI with a write-only per-tenant API key, reasoning density, live apply,
and tenant `no_egress` control). Embedding dimension is fixed to the configured embedding model and
shown read-only. Heavy runtimes (PaddleOCR, RapidOCR/OpenVINO, local reranker, GLiNER engine, libpostal,
projection) install via Make extras (`make ocr-paddle`, `make ocr-rapid`, `make reranker-models`,
`make ner-models`) and are **pruned by `uv sync`** — re-run the target after a full sync. Tuning:
[performance-and-ollama.md](docs/operations/performance-and-ollama.md) · [ADR-0010](docs/adr/ADR-0010-paddleocr-default-ocr-engine.md).

## Quickstart (local development)

Prerequisites: [`uv`](https://docs.astral.sh/uv/), [`pnpm`](https://pnpm.io/), Docker,
`libmagic` (`brew install libmagic` / `apt-get install libmagic1`), and Ollama running locally
(`ollama serve`). `uv` provides Python 3.12.

```bash
cp .env.example .env       # includes DOKTOK_DEV_TOKEN=dev-token-dev (tenant "dev")
make setup                 # uv sync --all-packages + pnpm install
make db                    # Postgres 17 + pgvector (host :5433) + Gotenberg (:3000)

# Terminal 1 — FastAPI backend (http://localhost:8000; preflights models, or DOKTOK_SKIP_PREFLIGHT=1)
make run-backend
# Terminal 2 — ingestion & feature worker (auto-resumes backlog)
make run-worker
# Terminal 3 — UI dev server (http://localhost:5174, injects dev bearer token)
make run-ui

# Full quality gate (ruff, mypy, pytest, import-linter, JS typecheck/lint/vitest)
make check
```

- Drop files into `storage/files/dev/ingest/` or upload in **Documents**. Health check:
  `curl http://localhost:8000/health`; API calls use `Authorization: Bearer dev-token-dev`.
- All Make targets: `make help`. Extra providers/tests docs: [running.md](docs/operations/running.md)
  ([startup order](docs/operations/running.md#startup-order-after-a-reboot),
  [what persists vs restarts](docs/operations/running.md#what-persists-vs-what-you-restart),
  [model preflight](docs/operations/running.md#model-stack-preflight)).

## Self-hosted production (Docker Compose)

Stack services in [`docker-compose.prod.yml`](docker-compose.prod.yml): `db`, `gotenberg`, `ollama`,
`backend`, `worker`, `caddy` (entry point on `DOKTOK_HTTP_PORT`, default `80`, and `443`), and
`backup-runner`. On a fresh box:

```bash
cp .env.production.example .env.production && chmod 600 .env.production   # fill REQUIRED secrets
docker compose -f docker-compose.prod.yml --env-file .env.production up -d --build
```

Day-2 update from git on the server:

```bash
git pull --ff-only origin main
docker compose -f docker-compose.prod.yml --env-file .env.production build backend worker caddy
docker compose -f docker-compose.prod.yml --env-file .env.production up -d
```

- **Install on phone (standalone PWA):** [Android & iPhone install guide](docs/operations/install-mobile-app.md)
  (no browser bars, safe areas, in-app Back layers, self-signed vs trusted HTTPS requirements).
- **How-to runbooks:** [fresh-box deploy runbook](docs/operations/deploy-fresh-box-runbook.md) ·
  `make deploy-box` from a workstation ([deploy/deploy-to-box.sh](deploy/deploy-to-box.sh)) ·
  small-CPU hybrid setups ([N95 runbook](docs/operations/deployment-trigkey-n95.md) /
  [ADR-0020](docs/adr/ADR-0020-hybrid-deployment-topology.md)).
- **Scanner drop folder:** [LAN SMB drop folder (ScanSnap iX1600)](docs/operations/drop-folder-scanner.md).
- **Voice over LAN:** Chrome speech recognition needs `localhost` or HTTPS. Easiest zero-cert access to
  a prod box is an SSH tunnel (`ssh -N -L 18080:localhost:80 user@server` → `http://localhost:18080`),
  or enable Caddy `tls internal` — see
  [voice dictation notes](docs/operations/running.md#voice-dictation-in-chat-chrome-web-speech-api).

## Authentication & tenants (short version)

- Static `DOKTOK_TENANT_TOKENS` map (`{"token": "tenant_id"}`) works out of the box; DB-backed users
  and hashed revocable API tokens are managed in **Admin**.
- **Opt-in password login** via `DOKTOK_AUTH_JWT_SECRET` (or `DOKTOK_SECRETS_KEY`): scrypt passwords,
  rate-limited login, short-lived JWT kept in memory + `sessionStorage`, invitations and immediate
  deactivation. Local demo users: `make seed-dev`.
- Roles `viewer` < `editor` < `admin`; cross-tenant/console actions (provisioning, DRP, global AI
  settings) require the static **host console** credential ([ADR-0025](docs/adr/ADR-0025-platform-owner-tier.md)).
  Walkthrough: [tenant & user management](docs/operations/running.md#tenant-and-user-management-in-your-dev-environment).

## Repository map

```text
contracts/           Port protocols & Pydantic schemas (doktok-contracts)
core/                Domain logic: ingestion, features, chat, memory, KG, security, settings, DRP
apps/backend/        FastAPI HTTP surface (/api/v1) and routers
apps/ui/             React + Vite SPA (built into Caddy image)
apps/worker/         Folder ingestion & feature reconciler daemon
apps/mcp/            Read-only MCP stdio server (doktok-mcp)
apps/mobile/         Android app (Expo; installed separately, outside pnpm workspace)
providers/           Adapters: ollama, openai, paddleocr, rapidocr, gliner, reranker, projection
storage/postgres/    Postgres repositories, Database pool & SQL migrations
storage/filesystem/  Local filesystem adapter
retrieval/hybrid/    Vector + FTS hybrid retriever (RRF)
modalities/files/    File extraction, MIME detection, Gotenberg normalization
tools/               Reserved workspace packages (active tools in core/doktok_core/tools/)
deploy/              Compose Dockerfiles, backup/restore engine, systemd, Terraform, scripts
scripts/             CLI helpers (tenant admin, seeding, evals, doc generator)
docs/                Architecture, ADRs, operations runbooks, interactive guides
```

## Documentation & how-tos (inside links)

### How-tos & operations

| Document | What it covers |
| --- | --- |
| [install-mobile-app.md](docs/operations/install-mobile-app.md) | Install DokTok standalone on Android/iPhone home screen, HTTPS/certificate trust notes, in-app Back behavior |
| [running.md](docs/operations/running.md) | Local dev startup, Docker volumes, reboot persistence, model preflight, cron backups, login/tenant walkthrough, voice LAN/TLS notes |
| [deploy-fresh-box-runbook.md](docs/operations/deploy-fresh-box-runbook.md) | Bootstrap a new server from scratch: SSH, packages, `.env.production`, image build, pgBackRest stanza, verification |
| [deployment-trigkey-n95.md](docs/operations/deployment-trigkey-n95.md) | Small fanless CPU deployment and hybrid local/OpenAI model split |
| [drp-overview.md](docs/operations/drp-overview.md) · [recovery-another-machine.md](docs/operations/recovery-another-machine.md) | Plain-language overview of DRP and restore drills, plus a step-by-step cross-machine recovery HOWTO (recover prod Azure backups onto a Mac or fresh Linux box without touching live data) |
| [backup-and-recovery.md](docs/operations/backup-and-recovery.md) · [backup-restore-consistency.md](docs/operations/backup-restore-consistency.md) | Backup cadence: local 4h restic (`pg-restic` + `files`), daily Azure `objects/` AzCopy sync + `db/` encrypted archives, restore & isolated verification |
| [performance-and-ollama.md](docs/operations/performance-and-ollama.md) | Ollama parallelism, CPU/GPU hardware tuning and model memory budgets |
| [security-runbook.md](docs/operations/security-runbook.md) · [SECURITY.md](SECURITY.md) | Threat model, host hardening, secrets rotation, vulnerability reporting |
| [testing.md](docs/operations/testing.md) | Test architecture, Postgres test database, Python/UI/Chrome layout gates |
| [rag-eval.md](docs/operations/rag-eval.md) | Retrieval/RAG evaluation harness (`make rag-eval`) |
| [documents-list-manual-matrix.md](docs/operations/documents-list-manual-matrix.md) | Manual QA matrix for the Documents list & thumbnails rework |
| [CONTRIBUTING.md](CONTRIBUTING.md) · [Mobile README](apps/mobile/README.md) | Contribution rules and Android app setup/emulator/USB how-to |

### Architecture, technologies & ADRs

- **Overviews:** [doktok-ng-architecture.md](docs/architecture/doktok-ng-architecture.md) ·
  [document-processing-audit-2026-10.md](docs/architecture/document-processing-audit-2026-10.md) ·
  [milestones history (M0–M10)](docs/milestones/M0-M10.md) · [CHANGELOG.md](CHANGELOG.md)
- **Information extraction & search NLP:** [search-and-extraction.md](docs/architecture/search-and-extraction.md) ·
  [Interactive HTML guide](docs/architecture/search-and-extraction.html) (offline, animated diagrams + playground) ·
  [diacritics & umlauts SVG](docs/architecture/diagrams/diacritics-and-umlauts.svg)
- **Chat, voice & memory:** [chat-with-documents.md](docs/architecture/chat-with-documents.md) ·
  [Interactive HTML guide](docs/architecture/chat-with-documents.html) (offline, self-contained) ·
  [Simple animated steps & glossary](docs/architecture/chat-pipelines-animated.html) (offline) ·
  [SVG system map](docs/architecture/diagrams/chat-architecture-overview.svg) ·
  [ADR-0018](docs/adr/ADR-0018-conversational-document-chat.md) · [ADR-0022](docs/adr/ADR-0022-agentic-chat-with-tools.md) ·
  [ADR-0027 Mem0](docs/adr/ADR-0027-mem0-long-term-memory.md)
- **Foundations & storage:** [ADR-0001 hexagonal](docs/adr/ADR-0001-modular-monolith-and-ports-adapters.md) ·
  [ADR-0002 Postgres+pgvector](docs/adr/ADR-0002-postgresql-pgvector-storage-spine.md) ·
  [ADR-0007 multi-tenancy](docs/adr/ADR-0007-multi-tenancy-shared-db-tenant-id.md) ·
  [ADR-0009 feature reconciliation](docs/adr/ADR-0009-document-feature-reconciliation.md)
- **Ingestion, OCR & security:** [ADR-0006 no-egress](docs/adr/ADR-0006-local-first-no-egress-security.md) ·
  [ADR-0010 PaddleOCR](docs/adr/ADR-0010-paddleocr-default-ocr-engine.md) · [ADR-0021 pluggable OCR](docs/adr/ADR-0021-pluggable-ocr-engines-and-device-aware-recommendation.md) ·
  [ADR-0011 enrichment](docs/adr/ADR-0011-document-enrichment-and-structured-records.md) ·
  [ADR-0015 staged pipeline](docs/adr/ADR-0015-staged-ingestion-pipeline.md) ·
  [ADR-0017 unidentifiable](docs/adr/ADR-0017-unidentifiable-document-marker.md)
- **Knowledge graph & insights:** [ADR-0023 NER/relations](docs/adr/ADR-0023-pluggable-ner-and-relation-backends.md) ·
  [ADR-0016 embedding map](docs/adr/ADR-0016-insights-embedding-visualization.md) ·
  [knowledge-graph-entities.md](docs/architecture/knowledge-graph-entities.md)
- **Auth & DR:** [ADR-0008 token auth](docs/adr/ADR-0008-token-authentication.md) ·
  [ADR-0024 tenant RBAC](docs/adr/ADR-0024-tenant-user-management-and-rbac.md) ·
  [ADR-0025 platform owner](docs/adr/ADR-0025-platform-owner-tier.md) ·
  [ADR-0026 offsite restic](docs/adr/ADR-0026-incremental-offsite-restic-transport.md)

## License

**PolyForm Noncommercial License 1.0.0** ([LICENSE](LICENSE)): free for personal, research,
education, nonprofit and evaluation use. **Commercial use requires a separate license** —
contact **lucianhanga@gmx.net** (see [COMMERCIAL.md](COMMERCIAL.md)). Commits before 2026-06-26 were
MIT-licensed under those terms. This summary is convenience, not legal advice; [LICENSE](LICENSE) governs.
