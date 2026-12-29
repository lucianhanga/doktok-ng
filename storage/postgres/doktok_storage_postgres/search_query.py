"""Parameterized Postgres compiler and runner for the Conversational Search Boolean AST (#1259).

Every user-supplied value, pattern, or date is bound via ``%s`` parameters; SQL text is assembled
only from fixed fragments, combinators, and boolean flags. Outer document alias is ``d``.

Date boundary semantics (documented, matching the V2 mockup calendar-day comparisons):
- ``document_date`` compares ``d.document_date`` (a DATE): ``before`` is ``< value`` and ``after``
  is ``> value`` (strict); ``between`` bounds are inclusive ``>= value`` / ``<= value`` and ``on``
  is equality. A NULL ``document_date`` never matches positive conditions (and NOT groups on
  conditions treat NULL as false via ``coalesce(..., false)`` leaf wrapping, NOT SQL NULL).
- ``ingestion_date`` compares ``COALESCE(d.ingested_at, d.created_at)`` timestamps with indexable
  calendar-day ranges: ``between`` is ``>= start_day`` and ``< end_day + 1`` (end day inclusive),
  ``on`` is ``[day, day + 1)``, ``before`` is ``< value::date`` (strictly before start of that day),
  and ``after`` is ``>= (value::date + 1)`` (strictly after the whole calendar day, i.e. calendar
  date ``> value`` on the ISO YYYY-MM-DD date part like the mockup).
"""

from __future__ import annotations

import re
import time
from datetime import date
from typing import Any

import psycopg
from doktok_core.db_statement_timeout import statement_timeout_scope
from doktok_core.search.query_ast import AstNode, GroupNode, RuleNode, is_rule_active
from doktok_core.search_fold import fold_search_text
from doktok_core.tags.normalize import normalize_tag_name
from psycopg import Connection
from psycopg.rows import dict_row

from doktok_storage_postgres.db import Database

MAX_PAGE_LIMIT = 100
MAX_PAGE_OFFSET = 10000
QUERY_STATEMENT_TIMEOUT_MS = 5000

_TS_COL = "COALESCE(d.ingested_at, d.created_at)"
_TSQUERY_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _escape_like(folded_value: str) -> str:
    escaped = folded_value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _like_frag(column_expr: str, value: str, negate: bool = False) -> tuple[str, list[Any]]:
    sql = f"{column_expr} LIKE %s ESCAPE '\\'"
    if negate:
        sql = f"NOT ({sql})"
    return sql, [_escape_like(fold_search_text(value))]


def _title_like(value: str, negate: bool = False) -> tuple[str, list[Any]]:
    return _like_frag("doktok_fold(coalesce(d.title, ''))", value, negate)


def _summary_like(value: str, negate: bool = False) -> tuple[str, list[Any]]:
    return _like_frag("doktok_fold(coalesce(d.summary, ''))", value, negate)


def _entity_like(value: str, negate: bool = False) -> tuple[str, list[Any]]:
    inner, params = _like_frag("doktok_fold(de.normalized_value)", value, False)
    sql = (
        "EXISTS (SELECT 1 FROM document_entities de "
        "WHERE de.tenant_id = d.tenant_id AND de.document_id = d.id AND "
        f"{inner})"
    )
    if negate:
        sql = f"NOT ({sql})"
    return sql, params


def _body_tsquery(value: str) -> str | None:
    tokens = list(dict.fromkeys(_TSQUERY_TOKEN_RE.findall(fold_search_text(value))))[:8]
    if not tokens:
        return None
    return " & ".join(f"{tok}:*" for tok in tokens)


def _body_ts_exists(tsquery: str) -> tuple[str, list[Any]]:
    return (
        "EXISTS (SELECT 1 FROM document_chunks c "
        "WHERE c.tenant_id = d.tenant_id AND c.document_id = d.id "
        "AND c.tsv @@ to_tsquery('simple', %s))",
        [tsquery],
    )


def _combine_or(parts: list[tuple[str, list[Any]]]) -> tuple[str, list[Any]]:
    sql = "(" + " OR ".join(p[0] for p in parts) + ")"
    params: list[Any] = []
    for p in parts:
        params.extend(p[1])
    return sql, params


def _any_contains(value: str) -> tuple[str, list[Any]]:
    parts = [_title_like(value), _summary_like(value), _entity_like(value)]
    tsq = _body_tsquery(value)
    if tsq is not None:
        parts.append(_body_ts_exists(tsq))
    return _combine_or(parts)


def _tag_exists(condition_sql: str, params: list[Any]) -> tuple[str, list[Any]]:
    return (
        "EXISTS (SELECT 1 FROM document_tags dt "
        "JOIN tags t ON t.id = dt.tag_id AND t.tenant_id = dt.tenant_id "
        "WHERE dt.tenant_id = d.tenant_id AND dt.document_id = d.id AND "
        f"{condition_sql})",
        params,
    )


def _tag_rule(rule: RuleNode) -> tuple[str, list[Any]]:
    val = rule.value.strip()
    if rule.operator == "has":
        return _tag_exists("t.normalized = %s", [normalize_tag_name(val)])
    like_param = _escape_like(fold_search_text(val))
    if rule.operator == "contains":
        return _tag_exists("doktok_fold(t.name) LIKE %s ESCAPE '\\'", [like_param])
    inner, params = _tag_exists("doktok_fold(t.name) LIKE %s ESCAPE '\\'", [like_param])
    return f"NOT ({inner})", params


def _date_parts(col_sql: str, rule: RuleNode) -> list[str]:
    op = rule.operator
    val = rule.value.strip()
    val2 = (rule.value2 or "").strip()
    out: list[str] = []
    if op == "between":
        if val:
            out.append(f"{col_sql} >= %s::date")
        if val2:
            out.append(f"{col_sql} <= %s::date")
        return out
    if op == "on":
        return [f"{col_sql} = %s::date"]
    if op == "before":
        return [f"{col_sql} < %s::date"]
    return [f"{col_sql} > %s::date"]


def _ingestion_date_rule(rule: RuleNode) -> tuple[str, list[Any]]:
    op = rule.operator
    val = rule.value.strip()
    val2 = (rule.value2 or "").strip()
    clauses: list[str] = []
    params: list[Any] = []
    if op == "between":
        if val:
            clauses.append(f"{_TS_COL} >= %s::date")
            params.append(date.fromisoformat(val))
        if val2:
            clauses.append(f"{_TS_COL} < (%s::date + 1)")
            params.append(date.fromisoformat(val2))
    elif op == "on":
        clauses.extend([f"{_TS_COL} >= %s::date", f"{_TS_COL} < (%s::date + 1)"])
        d = date.fromisoformat(val)
        params.extend([d, d])
    elif op == "before":
        clauses.append(f"{_TS_COL} < %s::date")
        params.append(date.fromisoformat(val))
    else:  # after
        clauses.append(f"{_TS_COL} >= (%s::date + 1)")
        params.append(date.fromisoformat(val))
    return "(" + " AND ".join(clauses) + ")", params


def _date_rule(rule: RuleNode) -> tuple[str, list[Any]]:
    if rule.field == "document_date":
        parts = _date_parts("d.document_date", rule)
        params: list[Any] = []
        op = rule.operator
        val = rule.value.strip()
        val2 = (rule.value2 or "").strip()
        if op == "between":
            if val:
                params.append(date.fromisoformat(val))
            if val2:
                params.append(date.fromisoformat(val2))
        else:
            params.append(date.fromisoformat(val))
        return "(" + " AND ".join(parts) + ")", params
    return _ingestion_date_rule(rule)


def _regex_rule(rule: RuleNode) -> tuple[str, list[Any]]:
    pat = rule.value
    if rule.field == "title":
        return "(coalesce(d.title, '') ~* %s)", [pat]
    if rule.field == "summary":
        return "(coalesce(d.summary, '') ~* %s)", [pat]
    if rule.field == "entity":
        return (
            "(EXISTS (SELECT 1 FROM document_entities de WHERE de.tenant_id = d.tenant_id "
            "AND de.document_id = d.id AND de.normalized_value ~* %s))",
            [pat],
        )
    return (
        "(coalesce(d.title, '') ~* %s OR coalesce(d.summary, '') ~* %s OR "
        "EXISTS (SELECT 1 FROM document_entities de WHERE de.tenant_id = d.tenant_id "
        "AND de.document_id = d.id AND de.normalized_value ~* %s) OR "
        "EXISTS (SELECT 1 FROM document_chunks c WHERE c.tenant_id = d.tenant_id "
        "AND c.document_id = d.id AND c.text ~* %s))",
        [pat, pat, pat, pat],
    )


def _rule_expr(rule: RuleNode) -> tuple[str, list[Any]]:
    if rule.field == "tag":
        inner, params = _tag_rule(rule)
    elif rule.field in ("document_date", "ingestion_date"):
        inner, params = _date_rule(rule)
    elif rule.operator == "regex":
        inner, params = _regex_rule(rule)
    elif rule.field == "title":
        inner, params = _title_like(rule.value, rule.operator == "not_contains")
    elif rule.field == "summary":
        inner, params = _summary_like(rule.value, rule.operator == "not_contains")
    elif rule.field == "entity":
        inner, params = _entity_like(rule.value, rule.operator == "not_contains")
    else:  # any
        inner, params = _any_contains(rule.value)
        if rule.operator == "not_contains":
            inner = f"NOT ({inner})"
    return f"(coalesce(({inner}), false))", params


def compile_ast_where(node: AstNode) -> tuple[str, list[Any]]:
    """Compile an AST node into a parameterized SQL fragment + bound params list."""
    if isinstance(node, RuleNode):
        if not is_rule_active(node):
            return ("true", [])
        return _rule_expr(node)
    active = [c for c in node.children if not (isinstance(c, RuleNode) and not is_rule_active(c))]
    frags: list[str] = []
    params: list[Any] = []
    for child in active:
        frag, p = compile_ast_where(child)
        frags.append(frag)
        params.extend(p)
    if not frags:
        base = "false" if node.combinator == "or" else "true"
    else:
        joiner = " OR " if node.combinator == "or" else " AND "
        base = "(" + joiner.join(frags) + ")"
    if node.not_ and frags:
        return f"NOT ({base})", params
    return base, params


def _collect_regex_patterns(node: AstNode, out: list[str]) -> None:
    if isinstance(node, RuleNode):
        if node.operator == "regex" and is_rule_active(node) and node.value not in out:
            out.append(node.value)
        return
    for child in node.children:
        _collect_regex_patterns(child, out)


def _is_regex_sqlstate(exc: BaseException) -> bool:
    code = getattr(exc, "sqlstate", None)
    return code in ("2201B", "22025")


def validate_regex_patterns(conn: Connection, ast: AstNode) -> None:
    """Validate every regex pattern via Postgres before the main query runs."""

    patterns: list[str] = []
    _collect_regex_patterns(ast, patterns)
    if not patterns:
        return
    try:
        with conn.transaction():
            for pattern in patterns:
                conn.execute("SELECT ''::text ~* %s", (pattern,))
    except psycopg.Error as exc:
        if _is_regex_sqlstate(exc):
            raise ValueError("Invalid regular expression pattern") from exc
        raise


def _match_regex_py(pattern: str, text: str) -> bool:
    try:
        return re.search(pattern, text, re.IGNORECASE) is not None
    except re.error:
        return False


def _positive_rule_matches(
    rule: RuleNode,
    title: str,
    summary: str,
    tags: list[str],
    entities: list[str],
    doc_date: str,
    ingested: str,
) -> bool:
    val = rule.value.strip()
    folded_val = fold_search_text(val)
    if rule.field == "tag":
        tag_norms = [normalize_tag_name(t) for t in tags]
        if rule.operator == "has":
            return normalize_tag_name(val) in tag_norms
        return any(fold_search_text(t).find(fold_search_text(val)) >= 0 for t in tags)
    if rule.field in ("document_date", "ingestion_date"):
        dstr = doc_date if rule.field == "document_date" else ingested[:10]
        if not dstr:
            return False
        if rule.operator == "between":
            return (not val or dstr >= val) and (not rule.value2 or dstr <= (rule.value2 or ""))
        if rule.operator == "on":
            return dstr == val
        if rule.operator == "before":
            return dstr < val
        return dstr > val
    if rule.field == "title":
        hay = title
    elif rule.field == "summary":
        hay = summary
    elif rule.field == "entity":
        hay = " ".join(entities)
    else:
        hay = " ".join([title, summary, *entities])
    if rule.operator == "regex":
        return _match_regex_py(rule.value, hay)
    return folded_val in fold_search_text(hay)


def _collect_matched_fields(
    node: AstNode,
    matched: set[str],
    title: str,
    summary: str,
    tags: list[str],
    entities: list[str],
    doc_date: str,
    ingested: str,
    negated: bool = False,
) -> None:
    if isinstance(node, RuleNode):
        if negated or not is_rule_active(node):
            return
        if node.operator == "not_contains":
            return
        if _positive_rule_matches(node, title, summary, tags, entities, doc_date, ingested):
            if node.field == "any":
                folded_val = fold_search_text(node.value)
                if folded_val in fold_search_text(title):
                    matched.add("title")
                if folded_val in fold_search_text(summary):
                    matched.add("summary")
                if folded_val in fold_search_text(" ".join(entities)):
                    matched.add("entity")
            elif node.field in ("document_date", "ingestion_date"):
                matched.add("date")
            else:
                matched.add(node.field)
        return
    child_neg = negated != node.not_
    for child in node.children:
        _collect_matched_fields(
            child, matched, title, summary, tags, entities, doc_date, ingested, child_neg
        )


def compute_matched_fields(ast: AstNode, item: dict[str, Any]) -> list[str]:
    """Pure helper computing positive match badges (title/summary/entity/tag/date) for one item."""
    matched: set[str] = set()
    _collect_matched_fields(
        ast,
        matched,
        item.get("title") or "",
        item.get("summary") or "",
        list(item.get("tags") or []),
        list(item.get("entities") or []),
        item.get("document_date") or "",
        item.get("ingested_at") or "",
    )
    order = ["title", "summary", "entity", "tag", "date"]
    return [f for f in order if f in matched]


def run_query(
    db: Database, tenant_id: str, ast: GroupNode, *, limit: int = 30, offset: int = 0
) -> dict[str, Any]:
    """Execute a validated AST tenant-scoped and enriched with tags, entities, badges."""
    safe_limit = max(1, min(int(limit), MAX_PAGE_LIMIT))
    safe_offset = max(0, min(int(offset), MAX_PAGE_OFFSET))
    where_sql, where_params = compile_ast_where(ast)
    t0 = time.perf_counter()

    with statement_timeout_scope(QUERY_STATEMENT_TIMEOUT_MS), db.connection() as conn:
        validate_regex_patterns(conn, ast)
        params: list[Any] = [tenant_id, *where_params, safe_limit, safe_offset]
        sql = (
            "SELECT d.id, d.title, d.original_filename, d.document_date, d.ingested_at, "
            "d.created_at, d.summary, d.status, COUNT(*) OVER() AS total_count "
            "FROM documents d "
            f"WHERE d.tenant_id = %s AND d.status = 'active' AND ({where_sql}) "
            "ORDER BY d.document_date DESC NULLS LAST, d.created_at DESC "
            "LIMIT %s OFFSET %s"
        )
        try:
            with conn.transaction():
                cur = conn.cursor(row_factory=dict_row)
                rows = cur.execute(sql, tuple(params)).fetchall()

                total = int(rows[0]["total_count"]) if rows else 0
                if not rows and safe_offset > 0:
                    cnt_row = conn.execute(
                        f"SELECT COUNT(*) AS n FROM documents d "
                        f"WHERE d.tenant_id = %s AND d.status = 'active' AND ({where_sql})",
                        (tenant_id, *where_params),
                    ).fetchone()
                    total = int(cnt_row[0]) if cnt_row else 0

                doc_ids = [r["id"] for r in rows]
                tags_by_doc: dict[str, list[str]] = {d: [] for d in doc_ids}
                ents_by_doc: dict[str, list[str]] = {d: [] for d in doc_ids}
                if doc_ids:
                    tag_rows = conn.execute(
                        "SELECT dt.document_id, t.name FROM document_tags dt "
                        "JOIN tags t ON t.id = dt.tag_id AND t.tenant_id = dt.tenant_id "
                        "WHERE dt.tenant_id = %s AND dt.document_id = ANY(%s) "
                        "ORDER BY t.name",
                        (tenant_id, doc_ids),
                    ).fetchall()
                    for tid_doc, tname in tag_rows:
                        bucket = tags_by_doc.setdefault(str(tid_doc), [])
                        if str(tname) not in bucket:
                            bucket.append(str(tname))

                    ent_rows = conn.execute(
                        "SELECT DISTINCT document_id, normalized_value FROM document_entities "
                        "WHERE tenant_id = %s AND document_id = ANY(%s) "
                        "ORDER BY document_id, normalized_value",
                        (tenant_id, doc_ids),
                    ).fetchall()
                    for edoc, eval_ in ent_rows:
                        ebucket = ents_by_doc.setdefault(str(edoc), [])
                        if len(ebucket) < 25 and str(eval_) not in ebucket:
                            ebucket.append(str(eval_))
        except Exception as exc:  # noqa: BLE001 - translate only known Postgres query errors
            if _is_regex_sqlstate(exc):
                raise ValueError("Invalid regular expression pattern") from exc
            if getattr(exc, "sqlstate", None) == "57014":
                raise ValueError("Query timed out — simplify the search conditions") from exc
            raise

    elapsed_ms = max(0, round((time.perf_counter() - t0) * 1000))
    items: list[dict[str, Any]] = []
    for r in rows:
        did = r["id"]
        doc_date = r["document_date"].isoformat() if r["document_date"] is not None else None
        ingested = r["ingested_at"].isoformat() if r["ingested_at"] is not None else None
        item: dict[str, Any] = {
            "document_id": did,
            "title": r["title"],
            "original_filename": r["original_filename"],
            "document_date": doc_date,
            "ingested_at": ingested,
            "summary": r["summary"],
            "tags": tags_by_doc.get(did, []),
            "entities": ents_by_doc.get(did, []),
        }
        item["matched_fields"] = compute_matched_fields(ast, item)
        items.append(item)
    return {"items": items, "total": total, "elapsed_ms": elapsed_ms}
