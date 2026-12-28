"""Postgres integration tests for migration 0069 thread ownership and aggregate timeouts."""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import Any

import psycopg
import psycopg.rows
import pytest
from doktok_core.aggregation.query_executor import execute_aggregate
from doktok_core.aggregation.query_plan import AggregatePlan
from doktok_storage_postgres import Database, PostgresChatThreadRepository

TENANT = "test-p4-owner"


def test_thread_owner_column_and_scoped_repo_operations(db: Database) -> None:
    repo = PostgresChatThreadRepository(db)
    with db.connection() as conn:
        cols = {
            r[0]
            for r in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = 'chat_threads' AND column_name = 'user_id'"
            ).fetchall()
        }
    assert cols == {"user_id"}

    ta = repo.create_thread(TENANT, title="A thread", user_id="user-a")
    tb = repo.create_thread(TENANT, title="B thread", user_id="user-b")
    legacy = repo.create_thread(TENANT, title="Legacy thread")
    assert ta.user_id == "user-a" and tb.user_id == "user-b" and legacy.user_id is None

    ma = repo.append_message(TENANT, ta.id, "user", "A secret", user_id="user-a")
    repo.append_message(TENANT, tb.id, "user", "B secret", user_id="user-b")
    repo.append_message(TENANT, legacy.id, "user", "legacy secret")

    a_list = repo.list_threads(TENANT, user_id="user-a")
    assert [t.id for t in a_list] == [ta.id]
    assert repo.thread_exists(TENANT, ta.id, user_id="user-a")
    assert not repo.thread_exists(TENANT, tb.id, user_id="user-a")
    assert not repo.thread_exists(TENANT, legacy.id, user_id="user-a")
    assert repo.thread_exists(TENANT, legacy.id, user_id="admin-user", is_admin=True)

    assert repo.get_messages(TENANT, ta.id, user_id="user-b") == []
    assert repo.get_messages(TENANT, legacy.id, user_id="user-b") == []
    assert len(repo.get_messages(TENANT, legacy.id, user_id="admin-user", is_admin=True)) == 1
    assert len(repo.get_messages(TENANT, ta.id)) == 1  # unscoped/token-only default

    # Cross-user mutations are no-ops / rejected.
    assert repo.update_title(TENANT, ta.id, "stolen", user_id="user-b") is None
    assert repo.delete_messages_from(TENANT, ta.id, ma.id, user_id="user-b") == 0
    repo.delete_thread(TENANT, ta.id, user_id="user-b")
    repo.update_summary(TENANT, ta.id, "stolen summary", 1, user_id="user-b")
    repo.set_auto_title(TENANT, ta.id, "stolen title", user_id="user-b")
    assert repo.get_summary(TENANT, ta.id, user_id="user-a") == ("", 0)
    assert len(repo.get_messages(TENANT, ta.id, user_id="user-a")) == 1

    # Owner operations work, including scoped version replace and summaries.
    repo.update_summary(TENANT, ta.id, "summary A", 1, user_id="user-a")
    assert repo.get_summary(TENANT, ta.id, user_id="user-a") == ("summary A", 1)
    assistant = repo.append_message(TENANT, ta.id, "assistant", "ans", user_id="user-a")
    replaced = repo.replace_message_with_version(
        TENANT, ta.id, assistant.id, content="ans2", user_id="user-a"
    )
    assert replaced is not None and replaced.content == "ans2"
    assert (
        repo.replace_message_with_version(
            TENANT, ta.id, assistant.id, content="evil", user_id="user-b"
        )
        is None
    )

    # Unscoped (token-only) still sees every thread in tenant.
    assert {t.id for t in repo.list_threads(TENANT)} == {ta.id, tb.id, legacy.id}


def test_aggregate_statement_timeout_cancels_slow_sql_and_restores(db: Database) -> None:
    def run(sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
        with db.connection() as conn:
            cur = conn.cursor(row_factory=psycopg.rows.dict_row)
            return [dict(r) for r in cur.execute(sql, tuple(params)).fetchall()]

    with pytest.raises(psycopg.errors.QueryCanceled):
        from doktok_core.aggregation.query_executor import statement_timeout

        with statement_timeout(run, 150):
            t0 = time.monotonic()
            run("SELECT pg_sleep(2)", ())
            raise AssertionError(f"pg_sleep was not cancelled (took {time.monotonic() - t0:.2f}s)")

    # Restored after timeout block on pooled connections.
    val = run("SELECT current_setting('statement_timeout') AS v", ())
    assert val and val[0]["v"] == "0"

    plan = AggregatePlan(is_aggregate=True, operation="count")
    res = execute_aggregate(plan, run, tenant_id=TENANT, statement_timeout_ms=15000)
    assert res.total_count == 0
    val_after = run("SELECT current_setting('statement_timeout') AS v", ())
    assert val_after and val_after[0]["v"] == "0"
