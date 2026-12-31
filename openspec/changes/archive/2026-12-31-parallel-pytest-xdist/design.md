# Design

## Context

Only one `conftest.py` exists today (`storage/postgres/tests/conftest.py`), which computes module-level `DSN` at import time and runs `migrate(database)` plus `_clean_test_tenants` around every test. Several `apps/backend/tests/*_pg.py` modules, `apps/mcp/tests/test_mcp_ro_security.py`, and `test_rotate_lease_upload_security.py` also bind module-level `DSN`/`PG_DSN` or call `migrate()` inside function-scoped fixtures. CI sets job-level `DOKTOK_DATABASE_URL` to the local `localhost:5432/doktok` database (not `DOKTOK_TEST_DATABASE_URL`) and runs `pgvector/pgvector:pg17` with user `doktok` (superuser in the official Postgres entrypoint).

Under `pytest-xdist`, worker processes run `xdist/remote.py`, which sets `PYTEST_XDIST_WORKER` (e.g. `gw0`) in `os.environ` before building the worker `Config`. Root `conftest.py` is imported before any sub-package conftest or test module is imported. Module-level DSN constants are therefore bound to whatever `DOKTOK_TEST_DATABASE_URL` / `DOKTOK_DATABASE_URL` hold when root `conftest.py` executes.

Architecture fit: production code under `contracts/`, `core/`, `storage/`, and `apps/` is untouched — hexagonal ports/adapters, tenant isolation (`tenant_id`), and principal scoping are unchanged. Isolation moves to the test process boundary (one database per worker) so tenant cleanup and session-scoped fixtures can never cross workers. Database migrations remain the unchanged SQL files in `storage/postgres/migrations/` applied by `migrate()`. Background jobs and HTTP routers under test run against their worker's private DSN; no production network egress or deployment behavior changes.

## Goals / Non-Goals

**Goals:**

- Make `uv run pytest` parallel by default with zero cross-worker database, role, port, or temp-file interference.
- Run `migrate()` once per worker database per session (not once per test).
- Preserve clean skip behavior when Postgres is unreachable and preserve `-n 0` serial execution.

**Non-Goals:**

- Distributing tests across multiple machines/containers (`--dist loadgroup` stays opt-in).
- Changing CI runner labels, service container topology, or required check names.

## Decisions

### 1. Worker database topology

- Worker identity: `config.workerinput["workerid"]` when present, falling back to `PYTEST_XDIST_WORKER` env var (already set on xdist workers during initial conftest import), else `"serial"`. Sanitize with `re.sub(r"[^a-z0-9_]", "_", raw.lower())` and non-alphanumeric-prefix guard so the suffix is a valid unquoted Postgres identifier suffix.
- Database name: `doktok_test_<workerid>` (for example `doktok_test_gw0` for `-n 4`, `doktok_test_serial` for `-n 0`). Serial runs therefore create at most one worker database and never fan out extra databases.
- Admin connection: connect with `psycopg.connect(base_dsn, autocommit=True, connect_timeout=2)` to the server/db from `DOKTOK_TEST_DATABASE_URL` or `DOKTOK_DATABASE_URL` (falling back to `storage/postgres/tests/conftest.py`'s existing default `localhost:5433/doktok` only for reachability probing, never failing startup if unreachable). Execute `CREATE DATABASE <ident>` guarded against `psycopg.errors.DuplicateDatabase` (or pre-check `pg_database` + catch race).
- Worker DSN: replace the path component of URL DSNs via `urlsplit`/`urlunsplit` (or `make_conninfo(base_dsn, dbname=db_name)` for keyword-format DSNs) so the URL shape is preserved while user, password, host, port, query and ssl options stay intact. Set both `os.environ["DOKTOK_TEST_DATABASE_URL"]` and `os.environ["DOKTOK_DATABASE_URL"]` to the worker DSN before sub-conftests and test modules import, and rewrite already-imported module globals named `DSN`, `PG_DSN`, or `_PG_DSN` if they still point at the pre-worker DSN (defensive only; normally none are imported yet). `test_user_history_pg.py` also builds its scratch-DB DSN with `make_conninfo(DSN, dbname=tmp_name)` rather than string `rsplit`.
- Unreachable Postgres: if the admin connect or `CREATE DATABASE` fails, leave `os.environ` untouched and let existing per-test/fixture `psycopg.connect(..., connect_timeout=...)` skip logic handle it. Pure unit runs without a database stay green.

### 2. Migration once per worker, env ordering, and DSN caches

- Root `conftest.py` sets the worker DSN env vars at module import time (top-level code, executed during initial conftest loading before sub-conftests/test modules), and registers a session-scoped autouse fixture `_worker_postgres_session` that runs `migrate(Database(worker_dsn))` once and closes the pool.
- Why a session-scoped autouse fixture rather than import-time migration: `--collect-only`, pure unit runs when PG is unreachable, and xdist controller processes never migrate or create databases unnecessarily; tests and function-scoped `db` fixtures only execute after the session fixture has migrated the worker DB.
- `lru_cache` check: tests construct `Settings(env="test", _env_file=None)` directly and no cached global settings singleton reads the DSN at import time; because env vars are set before all test imports, settings created later from ambient env also see the worker DSN. Existing `_isolate_env` fixtures explicitly keep `DOKTOK_DATABASE_URL` and `DOKTOK_TEST_DATABASE_URL` in their allowlists, so both remain pointed at the worker DB.
- Remove per-test `migrate(database)` / `migrate(db)` from function-scoped fixtures (`storage/postgres/tests/conftest.py` `db`, and the `db`/`client`/`pg_db` fixtures in backend PG test modules). Keep `_clean` / `_clean_test_tenants` before and after each test: each worker owns a separate database, so deleting `test%` tenants is now race-free. Keep explicit `migrate()` inside migration-correctness tests (e.g. `test_migration_dedup_pg.py` scratch UUID databases and `test_user_history_pg.py` fresh-DB migration test) since those intentionally exercise migrations.

### 3. Distribution, ports, containers, and filesystem isolation

- `addopts = "-q --import-mode=importlib -n auto --dist loadfile"` keeps every test module on one worker, protecting module-scoped state. `-n 0` on the CLI overrides `addopts` cleanly.
- Audited fixed external resources: `pg-rv-ops` scratch container tests (`core/tests/test_restore_backup_review_fixes.py`) skip unless that specific container is running and use UUID database names. `test_mcp_ro_security.py` uses a cluster-global Postgres role — suffix `role_name` with `os.getpid()` so concurrent runs on the same cluster never drop each other's role. Temp databases in `test_migration_dedup_pg.py` and `test_user_history_pg.py` already use `uuid4` names. Other `storage_path="/tmp/<doc_id>"` strings are opaque repository arguments, not files written to `/tmp`.
- CI runner sizing: `ubuntu-latest` runners provide 4 vCPUs; `-n auto` sizes workers to CPU count (4 on current GitHub-hosted runners). The Postgres service runs on localhost:5432 with 4 worker databases and default pool sizes (`min_size=1`, `max_size=4`), well within Postgres's default `max_connections=100`.

### 4. Failure handling and rollback

- Warm per-worker databases are reused across runs (`CREATE DATABASE` only if missing; `migrate()` applies only pending migrations, and `pg_advisory_lock` serializes any same-DB migration). Tests clean `test%` tenants around each case, and `--dist loadfile` avoids cross-worker module fixture splits.
- Escape hatch / rollback: `pytest -n 0` (or `pytest -n 4`) overrides `addopts` per invocation; reverting `pyproject.toml` `addopts` or the PR removes parallel-by-default behavior without touching any production data. Per-worker databases are named `doktok_test_*` and can be dropped manually at any time.

## Risks / Trade-offs

- Heavy test modules importing `torch` / OCR libraries in 4 workers increase peak RAM on local machines. `--dist loadfile` groups whole modules per worker and CI runners have ample memory; `-n 2` or `-n 0` can override locally.
- Warm `doktok_test_*` databases accumulate on long-lived local Postgres instances. They are tiny compared with document stores and can be dropped with standard SQL when desired.
