# DokTok NG

[![CI](https://github.com/lucianhanga/doktok-ng/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)
[![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![React 18 · TypeScript](https://img.shields.io/badge/React_18-TypeScript-61DAFB?logo=react&logoColor=black)](apps/ui/package.json)
[![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688?logo=fastapi&logoColor=white)](apps/backend/pyproject.toml)
[![PostgreSQL 17 · pgvector](https://img.shields.io/badge/PostgreSQL_17-pgvector-336791?logo=postgresql&logoColor=white)](docs/adr/ADR-0002-postgresql-pgvector-storage-spine.md)
[![Docker Compose](https://img.shields.io/badge/Docker_Compose-Self--hosted-2496ED?logo=docker&logoColor=white)](docker-compose.prod.yml)
[![License: PolyForm NC](https://img.shields.io/badge/License-PolyForm_NC_1.0.0-2563EB)](LICENSE)

**DokTok NG is your own private document assistant.** You scan a paper page, drop in PDFs or photos, or
point a folder scanner at it — DokTok reads the text, pulls out dates, people, amounts and places, and
lets you **find any document instantly** or **just ask a question in your own words** (by typing or by
speaking in German, English or Romanian) and get an answer that points back to your actual documents.

It is **self-hosted and local-first**: by default everything runs on your own machine or home server
(local AI models, your own database), and your files are not sent to external AI services unless you
explicitly enable them. Think of it as *paperless-ngx + local RAG/knowledge graph + voice + personal
memory*, tailored for household, office or small-team document collections.

## How it works, in five everyday steps

1. **Put documents in** — drag & drop in the browser, drop files into the watched folder, scan straight
   from a ScanSnap into the LAN drop folder, or take multi-page photos with document-edge detection in the phone app.
2. **DokTok reads and files them** — OCR (with searchable PDF text layers), duplicate detection, titles &
   descriptions, categories, dates, entities (people, places, organizations), and a knowledge graph of relations.
3. **Find things your way** — type a word or name (umlaut/diacritic-insensitive, so *Führerschein* and *Fuhereschein*
   both match), use token suggestions, filters and tags, or build a complex condition in conversational search.
4. **Ask, listen, follow up** — chat with your documents (with a short simple mode or detailed advanced mode),
   hear answers read aloud in the question's language, rate answers and save useful document sets or single files as favorites.
5. **Keep it private and protected** — separate user accounts, roles and personal spaces for chats/memory/favorites,
   scheduled local backups, encrypted daily offsite backups, and automatic restore drills that prove recovery works.

## What it can do — manuals, architectures and specs

Every row links to the **user manual** (how to use it), the **architecture overview** (how it works under the
hood, in readable terms) and its **OpenSpec specification** (the formal behavior contract used in development).

| Capability | In plain terms | User manual / how-to | Architecture & behavior spec |
| --- | --- | --- | --- |
| **Interface, Overview & modes** | Clean spartan screens for laptop and phone, Simple vs Advanced modes, hairline progress bars and 5s Undo toasts | [Interface guide (Simple & Advanced)](docs/manuals/interface-simple-and-advanced-guide.md) | [UI spec](openspec/specs/ui-shell-and-preferences/spec.md) · [Main architecture](docs/architecture/doktok-ng-architecture.md) |
| **Ingestion & OCR** | Uploads, watched folders, OCR engines, Office→PDF conversion, searchable PDF text layers, staged pipeline & reprocessing | [Documents & search manual](docs/manuals/documents-and-search.md) | [Ingestion & library architecture](docs/architecture/ingestion-ocr-and-library.md) · [Ingestion spec](openspec/specs/ingestion-ocr/spec.md) |
| **Documents list & search** | List or thumbnail tiles, instant token autocomplete, filter overlay, sorting, tags & status badges, selection & bulk actions, notes | [Documents & search manual](docs/manuals/documents-and-search.md) | [Search & extraction](docs/architecture/search-and-extraction.md) · [Interactive guide](docs/architecture/search-and-extraction.html) · [Search spec](openspec/specs/document-library-search/spec.md) |
| **Tags & metadata** | Manual tags with colors shown as badges and used as filters, notes, editable Location and Document Date | [Tags & notes manual](docs/manuals/tags-and-notes.md) | [Library architecture](docs/architecture/ingestion-ocr-and-library.md) · [Tags spec](openspec/specs/tags-and-metadata/spec.md) |
| **Chat & voice** | Ask by text or microphone (EN/DE/RO); Simple mode auto-escalates from fast memory/retrieval to deep/agentic; narration & stop/replay, citations & buckets | [Chat & voice manual](docs/manuals/chat-and-voice.md) | [Chat architecture & glossary](docs/architecture/chat-memory-and-conversational-search.md) · [Deep dive](docs/architecture/chat-with-documents.md) · [Animated steps](docs/architecture/chat-pipelines-animated.html) · [Chat spec](openspec/specs/chat-and-voice/spec.md) |
| **Conversational search** | Talk or type your filter idea, let the LLM build a visual query, refine it step by step, remove pieces you don't want | [Memory & conversational search](docs/manuals/memory-and-conversational-search.md) | [Query & chat architecture](docs/architecture/chat-memory-and-conversational-search.md) · [Conversational search spec](openspec/specs/conversational-search/spec.md) |
| **Long-term memory** | Personal memory recall from past answers and explicit saves, scope per user, view and purge memory safely | [Memory & conversational search](docs/manuals/memory-and-conversational-search.md) | [Chat & memory architecture](docs/architecture/chat-memory-and-conversational-search.md) · [ADR-0027](docs/adr/ADR-0027-mem0-long-term-memory.md) · [Memory spec](openspec/specs/long-term-memory/spec.md) |
| **Knowledge graph** | People, organizations and places connected by relations, clean entity identities, explore structure instead of noise | [Knowledge graph, duplicates & family](docs/manuals/knowledge-graph-duplicates-family.md) | [KG & favorites architecture](docs/architecture/knowledge-graph-duplicates-and-favorites.md) · [KG deep dive](docs/architecture/knowledge-graph-entities.md) · [KG spec](openspec/specs/knowledge-graph/spec.md) |
| **Duplicates & family hints** | Duplicates inbox with auto-merge rules & progress, merge & undo; family hints matched against your named family members | [Knowledge graph, duplicates & family](docs/manuals/knowledge-graph-duplicates-family.md) | [KG & favorites architecture](docs/architecture/knowledge-graph-duplicates-and-favorites.md) · [Duplicates & family spec](openspec/specs/duplicates-and-family/spec.md) |
| **Favorites** | Star single documents from anywhere and find them in Favorites, plus named chat answer buckets you can edit | [Favorites manual](docs/manuals/favorites.md) | [KG & favorites architecture](docs/architecture/knowledge-graph-duplicates-and-favorites.md) · [Favorites spec](openspec/specs/favorites/spec.md) |
| **Activity & audit** | Document timelines (ingestion, views, changes), per-user history, admin audit trail and tamper-evident backup history | [Documents & search manual](docs/manuals/documents-and-search.md) | [System & operations architecture](docs/architecture/system-topology-and-operations.md) · [Activity spec](openspec/specs/activity-and-audit/spec.md) |
| **Users, roles & API tokens** | Password logins, roles (`viewer`/`editor`/`admin`), invites, per-user data isolation, scoped API tokens, history & sessions per user | [Users & model stack manual](docs/manuals/users-and-model-stack.md) | [Users & Admin architecture](docs/architecture/users-admin-and-model-stack.md) · [Auth spec](openspec/specs/users-auth-rbac/spec.md) |
| **Admin & Model Stack** | One unified Admin area (Users, DRP, Model Stack — no Simple/Advanced split): choose per-purpose models, context sizes, keys and no-egress policy | [Users & model stack manual](docs/manuals/users-and-model-stack.md) | [Users & Admin architecture](docs/architecture/users-admin-and-model-stack.md) · [Admin/Model Stack spec](openspec/specs/admin-and-model-stack/spec.md) |
| **Backup, DRP & drills** | Local backups every 4h, encrypted daily Azure backups with versioning and Recovery Kit, isolated restore drills & cross-machine recovery | [Plain DRP overview + technical runbook](docs/operations/backup-and-recovery.md) · [Recover on another machine HOWTO](docs/operations/recovery-another-machine.md) | [System & operations architecture](docs/architecture/system-topology-and-operations.md) · [Interactive backup guide](docs/operations/backup-architecture.html) · [DRP spec](openspec/specs/backup-disaster-recovery/spec.md) |
| **MCP, phone app & scanner** | Read-only MCP server for external AI clients, standalone web app on phone home screen, Android Expo app, ScanSnap LAN SMB drop folder | [Scanner drop folder](docs/operations/drop-folder-scanner.md) · [Install mobile app](docs/operations/install-mobile-app.md) | [MCP, mobile & scanner architecture](docs/architecture/mcp-mobile-and-scanner.md) · [MCP & scanner spec](openspec/specs/mcp-and-scanner-integrations/spec.md) |

### Deep-dive architecture pages & interactive guides (existing)

- **Foundations:** [System architecture](docs/architecture/doktok-ng-architecture.md) · [Document processing audit](docs/architecture/document-processing-audit-2026-10.md) · [High-level system & topology overview](docs/architecture/system-topology-and-operations.md) · [MCP, mobile & scanner overview](docs/architecture/mcp-mobile-and-scanner.md)
- **Search & NLP (diacritics, umlauts, FTS + vector + RRF):** [search-and-extraction.md](docs/architecture/search-and-extraction.md) · [Interactive HTML playground](docs/architecture/search-and-extraction.html) · [Diacritics SVG](docs/architecture/diagrams/diacritics-and-umlauts.svg)
- **Chat pipelines, steps & voice:** [chat-with-documents.md](docs/architecture/chat-with-documents.md) · [Interactive HTML](docs/architecture/chat-with-documents.html) · [Simple animated pipeline](docs/architecture/chat-pipelines-animated.html) · [SVG system map](docs/architecture/diagrams/chat-architecture-overview.svg)
- **Knowledge graph entities & merging:** [knowledge-graph-entities.md](docs/architecture/knowledge-graph-entities.md)
- **All Architecture Decision Records (ADRs 0001–0027):** listed with titles in the [Documentation Hub](docs/README.md#architecture-decision-records-adrs)

## Spec-Driven Development (SDD) — how we build features from now on

DokTok NG uses **[OpenSpec](https://github.com/Fission-AI/OpenSpec)** for Spec-Driven Development.
Before implementing a feature or changing system behavior, we write a **change proposal with delta specs
and tasks**, validate it, then implement and archive its specs into `openspec/specs/` in the same PR.

- **What the system does today (formal specs):** `openspec/specs/<capability>/spec.md` (16 capabilities,
  all passing `openspec validate --strict`).
- **How to propose, implement & archive:** [SDD with OpenSpec guide](docs/development/sdd-with-openspec.md)
  — includes copy-ready strict templates and slash skills.
- **For Kimi Code:** official OpenSpec skills live in `.agents/skills/` (auto-discovered) — start a feature
  with `/skill:openspec-propose`, implement with `/skill:openspec-apply-change`, and sync/archive with
  `/skill:openspec-archive-change`. Rules are also written in root [`AGENTS.md`](AGENTS.md).
- **Open backlog mapped to capabilities:** [Open GitHub tickets → capability map](docs/development/open-tickets-capability-map.md)
  (tracked on GitHub Project #16; issues are linked in proposals and PRs with `Closes #n`).
- **Plugins & MCP recommendations:** [what we need vs don't need](docs/development/plugins-and-mcp-recommendations.md)
  (no extra plugin needed for OpenSpec; optional Playwright, GitHub or Context7 MCPs explained).
- **Validate specs locally:** `pnpm run spec:validate` (`openspec validate --all --strict`). CI also runs
  the `OpenSpec specs` job on every pull request.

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
- All Make targets: `make help`. Full details: [running.md](docs/operations/running.md) ·
  [testing.md](docs/operations/testing.md).

## Self-hosted production (Docker Compose)

Services in [`docker-compose.prod.yml`](docker-compose.prod.yml): database (`db`), local model server
(`ollama`), document conversion (`gotenberg`), API (`backend`), ingestion worker (`worker`), web UI and
reverse proxy (`caddy`), plus optional backup tools and scanner drop folder services.

Fresh server install: follow the step-by-step [fresh-box deployment runbook](docs/operations/deploy-fresh-box-runbook.md)
(secrets in `.env` on current cutover hosts — see [systemd & backup README](deploy/systemd/README.md) for
host-side backup secrets in `/etc/doktok/backup.env`).

Day-2 update on the server (pull and rebuild only what changed):

```bash
git pull --ff-only origin main
# Frontend-only changes:
docker compose -f docker-compose.prod.yml up -d --no-deps --build caddy
# Backend/UI changes together:
docker compose -f docker-compose.prod.yml up -d --no-deps --build backend caddy
```

## Authentication & tenants (short version)

- **Users & passwords:** database-backed users with scrypt-hashed passwords and JWT sessions
  (`DOKTOK_AUTH_JWT_SECRET` or `DOKTOK_SECRETS_KEY`), invites, immediate deactivation, admin role guards.
  Roles `viewer` < `editor` < `admin`; platform/DRP operator powers are separate ([ADR-0024](docs/adr/ADR-0024-tenant-user-management-and-rbac.md), [ADR-0025](docs/adr/ADR-0025-platform-owner-tier.md)).
- **Tokens:** static `DOKTOK_TENANT_TOKENS` JSON map (`{"token": "tenant_id"}`) for simple deployments/scripts,
  plus hashed, scoped, revocable API tokens managed in **Admin → Users**. Local demo users: `make seed-dev`.

## Repository map

```text
contracts/           Port protocols & Pydantic schemas (doktok-contracts)
core/                Domain logic: ingestion, features, chat, memory, KG, security, settings, DRP
apps/backend/        FastAPI HTTP surface (/api/v1) and routers
apps/ui/             React + TypeScript + Vite SPA (built into Caddy image)
apps/worker/         Folder ingestion & feature reconciler daemon
apps/mcp/            Read-only MCP stdio server (doktok-mcp)
apps/mobile/         Android app (Expo React Native; outside pnpm workspace)
providers/           Adapters: ollama, openai, paddleocr, rapidocr, gliner, reranker, projection
storage/postgres/    Postgres repositories, Database pool & SQL migrations
storage/filesystem/  Local filesystem adapter
retrieval/hybrid/    Vector + FTS hybrid retriever (RRF)
modalities/files/    File extraction, MIME detection, Gotenberg normalization
tools/               Tool packages (active built-in/MCP tools in tools/ and core/doktok_core/tools/)
deploy/              Compose Dockerfiles, backup/restore/drill engine, systemd units, scripts
openspec/            OpenSpec specs (behavior source of truth) and change proposals
.agents/skills/      OpenSpec skills for Kimi Code (auto-discovered project skills)
docs/                Manuals, architecture overviews, runbooks, ADRs and documentation hub
scripts/             CLI helpers (tenant admin, seeding, evals, secret scan check)
```

## Documentation hub & all manuals

**Start at the [Documentation Hub](docs/README.md)** — the complete, organized index of:

- **User manuals & how-tos:** [docs/manuals/](docs/manuals/) (documents & search, tags & notes, chat & voice,
  memory & conversational search, knowledge graph & family, favorites, users & model stack, interface guide),
  plus [mobile/PWA install](docs/operations/install-mobile-app.md), [Android native app](apps/mobile/README.md),
  and [scanner drop folder](docs/operations/drop-folder-scanner.md).
- **Architectures:** `docs/architecture/` overviews (linked in the table above) and [all ADRs](docs/README.md#architecture-decision-records-adrs).
- **Operations & DRP runbooks:** [running.md](docs/operations/running.md) (local dev), [deploy-fresh-box-runbook.md](docs/operations/deploy-fresh-box-runbook.md) (new server),
  [backup-and-recovery.md](docs/operations/backup-and-recovery.md) (plain overview + full backup/restore/drill runbook),
  [recovery-another-machine.md](docs/operations/recovery-another-machine.md) (recover onto a different machine),
  [security-runbook.md](docs/operations/security-runbook.md) · [SECURITY.md](SECURITY.md),
  [deployment-trigkey-n95.md](docs/operations/deployment-trigkey-n95.md) (small fanless CPU),
  [performance-and-ollama.md](docs/operations/performance-and-ollama.md), [rag-eval.md](docs/operations/rag-eval.md).
- **Contributing & history:** [CONTRIBUTING.md](CONTRIBUTING.md) · [testing.md](docs/operations/testing.md) ·
  [CHANGELOG.md](CHANGELOG.md) · [milestones history (M0–M10)](docs/milestones/M0-M10.md) · [Prompt brief](docs/prompts/README.md)

## Technology stack

| Layer | Stack |
| --- | --- |
| Backend & workers | Python 3.12 · FastAPI · `uv` workspace · Pydantic v2 |
| Frontend | React 18 · TypeScript · Vite · Caddy (SPA hosting + API proxy) |
| Storage & retrieval | PostgreSQL 17 + pgvector · filesystem document store · hybrid vector + full-text search (RRF) + local reranker |
| Local & external AI | Ollama (local chat & embeddings) · GLiNER / GLiNER-Relex (local NER/relations) · RapidOCR / PaddleOCR · Gotenberg (Office→PDF) · opt-in OpenAI models · Pydantic AI · Mem0 |
| Voice & browser | Chrome Web Speech API (dictation STT + read-aloud TTS) · PWA manifest & service worker |
| Backup & DR | restic (local encrypted repos) · Azure Blob Storage (versioned objects + AES-256 encrypted DB archives) · systemd timers/path units |
| Tooling & CI | Ruff · mypy · pytest · import-linter · Vitest · Playwright checks · pnpm workspaces · OpenSpec · GitHub Actions |

Model selection is per purpose and per tenant under **Admin → Model Stack** (no Simple/Advanced split).
See [Model Stack manual](docs/manuals/users-and-model-stack.md) and [ADR-0014](docs/adr/ADR-0014-runtime-ai-model-selection.md).
Heavy local runtimes install via Make extras (`make ocr-paddle`, `make ocr-rapid`, `make reranker-models`,
`make ner-models`) and are pruned by `uv sync` — re-run the target after a full sync. Tuning:
[performance-and-ollama.md](docs/operations/performance-and-ollama.md).

## License

**PolyForm Noncommercial License 1.0.0** ([LICENSE](LICENSE)): free for personal, research,
education, nonprofit and evaluation use. **Commercial use requires a separate license** —
contact **lucianhanga@gmx.net** (see [COMMERCIAL.md](COMMERCIAL.md)). Commits before 2026-06-26 were
MIT-licensed under those terms. This summary is convenience, not legal advice; [LICENSE](LICENSE) governs.
