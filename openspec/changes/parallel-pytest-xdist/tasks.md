# Tasks

## 1. Dependencies and OpenSpec artifacts

- [x] 1.1 Add `pytest-xdist` to `[dependency-groups].dev` in `pyproject.toml` and update `uv.lock` without unrelated version bumps; verify `git diff uv.lock` only adds `pytest-xdist` / `execnet` and dependency edges.
- [x] 1.2 Scaffold `openspec/changes/parallel-pytest-xdist` via OpenSpec CLI with `skip_specs: true` and write `proposal.md`, `design.md`, `tasks.md`; verify `pnpm exec openspec validate parallel-pytest-xdist --type change --strict` and `pnpm run spec:validate` (17 passed, 0 failed).

## 2. Per-worker Postgres isolation

- [x] 2.1 Add root `conftest.py` deriving sanitized worker id (`config.workerinput` / `PYTEST_XDIST_WORKER` / `serial`), creating `doktok_test_<worker>` on the configured Postgres server when reachable, exporting both DSN env vars before sub-conftest/test imports (plus defensive `DSN` module-attribute sync), and running `migrate()` once per session via an autouse session fixture; skip provisioning quietly when PG is unreachable.
- [x] 2.2 Remove per-test `migrate()` from `storage/postgres/tests/conftest.py` and other function-scoped PG fixtures in `apps/backend/tests`, keeping per-test tenant cleanup; make `role_name` unique per process in `apps/mcp/tests/test_mcp_ro_security.py`.

## 3. Parallel defaults and docs

- [x] 3.1 Set `addopts` to `-q --import-mode=importlib -n auto --dist loadfile` in `pyproject.toml` and verify `pytest -n 0` serial override works.
- [x] 3.2 Update testing documentation (`AGENTS.md` verification notes and relevant `docs/` pytest instructions) to mention parallel-by-default and `-n 0` serial runs.

## 4. Verification and gates

- [x] 4.1 Run `storage/postgres/tests` serially against dedicated scratch `pgvector/pgvector:pg17` on `127.0.0.1:15539`: `python -m pytest storage/postgres/tests -n 0` — expect 0 DB-connection skips and ~300+ passes.
- [x] 4.2 Run the full suite twice in parallel (`python -m pytest -n 4` and `-n 6`) with per-worker DBs and `PYTHONPATH` pointing at worktree sources and `/tmp/xdist-deps` — expect 0 failures and only pre-existing environment skips; record serial vs parallel wall times.
- [x] 4.3 Run quality gates from `/tmp/pytest-xdist-wt`: `ruff check .`, `ruff format --check` on changed `.py` files, CI mypy (`mypy contracts core apps/backend apps/worker apps/mcp storage modalities`), `lint-imports`, `pnpm run spec:validate`, YAML parse check on `.github/workflows/ci.yml`, and `python3 scripts/detect_secrets_check.py` after staging explicit files.

## Workflow follow-up

- Open a PR to `main` with `Closes #1393` and wait for required CI checks (`Frontend checks`, `Python checks`, `Security scans`, `OpenSpec specs`). Do not merge.
- Run OpenSpec archive inside the same PR before merge once review and CI requirements are satisfied.
