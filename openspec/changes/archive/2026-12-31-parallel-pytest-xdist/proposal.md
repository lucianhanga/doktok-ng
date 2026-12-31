# Proposal: parallel-pytest-xdist

GitHub: #1393

## Why

CI `Python checks` runs `uv run pytest` serially (about 11m48s baseline) even though most tests are CPU-light unit tests and Postgres integration tests. Running pytest in parallel with `pytest-xdist` cuts developer and CI feedback time, provided workers cannot clobber each other's Postgres state or delete each other's `test%` tenants.

## What Changes

- Add `pytest-xdist` to the `dev` dependency group and update `uv.lock` without bumping unrelated packages.
- Enable parallel execution by default in `pyproject.toml` `addopts` via `-n auto --dist loadfile`, keeping `pytest -n 0` (or `-n 4`) overrides working; `-n 0` remains the serial escape hatch.
- Add a root `conftest.py` that assigns each xdist worker (and serial runs) a private database `doktok_test_<worker>` on the Postgres server given by `DOKTOK_TEST_DATABASE_URL` / `DOKTOK_DATABASE_URL`, sets both env vars before sub-conftests or test modules import, and runs `migrate()` once per worker database per session. If Postgres is unreachable, leave configuration untouched so existing skip behavior is preserved.
- Remove per-test `migrate()` calls from Postgres fixtures that relied on shared-database migration, keeping per-test test-tenant cleanup inside each isolated worker database. Give the fixed test role in `test_mcp_ro_security.py` a process-unique name.
- Update contributor docs / `AGENTS.md` testing notes to mention parallel-by-default and the `-n 0` serial escape hatch.

## Capabilities

None — tooling-only change (`skip_specs: true` in `.openspec.yaml`); no product behavior contracts or specs change.

## Impact

- Affected files: `pyproject.toml`, `uv.lock`, root `conftest.py`, Postgres fixtures in `storage/postgres/tests/conftest.py` and PG test modules that run `migrate()` per test, `apps/mcp/tests/test_mcp_ro_security.py`, contributor testing docs / `AGENTS.md`, and this OpenSpec change folder.
- CI jobs and required status check names are unchanged; CI already runs `pgvector/pgvector:pg17` as superuser `doktok`, which can create databases and extensions. No production deployment, migration, or manual rollout steps are required.
- Rollback: run `pytest -n 0` to execute serially, or revert this PR.

## Out of scope

- Splitting production services or changing application database migrations or connection pooling.
- Sharding CI across multiple GitHub jobs or changing branch-protection required checks.
- Removing pre-existing environment-dependent test skips (optional external scratch containers such as `pg-rv-ops`).
