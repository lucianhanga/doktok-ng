"""Scoped money aggregation planner, scope gate, candidate discovery and grounded answer (Phase 1).

Replaces the unguarded global ``direction='debit'`` sum with a narrow-first pipeline: a
multilingual money gate -> typed ``ScopedAggregatePlan`` -> deterministic scope gate (merchant,
item topic, or bounded <=366-day date window required) -> verified active candidate documents for
topical queries -> exact SQL aggregation materialized within a row budget with outlier quarantine
and per-doc citations.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from statistics import median
from typing import Any, Literal, Self

from doktok_contracts.schemas import (
    AggregationIntent,
    Citation,
    ExtractedRecord,
    RagAnswer,
    TraceStep,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from doktok_core.aggregation.query_executor import JudgeCallBudget
from doktok_core.aggregation.query_plan import _FALSE_POSITIVE_RE
from doktok_core.chat.pipeline_common import parse_first_json
from doktok_core.db_statement_timeout import statement_timeout_scope
from doktok_core.search_fold import fold_search_text

DEFAULT_ROW_BUDGET = 300
ABSOLUTE_SUSPECT_MINOR = 1_000_000_000  # 10,000,000.00 currency units
MAX_INLINE_CITATIONS = 50
_LLM_BATCH_SIZE = 20

_DIRECTION_DEBIT_RE = re.compile(
    r"spend|spent|spending|pay|paid|payment|expense|ausgab|ausgeg|bezahl|kosten|cheltu|plata|plătit|platit",
    re.IGNORECASE,
)
_DIRECTION_CREDIT_RE = re.compile(
    r"income|received|revenue|einnahm|erhalt|eingegang|venit|primit",
    re.IGNORECASE,
)

_MONEY_INTENT_RE = re.compile(
    r"(\bhow much\b|\btotal (?:spend|spending|amount|cost|costs|expenses|paid)\b"
    r"|\b(?:spend|spent|spending)\b|\bpaid for\b|\bpay for\b|\bexpenses total\b"
    r"|\bwie viel\b|\bausgegeben\b|\bbezahlt\b|\bgezahlt\b|\bkosten\b"
    r"|\bgesamtbetrag\b|\bgesamtausgaben\b"
    r"|c[âa]t\b|\bcheltuit\b|\bpl[ăa]tit\b|\bsuma total[ăa]\b|\bcostul total\b)",
    re.IGNORECASE,
)

_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_WORD_COUNTS = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}


class ScopedAggregatePlan(BaseModel):
    """Typed money aggregation plan with topic/merchant/date narrowing and unmapped-term guard."""

    model_config = ConfigDict(extra="ignore")

    is_money_aggregate: bool = True
    measure: Literal["sum", "count"] = "sum"
    direction: Literal["debit", "credit"] | None = None
    merchant: str | None = None
    currency: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    time_basis: Literal["payment_date", "document_date"] = "payment_date"
    topic_terms: list[str] = Field(default_factory=list, max_length=12)
    exclude_terms: list[str] = Field(default_factory=list, max_length=12)
    match_scope: Literal["record", "document"] = "record"
    expected_document_count: int | None = Field(default=None, ge=1, le=1000)
    unmapped_terms: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list, max_length=12)

    @field_validator("currency", mode="before")
    @classmethod
    def _clean_currency(cls, v: object) -> str | None:
        if isinstance(v, str):
            code = v.strip().upper()
            return code if _CURRENCY_RE.match(code) else None
        return None

    @field_validator("direction", mode="before")
    @classmethod
    def _clean_direction(cls, v: object) -> str | None:
        if isinstance(v, str):
            d = v.strip().lower()
            return d if d in ("debit", "credit") else None
        return None

    @field_validator("merchant", mode="before")
    @classmethod
    def _clean_merchant(cls, v: object) -> object:
        if isinstance(v, str):
            return v.strip() or None
        return v

    @field_validator("date_from", "date_to", mode="before")
    @classmethod
    def _clean_date(cls, v: object) -> object:
        if isinstance(v, str):
            s = v.strip()
            return date.fromisoformat(s) if s else None
        return v

    @field_validator("topic_terms", "exclude_terms", mode="before")
    @classmethod
    def _clean_terms(cls, v: object) -> list[str]:
        if isinstance(v, str):
            v = [v]
        if not isinstance(v, list):
            return []
        out: list[str] = []
        seen: set[str] = set()
        for item in v:
            if not isinstance(item, str):
                continue
            phrase = item.strip()[:80].strip()
            key = phrase.casefold()
            if phrase and key not in seen:
                seen.add(key)
                out.append(phrase)
            if len(out) >= 12:
                break
        return out

    @field_validator("assumptions", mode="before")
    @classmethod
    def _clean_assumptions(cls, v: object) -> list[str]:
        if not isinstance(v, list):
            return []
        return [str(x).strip()[:200] for x in v if str(x).strip()][:12]

    @field_validator("unmapped_terms", mode="before")
    @classmethod
    def _clean_unmapped(cls, v: object) -> list[str]:
        if not isinstance(v, list):
            return []
        return [str(x).strip() for x in v if str(x).strip()]

    @model_validator(mode="after")
    def _check_date_order(self) -> Self:
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from must be <= date_to")
        return self


_PLAN_PROMPT = """Convert the user's money question into ONE JSON object for a transaction database.
Reply with ONLY a JSON object (no prose, no markdown fences):
{{"is_money_aggregate": true|false, "measure": "sum"|"count",
"direction": "debit"|"credit"|null, "merchant": string|null, "currency": string|null,
"date_from": "YYYY-MM-DD"|null, "date_to": "YYYY-MM-DD"|null,
"time_basis": "payment_date"|"document_date", "topic_terms": [string],
"exclude_terms": [string], "match_scope": "record"|"document",
"expected_document_count": integer|null, "unmapped_terms": [string], "assumptions": [string]}}

Today's date is {today} (use it to resolve relative months/dates).
Rules:
- is_money_aggregate is true only when the user asks for a total money amount or a count of
  payments/expenses. Otherwise false.
- measure is "sum" for totals of money and "count" for how many payments/records.
- direction is "debit" for spending/paid, "credit" for income/refunds received, else null.
- merchant is ONLY an actual shop/payee/person/company payee (e.g. "Rewe", "Block House").
  NEVER put an item/product noun (like "chairs") into merchant.
- currency is a 3-letter ISO code (e.g. "EUR") if stated, else null.
- date_from/date_to are inclusive ISO dates (for a month use 1st and last day, e.g. 2026-12-01 to
  2026-12-31). Resolve a bare month name (like "December") to its most recent occurrence relative
  to {today} and add an assumption string such as "Assumed December 2026". NEVER leave an explicitly
  stated date expression null: if you cannot resolve it, put that phrase in unmapped_terms.
- time_basis is "payment_date" when the user asks how much they paid/spent in a period; use
  "document_date" only when explicitly asking about invoices/receipts dated in that period.
- Put target item/topic/product nouns in topic_terms PLUS up to 5 concise singular/plural/synonym
  variants and translations for a multilingual English/German/Romanian corpus (for example "chairs"
  -> ["chairs", "chair", "Stuhl", "Stühle", "Lederstuhl", "scaune"]). Max 12 terms.
- match_scope is "record" (default, safe) when the item is a specific product/line and invoices may
  list other items; use "document" only when the topic spans whole documents (e.g. transport topic).
- expected_document_count: integer 1..1000 if the user states how many invoices/documents expected
  ("there should be two invoices" -> 2), else null.
- unmapped_terms: any meaningful filter condition in the question you could not express in the
  fields above; [] when everything meaningful was mapped.
- exclude_terms: terms that must exclude a payment/document; [] when none.
{history_block}
Question: {question}
JSON:"""

_JUDGE_PROMPT = """You verify candidate documents for a scoped money aggregation.
Requested topic terms: {topic}
Merchant filter (if any): {merchant}
Below is a JSON list of candidate documents (document_id, title, summary, matching record snippets).
Decide which candidate documents plausibly contain payments, invoices or receipts for the requested
item/topic (exclude incidental mentions of unrelated topics). Return ONLY JSON:
{{"keep": ["document_id", ...]}} listing only document_ids from the input list.
Candidates:
{items}
JSON:"""


def looks_like_money_aggregation(question: str) -> bool:
    """Multilingual money-intent gate; skips page/installment/last-payment false positives."""
    q = (question or "").strip()
    if not q or _FALSE_POSITIVE_RE.search(q):
        return False
    return bool(_MONEY_INTENT_RE.search(q))


def _coerce_expected_count(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        s = value.strip().lower()
        if s.isdigit():
            return int(s)
        return _WORD_COUNTS.get(s)
    return None


def plan_scoped_aggregate(
    question: str,
    chat_model: Any,
    *,
    today: date,
    history_text: str = "",
) -> ScopedAggregatePlan | None:
    """Run the single JSON-only money planner turn; returns None on non-money or any failure."""
    q = (question or "").strip()
    if not q or _FALSE_POSITIVE_RE.search(q):
        return None
    history_block = (
        f"Recent conversation context:\n{history_text.strip()}\n" if history_text.strip() else ""
    )
    prompt = _PLAN_PROMPT.format(today=today.isoformat(), history_block=history_block, question=q)
    try:
        reply = chat_model.complete(prompt)
        data = parse_first_json(str(reply))
        if not isinstance(data, dict):
            return None
        mapped = dict(data)
        if "is_money_aggregate" not in mapped:
            mapped["is_money_aggregate"] = bool(mapped.get("is_aggregation", False))
        if "measure" not in mapped:
            mapped["measure"] = "count" if mapped.get("operation") == "count" else "sum"
        if "expected_document_count" in mapped:
            mapped["expected_document_count"] = _coerce_expected_count(
                mapped["expected_document_count"]
            )
        plan = ScopedAggregatePlan.model_validate(mapped)
    except Exception:  # noqa: BLE001 - planner failures always fall back to normal chat
        return None
    if not plan.is_money_aggregate:
        return None
    return normalize_money_direction(plan, q)


def normalize_money_direction(plan: ScopedAggregatePlan, question: str) -> ScopedAggregatePlan:
    """Resolve explicit money flow direction when planner returned null; never mix flows.

    Existing ``debit``/``credit`` preserved. Spend/pay/expense phrasing (EN/DE/RO) defaults to
    ``debit``; income/received phrasing to ``credit``; unresolved neutral wording stays ``None``
    (which ``passes_scope_gate`` rejects).
    """
    if plan.direction in ("debit", "credit"):
        return plan
    combined = f"{fold_search_text(question or '')} {(question or '').lower()}"
    if _DIRECTION_DEBIT_RE.search(combined):
        return plan.model_copy(update={"direction": "debit"})
    if _DIRECTION_CREDIT_RE.search(combined):
        return plan.model_copy(update={"direction": "credit"})
    return plan


def passes_scope_gate(plan: ScopedAggregatePlan) -> tuple[bool, str | None]:
    """Fail closed unless direction resolved and merchant/topic/bounded date scope present."""
    if not plan.is_money_aggregate:
        return False, "not a money aggregation plan"
    if plan.direction not in ("debit", "credit"):
        return False, "money direction unresolved"
    if plan.unmapped_terms:
        return False, "unmapped filter terms: " + ", ".join(plan.unmapped_terms)
    if plan.merchant and plan.merchant.strip():
        return True, None
    if plan.topic_terms:
        return True, None
    if plan.date_from and plan.date_to:
        span = (plan.date_to - plan.date_from).days
        if 0 <= span <= 366:
            return True, None
    return False, "requires merchant, topic terms, or a date range spanning at most 366 days"


def _like_contains(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _like_patterns(terms: Sequence[str]) -> list[str]:
    return [_like_contains(fold_search_text(t)) for t in terms if t and t.strip()]


def build_candidate_doc_sql(
    plan: ScopedAggregatePlan, cap: int, tenant_id: str | None = None
) -> tuple[str, list[Any]]:
    """Parameterized active-document topic candidate query (ORDER BY d.id LIMIT cap+1).

    When ``tenant_id`` is given its param leads the params list; otherwise ``%s`` is first and the
    caller prepends ``tenant_id``.
    """
    where: list[str] = ["d.tenant_id = %s", "d.status = 'active'"]
    params: list[Any] = [tenant_id] if tenant_id is not None else []
    if plan.time_basis == "document_date":
        if plan.date_from:
            where.append("d.document_date >= %s")
            params.append(plan.date_from)
        if plan.date_to:
            where.append("d.document_date <= %s")
            params.append(plan.date_to)
    elif plan.date_from or plan.date_to:
        er_bounds = ["er.document_id = d.id", "er.tenant_id = d.tenant_id"]
        if plan.date_from:
            er_bounds.append("er.occurred_on >= %s")
            params.append(plan.date_from)
        if plan.date_to:
            er_bounds.append("er.occurred_on <= %s")
            params.append(plan.date_to)
        where.append(
            "EXISTS (SELECT 1 FROM extracted_records er WHERE " + " AND ".join(er_bounds) + ")"
        )

    patterns = _like_patterns(plan.topic_terms)
    if patterns:
        term_groups: list[str] = []
        for pat in patterns:
            term_groups.append(
                "(doktok_fold(COALESCE(d.title, '')) LIKE %s"
                " OR doktok_fold(COALESCE(d.summary, '')) LIKE %s"
                " OR doktok_fold(COALESCE(d.original_filename, '')) LIKE %s"
                " OR EXISTS (SELECT 1 FROM document_chunks c WHERE c.document_id = d.id"
                " AND c.tenant_id = d.tenant_id AND doktok_fold(c.text) LIKE %s)"
                " OR EXISTS (SELECT 1 FROM extracted_records er WHERE er.document_id = d.id"
                " AND er.tenant_id = d.tenant_id AND ("
                "doktok_fold(COALESCE(er.description, '')) LIKE %s"
                " OR doktok_fold(er.raw_text) LIKE %s)))"
            )
            params.extend([pat] * 6)
        where.append("(" + " OR ".join(term_groups) + ")")

    sql = (
        "SELECT d.id AS document_id, d.title AS title, "
        "LEFT(COALESCE(d.summary, ''), 200) AS summary "
        "FROM documents d WHERE " + " AND ".join(where) + " ORDER BY d.id LIMIT %s"
    )
    params.append(cap + 1)
    return sql, params


def _build_record_snippets_sql(topic_terms: Sequence[str]) -> tuple[str, list[Any]]:
    pats = _like_patterns(topic_terms)
    topic_filter = ""
    params_tail: list[Any] = []
    if pats:
        col = "doktok_fold(COALESCE(er.description, '') || ' ' || COALESCE(er.raw_text, ''))"
        topic_filter = " AND (" + " OR ".join(f"{col} LIKE %s" for _ in pats) + ")"
        params_tail = list(pats)
    sql = (
        "SELECT document_id, raw_text, description, occurred_on, amount_minor, currency FROM ("
        "SELECT er.document_id, er.raw_text, er.description, er.occurred_on, er.amount_minor, "
        "er.currency, ROW_NUMBER() OVER (PARTITION BY er.document_id "
        "ORDER BY er.occurred_on DESC NULLS LAST, er.id) AS rn "
        "FROM extracted_records er WHERE er.tenant_id = %s "
        f"AND er.document_id = ANY(%s){topic_filter}"
        ") ranked WHERE rn <= 3"
    )
    return sql, params_tail


@dataclass
class CandidateScreenResult:
    """Full topical candidate screening outcome with exact candidate/verified totals."""

    verified_ids: list[str]
    truncated: bool
    candidate_total: int
    screened_total: int


def screen_and_verify_candidate_docs(
    plan: ScopedAggregatePlan,
    run_sql: Callable[[str, Sequence[Any]], list[dict[str, Any]]],
    chat_model: Any,
    tenant_id: str,
    *,
    cap: int = 300,
    judge_max_calls: int = 12,
    judge_budget: JudgeCallBudget | None = None,
    statement_timeout_ms: int = 15000,
) -> CandidateScreenResult:
    """Screen ALL candidate docs in batches of 20 within shared judge budget; fail closed.

    Any budget exhaustion, cap overflow, judge exception or malformed judge JSON returns
    ``truncated=True`` and never retains unverified batch IDs. ``truncated=False`` is returned
    only after every candidate batch has been verified.
    """
    sql, params = build_candidate_doc_sql(plan, cap, tenant_id)
    with statement_timeout_scope(statement_timeout_ms):
        rows = run_sql(sql, params)
    ordered_ids: list[str] = []
    by_id: dict[str, dict[str, Any]] = {}
    for r in rows:
        doc_id = str(r["document_id"])
        if doc_id not in by_id:
            ordered_ids.append(doc_id)
            by_id[doc_id] = r
    candidate_total = len(ordered_ids)
    if candidate_total > cap:
        return CandidateScreenResult([], True, candidate_total, 0)
    if not ordered_ids:
        return CandidateScreenResult([], False, 0, 0)
    if chat_model is None:
        return CandidateScreenResult(list(ordered_ids), False, candidate_total, candidate_total)

    snippets_by_doc: dict[str, list[str]] = {}
    try:
        ssql, stail = _build_record_snippets_sql(plan.topic_terms)
        with statement_timeout_scope(statement_timeout_ms):
            srows = run_sql(ssql, [tenant_id, list(ordered_ids), *stail])
        for sr in srows:
            doc_id = str(sr["document_id"])
            bucket = snippets_by_doc.setdefault(doc_id, [])
            if len(bucket) < 3:
                text = (sr.get("description") or sr.get("raw_text") or "").strip()
                amt = sr.get("amount_minor")
                cur = sr.get("currency") or ""
                amt_str = _fmt_amount(int(amt)) if amt is not None else ""
                snippet = f"{sr.get('occurred_on') or ''} {text} {amt_str} {cur}".strip()
                bucket.append(snippet[:240])
    except Exception:  # noqa: BLE001 - snippets are optional context for the judge
        snippets_by_doc = {}

    budget = judge_budget or JudgeCallBudget(judge_max_calls)
    verified: list[str] = []
    for start in range(0, candidate_total, _LLM_BATCH_SIZE):
        if not budget.consume(1):
            return CandidateScreenResult([], True, candidate_total, len(verified))
        batch_ids = ordered_ids[start : start + _LLM_BATCH_SIZE]
        items = [
            {
                "document_id": did,
                "title": by_id[did].get("title"),
                "summary": by_id[did].get("summary"),
                "records": snippets_by_doc.get(did, []),
            }
            for did in batch_ids
        ]
        prompt = _JUDGE_PROMPT.format(
            topic=", ".join(plan.topic_terms),
            merchant=plan.merchant or "(none)",
            items=json.dumps(items, ensure_ascii=False, default=str),
        )
        try:
            reply = chat_model.complete(prompt)
            parsed = parse_first_json(str(reply))
            if not isinstance(parsed, dict) or not isinstance(parsed.get("keep"), list):
                raise ValueError("invalid judge payload")
            keep_set = {str(x) for x in parsed["keep"]}
        except Exception:  # noqa: BLE001 - judge failure fails CLOSED (never keep unverified IDs)
            return CandidateScreenResult([], True, candidate_total, len(verified))
        verified.extend(did for did in batch_ids if did in keep_set)
    return CandidateScreenResult(verified, False, candidate_total, candidate_total)


def find_and_verify_candidate_docs(
    plan: ScopedAggregatePlan,
    run_sql: Callable[[str, Sequence[Any]], list[dict[str, Any]]],
    chat_model: Any,
    tenant_id: str,
    *,
    cap: int = 300,
    judge_max_calls: int = 12,
    judge_budget: JudgeCallBudget | None = None,
    statement_timeout_ms: int = 15000,
) -> tuple[list[str], bool]:
    """Backward-compatible 2-tuple wrapper over ``screen_and_verify_candidate_docs``."""
    res = screen_and_verify_candidate_docs(
        plan,
        run_sql,
        chat_model,
        tenant_id,
        cap=cap,
        judge_max_calls=judge_max_calls,
        judge_budget=judge_budget,
        statement_timeout_ms=statement_timeout_ms,
    )
    return res.verified_ids, res.truncated


def _fmt_amount(minor: int) -> str:
    """Exact cents formatting; thousands separator only for |amount| >= 1,000.00."""
    sign = "-" if minor < 0 else ""
    a = abs(minor)
    whole, frac = divmod(a, 100)
    if a >= 100000:
        return f"{sign}{whole:,}.{frac:02d}"
    return f"{sign}{whole}.{frac:02d}"


def _fmt_money_cur(minor: int, currency: str | None) -> str:
    return f"{_fmt_amount(minor)} {currency or ''}".strip()


def _row_label(r: ExtractedRecord) -> str:
    text = (r.description or r.raw_text or "").strip()
    return text or "(record)"


def _row_date(r: ExtractedRecord) -> str:
    return r.occurred_on.isoformat() if r.occurred_on else "(no date)"


def _is_suspect_amount(minor: int | None) -> bool:
    return minor is not None and abs(minor) >= ABSOLUTE_SUSPECT_MINOR


def _quarantine_outliers(
    rows: list[ExtractedRecord],
) -> tuple[list[ExtractedRecord], list[ExtractedRecord]]:
    clean: list[ExtractedRecord] = []
    suspects: list[ExtractedRecord] = []
    for r in rows:
        if _is_suspect_amount(r.amount_minor):
            suspects.append(r)
        else:
            clean.append(r)

    by_cur: dict[str | None, list[int]] = {}
    for r in clean:
        if r.amount_minor is not None:
            by_cur.setdefault(r.currency, []).append(r.amount_minor)
    thresholds: dict[str | None, tuple[float, float]] = {}
    for cur, vals in by_cur.items():
        if len(vals) >= 5:
            med = float(median(vals))
            mad = float(median(abs(v - med) for v in vals))
            thresholds[cur] = (med, max(20 * abs(med), 30 * mad))

    final_clean: list[ExtractedRecord] = []
    for r in clean:
        guard = thresholds.get(r.currency)
        if (
            guard is not None
            and r.amount_minor is not None
            and abs(r.amount_minor - guard[0]) > guard[1]
        ):
            suspects.append(r)
        else:
            final_clean.append(r)
    return final_clean, suspects


def run_scoped_aggregation(
    plan: ScopedAggregatePlan,
    candidate_doc_ids: Sequence[str] | None,
    repo: Any,
    tenant_id: str,
    doc_repo: Any,
    *,
    statement_timeout_ms: int = 15000,
    judge_budget: JudgeCallBudget | None = None,
    screen_result: CandidateScreenResult | None = None,
) -> RagAnswer | None:
    """Execute guarded materialized aggregation -> grounded answer + citations (or None)."""
    setter = getattr(repo, "set_document_repository", None)
    if callable(setter) and doc_repo is not None:
        setter(doc_repo)

    intent = AggregationIntent(
        operation="sum" if plan.measure == "sum" else "count",
        direction=plan.direction,
        merchant=plan.merchant,
        currency=plan.currency,
        date_from=plan.date_from,
        date_to=plan.date_to,
        document_ids=list(candidate_doc_ids) if candidate_doc_ids is not None else None,
        text_terms=plan.topic_terms
        if (plan.topic_terms and plan.match_scope == "record")
        else None,
        exclude_terms=plan.exclude_terms or None,
        time_basis=plan.time_basis,
        materialize_limit=DEFAULT_ROW_BUDGET,
        sample_limit=10,
    )
    with statement_timeout_scope(statement_timeout_ms):
        result = repo.aggregate(tenant_id, intent)
    if result.rows_truncated:
        return None

    materialized: list[ExtractedRecord] = list(result.materialized_rows or [])
    legacy_shape = not materialized and result.count > 0
    if not materialized and not legacy_shape:
        return None

    suspects: list[ExtractedRecord] = []
    if legacy_shape:
        clean_rows: list[ExtractedRecord] = list(result.samples)
        totals: dict[str | None, list[int]] = {
            b.currency: [int(b.total_minor), int(b.count)] for b in result.by_currency
        }
    else:
        if plan.measure == "sum":
            clean_rows, suspects = _quarantine_outliers(materialized)
        else:
            clean_rows = materialized
        if not clean_rows:
            return None
        totals = {}
        for r in clean_rows:
            bucket = totals.setdefault(r.currency, [0, 0])
            bucket[0] += r.amount_minor or 0
            bucket[1] += 1

    if not clean_rows:
        return None

    by_doc: dict[str, list[ExtractedRecord]] = {}
    for r in clean_rows:
        by_doc.setdefault(r.document_id, []).append(r)
    ndocs = len(by_doc)

    doc_totals: dict[str, dict[str | None, int]] = {}
    for doc_id, drows in by_doc.items():
        sub: dict[str | None, int] = {}
        for r in drows:
            sub[r.currency] = sub.get(r.currency, 0) + (r.amount_minor or 0)
        doc_totals[doc_id] = sub

    def doc_sort_key(doc_id: str) -> tuple[Any, ...]:
        if plan.measure == "count":
            latest = max((r.occurred_on or date.min) for r in by_doc[doc_id])
            return (-latest.toordinal(), doc_id)
        magnitude = sum(abs(v) for v in doc_totals[doc_id].values())
        return (-magnitude, doc_id)

    ordered_doc_ids = sorted(by_doc.keys(), key=doc_sort_key)
    cited_doc_ids = ordered_doc_ids[:MAX_INLINE_CITATIONS]

    doc_cache: dict[str, Any] = {}

    def get_doc(doc_id: str) -> Any:
        if doc_id not in doc_cache:
            try:
                doc_cache[doc_id] = (
                    doc_repo.get(tenant_id, doc_id) if doc_repo is not None else None
                )
            except Exception:  # noqa: BLE001 - citation metadata is best effort
                doc_cache[doc_id] = None
        return doc_cache[doc_id]

    citations: list[Citation] = []
    cite_index_by_doc: dict[str, int] = {}
    for doc_id in cited_doc_ids:
        drows = by_doc[doc_id]
        doc = get_doc(doc_id)
        parts = []
        for r in drows[:3]:
            amt = _fmt_money_cur(r.amount_minor, r.currency) if r.amount_minor is not None else ""
            parts.append(f"{_row_date(r)} {_row_label(r)} {amt}".strip())
        snippet = " | ".join(parts)[:300] or "(record)"
        cite = Citation(
            index=len(citations) + 1,
            document_id=doc_id,
            chunk_id=f"record:{drows[0].id}",
            original_filename=doc.original_filename if doc else "document",
            title=doc.title if doc else None,
            snippet=snippet,
            source_kind="transaction",
            cited=True,
            relevance=None,
        )
        citations.append(cite)
        cite_index_by_doc[doc_id] = cite.index

    total_records = sum(v[1] for v in totals.values())
    label = (
        "Total spend (debit)"
        if plan.direction == "debit"
        else ("Total received (credit)" if plan.direction == "credit" else "Total amount")
    )
    sorted_buckets = sorted(totals.items(), key=lambda kv: (-kv[1][1], kv[0] or ""))
    if plan.measure == "count":
        headline = f"Total matching payment records: {total_records} (across {ndocs} document(s))"
    elif len(sorted_buckets) == 1:
        cur, (minor, cnt) = sorted_buckets[0]
        headline = (
            f"{label}: {_fmt_money_cur(minor, cur)} ({cnt} record(s) across {ndocs} document(s))"
        )
    else:
        buckets_str = "; ".join(
            f"{_fmt_money_cur(minor, cur)} ({cnt} record(s))"
            for cur, (minor, cnt) in sorted_buckets
        )
        headline = f"{label}: {buckets_str} (across {ndocs} document(s))"

    scope_parts: list[str] = []
    if plan.merchant:
        scope_parts.append(f"merchant '{plan.merchant}'")
    if plan.topic_terms:
        scope_parts.append("topic " + ", ".join(plan.topic_terms[:12]))
    if plan.date_from or plan.date_to:
        basis_label = "payment date" if plan.time_basis == "payment_date" else "document date"
        scope_parts.append(
            f"{basis_label} {plan.date_from.isoformat() if plan.date_from else '...'} to "
            f"{plan.date_to.isoformat() if plan.date_to else '...'}"
        )
    if plan.direction:
        scope_parts.append(f"direction {plan.direction}")
    if plan.currency:
        scope_parts.append(f"currency {plan.currency}")
    if candidate_doc_ids is not None:
        verified_n = len(candidate_doc_ids)
        total_scr = screen_result.candidate_total if screen_result is not None else verified_n
        candidate_summary = (
            f"{verified_n} verified candidate document(s) out of {total_scr} screened candidate(s)"
        )
        if plan.topic_terms:
            scope_parts.append(candidate_summary)
    else:
        candidate_summary = (
            f"merchant/date-narrowed query without topical candidate verification "
            f"(direction {plan.direction})"
        )
        scope_parts.append("merchant/date-narrowed without topical candidate verification")
    scope_line = "Scope: " + ("; ".join(scope_parts) if scope_parts else "all matching records")

    breakdown_lines = ["Breakdown by document:"]
    for doc_id in cited_doc_ids:
        doc = get_doc(doc_id)
        name = (doc.title or doc.original_filename) if doc else doc_id
        drows = by_doc[doc_id]
        if plan.measure == "count":
            sub_str = f"{len(drows)} record(s)"
        else:
            sub_str = "; ".join(
                _fmt_money_cur(v, cur)
                for cur, v in sorted(doc_totals[doc_id].items(), key=lambda kv: str(kv[0]))
            )
        row_details = []
        for r in drows[:4]:
            amt = _fmt_money_cur(r.amount_minor, r.currency) if r.amount_minor is not None else ""
            row_details.append(f"{_row_date(r)} {amt}".strip())
        detail_str = ", ".join(row_details)
        if len(drows) > 4:
            detail_str += f", +{len(drows) - 4} more"
        breakdown_lines.append(f"- [{cite_index_by_doc[doc_id]}] {name} — {sub_str} ({detail_str})")
    if ndocs > len(cited_doc_ids):
        breakdown_lines.append(
            f"- ... and {ndocs - len(cited_doc_ids)} further contributing document(s)"
        )

    notes: list[str] = []
    seen_assump: set[str] = set()
    for a in plan.assumptions:
        if a not in seen_assump:
            seen_assump.add(a)
            notes.append(a)
    if suspects:
        largest = max(suspects, key=lambda r: abs(r.amount_minor or 0))
        largest_str = _fmt_money_cur(largest.amount_minor or 0, largest.currency)
        raw_snip = (largest.raw_text or largest.description or "")[:120].replace("\n", " ")
        notes.append(
            f"Excluded {len(suspects)} anomalous/suspect amount row(s) from sum "
            f'(largest: {largest_str} — "{raw_snip}")'
        )
    if plan.expected_document_count is not None and plan.expected_document_count != ndocs:
        notes.append(
            f"Expected {plan.expected_document_count} documents mentioned, found {ndocs} "
            "contributing documents"
        )
    if ndocs > len(cited_doc_ids):
        notes.append(f"Only top {len(cited_doc_ids)} documents shown inline ({ndocs} total)")

    sections = [headline, scope_line, "\n".join(breakdown_lines)]
    if notes:
        sections.append("Notes:\n" + "\n".join(f"- {n}" for n in notes))
    text = "\n\n".join(sections)

    scope_short = "; ".join(scope_parts)[:600] if scope_parts else "all matching records"
    candidate_detail = candidate_summary
    steps = [
        TraceStep(
            kind="plan",
            label="Scope & plan",
            detail=scope_short[:300],
            status="done",
            input_summary=scope_short,
            output_summary=f"{plan.measure} plan accepted by scope gate",
        ),
        TraceStep(
            kind="count",
            label="Candidate documents",
            detail=candidate_detail,
            status="done",
            hit_count=len(candidate_doc_ids) if candidate_doc_ids is not None else None,
            output_summary=candidate_detail,
        ),
        TraceStep(
            kind="aggregate",
            label="Exact SQL aggregation",
            detail=(
                f"{len(clean_rows)} clean contributing row(s), {len(suspects)} suspect excluded, "
                f"{ndocs} document(s)"
            ),
            status="done",
            hit_count=len(clean_rows),
            output_summary=headline[:400],
        ),
    ]
    answer = RagAnswer(answer=text, citations=citations, grounded=True)
    object.__setattr__(answer, "steps", steps)
    return answer
