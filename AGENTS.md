# DokTok NG — Project & Agent Instructions

## Spec-Driven Development (SDD) with OpenSpec — MANDATORY for new features & behavior changes

From now on, DokTok NG develops features and behavior changes **spec-first using OpenSpec**
(`schema: spec-driven`, pinned CLI `@fission-ai/openspec` in root `package.json`).

1. **Spec inventory & roadmap:**
   - Current behavior contracts live in `openspec/specs/<capability>/spec.md` — they are the source of
     truth for what the system does today. Run `pnpm exec openspec list --specs` or read
     `docs/development/sdd-with-openspec.md` for the full capability map and templates.
   - Open backlog lives in **GitHub Issues and Roadmap Project #16**
     (`lucianhanga/doktok-ng`, project node `PVT_kwHOAGuRcs4BaPSI`). See
     `docs/development/open-tickets-capability-map.md` for open tickets grouped by capability.
2. **Propose before implementing:**
   - Non-trivial features and behavior changes start with an OpenSpec change proposal via
     `/skill:openspec-propose` (Kimi skills are in `.agents/skills/` and auto-discovered by Kimi Code)
     or by creating `openspec/changes/<change-name>/` following the exact templates in
     `docs/development/sdd-with-openspec.md`.
   - A change folder contains `proposal.md` (with `## Why`, `## What Changes`, `## Capabilities`
     using `### New Capabilities` / `### Modified Capabilities`, `## Impact`, and GitHub issue ref),
     `specs/<capability>/spec.md` delta specs, `design.md`, and `tasks.md` with numbered checkboxes.
   - Every feature/bugfix issue should exist on GitHub Project #16 first; reference `GitHub: #<n>`
     in `proposal.md` and `Closes #<n>` in the PR body. Set project Status (`In Progress` while
     implementing, `Done` after merge).
   - For major UI/UX changes, also present an interactive browser mockup (non-headless Chrome) with
     options for the user to choose before coding — that has been the project's working pattern.
3. **Implement against the delta specs & tasks (`/skill:openspec-apply-change`):**
   - Work in an isolated git worktree/branch off latest `origin/main` (especially when parallel
     agents run). Stage explicit file paths (`git add <files>`), never `git add -A` in shared trees.
   - If implementation changes the design or behavior, update `proposal.md` / delta `specs/` /
     `design.md` / `tasks.md` in the same iteration so specs never lag code.
4. **Validate, PR, merge, archive (`/skill:openspec-archive-change`):**
   - Run `pnpm run spec:validate` (`openspec validate --all --strict`) — **must pass with 0 warnings**.
   - Open a PR to `main`, get all GitHub CI checks green (`Frontend checks`, `Python checks`,
     `Security scans`, `OpenSpec specs`), then merge via PR. Never push directly to protected `main`.
   - Archive completed changes with `/skill:openspec-archive-change` (or `openspec archive`) **as
     part of the same PR before merging** once `tasks.md` items are checked, so `openspec/specs/`
     is updated in the same merge. Mark linked GitHub issues/project items Done after merge.
   - Clean up merged feature branches (local and remote) and temporary worktrees afterwards.
5. **Lightweight exceptions (keep them narrow):**
   - Bug fixes that restore already-specified behavior do not need a new change proposal — link the
     GitHub issue, cite the relevant spec requirement, add a regression test, and fix the code.
     If the fix changes observable behavior intentionally, propose a spec delta first.
   - Pure documentation, comment-only or dependency/tooling changes with no behavior change either
     omit OpenSpec change folders (plain PR) or use `skip_specs: true` in the change's `.openspec.yaml`.

Full workflow guide, strict-format rules and templates: `docs/development/sdd-with-openspec.md`.

## Repository & code conventions

- **Architecture:** modular monolith, hexagonal ports & adapters (enforced by import-linter).
  Port protocols and Pydantic schemas in `contracts/doktok_contracts/`; domain logic in
  `core/doktok_core/`; Postgres repositories & SQL migrations in `storage/postgres/`; FastAPI
  routers in `apps/backend/doktok_api/routers/`; React UI in `apps/ui/src/`.
- **Isolation & security:** tenant isolation (`tenant_id`) everywhere, plus **per-principal user
  scoping** for personal resources (chats, memory, favorites, search & history, preferences,
  document favorites via `memory_principal`). Passwords, SAS tokens and API keys must never appear
  in argv (`ps`), logs or committed files — pass via environment variables. Never commit `.kimi/`,
  `.claude/` or `.env` secrets; the `detect-secrets` check gates CI (use `// pragma: allowlist secret`
  or `<placeholder>` only for genuine test fakes/placeholders).
- **Migrations:** new SQL migration in `storage/postgres/migrations/` with monotonic name — do not
  edit already-applied migrations. Production runs migrations on backend startup; note that
  restore/drill flows must tolerate schema functions (e.g. `doktok_fold`) existing before restore.
- **Workers vs HTTP:** heavy background work runs in `apps/worker` or one-off containers / systemd
  units (for DRP root actions). The backend never executes privileged restore commands directly.

## Verification commands (run on the branch before PR)

- Python: `ruff check .`, `ruff format --check .`, `mypy contracts core apps/backend apps/worker apps/mcp storage modalities`,
  `pytest` (runs parallel by default via `pytest-xdist` with `-n auto --dist loadfile`; root `conftest.py`
  gives each worker a private Postgres DB `doktok_test_<worker>` migrated once per session when PG from
  `DOKTOK_TEST_DATABASE_URL`/`DOKTOK_DATABASE_URL` is reachable, else PG tests skip as before. Use
  `pytest -n 0` for serial runs on `doktok_test_serial`, or `pytest -n 4` for a fixed worker count), `lint-imports`.
- Frontend (from `apps/ui`): `pnpm run typecheck`, `pnpm run lint` (or eslint on changed files),
  `pnpm exec vitest run`, `pnpm run build`.
- Detection: run `python3 scripts/detect_secrets_check.py` (with `detect-secrets` installed locally; CI pins and runs it on every PR).
- Specs: `pnpm run spec:validate`.

## UI/UX guardrails

- Spartan, minimal UI following existing tokens and `Simple`/`Advanced` modes: Simple keeps minimal
  primary controls; metrics, diagnostics and complex settings live in Advanced.
- Exception: `Admin` pages (`Users`, `DRP`, `Model Stack`) have **one layout with no Simple/Advanced
  split** and use **full phone width** (`100%`, no narrow centered wrapper).
- Standard controls: 5-second `ActionToast` with Undo; thin hairline progress indicators (full→empty
  right-to-left countdown bars where specified); square tag badges and small dot status indicators;
  consistent look across phone/laptop and dark/light themes.

## Production operations rule

Never deploy to production, run cutover/prune scripts, or rotate prod secrets on your own — the user
executes production commands. Provide exact, minimal commands (typically `git pull --ff-only origin main`
plus `docker compose -f docker-compose.prod.yml up -d --no-deps --build <services>`). SSH access to prod
for **read-only** log/status investigation is allowed when debugging.
