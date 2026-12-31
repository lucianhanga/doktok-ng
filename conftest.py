"""Session-wide test isolation for parallel pytest runs (pytest-xdist).

Each xdist worker gets a private Postgres database ``doktok_test_<worker>`` on the server from
``DOKTOK_TEST_DATABASE_URL`` / ``DOKTOK_DATABASE_URL`` so tests sharing hardcoded ``test%`` tenant
ids never interfere across workers. Serial runs (``pytest -n 0``) use ``doktok_test_serial``.
The worker DSN is exported to both env vars before sub-conftests or test modules import, and each
worker database is migrated once per session (never per test). When Postgres is unreachable,
environment variables are left untouched so existing test skip behavior applies.
"""

from __future__ import annotations

import contextlib
import os
import re
import sys
from collections.abc import Iterator
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

_DEFAULT_LOCAL_DSN = "postgresql://doktok:doktok@localhost:5433/doktok"  # pragma: allowlist secret
_WORKER_DSN: str | None = None
_WORKER_DB_NAME: str | None = None


def _sanitize_worker_id(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_]", "_", raw.lower()).strip("_")
    if not cleaned:
        return "serial"
    if not (cleaned[0].isalpha() or cleaned[0] == "_"):
        cleaned = f"w_{cleaned}"
    return cleaned[:48]


def _resolve_worker_id(config: pytest.Config | None = None) -> str:
    if config is not None:
        workerinput = getattr(config, "workerinput", None)
        if workerinput and workerinput.get("workerid"):
            return _sanitize_worker_id(str(workerinput["workerid"]))
    env_worker = os.environ.get("PYTEST_XDIST_WORKER")
    if env_worker:
        return _sanitize_worker_id(env_worker)
    return "serial"


def _provision_database(base_dsn: str, db_name: str) -> bool:
    admin_conn = None
    for candidate in (make_conninfo(base_dsn, dbname="postgres"), base_dsn):
        try:
            admin_conn = psycopg.connect(candidate, autocommit=True, connect_timeout=2)
            break
        except Exception:  # noqa: BLE001
            continue
    if admin_conn is None:
        return False
    try:
        with contextlib.suppress(psycopg.errors.DuplicateDatabase, psycopg.errors.UniqueViolation):
            admin_conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))
        row = admin_conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s", (db_name,)
        ).fetchone()
        return row is not None
    except Exception:  # noqa: BLE001
        return False
    finally:
        admin_conn.close()


def _sync_imported_dsn_globals(previous_dsn: str | None, worker_dsn: str) -> None:
    if not previous_dsn or previous_dsn == worker_dsn:
        return
    for module in list(sys.modules.values()):
        path = str(getattr(module, "__file__", "") or "")
        if not path or ("/tests/" not in path and not path.endswith("conftest.py")):
            continue
        for attr in ("DSN", "PG_DSN", "_PG_DSN"):
            if getattr(module, attr, None) == previous_dsn:
                setattr(module, attr, worker_dsn)


def _dsn_for_database(base_dsn: str, db_name: str) -> str:
    if "://" in base_dsn:
        return urlunsplit(urlsplit(base_dsn)._replace(path=f"/{db_name}"))
    return make_conninfo(base_dsn, dbname=db_name)


def _configure_worker_dsn(config: pytest.Config | None = None) -> str | None:
    global _WORKER_DSN, _WORKER_DB_NAME
    worker_id = _resolve_worker_id(config)
    db_name = f"doktok_test_{worker_id}"
    if _WORKER_DSN is not None and db_name == _WORKER_DB_NAME:
        return _WORKER_DSN

    base_dsn = (
        os.environ.get("DOKTOK_TEST_DATABASE_URL")
        or os.environ.get("DOKTOK_DATABASE_URL")
        or _DEFAULT_LOCAL_DSN
    )
    previous_test_dsn = os.environ.get("DOKTOK_TEST_DATABASE_URL")
    previous_dsn = os.environ.get("DOKTOK_DATABASE_URL")
    if not _provision_database(base_dsn, db_name):
        return None

    worker_dsn = _dsn_for_database(base_dsn, db_name)
    os.environ["DOKTOK_TEST_DATABASE_URL"] = worker_dsn
    os.environ["DOKTOK_DATABASE_URL"] = worker_dsn
    _WORKER_DSN = worker_dsn
    _WORKER_DB_NAME = db_name
    for old in {previous_test_dsn, previous_dsn, base_dsn}:
        if old and old != worker_dsn:
            _sync_imported_dsn_globals(old, worker_dsn)
    return worker_dsn


_configure_worker_dsn()


@pytest.hookimpl(trylast=True)
def pytest_configure(config: pytest.Config) -> None:
    _configure_worker_dsn(config)


@pytest.fixture(scope="session", autouse=True)
def _worker_postgres_session() -> Iterator[None]:
    if _WORKER_DSN is not None:
        from doktok_storage_postgres import Database, migrate

        database = Database(_WORKER_DSN, min_size=1, max_size=4)
        try:
            migrate(database)
        finally:
            database.close()
    yield
