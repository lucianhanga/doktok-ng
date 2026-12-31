# Open GitHub tickets mapped to OpenSpec capabilities

This is the bridge between **GitHub Issues / Roadmap Project #16** and **OpenSpec**.

- Open issues at snapshot **2026-12-31** (30 open issues). Regenerate the raw list anytime with:
  `gh issue list --repo lucianhanga/doktok-ng --state open --limit 1000 --json number,title,labels`.
- `openspec/specs/` describes **implemented behavior on main** — open tickets are **proposed changes** and
  intentionally do **not** live as requirements in main specs until implemented.
- `openspec/changes/` is for **reviewed, concrete change proposals**. We do **not** pre-fill `openspec/changes/`
  with 30 unreviewed backlog folders, because an agent picking up work could mistake an unapproved backlog
  idea for an approved change. Instead, turn a ticket into a change with `/skill:openspec-propose` when you
  actually schedule it (see `docs/development/sdd-with-openspec.md`).
- When an OpenSpec change is merged and archived, close its linked GitHub issue (`Closes #n`) and mark its
  item **Done** on Project #16. Keep partially-implemented issues open with a comment linking the OpenSpec
  change name for what remains.

## Open epics / umbrella trackers

Epics (by `epic` label or `Epic` in title) are tracking containers — **split them into concrete child tickets**
before writing an OpenSpec change, so each change has one coherent scope and testable delta specs:

- **#19** — [M8] Read-only MCP server (EPIC)
- **#20** — [M9] Advanced document tools (EPIC)
- **#21** — [M10] External integrations (EPIC)
- **#769** — EPIC: Mobile client (React Native, Android first) - spartan UI, camera ingest, iterative MVP
- **#848** — Epic: UI rework — installable Chrome app + responsive design
- **#1032** — Epic: Tab-by-tab UI/UX optimization for laptop Chrome and phone Chrome (spartan, minimal Simple)
- **#1103** — Epic: Tags — main menu entry and user-driven tags management
- **#1195** — Epic: Deep code review remediation (2026-12-28 audit)

## Open issues → target OpenSpec capability

The capability column is the **recommended home spec** for that ticket's behavior delta (a change touching
two capabilities may list both — just ensure every modified capability has a delta spec file).

| Issue | Title | Labels | Target capability slug | Notes on scope / SDD handling |
| --- | --- | --- | --- | --- |
| [#19](https://github.com/lucianhanga/doktok-ng/issues/19) | [M8] Read-only MCP server (EPIC) | `task`, `security`, `mcp`, `epic`, `milestone-m8` | `mcp-and-scanner-integrations` | Epic — read-only MCP server follow-ups |
| [#20](https://github.com/lucianhanga/doktok-ng/issues/20) | [M9] Advanced document tools (EPIC) | `task`, `rag`, `epic`, `milestone-m9` | `mcp-and-scanner-integrations` | Epic — advanced document tools (tools surface) |
| [#21](https://github.com/lucianhanga/doktok-ng/issues/21) | [M10] External integrations (EPIC) | `documentation`, `task`, `mcp`, `epic`, `milestone-m10` | `mcp-and-scanner-integrations` | Epic — external integrations |
| [#286](https://github.com/lucianhanga/doktok-ng/issues/286) | Page rotation + Enhanced re-OCR (detect/correct 90/180/270, quality re-OCR profile) | — | `ingestion-ocr` | Auto-detect rotation + enhanced re-OCR profile (manual rotation exists; verify scope of delta) |
| [#445](https://github.com/lucianhanga/doktok-ng/issues/445) | Improve the multi-agent chat graph (ADR-0022 "multi" mode) | — | `chat-and-voice` | Multi-agent chat graph "multi" mode (ADR-0022) |
| [#464](https://github.com/lucianhanga/doktok-ng/issues/464) | feat(memory): mature long-term memory — type taxonomy, acquisition paths, and full CRUD | `enhancement`, `contracts`, `backend`, `ui`, `storage` | `long-term-memory` | Memory type taxonomy, acquisition paths and full CRUD maturity |
| [#473](https://github.com/lucianhanga/doktok-ng/issues/473) | feat(ocr): layout-aware OCR + vision-LLM review pass to fix tables/columns/line-splits | `enhancement`, `ui`, `worker`, `provider` | `ingestion-ocr` | Layout-aware OCR and vision-LLM review pass for tables/columns |
| [#502](https://github.com/lucianhanga/doktok-ng/issues/502) | [backlog] Multimodal chat attachments (images + vision, audio/voice + STT, documents + ingest) - personalAI parity Tier 3 | `enhancement` | `chat-and-voice` | Multimodal chat attachments (image/vision, audio STT, file ingest) |
| [#551](https://github.com/lucianhanga/doktok-ng/issues/551) | feat(tags): [FUTURE/backlog] suggestion-only auto-tagging assist (embedding kNN + rules) | `enhancement`, `backend` | `tags-and-metadata` | Suggestion-only auto-tagging assist (embedding kNN + rules; backlog) |
| [#769](https://github.com/lucianhanga/doktok-ng/issues/769) | EPIC: Mobile client (React Native, Android first) - spartan UI, camera ingest, iterative MVP | — | `mcp-and-scanner-integrations` | Mobile client Epic (Android-first; consider new capability `mobile-client` for mobile-specific changes) |
| [#780](https://github.com/lucianhanga/doktok-ng/issues/780) | feat(mobile): M5.2 - iOS pass (VisionKit scanner, theme check, builds) | — | `mcp-and-scanner-integrations` | Mobile iOS pass (VisionKit scanner, theme, builds; future `mobile-client` or `ios-client` capability) |
| [#781](https://github.com/lucianhanga/doktok-ng/issues/781) | feat(mobile): M5.3 - Build + release pipeline (EAS, internal testing) | — | `mcp-and-scanner-integrations` | Mobile build & release pipeline (EAS/internal testing; tooling/release tasks may use skip_specs) |
| [#839](https://github.com/lucianhanga/doktok-ng/issues/839) | Security: worker robustness batch (audit v2 D-02..D-05) | `bug` | `deployment-and-observability` | Security audit follow-up: worker robustness items (bug/behavior fixes) |
| [#840](https://github.com/lucianhanga/doktok-ng/issues/840) | Security: supply-chain hardening batch (audit v2 F-2..F-4, F-7) | `task` | `deployment-and-observability` | Supply-chain hardening batch (CI/build config — many parts skip_specs, dependency behavior where applicable) |
| [#841](https://github.com/lucianhanga/doktok-ng/issues/841) | Security hardening backlog (audit v2 lows: host secret hygiene, mobile, API nits) | `task` | `users-auth-rbac` | Security hardening backlog (host secret hygiene, mobile, API nits — scope into concrete fixes first) |
| [#848](https://github.com/lucianhanga/doktok-ng/issues/848) | Epic: UI rework — installable Chrome app + responsive design | — | `ui-shell-and-preferences` | Manifest/icons/SW shipped; remaining: header `beforeinstallprompt` Install button and some KG/tablet responsive items (note: #848 groups under `ui-shell-and-preferences` + `knowledge-graph` deltas) |
| [#880](https://github.com/lucianhanga/doktok-ng/issues/880) | chore(deps): upgrade all workspace packages, rebuild, and test | `task` | `deployment-and-observability` | Dependency upgrades + rebuild + tests (pure version bumps with no behavior change -> skip_specs: true) |
| [#1032](https://github.com/lucianhanga/doktok-ng/issues/1032) | Epic: Tab-by-tab UI/UX optimization for laptop Chrome and phone Chrome (spartan, minimal Simple) | `enhancement`, `ui` | `ui-shell-and-preferences` | Tab-by-tab UI/UX optimization epic (parent tracker — split children before proposing) |
| [#1037](https://github.com/lucianhanga/doktok-ng/issues/1037) | UI/UX #5: Activity tab Simple vs Advanced & phone layout | — | `activity-and-audit` | Activity tab Simple vs Advanced and phone layout UI/UX rework |
| [#1103](https://github.com/lucianhanga/doktok-ng/issues/1103) | Epic: Tags — main menu entry and user-driven tags management | `enhancement`, `epic` | `tags-and-metadata` | Main-menu Tags (`#/tags`) and tag workbench already implemented; remaining: tag UX polish and further follow-ups (tags are manual today, auto-tagging #551 is separate) |
| [#1174](https://github.com/lucianhanga/doktok-ng/issues/1174) | Chat UI: opt-in Web search toggle for Agentic mode | — | `chat-and-voice` | Opt-in Web search toggle for Agentic mode in chat UI |
| [#1175](https://github.com/lucianhanga/doktok-ng/issues/1175) | Security: finish no_egress embedder/loopback/worker offline items (#1136) | — | `admin-and-model-stack` | Remaining unimplemented: embedder client sink guards, internal compose Ollama hostnames treated as non-loopback, worker GLiNER offline weight flags (`admin-and-model-stack` + NER config) |
| [#1195](https://github.com/lucianhanga/doktok-ng/issues/1195) | Epic: Deep code review remediation (2026-12-28 audit) | `bug` | `deployment-and-observability` | Umbrella bug tracker with stale checkboxes (many children already CLOSED on GitHub — check child state via API, propose per genuinely open child against its owning spec) |
| [#1240](https://github.com/lucianhanga/doktok-ng/issues/1240) | fix(retrieval): chat FTS WHERE ignores title/summary and chunk tsv misses OCR-glued names & summary not embedded | `bug` | `document-library-search` | Partial shipped (migration 0074 added anchor-OR fallback and token splitting); remaining: summary not embedded in chunk vectors & date prompt nuance (affects document-library-search and chat-and-voice retrieval) |
| [#1248](https://github.com/lucianhanga/doktok-ng/issues/1248) | fix(ocr): Re-OCR enhanced and ingest.enhanced folder ignored in staged ingestion mode | `bug` | `ingestion-ocr` | Bug: Re-OCR enhanced and ingest.enhanced folder ignored in staged ingestion mode |
| [#1333](https://github.com/lucianhanga/doktok-ng/issues/1333) | Money aggregation Phase 2: record_kind, verbatim amount_text and parser quality flags | — | `chat-and-voice` | Money aggregation Phase 2: record_kind, verbatim amount_text and parser quality flags |
| [#1334](https://github.com/lucianhanga/doktok-ng/issues/1334) | Money aggregation Phase 2: invoice-bank payment reconciliation and basis precedence | — | `chat-and-voice` | Money aggregation Phase 2: invoice-bank payment reconciliation and basis precedence |
| [#1335](https://github.com/lucianhanga/doktok-ng/issues/1335) | SimHash near-duplicate DOCUMENT fingerprinting (distinct from KG person/org entity dedup) + money aggregation exclusion (cross-cuts `duplicates-and-family` and `chat-and-voice`) | — | `duplicates-and-family` | SimHash near-duplicate DOCUMENT fingerprinting (distinct from KG person/org entity dedup) + money aggregation exclusion (cross-cuts `duplicates-and-family` and `chat-and-voice`) |
| [#1336](https://github.com/lucianhanga/doktok-ng/issues/1336) | Money aggregation Phase 2: offline amount data-quality audit, cleanup and prod chair duplicates | — | `duplicates-and-family` | Money aggregation Phase 2: offline amount audit, cleanup and prod chair duplicates (one-off data cleanup parts -> skip_specs) |
| [#1364](https://github.com/lucianhanga/doktok-ng/issues/1364) | Security: encrypt ALL Azure backups client-side with user key (documents/objects currently plaintext with rcwl SAS) | `security` | `backup-disaster-recovery` | Security: encrypt ALL Azure backups client-side (objects/ files currently unencrypted in Azure) |

## New capabilities from backlog

Some tickets introduce behavior that does not belong to an existing spec (for example native iOS/Android
release pipelines under `mobile-client`). Per OpenSpec rules, new capability slugs in `proposal.md` must be
kebab-case and cohesive, and their change delta files include a `## Purpose` section (50+ characters).
Check `pnpm exec openspec list --specs` before inventing a slug so we don't create near-duplicates.

---

## Code-audit discrepancies saved to implement later (tracked, Todo on Project #16)

Follow-up to PR #1382 (OpenSpec baseline): real code-vs-UI/docs discrepancies found during the deep code audit are **durable GitHub tickets on Project #16 in Todo status** — intentionally **not** placed in `openspec/changes/` so they are not mistaken for approved, active work. Convert each to an OpenSpec change with `/skill:openspec-propose` when scheduled.

**Umbrella tracker:** [#1387 — Code-audit discrepancies backlog (from OpenSpec baseline — implement later)](https://github.com/lucianhanga/doktok-ng/issues/1387)

| Ticket | Summary | Target OpenSpec capability slug |
| --- | --- | --- |
| [#1383](https://github.com/lucianhanga/doktok-ng/issues/1383) | Stale `>5 documents` auto-merge label/comment vs actual `>3` (≥4 docs), strictly `>70%` rule | `duplicates-and-family` |
| [#1384](https://github.com/lucianhanga/doktok-ng/issues/1384) | Model Stack Ollama Test/Warmup 403 and failing-looking health dots for non-platform-admin tenant admins | `admin-and-model-stack` |
| [#1385](https://github.com/lucianhanga/doktok-ng/issues/1385) | Invite "link" mode shows raw token only; add full invite URL and SPA accept-invite page | `users-auth-rbac` |
| [#1386](https://github.com/lucianhanga/doktok-ng/issues/1386) | API tokens have no automatic expiry — add optional TTL / `expires_at` enforcement | `users-auth-rbac` |
| [#1364](https://github.com/lucianhanga/doktok-ng/issues/1364) | Encrypt ALL Azure `objects/` files client-side (currently uploaded plaintext via AzCopy) | `backup-disaster-recovery` |
| [#1175](https://github.com/lucianhanga/doktok-ng/issues/1175) | Finish `no_egress` embedder sink guards, compose Ollama loopback equivalence & worker offline flags | `admin-and-model-stack` |
| [#841](https://github.com/lucianhanga/doktok-ng/issues/841) | Remaining security lows (mobile stored password/session fallback, host secret hygiene, CSP) | `users-auth-rbac` |

Also note: umbrella issues #1195 and #848 contain stale unchecked boxes for child issues already closed on GitHub — verify live state via `gh` before proposing work from them.
