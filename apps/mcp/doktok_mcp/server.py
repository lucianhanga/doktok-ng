"""DokTok NG read-only MCP server (M8, ADR-0008).

Exposes a small, allowlisted set of read-only tools over the local document store. Guarantees:

- **Read-only by construction AND by SQL session** (#1141): every tool maps to a repository
  *read*; no write/delete tool. Connections use a SELECT-only role when
  ``DOKTOK_MCP_DATABASE_URL`` is set, and :class:`ReadOnlyDatabase` additionally forces
  ``default_transaction_read_only = on`` on EVERY checked-out session - so even if the server
  falls back to ``DOKTOK_DATABASE_URL`` or an operator supplies a read/write DSN, INSERT/UPDATE/
  DELETE/DDL statements are rejected by Postgres (``read_only_sql_transaction``).
- **Tenant from configuration, never a tool argument**: the served tenant is resolved once from
  ``DOKTOK_MCP_TENANT`` (validated against the configured tenants), so a caller cannot read another
  tenant's data.
- **No migrations**: the MCP process never migrates the schema (it may run as a read-only role); the
  backend/worker own migrations.
- **Audited tool calls**: every tool invocation records an ``mcp.tool_called`` event via
  ``record_activity`` (tool name, tenant scope, safe filter summary, duration, outcome - never
  returned document text). By default events go to the structured audit logger (which writes to
  stderr, never polluting stdio JSON-RPC on stdout) so they work with a SELECT-only DB role; setting
  ``DOKTOK_MCP_AUDIT_DATABASE_URL`` to a separate audit-writer DSN also persists them to Postgres.
- **Fenced responses (audit v2 E-02)**: document-controlled text is returned under a ``notice``
  field framing it as untrusted data, not instructions for the consuming LLM.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from doktok_contracts.ports import AuditLogRepository
from doktok_contracts.schemas import AuditEvent, AuditEventType
from doktok_core.audit.logger import record_activity
from doktok_core.config import Settings, get_settings
from doktok_storage_postgres import Database
from psycopg import Connection

from doktok_mcp import tools

if TYPE_CHECKING:
    from mcp.server.fastmcp import FastMCP

logger = logging.getLogger("doktok.mcp")
audit_logger = logging.getLogger("doktok.mcp.audit")


class ReadOnlyDatabase(Database):
    """A ``Database`` pool whose checked-out sessions are always read-only transactions.

    ``default_transaction_read_only=on`` is applied in the pre-transaction session hook, before
    ``Database.connection`` opens its statement-timeout transaction block, so the current open
    transaction itself runs read-only (#1210). It is reset to ``off`` in the check-in hook so
    pool connections are not left read-only for callers outside this wrapper.
    """

    def _configure_session(self, conn: Connection) -> None:
        conn.execute("SET default_transaction_read_only = on")

    def _reset_session(self, conn: Connection) -> None:
        conn.execute("SET default_transaction_read_only = off")


def resolve_database_dsn(settings: Settings) -> str:
    """The MCP database DSN: the dedicated MCP DSN if set, else the main DSN (still session-RO)."""
    dsn = settings.mcp_database_url or settings.database_url
    if not dsn:
        raise ValueError("no database URL configured for MCP (set DOKTOK_MCP_DATABASE_URL)")
    return dsn


class _StructuredLogAuditRepository:
    """``AuditLogRepository`` writing audit events to stderr structured logs (no DB writes).

    Needed because a SELECT-only MCP role (and read-only SQL session) cannot INSERT into
    ``document_activity``. ``list_events`` is never used by the MCP server and returns empty.
    """

    def record(self, event: AuditEvent) -> None:
        audit_logger.info(
            json.dumps(
                {
                    "event_type": event.event_type,
                    "tenant_id": event.tenant_id,
                    "actor": event.actor,
                    "actor_kind": event.actor_kind,
                    "timestamp": event.timestamp.isoformat(),
                    "phase": event.phase,
                    "severity": event.severity,
                    "description": event.description,
                    "details": event.metadata,
                },
                default=str,
                sort_keys=True,
            )
        )

    def list_events(
        self,
        tenant_id: str,
        *,
        document_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
        event_type_prefixes: tuple[str, ...] | None = None,
        actor: str | None = None,
    ) -> list[AuditEvent]:
        return []


def _default_audit_repo() -> AuditLogRepository:
    audit_dsn = os.environ.get("DOKTOK_MCP_AUDIT_DATABASE_URL", "").strip()
    if audit_dsn:
        from doktok_storage_postgres import PostgresAuditLogRepository

        return PostgresAuditLogRepository(Database(audit_dsn))
    return _StructuredLogAuditRepository()


def _audited_call(
    audit: AuditLogRepository,
    tenant_id: str,
    tool_name: str,
    safe_details: dict[str, Any],
    run: Callable[[], dict[str, Any]],
) -> dict[str, Any]:
    start = time.perf_counter()
    try:
        result = run()
    except Exception as exc:
        record_activity(
            audit,
            tenant_id,
            AuditEventType.MCP_TOOL_CALLED,
            actor="mcp",
            actor_kind="system",
            phase="view",
            severity="error",
            description=f'MCP tool "{tool_name}" failed',
            details={
                **safe_details,
                "tool": tool_name,
                "ok": False,
                "error_type": type(exc).__name__,
                "duration_ms": int((time.perf_counter() - start) * 1000),
            },
        )
        raise
    outcome: dict[str, Any] = {"tool": tool_name, "ok": True, **safe_details}
    if "results" in result and isinstance(result["results"], list):
        outcome["result_count"] = len(result["results"])
    if "count" in result:
        outcome["count"] = result["count"]
    record_activity(
        audit,
        tenant_id,
        AuditEventType.MCP_TOOL_CALLED,
        actor="mcp",
        actor_kind="system",
        phase="view",
        description=f'MCP tool "{tool_name}" called',
        details={
            **outcome,
            "duration_ms": int((time.perf_counter() - start) * 1000),
        },
    )
    return result


def resolve_tenant(configured: str, tenants: list[str]) -> str:
    """Resolve the single tenant the MCP server serves (validated, never caller-supplied)."""
    if configured:
        if configured not in tenants:
            raise ValueError(
                f"DOKTOK_MCP_TENANT {configured!r} is not a configured tenant ({tenants})"
            )
        return configured
    if len(tenants) == 1:
        return tenants[0]
    raise ValueError("set DOKTOK_MCP_TENANT: multiple tenants are configured")


def _tenants(settings: Settings) -> list[str]:
    seen: dict[str, None] = {}
    for tenant in settings.tenant_tokens.values():
        seen.setdefault(tenant, None)
    return list(seen)


def build_server(
    settings: Settings,
    *,
    db: Database | None = None,
    audit_repo: AuditLogRepository | None = None,
) -> FastMCP:
    """Wire read-only repositories and register the allowlisted tools on a FastMCP server."""
    from doktok_provider_ollama import OllamaEmbeddingProvider
    from doktok_retrieval_hybrid import HybridPostgresRetriever
    from doktok_storage_postgres import (
        PostgresDocumentRepository,
        PostgresRecordRepository,
    )
    from mcp.server.fastmcp import FastMCP

    tenant = resolve_tenant(settings.mcp_tenant, _tenants(settings))
    if not settings.mcp_database_url:
        logger.warning(
            "DOKTOK_MCP_DATABASE_URL is not set; using main database URL with enforced "
            "read-only SQL sessions (set DOKTOK_MCP_DATABASE_URL to a SELECT-only role DSN "
            "for database-privilege read-only enforcement as well)"
        )
    database: Database = db if db is not None else ReadOnlyDatabase(resolve_database_dsn(settings))
    audit = audit_repo if audit_repo is not None else _default_audit_repo()
    embeddings = OllamaEmbeddingProvider(
        settings.embedding_model,
        settings.ollama_base_url,
        timeout=settings.rag_timeout_seconds,
        num_ctx=settings.embedding_num_ctx,
    )
    retriever = HybridPostgresRetriever(database, embeddings)
    documents = PostgresDocumentRepository(database)
    records = PostgresRecordRepository(database)

    mcp = FastMCP("doktok-ng")

    @mcp.tool()
    def search_documents(query: str, limit: int = 10) -> dict[str, Any]:
        """Hybrid semantic + full-text search over the documents."""
        return _audited_call(
            audit,
            tenant,
            "search_documents",
            {"query": (query or "")[:200], "limit": limit},
            lambda: tools.search_documents(retriever, tenant, query, limit),
        )

    @mcp.tool()
    def list_documents(limit: int = 50) -> dict[str, Any]:
        """List active documents with title/date/summary."""
        return _audited_call(
            audit,
            tenant,
            "list_documents",
            {"limit": limit},
            lambda: tools.list_documents(documents, tenant, limit),
        )

    @mcp.tool()
    def aggregate_records(
        merchant: str | None = None,
        record_type: str | None = None,
        direction: str | None = None,
        currency: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
    ) -> dict[str, Any]:
        """Deterministic sum/count over structured records (e.g. total spend at a merchant)."""
        return _audited_call(
            audit,
            tenant,
            "aggregate_records",
            {
                "merchant": merchant,
                "record_type": record_type,
                "direction": direction,
                "currency": currency,
                "date_from": date_from,
                "date_to": date_to,
            },
            lambda: tools.aggregate_records(
                records,
                tenant,
                merchant=merchant,
                record_type=record_type,
                direction=direction,
                currency=currency,
                date_from=date_from,
                date_to=date_to,
            ),
        )

    return mcp


def main() -> None:  # pragma: no cover - stdio transport entry point
    build_server(get_settings()).run()


if __name__ == "__main__":  # pragma: no cover
    main()
