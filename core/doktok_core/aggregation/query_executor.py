"""Exact parameterized Tier A SQL executor for ``AggregatePlan`` (pure core, injected runner).

All SQL is parameterized with positional ``%s`` placeholders and uses the IMMUTABLE ``doktok_fold``
SQL function (never ``unaccent`` in predicates). Python never counts from an LLM or a retrieval
window: counts come from ``COUNT(DISTINCT d.id)`` over active tenant documents, and pagination uses
keyset cursors with ``NULLS LAST`` and a deterministic ``d.id ASC`` tiebreak.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import contextvars
import json
import re
import threading
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from typing import Any

from doktok_core.aggregation.enumeration import _SYNONYM_TO_KEY, _TYPE_EXCLUDES, _TYPE_SYNONYMS
from doktok_core.aggregation.query_plan import AggregatePlan
from doktok_core.chat.query_expansion import build_fts_tsquery, distinctive_topic_terms
from doktok_core.db_statement_timeout import statement_timeout_scope
from doktok_core.search_fold import fold_search_text, query_umlaut_variants, ue_to_u_form

QueryRunner = Callable[[str, Sequence[Any]], list[dict[str, Any]]]
JudgeFn = Callable[[str], str]


class JudgeCallBudget:
    """Thread-safe budget of inner judge LLM calls shared across tool calls / fan-out."""

    def __init__(self, max_calls: int) -> None:
        self._max_calls = max(0, int(max_calls))
        self._used = 0
        self._lock = threading.Lock()

    @property
    def max_calls(self) -> int:
        return self._max_calls

    @property
    def used(self) -> int:
        with self._lock:
            return self._used

    @property
    def remaining(self) -> int:
        with self._lock:
            return max(0, self._max_calls - self._used)

    def consume(self, n: int = 1) -> bool:
        """Atomically reserve ``n`` LLM calls; returns False (consuming nothing) if over budget."""
        if n < 0:
            raise ValueError("consume amount must be non-negative")
        if n == 0:
            return True
        with self._lock:
            if self._used + n > self._max_calls:
                return False
            self._used += n
            return True


_ACTIVE_JUDGE_BUDGET: contextvars.ContextVar[JudgeCallBudget | None] = contextvars.ContextVar(
    "doktok_active_judge_budget", default=None
)


def get_active_judge_budget() -> JudgeCallBudget | None:
    return _ACTIVE_JUDGE_BUDGET.get()


@contextlib.contextmanager
def use_judge_budget(budget: JudgeCallBudget | None) -> Iterator[JudgeCallBudget | None]:
    if budget is None:
        yield None
        return
    token = _ACTIVE_JUDGE_BUDGET.set(budget)
    try:
        yield budget
    finally:
        _ACTIVE_JUDGE_BUDGET.reset(token)


@contextlib.contextmanager
def statement_timeout(query_runner: QueryRunner, timeout_ms: int | None) -> Iterator[None]:
    """Apply statement_timeout to Postgres transactions opened inside the scope."""
    del query_runner  # Postgres connections apply the scope locally per transaction
    with statement_timeout_scope(timeout_ms):
        yield


_GENERIC_KIND_TERMS = frozenset(
    {
        "document",
        "documents",
        "file",
        "files",
        "pdf",
        "pdfs",
        "dokument",
        "dokumente",
        "datei",
        "dateien",
        "documente",
        "act",
        "acte",
        "doc",
        "docs",
    }
)


@dataclass
class AggregateDocItem:
    document_id: str
    title: str | None = None
    original_filename: str = ""
    document_date: date | None = None
    created_at: datetime | None = None
    snippet: str = ""
    page_start: int | None = None
    chunk_id: str | None = None
    person_names: list[str] = field(default_factory=list)
    category_names: list[str] = field(default_factory=list)


@dataclass
class AggregateResult:
    plan: AggregatePlan
    operation: str
    total_count: int
    returned_count: int
    items: list[AggregateDocItem]
    has_more: bool
    next_cursor: str | None
    scope_label: str
    grounded: bool = True
    sample_doc_ids: list[str] = field(default_factory=list)
    null_date_count: int = 0
    group_counts: list[tuple[str, int]] = field(default_factory=list)
    null_group_count: int = 0
    assumptions: list[str] = field(default_factory=list)
    note_codes: list[str] = field(default_factory=list)
    filter_steps: list[dict[str, Any]] = field(default_factory=list)
    is_tier_b: bool = False
    candidates_total: int = 0
    candidates_checked: int = 0
    candidates_unverified: int = 0
    all_candidates_checked: bool = True
    rolled_back_steps: list[str] = field(default_factory=list)
    unverified_failed_batches: int = 0
    snapshots: list[list[str]] = field(default_factory=list)
    group_refs: list[int | None] = field(default_factory=list)


MAX_GROUP_ITEMS = 50


def encode_cursor(key: str | None, last_id: str) -> str:
    raw = json.dumps({"k": key, "id": last_id}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


def decode_cursor(cursor: str | None) -> tuple[str | None, str] | None:
    if not cursor or not isinstance(cursor, str):
        return None
    try:
        pad = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(pad.encode("ascii"))
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    last_id = data.get("id")
    k = data.get("k")
    if not isinstance(last_id, str) or not last_id:
        return None
    if k is not None and not isinstance(k, str):
        return None
    return k, last_id


def _fold_variants(term: str) -> list[str]:
    out: list[str] = []
    for v in query_umlaut_variants(term):
        fv = fold_search_text(v)
        if fv and fv not in out:
            out.append(fv)
    return out


def effective_type_terms(plan: AggregatePlan) -> list[str]:
    """Merged kind keywords (LLM terms + doc_type + known synonyms), or [] for generic documents."""
    raw: list[str] = [*plan.type_terms]
    dt = (plan.doc_type or "").strip()
    key = _SYNONYM_TO_KEY.get(dt.lower(), dt.lower()) if dt else ""
    if dt and fold_search_text(dt) not in _GENERIC_KIND_TERMS:
        raw.append(dt)
        raw.extend(_TYPE_SYNONYMS.get(key, []))
    elif not raw:
        return []
    else:
        raw.extend(_TYPE_SYNONYMS.get(key, []))

    out: list[str] = []
    for term in raw:
        s = " ".join(term.split())
        if not s or fold_search_text(s) in _GENERIC_KIND_TERMS:
            continue
        if s.lower() not in {x.lower() for x in out}:
            out.append(s)
    return out[:12]


def effective_exclude_terms(plan: AggregatePlan, type_terms: Sequence[str]) -> list[str]:
    dt = (plan.doc_type or "").strip().lower()
    key = _SYNONYM_TO_KEY.get(dt, dt)
    candidates = list(plan.exclude_terms) + list(_TYPE_EXCLUDES.get(key, []))
    type_folds = [fold_search_text(t) for t in type_terms]
    out: list[str] = []
    for term in candidates:
        s = " ".join(term.split())
        if not s:
            continue
        fs = fold_search_text(s)
        if any(fs == tf or (len(fs) >= 4 and fs in tf) for tf in type_folds):
            continue
        if s.lower() not in {x.lower() for x in out}:
            out.append(s)
    return out[:12]


def _like_any_patterns(terms: Sequence[str]) -> list[str]:
    patterns: list[str] = []
    for t in terms:
        for fv in _fold_variants(t):
            pat = f"%{fv}%"
            if pat not in patterns:
                patterns.append(pat)
    return patterns


def _title_like_clause(terms: Sequence[str], params: list[Any]) -> str:
    ors: list[str] = []
    for pat in _like_any_patterns(terms):
        inner = pat.strip("%")
        collapsed = f"%{ue_to_u_form(inner)}%"
        ors.append(
            "(doktok_fold(COALESCE(d.title, '')) LIKE %s "
            "OR doktok_fold(d.original_filename) LIKE %s "
            "OR replace(doktok_fold(COALESCE(d.title, '')), 'ue', 'u') LIKE %s "
            "OR replace(doktok_fold(d.original_filename), 'ue', 'u') LIKE %s)"
        )
        params.extend([pat, pat, collapsed, collapsed])
    return "(" + " OR ".join(ors) + ")" if ors else ""


_HONORIFICS = frozenset({"herr", "herrn", "frau", "dr", "med", "prof", "mr", "mrs", "ms"})


def _strip_honorifics(surface: str) -> str:
    kept: list[str] = []
    for tok in (surface or "").split():
        parts = [fold_search_text(p) for p in tok.split(".") if p.strip(".,")]
        if parts and all(p in _HONORIFICS for p in parts):
            continue
        cleaned = tok.strip(",")
        if cleaned:
            kept.append(cleaned)
    return " ".join(kept).strip()


def _person_doc_ids_for_tenant(
    tenant_id: str, plan: AggregatePlan, query_runner: QueryRunner, extra_assumptions: list[str]
) -> tuple[list[str], str]:
    role = plan.entity_role
    etype: str | None
    if role in ("person", "owner", "holder"):
        etype = "PERSON"
    elif role in ("org", "organization", "company"):
        etype = "ORG"
    else:
        etype = None
    raw_entity = (plan.entity or "").strip()
    cleaned_entity = _strip_honorifics(raw_entity)
    entity = cleaned_entity or raw_entity

    def _lookup(surface: str) -> list[str]:
        exact = _fold_variants(surface)
        patterns = _like_any_patterns([surface])
        if not exact or not patterns:
            return []
        et_sql = "AND e.entity_type = %s" if etype else ""
        at_sql = "AND a.entity_type = %s" if etype else ""
        q1: list[Any] = [tenant_id]
        if etype:
            q1.append(etype)
        q1.extend([exact, exact, patterns[0]])
        q2: list[Any] = [tenant_id]
        if etype:
            q2.append(etype)
        q2.extend([exact, patterns[0]])
        cid_rows = query_runner(
            "SELECT CASE WHEN e.canonical_id IS NULL OR e.canonical_id = e.id "
            "THEN e.id ELSE e.canonical_id END AS cid "
            "FROM kg_entities e WHERE e.tenant_id = %s "
            + et_sql
            + " AND (doktok_fold(e.normalized_value) = ANY(%s::text[]) "
            "OR doktok_fold(COALESCE(e.display_name, '')) = ANY(%s::text[]) "
            "OR doktok_fold(e.normalized_value) LIKE %s) "
            "UNION "
            "SELECT CASE WHEN e.canonical_id IS NULL OR e.canonical_id = e.id "
            "THEN e.id ELSE e.canonical_id END AS cid "
            "FROM kg_entity_aliases a "
            "JOIN kg_entities e ON e.tenant_id = a.tenant_id AND e.id = a.canonical_entity_id "
            "WHERE a.tenant_id = %s "
            + at_sql
            + " AND (doktok_fold(a.alias_normalized) = ANY(%s::text[]) "
            "OR doktok_fold(a.alias_normalized) LIKE %s)",
            [*q1, *q2],
        )
        canonical_ids = sorted({str(r["cid"]) for r in cid_rows if r.get("cid")})
        doc_ids: set[str] = set()
        if canonical_ids:
            m_rows = query_runner(
                "SELECT DISTINCT m.document_id AS doc_id FROM kg_entity_mentions m "
                "JOIN kg_entities e ON e.tenant_id = m.tenant_id AND e.id = m.canonical_entity_id "
                "WHERE m.tenant_id = %s "
                "AND CASE WHEN e.canonical_id IS NULL OR e.canonical_id = e.id "
                "THEN e.id ELSE e.canonical_id END = ANY(%s::text[])",
                [tenant_id, canonical_ids],
            )
            doc_ids.update(str(r["doc_id"]) for r in m_rows if r.get("doc_id"))
        de_et_sql = "AND entity_type = %s" if etype else ""
        de_params: list[Any] = [tenant_id]
        if etype:
            de_params.append(etype)
        de_params.extend([exact, patterns[0]])
        de_rows = query_runner(
            "SELECT DISTINCT document_id AS doc_id FROM document_entities WHERE tenant_id = %s "
            + de_et_sql
            + " AND (doktok_fold(normalized_value) = ANY(%s::text[]) "
            "OR doktok_fold(normalized_value) LIKE %s)",
            de_params,
        )
        doc_ids.update(str(r["doc_id"]) for r in de_rows if r.get("doc_id"))
        return sorted(doc_ids)

    ids = _lookup(entity)
    used_surface = entity
    if not ids and raw_entity and raw_entity != entity:
        raw_ids = _lookup(raw_entity)
        if raw_ids:
            ids = raw_ids
            used_surface = raw_entity
    parts = used_surface.split()
    if not ids and len(parts) >= 2 and len(parts[-1]) >= 3:
        alt = parts[-1]
        alt_ids = _lookup(alt)
        if alt_ids:
            ids = alt_ids
            used_surface = alt
            extra_assumptions.append(f"Entity matched by name part '{alt}'")
    return ids, used_surface


@dataclass
class _Where:
    sql: str
    params: list[Any]
    type_terms: list[str]
    exclude_terms: list[str]
    snippet_term: str
    person_doc_ids: list[str] | None
    entity_unresolved: bool = False


def _entity_text_fallback_clause(surface: str, params: list[Any]) -> str:
    ors: list[str] = []
    for pat in _like_any_patterns([surface]):
        inner = pat.strip("%")
        collapsed = f"%{ue_to_u_form(inner)}%"
        ors.append(
            "(doktok_fold(COALESCE(d.title, '')) LIKE %s "
            "OR doktok_fold(d.original_filename) LIKE %s "
            "OR doktok_fold(COALESCE(d.summary, '')) LIKE %s "
            "OR replace(doktok_fold(COALESCE(d.title, '')), 'ue', 'u') LIKE %s "
            "OR replace(doktok_fold(d.original_filename), 'ue', 'u') LIKE %s)"
        )
        params.extend([pat, pat, pat, collapsed, collapsed])
    tsq = build_fts_tsquery([surface], max_groups=6)
    if tsq:
        ors.append(
            "EXISTS (SELECT 1 FROM document_chunks c WHERE c.tenant_id = d.tenant_id "
            "AND c.document_id = d.id AND c.tsv @@ to_tsquery('simple', %s))"
        )
        params.append(tsq)
    return "(" + " OR ".join(ors) + ")" if ors else "FALSE"


def _build_where(
    tenant_id: str, plan: AggregatePlan, query_runner: QueryRunner, extra_assumptions: list[str]
) -> _Where:
    clauses: list[str] = ["d.tenant_id = %s", "d.status = 'active'"]
    params: list[Any] = [tenant_id]
    terms = effective_type_terms(plan)
    excludes = effective_exclude_terms(plan, terms)

    if terms:
        t_params: list[Any] = []
        title_clause = _title_like_clause(terms, t_params)
        fts_terms = list(terms) + [t.replace("u", "ue") for t in terms if "u" in t]
        tsq = build_fts_tsquery(fts_terms, max_groups=12)
        parts: list[str] = []
        p_list: list[Any] = []
        if plan.operation == "extremum" and not plan.semantic_criteria:
            if title_clause:
                clauses.append(title_clause)
                params.extend(t_params)
        else:
            if title_clause:
                parts.append(title_clause)
                p_list.extend(t_params)
            if tsq:
                parts.append(
                    "EXISTS (SELECT 1 FROM document_chunks c WHERE c.tenant_id = d.tenant_id "
                    "AND c.document_id = d.id AND c.tsv @@ to_tsquery('simple', %s))"
                )
                p_list.append(tsq)
            if parts:
                clauses.append("(" + " OR ".join(parts) + ")")
                params.extend(p_list)

    if excludes:
        title_excl_ors: list[str] = []
        excl_params: list[Any] = []
        for pat in _like_any_patterns(excludes):
            title_excl_ors.append("doktok_fold(COALESCE(d.title, '')) LIKE %s")
            excl_params.append(pat)
        clauses.append("NOT (" + " OR ".join(title_excl_ors) + ")")
        params.extend(excl_params)

    person_ids: list[str] | None = None
    entity_unresolved = False
    if plan.entity:
        person_ids, used_surface = _person_doc_ids_for_tenant(
            tenant_id, plan, query_runner, extra_assumptions
        )
        if person_ids:
            clauses.append("d.id = ANY(%s::text[])")
            params.append(person_ids)
        else:
            entity_unresolved = True
            surface = used_surface or plan.entity
            clauses.append(_entity_text_fallback_clause(surface, params))
            extra_assumptions.append(
                f"Entity '{surface}' not found in index entities; matched by text"
            )

    time_col = "d.document_date" if plan.time_field == "document_date" else "d.created_at::date"
    if plan.date_from:
        clauses.append(f"{time_col} >= %s::date")
        params.append(plan.date_from)
    if plan.date_to:
        clauses.append(f"{time_col} <= %s::date")
        params.append(plan.date_to)

    if plan.category:
        clauses.append(
            "EXISTS (SELECT 1 FROM document_category_links l "
            "JOIN categories cat ON cat.id = l.category_id AND cat.tenant_id = l.tenant_id "
            "WHERE l.tenant_id = d.tenant_id AND l.document_id = d.id AND cat.status = 'active' "
            "AND doktok_fold(cat.name) = ANY(%s::text[]))"
        )
        params.append(_fold_variants(plan.category) or [fold_search_text(plan.category)])

    for tag in plan.tags:
        clauses.append(
            "EXISTS (SELECT 1 FROM document_tags dt "
            "JOIN tags tg ON tg.id = dt.tag_id AND tg.tenant_id = dt.tenant_id "
            "WHERE dt.tenant_id = d.tenant_id AND dt.document_id = d.id "
            "AND tg.status = 'active' AND doktok_fold(tg.normalized) = ANY(%s::text[]))"
        )
        params.append(_fold_variants(tag) or [fold_search_text(tag)])

    snippet_candidates = terms or semantic_subject_terms(plan, max_terms=1)
    snippet_term = fold_search_text(max(snippet_candidates, key=len)) if snippet_candidates else ""
    return _Where(
        sql=" AND ".join(clauses),
        params=params,
        type_terms=terms,
        exclude_terms=excludes,
        snippet_term=snippet_term,
        person_doc_ids=person_ids,
        entity_unresolved=entity_unresolved,
    )


def _scope_label(w: _Where, plan: AggregatePlan) -> str:
    bits: list[str] = []
    if w.type_terms:
        bits.append(
            "title/filename kind match"
            if plan.operation == "extremum"
            else "title/filename or full-text kind match"
        )
    else:
        bits.append("all active documents")
    if w.person_doc_ids is not None:
        bits.append(
            "entity text fallback" if w.entity_unresolved else "person/entity mention filter"
        )
    if w.exclude_terms:
        bits.append("title exclusions applied")
    if plan.date_from or plan.date_to:
        bits.append("date range filter")
    return " + ".join(bits)


def _row_from_dict(r: dict[str, Any]) -> AggregateDocItem:
    dd = r.get("document_date")
    if isinstance(dd, datetime):
        dd = dd.date()
    ca = r.get("created_at")
    return AggregateDocItem(
        document_id=str(r.get("document_id") or r.get("id") or ""),
        title=r.get("title") if isinstance(r.get("title"), str) else None,
        original_filename=str(r.get("original_filename") or ""),
        document_date=dd if isinstance(dd, date) else None,
        created_at=ca if isinstance(ca, datetime) else None,
        snippet=str(r.get("snippet") or ""),
        page_start=r.get("page_start") if isinstance(r.get("page_start"), int) else None,
        chunk_id=r.get("chunk_id") if isinstance(r.get("chunk_id"), str) else None,
        person_names=[str(x) for x in (r.get("person_names") or []) if x],
        category_names=[str(x) for x in (r.get("category_names") or []) if x],
    )


def _sort_iso(item: AggregateDocItem, time_field: str) -> str | None:
    val: date | datetime | None
    val = item.document_date if time_field == "document_date" else item.created_at
    return val.isoformat() if val is not None else None


def semantic_subject_terms(plan: AggregatePlan, max_terms: int = 3) -> list[str]:
    """Distinctive folded subject keywords from ``semantic_criteria`` for SQL prefiltering."""
    return distinctive_topic_terms(plan.semantic_criteria or "", min_len=5, max_terms=max_terms)


def topic_prefilter_clause(terms: Sequence[str], *, mode: str = "and") -> tuple[str, list[Any]]:
    """Doc-level topic tsquery clause: each term matches title or any chunk (cross-page safe)."""
    clean = list(dict.fromkeys(t for t in terms if t))[:4]
    if not clean:
        return "", []
    parts: list[str] = []
    params: list[Any] = []
    for term in clean:
        tsq = build_fts_tsquery([term], max_groups=2)
        if not tsq:
            continue
        parts.append(
            "(d.title_tsv @@ to_tsquery('simple', %s) OR EXISTS ("
            "SELECT 1 FROM document_chunks c WHERE c.tenant_id = d.tenant_id "
            "AND c.document_id = d.id AND c.tsv @@ to_tsquery('simple', %s)))"
        )
        params.extend([tsq, tsq])
    if not parts:
        return "", []
    joiner = " AND " if mode == "and" else " OR "
    return "(" + joiner.join(parts) + ")", params


def _row_select_sql(w: _Where) -> str:
    cat_col = (
        ", (SELECT COALESCE(array_agg(DISTINCT c.name), '{}'::text[]) "
        "FROM document_category_links l JOIN categories c ON c.id = l.category_id "
        "AND c.tenant_id = l.tenant_id WHERE l.tenant_id = d.tenant_id AND l.document_id = d.id) "
        "AS category_names"
    )
    return (
        "SELECT d.id AS document_id, d.title, d.original_filename, d.document_date, d.created_at, "
        "ch.chunk_id, ch.snippet, ch.page_start, "
        "(SELECT COALESCE(array_agg(DISTINCT de.normalized_value), '{}'::text[]) "
        "FROM document_entities de WHERE de.tenant_id = d.tenant_id AND de.document_id = d.id "
        "AND de.entity_type = 'PERSON') AS person_names"
        f"{cat_col} "
        "FROM documents d LEFT JOIN LATERAL ("
        "SELECT c.id AS chunk_id, c.page_start, left(c.text, 900) AS snippet "
        "FROM document_chunks c WHERE c.tenant_id = d.tenant_id AND c.document_id = d.id "
        "ORDER BY CASE WHEN doktok_fold(c.text) ~ %s THEN 0 "
        "WHEN position(%s IN doktok_fold(left(c.text, 4000))) > 0 THEN 1 ELSE 2 END, "
        "position(%s IN doktok_fold(left(c.text, 4000))) ASC NULLS LAST, "
        "c.page_start NULLS LAST, c.id ASC LIMIT 1"
        ") ch ON TRUE"
    )


def _fetch_page(
    plan: AggregatePlan,
    w: _Where,
    query_runner: QueryRunner,
    limit: int,
    *,
    no_limit: bool = False,
) -> list[AggregateDocItem]:
    order_dir = "ASC" if plan.order == "asc" else "DESC"
    sort_col = "d.document_date" if plan.time_field == "document_date" else "d.created_at"
    ctype = "date" if plan.time_field == "document_date" else "timestamptz"
    clauses = [w.sql]
    extra_list: list[Any] = []

    if plan.cursor:
        cur = decode_cursor(plan.cursor)
        if cur is not None:
            k, last_id = cur
            if k is not None:
                cmp = ">" if plan.order == "asc" else "<"
                clauses.append(
                    f"({sort_col} {cmp} %s::{ctype} OR ({sort_col} = %s::{ctype} AND d.id > %s) "
                    f"OR {sort_col} IS NULL)"
                )
                extra_list.extend([k, k, last_id])
            else:
                clauses.append(f"({sort_col} IS NULL AND d.id > %s)")
                extra_list.append(last_id)
    offset_sql = " OFFSET %s" if plan.offset else ""
    limit_sql = "" if no_limit else f"{offset_sql} LIMIT %s"
    snippet_pattern = (
        re.escape(w.snippet_term) + r"[^0-9]{0,8}[0-9]+[.,][0-9]" if w.snippet_term else ""
    )
    all_params: list[Any] = [
        snippet_pattern,
        w.snippet_term,
        w.snippet_term,
        *w.params,
        *extra_list,
    ]
    if plan.offset and not no_limit:
        all_params.append(plan.offset)
    if not no_limit:
        all_params.append(limit)
    sql = (
        _row_select_sql(w)
        + f" WHERE {w.sql}"
        + ("".join(f" AND {c}" for c in clauses[1:]))
        + f" ORDER BY {sort_col} {order_dir} NULLS LAST, d.id ASC"
        + limit_sql
    )
    params = all_params

    rows = query_runner(sql, params)
    return [_row_from_dict(r) for r in rows]


@dataclass
class _GroupComputation:
    groups: list[tuple[str, int]]
    null_count: int
    rep_doc_ids: list[str | None]


def _compute_groups(
    plan: AggregatePlan,
    w: _Where,
    total_count: int,
    query_runner: QueryRunner,
    group_row_cap: int = 2000,
) -> _GroupComputation:
    """Compute group counts in SQL over ALL matches; return aligned representative doc ids.

    ``group_row_cap`` is accepted for signature compatibility and ignored for counting.
    """
    del group_row_cap
    gb = plan.group_by or "person"
    if gb in ("month", "year"):
        time_col = "d.document_date" if plan.time_field == "document_date" else "d.created_at"
        fmt = "YYYY-MM" if gb == "month" else "YYYY"
        rows = query_runner(
            f"SELECT to_char(date_trunc('{gb}', {time_col}), '{fmt}') AS grp, "
            f"COUNT(DISTINCT d.id) AS n, "
            f"(array_agg(d.id ORDER BY d.id))[1] AS rep_doc_id "
            f"FROM documents d WHERE {w.sql} "
            f"AND {time_col} IS NOT NULL GROUP BY grp ORDER BY grp ASC",
            w.params,
        )
        groups: list[tuple[str, int]] = []
        rep_ids: list[str | None] = []
        for r in rows:
            if r.get("grp"):
                groups.append((str(r["grp"]), int(r["n"])))
                rep_ids.append(str(r["rep_doc_id"]) if r.get("rep_doc_id") is not None else None)
        null_row = query_runner(
            f"SELECT COUNT(DISTINCT d.id) AS n FROM documents d WHERE {w.sql} "
            f"AND {time_col} IS NULL",
            w.params,
        )
        null_n = int(null_row[0]["n"]) if null_row else 0
        return _GroupComputation(groups, null_n, rep_ids)

    if gb == "category":
        rows = query_runner(
            "SELECT gc.name AS grp, COUNT(DISTINCT d.id) AS n, "
            "(array_agg(d.id ORDER BY d.id))[1] AS rep_doc_id "
            "FROM documents d "
            "JOIN document_category_links gl ON gl.tenant_id = d.tenant_id "
            "AND gl.document_id = d.id "
            "JOIN categories gc ON gc.id = gl.category_id AND gc.tenant_id = gl.tenant_id "
            f"WHERE {w.sql} GROUP BY gc.name ORDER BY n DESC, gc.name ASC",
            w.params,
        )
    else:
        rows = query_runner(
            "SELECT ge.normalized_value AS grp, COUNT(DISTINCT d.id) AS n, "
            "(array_agg(d.id ORDER BY d.id))[1] AS rep_doc_id "
            "FROM documents d "
            "JOIN document_entities ge ON ge.tenant_id = d.tenant_id "
            "AND ge.document_id = d.id AND ge.entity_type = 'PERSON' "
            f"WHERE {w.sql} AND ge.normalized_value <> '' "
            "GROUP BY ge.normalized_value ORDER BY n DESC, ge.normalized_value ASC",
            w.params,
        )
    groups = []
    rep_ids = []
    for r in rows:
        if r.get("grp"):
            groups.append((str(r["grp"]), int(r["n"])))
            rep_ids.append(str(r["rep_doc_id"]) if r.get("rep_doc_id") is not None else None)
    return _GroupComputation(groups, 0, rep_ids)


def _hydrate_group_representatives(
    plan: AggregatePlan,
    w: _Where,
    comp: _GroupComputation,
    query_runner: QueryRunner,
) -> tuple[list[AggregateDocItem], list[int | None]]:
    """Fetch representative docs in one batched query; align group_refs with result.items."""
    non_null_ids = list(dict.fromkeys(r for r in comp.rep_doc_ids if r))[:MAX_GROUP_ITEMS]
    by_doc: dict[str, AggregateDocItem] = {}
    if non_null_ids:
        w_rep = replace(
            w,
            sql=f"({w.sql}) AND d.id = ANY(%s::text[])",
            params=[*w.params, non_null_ids],
        )
        fetched = _fetch_page(plan, w_rep, query_runner, len(non_null_ids))
        by_doc = {it.document_id: it for it in fetched}
    items: list[AggregateDocItem] = []
    group_refs: list[int | None] = []
    for i in range(len(comp.groups)):
        rid = comp.rep_doc_ids[i] if i < len(comp.rep_doc_ids) else None
        it = by_doc.get(rid) if rid else None
        if it is not None and len(items) < MAX_GROUP_ITEMS:
            items.append(it)
            group_refs.append(len(items))
        else:
            group_refs.append(None)
    return items, group_refs


def execute_aggregate(
    plan: AggregatePlan,
    query_runner: QueryRunner,
    *,
    judge: JudgeFn | None = None,
    candidate_cap: int = 400,
    judge_batch_size: int = 20,
    judge_max_calls: int = 12,
    tenant_id: str = "",
    judge_budget: JudgeCallBudget | None = None,
    statement_timeout_ms: int | None = 15000,
    group_row_cap: int = 2000,
) -> AggregateResult:
    """Execute an ``AggregatePlan`` under a statement timeout and optional shared judge budget.

    ``group_row_cap`` is kept for call compatibility and ignored: group counts are computed by
    SQL ``GROUP BY`` over all matching rows.
    """
    with statement_timeout(query_runner, statement_timeout_ms):
        return _execute_aggregate_impl(
            plan,
            query_runner,
            judge=judge,
            candidate_cap=candidate_cap,
            judge_batch_size=judge_batch_size,
            judge_max_calls=judge_max_calls,
            tenant_id=tenant_id,
            judge_budget=judge_budget,
            group_row_cap=group_row_cap,
        )


def _execute_aggregate_impl(
    plan: AggregatePlan,
    query_runner: QueryRunner,
    *,
    judge: JudgeFn | None = None,
    candidate_cap: int = 400,
    judge_batch_size: int = 20,
    judge_max_calls: int = 12,
    tenant_id: str = "",
    judge_budget: JudgeCallBudget | None = None,
    group_row_cap: int = 2000,
) -> AggregateResult:
    """Execute an ``AggregatePlan`` exactly in SQL (Tier A); Tier B hook for semantic criteria."""
    if plan.semantic_criteria and judge is not None:
        from doktok_core.aggregation.semantic_executor import execute_semantic_aggregate

        return execute_semantic_aggregate(
            plan,
            query_runner,
            judge=judge,
            candidate_cap=candidate_cap,
            judge_batch_size=judge_batch_size,
            judge_max_calls=judge_max_calls,
            tenant_id=tenant_id,
            judge_budget=judge_budget,
        )

    extra_assumptions: list[str] = []
    note_codes: list[str] = []
    if plan.semantic_criteria and judge is None:
        note_codes.append("semantic_unavailable")
    if plan.cursor and decode_cursor(plan.cursor) is None:
        note_codes.append("invalid_cursor")
    w = _build_where(tenant_id, plan, query_runner, extra_assumptions)
    if w.entity_unresolved:
        note_codes.append("entity_not_resolved")
    scope_label = _scope_label(w, plan)

    count_row = query_runner(
        f"SELECT COUNT(DISTINCT d.id) AS n FROM documents d WHERE {w.sql}", w.params
    )
    total_count = int(count_row[0]["n"]) if count_row else 0

    null_date_count = 0
    if plan.time_field == "document_date":
        nd_row = query_runner(
            f"SELECT COUNT(DISTINCT d.id) AS n FROM documents d "
            f"WHERE {w.sql} AND d.document_date IS NULL",
            w.params,
        )
        null_date_count = int(nd_row[0]["n"]) if nd_row else 0

    group_counts: list[tuple[str, int]] = []
    group_refs: list[int | None] = []
    null_group_count = 0
    has_more = False
    next_cursor: str | None = None

    if plan.operation == "group_count":
        comp = _compute_groups(plan, w, total_count, query_runner, group_row_cap=group_row_cap)
        group_counts = comp.groups
        null_group_count = comp.null_count
        items, group_refs = _hydrate_group_representatives(plan, w, comp, query_runner)
    else:
        fetch_n = min(plan.limit, 30) if plan.operation == "count" else plan.limit + 1
        page_items = _fetch_page(plan, w, query_runner, fetch_n)
        if plan.operation == "count":
            items = page_items[: min(plan.limit, 30)]
        else:
            items = page_items[: plan.limit]
            has_more = len(page_items) > plan.limit
            if has_more and items:
                last = items[-1]
                next_cursor = encode_cursor(_sort_iso(last, plan.time_field), last.document_id)

    return AggregateResult(
        plan=plan,
        operation=plan.operation,
        total_count=total_count,
        returned_count=len(items),
        items=items,
        has_more=has_more,
        next_cursor=next_cursor,
        scope_label=scope_label,
        sample_doc_ids=[it.document_id for it in items],
        null_date_count=null_date_count,
        group_counts=group_counts,
        group_refs=group_refs,
        null_group_count=null_group_count,
        assumptions=extra_assumptions,
        note_codes=note_codes,
        is_tier_b=False,
        candidates_total=total_count,
        candidates_checked=total_count,
        candidates_unverified=0,
        all_candidates_checked=True,
    )
