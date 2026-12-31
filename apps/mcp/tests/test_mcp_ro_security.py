"""Security tests for MCP read-only session/role enforcement and tool-call audit (#1141 item 4)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import UTC, datetime
from typing import Any, cast

import psycopg
import pytest
from doktok_contracts.schemas import AuditEvent
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_mcp import server, tools
from doktok_storage_postgres import Database, migrate
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

PG_DSN = os.environ.get("DOKTOK_TEST_DATABASE_URL") or os.environ.get("DOKTOK_DATABASE_URL") or ""
# Non-secret test role password on the throwaway local Postgres container.
RO_ROLE_PW = "p3-ro-role-test-pw"  # pragma: allowlist secret


def _settings(**kw: Any) -> Settings:
    base: dict[str, Any] = {
        "mcp_tenant": "tenant-a",
        "tenant_tokens": {"tok-a": "tenant-a"},
        "database_url": PG_DSN or "postgresql://localhost/unused-in-unit-tests",
        "mcp_database_url": "",
    }
    base.update(kw)
    return Settings(**base, _env_file=None)  # type: ignore[call-arg]


def _scalar(conn: psycopg.Connection, query: str) -> Any:
    row = conn.execute(query).fetchone()
    assert row is not None
    return row[0]


def test_resolve_database_dsn_prefers_mcp_url_and_rejects_empty() -> None:
    assert (
        server.resolve_database_dsn(
            _settings(mcp_database_url="postgresql://mcp_ro@db/doktok", database_url="rw")
        )
        == "postgresql://mcp_ro@db/doktok"
    )
    # Fallback to the main DSN is allowed ONLY because ReadOnlyDatabase forces session RO.
    assert (
        server.resolve_database_dsn(_settings(mcp_database_url="", database_url="main-dsn"))
        == "main-dsn"
    )
    with pytest.raises(ValueError, match="database URL"):
        server.resolve_database_dsn(_settings(mcp_database_url="", database_url=""))


def test_mcp_tool_allowlist_unchanged_and_every_call_audited(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        tools,
        "search_documents",
        lambda retriever, tenant, query, limit: {
            "notice": tools.UNTRUSTED_NOTICE,
            "results": [{"document_id": "d1", "snippet": "CONFIDENTIAL-DOC-SNIPPET"}],
        },
    )
    monkeypatch.setattr(
        tools,
        "list_documents",
        lambda repo, tenant, limit: {
            "notice": tools.UNTRUSTED_NOTICE,
            "results": [{"document_id": "d1", "title": "CONFIDENTIAL-TITLE"}],
        },
    )
    monkeypatch.setattr(
        tools,
        "aggregate_records",
        lambda repo, tenant, **kw: {
            "notice": tools.UNTRUSTED_NOTICE,
            "count": 2,
            "by_currency": [],
        },
    )
    audit = InMemoryAuditLogRepository()
    mcp = server.build_server(_settings(), db=cast(Database, object()), audit_repo=audit)
    assert isinstance(mcp, FastMCP)

    async def run() -> list[str]:
        names = sorted(t.name for t in await mcp.list_tools())
        await mcp.call_tool("search_documents", {"query": "rent", "limit": 3})
        await mcp.call_tool("list_documents", {"limit": 5})
        await mcp.call_tool("aggregate_records", {"merchant": "acme"})
        return names

    names = asyncio.run(run())
    assert names == ["aggregate_records", "list_documents", "search_documents"]

    events = audit.list_events("tenant-a")
    assert len(events) == 3
    assert {e.event_type for e in events} == {"mcp.tool_called"}
    assert {e.metadata["tool"] for e in events} == {
        "search_documents",
        "list_documents",
        "aggregate_records",
    }
    assert all(e.tenant_id == "tenant-a" and e.metadata["ok"] is True for e in events)
    # Audit rows never carry returned document content/snippets/titles.
    for e in events:
        assert "CONFIDENTIAL" not in json.dumps(e.metadata)


def test_mcp_failed_tool_call_is_audited_and_error_propagates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(repo: object, tenant: str, limit: int) -> dict[str, Any]:
        raise RuntimeError("database exploded")

    monkeypatch.setattr(tools, "list_documents", boom)
    audit = InMemoryAuditLogRepository()
    mcp = server.build_server(_settings(), db=cast(Database, object()), audit_repo=audit)

    async def run() -> None:
        with pytest.raises(ToolError):
            await mcp.call_tool("list_documents", {"limit": 10})

    asyncio.run(run())
    events = audit.list_events("tenant-a")
    assert len(events) == 1
    assert events[0].event_type == "mcp.tool_called"
    assert events[0].metadata["ok"] is False
    assert events[0].metadata["tool"] == "list_documents"
    assert events[0].severity == "error"


def test_structured_log_audit_repo_emits_log_line(caplog: pytest.LogCaptureFixture) -> None:
    repo = server._StructuredLogAuditRepository()  # noqa: SLF001
    with caplog.at_level(logging.INFO, logger="doktok.mcp.audit"):
        repo.record(
            AuditEvent(
                id="e1",
                tenant_id="tenant-a",
                event_type="mcp.tool_called",
                actor="mcp",
                timestamp=datetime.now(UTC),
            )
        )
    assert "mcp.tool_called" in caplog.text
    assert repo.list_events("tenant-a") == []


def _pg_available() -> bool:
    if not PG_DSN:
        return False
    try:
        with psycopg.connect(PG_DSN, connect_timeout=2):
            return True
    except Exception:  # noqa: BLE001
        return False


@pytest.mark.skipif(not _pg_available(), reason="scratch Postgres not reachable")
def test_read_only_database_blocks_writes_even_with_rw_owner_dsn() -> None:
    from doktok_contracts.schemas import AggregationIntent
    from doktok_storage_postgres import PostgresDocumentRepository, PostgresRecordRepository

    admin = Database(PG_DSN)
    migrate(admin)
    try:
        ro = server.ReadOnlyDatabase(PG_DSN, min_size=1, max_size=2)
        try:
            for _ in range(3):  # pool reuses connections -> stays read-only across checkouts
                with ro.connection() as conn:
                    assert _scalar(conn, "SHOW default_transaction_read_only") == "on"
                    assert _scalar(conn, "SHOW transaction_read_only") == "on"
                    assert _scalar(conn, "SELECT count(*) FROM tenants") >= 0

            # Real repositories execute their read paths cleanly on the read-only pool.
            docs, _total, _next = PostgresDocumentRepository(ro).list_documents("mcp-nonexistent")
            assert docs == []
            agg = PostgresRecordRepository(ro).aggregate(
                "mcp-nonexistent", AggregationIntent(operation="sum")
            )
            assert agg.count == 0

            with (
                pytest.raises(psycopg.errors.ReadOnlySqlTransaction),
                ro.connection() as conn,
            ):
                conn.execute("INSERT INTO tenants (id, name) VALUES ('mcp-should-fail', 'nope')")
            with (
                pytest.raises(psycopg.errors.ReadOnlySqlTransaction),
                ro.connection() as conn,
            ):
                conn.execute("UPDATE tenants SET name=name WHERE false")
            with (
                pytest.raises(psycopg.errors.ReadOnlySqlTransaction),
                ro.connection() as conn,
            ):
                conn.execute("DELETE FROM tenants WHERE false")
            with (
                pytest.raises(psycopg.errors.ReadOnlySqlTransaction),
                ro.connection() as conn,
            ):
                conn.execute("CREATE TABLE mcp_ro_fail (id int)")
        finally:
            ro.close()
        with admin.connection() as conn:
            assert _scalar(conn, "SELECT count(*) FROM tenants WHERE id='mcp-should-fail'") == 0
    finally:
        admin.close()


@pytest.mark.skipif(not _pg_available(), reason="scratch Postgres not reachable")
def test_select_only_role_rejects_writes_by_privilege_even_if_session_ro_disabled() -> None:
    admin = Database(PG_DSN)
    role_name = f"p3_mcp_ro_test_{os.getpid()}"
    ro: server.ReadOnlyDatabase | None = None
    try:
        with admin.connection() as conn:
            if _role_exists(conn, role_name):
                conn.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role_name)))
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role_name)))
            conn.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(role_name), sql.Literal(RO_ROLE_PW)
                )
            )
            db_name = str(_scalar(conn, "SELECT current_database()"))
            conn.execute(
                sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    sql.Identifier(db_name), sql.Identifier(role_name)
                )
            )
            conn.execute(
                sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role_name))
            )
            conn.execute(
                sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(
                    sql.Identifier(role_name)
                )
            )

        params = conninfo_to_dict(PG_DSN)
        dsn = make_conninfo(
            "",
            host=str(params.get("host") or "127.0.0.1"),
            port=str(params.get("port") or "5432"),
            dbname=str(params.get("dbname") or "doktok"),
            user=role_name,
            password=RO_ROLE_PW,
        )
        ro = server.ReadOnlyDatabase(dsn, min_size=1, max_size=1)
        with ro.connection() as conn:
            assert _scalar(conn, "SELECT current_user") == role_name
            assert _scalar(conn, "SELECT count(*) FROM tenants") >= 0
            # Even if someone turned the session default back off on the connection, the
            # SELECT-only role still lacks INSERT privilege.
            conn.execute("SET default_transaction_read_only = off")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("INSERT INTO tenants (id, name) VALUES ('mcp-ro-role', 'x')")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute("UPDATE users SET role=role")
    finally:
        if ro is not None:
            ro.close()
        with admin.connection() as conn:
            if _role_exists(conn, role_name):
                conn.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role_name)))
            conn.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role_name)))
        admin.close()


def _role_exists(conn: psycopg.Connection, name: str) -> bool:
    row = conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (name,)).fetchone()
    return row is not None


@pytest.mark.skipif(not _pg_available(), reason="scratch Postgres not reachable")
def test_read_only_database_stays_read_only_inside_statement_timeout_scope() -> None:
    from doktok_core.db_statement_timeout import statement_timeout_scope

    admin = Database(PG_DSN)
    migrate(admin)
    ro = server.ReadOnlyDatabase(PG_DSN, min_size=1, max_size=1)
    try:
        with statement_timeout_scope(15000), ro.connection() as conn:
            assert _scalar(conn, "SELECT current_setting('transaction_read_only')") == "on"
            assert _scalar(conn, "SELECT current_setting('default_transaction_read_only')") == "on"
            assert _scalar(conn, "SELECT current_setting('statement_timeout')") == "15s"
            # Failed INSERT rolls back to a savepoint so the outer transaction stays usable.
            with (
                pytest.raises(psycopg.errors.ReadOnlySqlTransaction),
                conn.transaction(),
            ):
                conn.execute(
                    "INSERT INTO tenants (id, name) VALUES ('mcp-ro-timeout-fail', 'nope')"
                )
            assert _scalar(conn, "SELECT 1") == 1

        with ro.connection() as conn:
            assert _scalar(conn, "SELECT current_setting('transaction_read_only')") == "on"

        # Pool connections are reset on return: raw checkout from the same underlying pool
        # sees default_transaction_read_only=off and can write/delete again.
        with ro._pool.connection() as raw_conn:  # noqa: SLF001
            assert (
                _scalar(raw_conn, "SELECT current_setting('default_transaction_read_only')")
                == "off"
            )
            raw_conn.execute("INSERT INTO tenants (id, name) VALUES ('mcp-plain-pool-rw', 'ok')")
            raw_conn.execute("DELETE FROM tenants WHERE id='mcp-plain-pool-rw'")

        with admin.connection() as conn:
            assert (
                _scalar(
                    conn,
                    "SELECT count(*) FROM tenants WHERE id IN "
                    "('mcp-ro-timeout-fail', 'mcp-plain-pool-rw')",
                )
                == 0
            )
    finally:
        ro.close()
        admin.close()
