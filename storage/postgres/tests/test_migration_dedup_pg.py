"""Pre-index dedup safety for edited migrations 0015 and 0054 (#1210), on real Postgres."""

from __future__ import annotations

import os
import shutil
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
from doktok_storage_postgres import Database, migrate
from doktok_storage_postgres.db import MIGRATIONS_DIR
from psycopg import sql
from psycopg.conninfo import make_conninfo

DSN = os.environ.get("DOKTOK_TEST_DATABASE_URL") or os.environ.get("DOKTOK_DATABASE_URL") or ""


def _pg_or_skip() -> str:
    if not DSN:
        pytest.skip("DOKTOK_TEST_DATABASE_URL not set")
    try:
        with psycopg.connect(DSN, connect_timeout=2):
            pass
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"postgres not reachable: {exc}")
    return DSN


@contextmanager
def _scratch_database() -> Iterator[tuple[str, Database]]:
    dsn = _pg_or_skip()
    name = f"test_mig_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    tmp_dsn = make_conninfo(dsn, dbname=name)
    db = Database(tmp_dsn, min_size=1, max_size=2)
    try:
        yield tmp_dsn, db
    finally:
        db.close()
        with psycopg.connect(dsn, autocommit=True) as admin:
            admin.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
            )


def _apply_up_to(db: Database, cutoff: int, work_dir: Path) -> None:
    part_dir = work_dir / f"migs_up_to_{cutoff:04d}"
    part_dir.mkdir(parents=True)
    for path in sorted(Path(MIGRATIONS_DIR).glob("*.sql")):
        if int(path.name[:4]) <= cutoff:
            shutil.copy2(path, part_dir / path.name)
    migrate(db, migrations_dir=part_dir)


def _index_exists(db: Database, index_name: str) -> bool:
    with db.connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM pg_indexes WHERE schemaname='public' AND indexname=%s",
            (index_name,),
        ).fetchone()
    return row is not None


def test_0015_dedups_preexisting_active_same_sha_then_full_migrate_succeeds(
    tmp_path: Path,
) -> None:
    with _scratch_database() as (_dsn, db):
        _apply_up_to(db, 14, tmp_path)
        assert not _index_exists(db, "uq_documents_active_sha")
        with db.connection() as conn:
            for doc_id, created, status in (
                ("doc-b-later", "2026-02-01T10:00:00+00", "active"),
                ("doc-a-earliest", "2026-01-01T10:00:00+00", "active"),
                ("doc-c-failed", "2026-01-02T10:00:00+00", "failed"),
            ):
                conn.execute(
                    "INSERT INTO documents (id, tenant_id, sha256, original_filename, "
                    "status, created_at) VALUES (%s, 't1', 'same-sha', %s, %s, %s)",
                    (doc_id, f"{doc_id}.pdf", status, created),
                )

        # Full production migrate() from 0015 onward succeeds and is idempotent on re-run.
        applied = migrate(db)
        assert "0015_documents_active_sha_unique.sql" in applied
        assert _index_exists(db, "uq_documents_active_sha")
        assert migrate(db) == []

        with db.connection() as conn:
            rows = {
                r[0]: (r[1], r[2])
                for r in conn.execute(
                    "SELECT id, status, duplicate_of FROM documents WHERE tenant_id='t1'"
                ).fetchall()
            }
        assert rows["doc-a-earliest"] == ("active", None)
        assert rows["doc-b-later"] == ("duplicate", "doc-a-earliest")
        assert rows["doc-c-failed"] == ("failed", None)


def test_0054_dedups_case_variant_users_repointing_fks_then_full_migrate_succeeds(
    tmp_path: Path,
) -> None:
    with _scratch_database() as (_dsn, db):
        _apply_up_to(db, 53, tmp_path)
        assert not _index_exists(db, "users_tenant_email_lower_uniq")
        with db.connection() as conn:
            conn.execute("INSERT INTO tenants (id, name) VALUES ('t1', 'T1'), ('t2', 'T2')")
            for uid, tenant, email, created in (
                ("u-earliest", "t1", "Alice@Example.com", "2026-01-01T10:00:00+00"),
                ("u-later-1", "t1", "alice@example.com", "2026-01-02T10:00:00+00"),
                ("u-later-2", "t1", "ALICE@example.com", "2026-01-03T10:00:00+00"),
                ("u-other-tenant", "t2", "alice@example.com", "2026-01-04T10:00:00+00"),
            ):
                conn.execute(
                    "INSERT INTO users (id, tenant_id, email, created_at) VALUES (%s, %s, %s, %s)",
                    (uid, tenant, email, created),
                )
            for tok_id, tenant, uid in (
                ("tok-1", "t1", "u-later-1"),
                ("tok-2", "t1", "u-later-2"),
                ("tok-other", "t2", "u-other-tenant"),
            ):
                conn.execute(
                    "INSERT INTO api_tokens (id, tenant_id, user_id, token_sha256) "
                    "VALUES (%s, %s, %s, %s)",
                    (tok_id, tenant, uid, f"sha-{tok_id}"),
                )
            for inv_id, tenant, uid in (
                ("inv-1", "t1", "u-later-1"),
                ("inv-2", "t1", "u-later-2"),
            ):
                conn.execute(
                    "INSERT INTO invitations "
                    "(id, tenant_id, user_id, email, token_sha256, expires_at) "
                    "VALUES (%s, %s, %s, 'alice@example.com', %s, now() + interval '1 day')",
                    (inv_id, tenant, uid, f"sha-{inv_id}"),
                )

        applied = migrate(db)
        assert "0054_users_email_lower_unique.sql" in applied
        assert _index_exists(db, "users_tenant_email_lower_uniq")
        assert migrate(db) == []

        with db.connection() as conn:
            t1_users = conn.execute("SELECT id, email FROM users WHERE tenant_id='t1'").fetchall()
            other_user = conn.execute("SELECT id FROM users WHERE tenant_id='t2'").fetchall()
            tokens = dict(conn.execute("SELECT id, user_id FROM api_tokens ORDER BY id").fetchall())
            invites = dict(
                conn.execute("SELECT id, user_id FROM invitations ORDER BY id").fetchall()
            )
        assert t1_users == [("u-earliest", "Alice@Example.com")]
        assert other_user == [("u-other-tenant",)]
        assert tokens == {
            "tok-1": "u-earliest",
            "tok-2": "u-earliest",
            "tok-other": "u-other-tenant",
        }
        assert invites == {"inv-1": "u-earliest", "inv-2": "u-earliest"}
