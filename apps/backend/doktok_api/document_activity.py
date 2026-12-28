"""Unified per-document activity timeline: audit rows + chat citations (#1096)."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, Literal

from doktok_contracts.schemas import AuditEvent, DocumentActivityItem, DocumentActivityPage
from fastapi import Request
from psycopg.rows import dict_row

if TYPE_CHECKING:
    from doktok_storage_postgres import Database

ActivityCategory = Literal["processing", "access", "edits", "chat"]
ActivityFilter = Literal["all", "processing", "access", "edits", "chat"]

_ACCESS_EXACT = frozenset({"document.viewed", "document.downloaded", "document.opened"})
_ACCESS_PREFIXES = ("document.view", "document.access")
_EDIT_EXACT = frozenset(
    {
        "document.renamed",
        "document.metadata_updated",
        "document.note_added",
        "document.note_deleted",
        "document.tagged",
        "document.untagged",
        "document.rotated",
        "document.reingested",
        "entity.merged",
        "entity.united",
    }
)
_EDIT_PREFIXES = ("document.kg_link",)
_SEVERITIES = frozenset({"info", "warning", "error"})
_MAX_STR_CHARS = 500
_MAX_LIST_ITEMS = 50
_MAX_DICT_KEYS = 50
_MAX_DEPTH = 4

_CHAT_CITATIONS_SQL = """
SELECT
    m.id AS message_id,
    m.thread_id AS thread_id,
    m.created_at AS created_at,
    m.agent_mode AS agent_mode,
    t.title AS thread_title,
    t.user_id AS thread_owner,
    lat.chunk_id,
    lat.page_start,
    lat.page_end,
    lat.snippet,
    lat.cited,
    lat.citation_count
FROM chat_messages m
JOIN chat_threads t ON t.id = m.thread_id AND t.tenant_id = m.tenant_id
CROSS JOIN LATERAL (
    SELECT
        e.elem->>'chunk_id' AS chunk_id,
        NULLIF(e.elem->>'page_start', '')::int AS page_start,
        NULLIF(e.elem->>'page_end', '')::int AS page_end,
        e.elem->>'snippet' AS snippet,
        COALESCE((e.elem->>'cited')::boolean, true) AS cited,
        COUNT(*) OVER () AS citation_count
    FROM jsonb_array_elements(COALESCE(m.citations, '[]'::jsonb)) WITH ORDINALITY
        AS e(elem, ordinality)
    WHERE e.elem->>'document_id' = %s
      AND COALESCE(e.elem->>'cited', 'true') <> 'false'
    ORDER BY e.ordinality
    LIMIT 1
) lat
WHERE m.tenant_id = %s AND m.role = 'assistant'
{scope_sql}
ORDER BY m.created_at DESC, m.id DESC
LIMIT %s
"""


def categorize_event(event_type: str) -> ActivityCategory:
    if event_type in _ACCESS_EXACT or event_type.startswith(_ACCESS_PREFIXES):
        return "access"
    if event_type in _EDIT_EXACT or event_type.startswith(_EDIT_PREFIXES):
        return "edits"
    if event_type.startswith("chat.") or event_type.startswith("document.cited"):
        return "chat"
    return "processing"


def thread_visible_to_caller(
    thread_owner: str | None, user_id: str | None, *, is_admin: bool
) -> bool:
    """Mirror PostgresChatThreadRepository._access_sql (#1139) for in-memory citation sources."""
    if user_id is None:
        return True
    if is_admin:
        return thread_owner is None or thread_owner == user_id
    return thread_owner == user_id


def bound_details(details: dict[str, Any], *, max_str: int = _MAX_STR_CHARS) -> dict[str, Any]:
    """Return a bounded, JSON-safe copy of event details (long strings/snippets capped)."""
    bounded = _bound_value(details, depth=0, max_str=max_str)
    return bounded if isinstance(bounded, dict) else {}


def _bound_value(value: Any, *, depth: int, max_str: int) -> Any:
    if isinstance(value, str):
        return value[:max_str]
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (datetime, date)):
        return value.isoformat()[:max_str]
    if depth >= _MAX_DEPTH:
        return str(value)[:max_str]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for i, (k, v) in enumerate(value.items()):
            if i >= _MAX_DICT_KEYS:
                break
            out[str(k)[:100]] = _bound_value(v, depth=depth + 1, max_str=max_str)
        return out
    if isinstance(value, (list, tuple)):
        return [_bound_value(v, depth=depth + 1, max_str=max_str) for v in value[:_MAX_LIST_ITEMS]]
    return str(value)[:max_str]


def audit_event_to_item(event: AuditEvent) -> DocumentActivityItem:
    ts = (
        event.timestamp
        if event.timestamp.tzinfo is not None
        else event.timestamp.replace(tzinfo=UTC)
    )
    raw_page = (event.metadata or {}).get("page_start")
    page_start = raw_page if isinstance(raw_page, int) and not isinstance(raw_page, bool) else None
    return DocumentActivityItem(
        id=str(event.id),
        category=categorize_event(event.event_type),
        event_type=event.event_type,
        severity=event.severity if event.severity in _SEVERITIES else "info",
        actor=event.actor or "worker",
        actor_kind=event.actor_kind or "worker",
        timestamp=ts,
        summary=event.description or event.event_type,
        phase=event.phase or "",
        details=bound_details(event.metadata or {}),
        thread_id=None,
        thread_title=None,
        agent_mode=None,
        page_start=page_start,
    )


class ChatCitationSource:
    """Reader of explicit chat citations for one document, scoped by thread visibility."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def list_for_document(
        self,
        tenant_id: str,
        document_id: str,
        *,
        user_id: str | None,
        is_admin: bool,
        limit: int = 1000,
    ) -> list[DocumentActivityItem]:
        if user_id is None:
            scope_sql, scope_params = "", []
        elif is_admin:
            scope_sql, scope_params = " AND (t.user_id = %s OR t.user_id IS NULL)", [user_id]
        else:
            scope_sql, scope_params = " AND t.user_id = %s", [user_id]

        params = (document_id, tenant_id, *scope_params, limit)
        with self._db.connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            rows = cur.execute(_CHAT_CITATIONS_SQL.format(scope_sql=scope_sql), params).fetchall()

        items: list[DocumentActivityItem] = []
        for row in rows:
            ts = row["created_at"]
            if isinstance(ts, datetime) and ts.tzinfo is None:
                ts = ts.replace(tzinfo=UTC)
            title = row["thread_title"] or None
            page_start = row["page_start"] if isinstance(row["page_start"], int) else None
            page_end = row["page_end"] if isinstance(row["page_end"], int) else None
            snippet = str(row["snippet"] or "")[:_MAX_STR_CHARS]
            details = bound_details(
                {
                    "snippet": snippet,
                    "cited": bool(row["cited"]),
                    "chunk_id": row["chunk_id"],
                    "citation_count": int(row["citation_count"] or 1),
                    "page_end": page_end,
                }
            )
            items.append(
                DocumentActivityItem(
                    id=f"chat-{row['message_id']}-{document_id}",
                    category="chat",
                    event_type="chat.citation",
                    severity="info",
                    actor=str(row["thread_owner"] or "user"),
                    actor_kind="user",
                    timestamp=ts,
                    summary=f"Cited in chat: {title or 'Untitled conversation'}",
                    phase="chat",
                    details=details,
                    thread_id=str(row["thread_id"]),
                    thread_title=title,
                    agent_mode=row["agent_mode"],
                    page_start=page_start,
                )
            )
        return items


def get_chat_citation_source(request: Request) -> ChatCitationSource:
    from doktok_api.dependencies import _get_database

    return ChatCitationSource(_get_database(request))


def build_document_activity_page(
    events: list[AuditEvent],
    chat_items: list[DocumentActivityItem],
    *,
    category: ActivityFilter,
    limit: int,
    offset: int,
) -> DocumentActivityPage:
    by_id: dict[str, DocumentActivityItem] = {}
    for item in [*(audit_event_to_item(e) for e in events), *chat_items]:
        by_id.setdefault(item.id, item)
    merged = sorted(by_id.values(), key=lambda i: (i.timestamp, i.id), reverse=True)
    counts = {
        "all": len(merged),
        "processing": sum(1 for i in merged if i.category == "processing"),
        "access": sum(1 for i in merged if i.category == "access"),
        "edits": sum(1 for i in merged if i.category == "edits"),
        "chat": sum(1 for i in merged if i.category == "chat"),
    }
    filtered = merged if category == "all" else [i for i in merged if i.category == category]
    return DocumentActivityPage(
        items=filtered[offset : offset + limit],
        total=len(filtered),
        counts=counts,
        limit=limit,
        offset=offset,
    )
