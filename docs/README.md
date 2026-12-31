# DokTok NG — Documentation Hub

The complete map of human-readable documentation and formal specifications. New here? Start with the [README](../README.md) for a plain-English overview.

- **User manuals & how-tos** help you use a feature day to day.
- **Architecture overviews & deep dives** explain how a feature is built and why (with links to ADRs).
- **OpenSpec specifications** are the formal, machine-validated behavior contracts used in Spec-Driven Development (`SDD`).

## User manuals and how-tos

| Manual | What it helps you do |
| --- | --- |
| [documents-and-search.md](manuals/documents-and-search.md) | Uploading, searching, filtering, viewing, selecting, bulk actions, notes and activity on documents |
| [tags-and-notes.md](manuals/tags-and-notes.md) | Manual tags with colors, filtering and the Tags workbench, plus document notes and editable fields |
| [chat-and-voice.md](manuals/chat-and-voice.md) | Text and voice chat in Simple and Advanced modes, pipelines, badges, narration, dictation, buckets & ratings |
| [memory-and-conversational-search.md](manuals/memory-and-conversational-search.md) | Long-term memory recall and management, plus building and refining queries conversationally |
| [knowledge-graph-duplicates-family.md](manuals/knowledge-graph-duplicates-family.md) | Exploring the Knowledge Graph, resolving duplicates (manual and auto-merge) and family hints |
| [favorites.md](manuals/favorites.md) | Favoriting single documents and chat buckets, managing them and syncing across devices |
| [users-and-model-stack.md](manuals/users-and-model-stack.md) | Admin → Users (roles, invites, tokens, guards) and Admin → Model Stack (per-purpose models, keys, no-egress) |
| [interface-simple-and-advanced-guide.md](manuals/interface-simple-and-advanced-guide.md) | How Simple and Advanced modes work across laptop and phone, Admin exception, badges, toasts, themes & PWA |

Related external-app & scanner how-tos: [Install web app on phone](operations/install-mobile-app.md) · [Native Android app README](../apps/mobile/README.md) · [Scanner drop folder setup](operations/drop-folder-scanner.md).

## High-level architectures and deep dives

Concise per-domain architecture overviews (written alongside the OpenSpec baseline) plus the existing deep-dive documents and offline interactive HTML guides:

| Document | Covers |
| --- | --- |
| [docs/architecture/system-topology-and-operations.md](architecture/system-topology-and-operations.md) | High-level system topology — containers, host systemd units, networking/TLS, backup & restore flows, worker & observability |
| [docs/architecture/ingestion-ocr-and-library.md](architecture/ingestion-ocr-and-library.md) | Ingestion, OCR, searchable PDFs, feature pipeline, hybrid retrieval & diacritic folding, tags |
| [docs/architecture/chat-memory-and-conversational-search.md](architecture/chat-memory-and-conversational-search.md) | Chat pipelines (Simple cascade & Advanced Quick/Deep/Agentic), memory, buckets & conversational query builder |
| [docs/architecture/knowledge-graph-duplicates-and-favorites.md](architecture/knowledge-graph-duplicates-and-favorites.md) | Entity & relation extraction, KG hygiene, duplicates/auto-merge, family hints and favorites stores |
| [docs/architecture/users-admin-and-model-stack.md](architecture/users-admin-and-model-stack.md) | Authentication, roles & principal scoping, user preferences sync, model catalog & tenant overrides |
| [docs/architecture/mcp-mobile-and-scanner.md](architecture/mcp-mobile-and-scanner.md) | Read-only MCP server, native mobile scanner vs PWA scanner, and LAN SMB ScanSnap drop folder |
| [docs/architecture/doktok-ng-architecture.md](architecture/doktok-ng-architecture.md) | Full foundational system architecture document (modules, layers, data model, APIs) |
| [docs/architecture/search-and-extraction.md](architecture/search-and-extraction.md) | Deep dive on information extraction, indexing, diacritic/umlaut folding and hybrid retrieval (+ interactive HTML) |
| [docs/architecture/chat-with-documents.md](architecture/chat-with-documents.md) | Deep dive on conversational chat, voice, memory and agent tools (+ interactive HTML and animated pipeline) |
| [docs/architecture/knowledge-graph-entities.md](architecture/knowledge-graph-entities.md) | Canonical entity model, lineage, merges and KAG reference (note: some UI route passages predate current UI — see KG manual) |
| [docs/architecture/document-processing-audit-2026-10.md](architecture/document-processing-audit-2026-10.md) | Consistency audit of the three state machines: ingestion job, document and feature ledger |

**Interactive & visual guides (self-contained HTML/SVG, open offline in a browser):**
- [Search & extraction interactive playground](architecture/search-and-extraction.html) · [Diacritics & umlauts SVG](architecture/diagrams/diacritics-and-umlauts.svg)
- [Chat with documents interactive guide](architecture/chat-with-documents.html) · [Simple chat pipeline animated steps](architecture/chat-pipelines-animated.html) · [Chat architecture SVG map](architecture/diagrams/chat-architecture-overview.svg)
- [Backup & recovery interactive guide](operations/backup-architecture.html)
- UI prototypes used during interactive design review: `docs/prototypes/` ([Overview](prototypes/overview-modes.html), [Documents](prototypes/documents-simple-advanced.html), [Chat](prototypes/chat-modes.html))

## Operations, deployment and DRP runbooks

| Runbook / note | Purpose |
| --- | --- |
| [running.md](operations/running.md) | Local development startup, volumes, reboots, model preflight, tenant & login walkthrough |
| [deploy-fresh-box-runbook.md](operations/deploy-fresh-box-runbook.md) | Step-by-step bootstrap of a fresh Linux server (note: Day-2 backup parts describe legacy pgBackRest — use backup-and-recovery.md for current strategy) |
| [backup-and-recovery.md](operations/backup-and-recovery.md) | DRP overview in plain language at the top + complete technical runbook for local 4h and daily Azure backups, drills and restores |
| [recovery-another-machine.md](operations/recovery-another-machine.md) | Cross-machine recovery HOWTO + new-host secrets checklist + Recovery Kit unpack + expired SAS handling |
| [backup-restore-consistency.md](operations/backup-restore-consistency.md) | Concept note on keeping database and file backups consistent |
| [security-runbook.md](operations/security-runbook.md) | Host hardening, exposure checklist, egress rules, secrets rotation and incident handling |
| [deployment-trigkey-n95.md](operations/deployment-trigkey-n95.md) | Small fanless CPU (N95) hybrid deployment runbook |
| [performance-and-ollama.md](operations/performance-and-ollama.md) | Ollama and OCR parallelism, CPU/memory budgets and tuning |
| [install-mobile-app.md](operations/install-mobile-app.md) | Install the web app standalone on Android/iPhone home screens, HTTPS certificate trust and Back behavior |
| [drop-folder-scanner.md](operations/drop-folder-scanner.md) | Set up the LAN SMB ScanSnap drop folder and scan profiles |
| [rag-eval.md](operations/rag-eval.md) | Retrieval/RAG evaluation harness |
| [testing.md](operations/testing.md) | Test architecture and gates (Python, UI, layout checks) |
| [documents-list-manual-matrix.md](operations/documents-list-manual-matrix.md) | Manual QA checklist for Documents list & thumbnails responsiveness/accessibility |

Additional references: [systemd units README](../deploy/systemd/README.md) · [Mobile app dev setup](../apps/mobile/README.md) · [Milestones history (M0–M10)](milestones/M0-M10.md) · [CHANGELOG](../CHANGELOG.md)

## OpenSpec specifications and SDD development

**Spec-Driven Development (SDD) is mandatory for features and behavior changes** — see [`AGENTS.md`](../AGENTS.md) and the [SDD with OpenSpec guide](development/sdd-with-openspec.md).

### SDD guides & tooling

| Resource | What it is |
| --- | --- |
| [sdd-with-openspec.md](development/sdd-with-openspec.md) | Full workflow: propose → review → apply → verify → archive-in-PR, strict format rules & copy-ready templates |
| [open-tickets-capability-map.md](development/open-tickets-capability-map.md) | Open GitHub issues and epics mapped to OpenSpec capabilities for future change proposals |
| [plugins-and-mcp-recommendations.md](development/plugins-and-mcp-recommendations.md) | What plugins/MCPs we need (none required for OpenSpec) vs useful optional MCPs with config snippets |
| [AGENTS.md](../AGENTS.md) | Root project and agent instructions (mandatory SDD, code/security/UI rules, verification commands) |
| [openspec/config.yaml](../openspec/config.yaml) | OpenSpec schema (`spec-driven`) and project context/rules |
| [openspec/changes/](../openspec/changes/) | Active in-flight change proposals (and `archive/` for completed ones) |

### Current capability specs (behavior source of truth)

| Capability slug | Specification file |
| --- | --- |
| `activity-and-audit` | [../openspec/specs/activity-and-audit/spec.md](../openspec/specs/activity-and-audit/spec.md) |
| `admin-and-model-stack` | [../openspec/specs/admin-and-model-stack/spec.md](../openspec/specs/admin-and-model-stack/spec.md) |
| `backup-disaster-recovery` | [../openspec/specs/backup-disaster-recovery/spec.md](../openspec/specs/backup-disaster-recovery/spec.md) |
| `chat-and-voice` | [../openspec/specs/chat-and-voice/spec.md](../openspec/specs/chat-and-voice/spec.md) |
| `conversational-search` | [../openspec/specs/conversational-search/spec.md](../openspec/specs/conversational-search/spec.md) |
| `deployment-and-observability` | [../openspec/specs/deployment-and-observability/spec.md](../openspec/specs/deployment-and-observability/spec.md) |
| `document-library-search` | [../openspec/specs/document-library-search/spec.md](../openspec/specs/document-library-search/spec.md) |
| `duplicates-and-family` | [../openspec/specs/duplicates-and-family/spec.md](../openspec/specs/duplicates-and-family/spec.md) |
| `favorites` | [../openspec/specs/favorites/spec.md](../openspec/specs/favorites/spec.md) |
| `ingestion-ocr` | [../openspec/specs/ingestion-ocr/spec.md](../openspec/specs/ingestion-ocr/spec.md) |
| `knowledge-graph` | [../openspec/specs/knowledge-graph/spec.md](../openspec/specs/knowledge-graph/spec.md) |
| `long-term-memory` | [../openspec/specs/long-term-memory/spec.md](../openspec/specs/long-term-memory/spec.md) |
| `mcp-and-scanner-integrations` | [../openspec/specs/mcp-and-scanner-integrations/spec.md](../openspec/specs/mcp-and-scanner-integrations/spec.md) |
| `tags-and-metadata` | [../openspec/specs/tags-and-metadata/spec.md](../openspec/specs/tags-and-metadata/spec.md) |
| `ui-shell-and-preferences` | [../openspec/specs/ui-shell-and-preferences/spec.md](../openspec/specs/ui-shell-and-preferences/spec.md) |
| `users-auth-rbac` | [../openspec/specs/users-auth-rbac/spec.md](../openspec/specs/users-auth-rbac/spec.md) |

Validate all specs and changes locally: `pnpm run spec:validate` (`openspec validate --all --strict`).

## ADR references and project governance

- [CONTRIBUTING.md](../CONTRIBUTING.md) — contribution rules
- [SECURITY.md](../SECURITY.md) — vulnerability reporting & security policy
- [docs/prompts/](prompts/) — original product brief context
- `docs/prototypes/` — saved HTML mockups from interactive UI reviews

## Architecture Decision Records (ADRs)

Accepted architectural decisions, numbered in order (`docs/adr/`). ADRs record why a decision was made at the time; where later work changes details, the OpenSpec specs and current manuals describe current behavior.

| ADR | Decision |
| --- | --- |
| [ADR-0001-modular-monolith-and-ports-adapters.md](adr/ADR-0001-modular-monolith-and-ports-adapters.md) | ADR-0001: Modular Monolith and Ports/Adapters |
| [ADR-0002-postgresql-pgvector-storage-spine.md](adr/ADR-0002-postgresql-pgvector-storage-spine.md) | ADR-0002: PostgreSQL + pgvector as the First Storage Spine |
| [ADR-0003-ollama-default-local-model-runtime.md](adr/ADR-0003-ollama-default-local-model-runtime.md) | ADR-0003: Ollama as the Default Local Model Runtime |
| [ADR-0004-folder-ingestion-with-db-job-state.md](adr/ADR-0004-folder-ingestion-with-db-job-state.md) | ADR-0004: Folder-Based Ingestion with Database Job State |
| [ADR-0005-hybrid-retrieval-first-search-milestone.md](adr/ADR-0005-hybrid-retrieval-first-search-milestone.md) | ADR-0005: Hybrid Retrieval from the First Search Milestone |
| [ADR-0006-local-first-no-egress-security.md](adr/ADR-0006-local-first-no-egress-security.md) | ADR-0006: Local-First and No-Egress-by-Default Security Posture |
| [ADR-0007-multi-tenancy-shared-db-tenant-id.md](adr/ADR-0007-multi-tenancy-shared-db-tenant-id.md) | ADR-0007: Multi-Tenancy via Shared Database with tenant_id |
| [ADR-0008-token-authentication.md](adr/ADR-0008-token-authentication.md) | ADR-0008: Token Authentication and Tenant Resolution |
| [ADR-0009-document-feature-reconciliation.md](adr/ADR-0009-document-feature-reconciliation.md) | ADR-0009: Document feature reconciliation (per-feature processing ledger) |
| [ADR-0010-paddleocr-default-ocr-engine.md](adr/ADR-0010-paddleocr-default-ocr-engine.md) | ADR-0010: PaddleOCR as the default OCR engine |
| [ADR-0011-document-enrichment-and-structured-records.md](adr/ADR-0011-document-enrichment-and-structured-records.md) | ADR-0011: Document enrichment and structured records |
| [ADR-0012-referential-integrity-and-activation-ordering.md](adr/ADR-0012-referential-integrity-and-activation-ordering.md) | ADR-0012: Referential integrity via FK cascade + activation ordering |
| [ADR-0013-document-list-query-contract.md](adr/ADR-0013-document-list-query-contract.md) | ADR-0013: Document-list query contract (keyset cursor, multi-sort, token filtering) |
| [ADR-0014-runtime-ai-model-selection.md](adr/ADR-0014-runtime-ai-model-selection.md) | ADR-0014: Runtime AI model selection (per-purpose, with opt-in OpenAI) |
| [ADR-0015-staged-ingestion-pipeline.md](adr/ADR-0015-staged-ingestion-pipeline.md) | ADR-0015: Staged ingestion pipeline (intake as resumable ledger stages) |
| [ADR-0016-insights-embedding-visualization.md](adr/ADR-0016-insights-embedding-visualization.md) | ADR-0016: Insights tab and embedding-space visualization |
| [ADR-0017-unidentifiable-document-marker.md](adr/ADR-0017-unidentifiable-document-marker.md) | ADR-0017: Unidentifiable-document marker |
| [ADR-0018-conversational-document-chat.md](adr/ADR-0018-conversational-document-chat.md) | ADR-0018: Conversational document chat (multi-turn RAG) |
| [ADR-0019-office-documents-via-local-gotenberg.md](adr/ADR-0019-office-documents-via-local-gotenberg.md) | ADR-0019: Office documents via a local Gotenberg normalizer |
| [ADR-0020-hybrid-deployment-topology.md](adr/ADR-0020-hybrid-deployment-topology.md) | ADR-0020: Hybrid deployment topology for limited production (local OCR + embeddings, remote OpenAI enrichment + chat) |
| [ADR-0021-pluggable-ocr-engines-and-device-aware-recommendation.md](adr/ADR-0021-pluggable-ocr-engines-and-device-aware-recommendation.md) | ADR-0021: Pluggable OCR engines and device-aware recommendation |
| [ADR-0022-agentic-chat-with-tools.md](adr/ADR-0022-agentic-chat-with-tools.md) | ADR-0022: Agentic chat with tool-calling (LangGraph orchestration) |
| [ADR-0023-pluggable-ner-and-relation-backends.md](adr/ADR-0023-pluggable-ner-and-relation-backends.md) | ADR-0023: Pluggable NER and relation backends |
| [ADR-0024-tenant-user-management-and-rbac.md](adr/ADR-0024-tenant-user-management-and-rbac.md) | ADR-0024: Tenant and user management with login, RBAC, and per-user state |
| [ADR-0025-platform-owner-tier.md](adr/ADR-0025-platform-owner-tier.md) | ADR-0025: Platform-owner tier for deployment-spanning surfaces |
| [ADR-0026-incremental-offsite-restic-transport.md](adr/ADR-0026-incremental-offsite-restic-transport.md) | ADR-0026: Incremental offsite backup via restic repos on Azure Blob |
| [ADR-0027-mem0-long-term-memory.md](adr/ADR-0027-mem0-long-term-memory.md) | ADR-0027: Long-term chat memory on Mem0 OSS with PostgreSQL/pgvector storage |
