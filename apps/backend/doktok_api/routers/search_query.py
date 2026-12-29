"""LLM Conversational Search endpoints (#1259): ``/api/v1/search/refine`` and ``/search/query``.

Search execution reuses the validated Boolean AST + parameterized SQL compiler and applies the
same ``d.status = 'active'`` visibility filter and tenant isolation as ``/api/v1/search``. History
recording is opt-in per request (``record=true`` and not ``incognito``) storing
``kind='boolean_query'`` and the normalized AST in ``filters`` so History re-run restores the tree.

Refinement reuses ``get_quick_model`` (the tenant's configured ``understand_model`` provider used by
chat: OpenAI or Ollama per tenant AI settings, egress-checked, API key resolved server-side). Any
LLM failure, timeout, non-JSON reply, or invalid AST returns HTTP 200 with the unchanged current AST
and ``no_change=true`` — refinement can never corrupt a caller's query or 500 on model errors.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Annotated, Any

from doktok_contracts.ports import ChatModelProvider
from doktok_core.chat.pipeline_common import get_usage, parse_first_json
from doktok_core.search.query_ast import (
    GroupNode,
    ast_to_dict,
    format_query_formula,
    normalize_ast,
)
from doktok_storage_postgres import Database, PostgresSearchHistoryRepository
from doktok_storage_postgres.search_query import run_query
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from doktok_api.dependencies import (
    Tenant,
    _get_database,
    get_quick_model,
    get_search_history_provider,
    history_principal,
)

logger = logging.getLogger("doktok.api.search_query")

router = APIRouter(prefix="/api/v1/search", tags=["search-query"])

HistoryProvider = Annotated[
    Callable[[], PostgresSearchHistoryRepository], Depends(get_search_history_provider)
]
UnderstandModel = Annotated[ChatModelProvider, Depends(get_quick_model)]
Db = Annotated[Database, Depends(_get_database)]

MAX_HISTORY_QUERY_CHARS = 300
MAX_APPLIED_SUMMARY_CHARS = 100
MAX_UTTERANCE_CHARS = 500
FALLBACK_SUMMARY = "Couldn't apply refinement — kept previous query"


class SearchQueryBody(BaseModel):
    ast: dict[str, Any]
    limit: int = 30
    offset: int = 0
    record: bool = False
    incognito: bool = False


class SearchQueryResult(BaseModel):
    items: list[dict[str, Any]] = Field(default_factory=list)
    total: int
    elapsed_ms: int


class SearchRefineBody(BaseModel):
    current_ast: dict[str, Any] | None = None
    utterance: str
    language: str | None = None
    history: list[str] | None = None


class SearchRefineResult(BaseModel):
    ast: dict[str, Any]
    applied_summary: str
    no_change: bool
    model: str | None = None
    usage: dict[str, Any] | None = None


_PROMPT_LINES = [
    "You are a search query AST builder for a document search engine.",
    "Convert the user's incremental search utterance into a modified JSON Boolean query AST.",
    "Return ONLY one JSON object, with NO markdown fences and NO prose outside JSON.",
    "",
    "Return shape (exact keys):",
    '{"ast": <complete AST object>, "applied_summary": "<short summary of the change, max'
    '90 chars, in the user language>", "no_change": <true|false>}',
    "",
    "AST JSON schema:",
    '- Group node: {"kind":"group", "id":"<string>", "combinator":"and"|"or",'
    '"not":true|false, "children":[...nodes]}',
    '  - "not": true means invert this group (logical NOT).',
    '- Rule node: {"kind":"rule", "id":"<string>", "field":"<field>", "operator":"<op>",'
    '"value":"<string>", "value2":"<optional string>"}',
    "- Allowed fields and their allowed operators (never invent fields or operators):",
    '  - "title": contains, not_contains, regex',
    '  - "summary": contains, not_contains, regex (summary / description text)',
    '  - "any": contains, not_contains, regex (title + summary + body + entities)',
    '  - "entity": contains, not_contains, regex (indexed person/org/place/identifier entities)',
    '  - "tag": has (exact tag name), contains (tag substring), not_contains (exclude tag'
    "substring)",
    '  - "document_date": between (value=start YYYY-MM-DD, value2=end YYYY-MM-DD, blank'
    "bound = open bound), on (value=YYYY-MM-DD), before (value=YYYY-MM-DD, strict), after"
    "(value=YYYY-MM-DD, strict)",
    '  - "ingestion_date": same operators as document_date (when the document was'
    "ingested/uploaded)",
    "- Regex is allowed ONLY on text fields (title, summary, any, entity), max 160 chars.",
    "- Limits: maximum nesting depth 5, maximum 60 total nodes, maximum 10 regex rules,"
    "text value max 200 chars.",
    "Non-between rules need a non-blank value.",
    "",
    "Delta semantics - apply ONLY the change requested by utterance to current_ast and"
    "return the COMPLETE resulting AST:",
    "- PRESERVE existing filters, groups, and their exact ids unless the utterance modifies"
    "or removes them.",
    "- Never drop prior filters when the user adds exclusions or extra terms.",
    '- Unchanged nodes keep their existing "id" and structure. Changed rule values keep the'
    'rule "id".',
    '- New nodes get short fresh unique ids like "u1", "u2" that do not collide with existing ids.',
    "- Root must be a group (if current root is not a plain AND group, wrap it under an ANDgroup).",
    "- Field name mapping (EN / DE / RO):",
    '  - "title" / "titel" / "titlu" -> title',
    '  - "summary" / "description" / "beschreibung" / "descriere" -> summary',
    '  - "tag" / "schlagwort" / "eticheta" -> tag (exact tag name -> has; substring -> contains)',
    '  - "entity" / "person" / "name" / "entitate" / "persoana" -> entity',
    '  - "ingested" / "uploaded" / "hochgeladen" / "eingegangen" / "importat" -> ingestion_date',
    '  - "document date" / "Dokumentdatum" / "data documentului" -> document_date',
    '  - Bare topic word or explicit "in text" / "body" / "text" -> any. Exception: short'
    "follow-up phrases",
    "    without a field name continuing an existing text exclusion (e.g. right after"
    '"title contains Lucian"',
    '    saying "but does not contain daniel or viviana") inherit that nearest existing'
    "text field (title).",
    '- Operators: "contains"/"enthaelt"/"enthält"/"contine"/"conține" -> contains;',
    '  "does not contain"/"without"/"ohne"/"nicht enthalten"/"fara"/"fără" -> not_contains'
    "or NOT group.",
    "",
    "Examples:",
    "1. current_ast root AND has r1 title contains Lucian; utterance 'but does not contain"
    "daniel or viviana' ->",
    '   add child {"kind":"group","id":"u1","combinator":"or","not":true,"children":['
    '{"kind":"rule","id":"u2","field":"title","operator":"contains","value":"daniel"},'
    '{"kind":"rule","id":"u3","field":"title","operator":"contains","value":"viviana"}]} to'
    "root children.",
    '   Formula: title:"Lucian" AND NOT (title:"daniel" OR title:"viviana").',
    "2. utterance 'and KFZ or PKW' -> add group combinator 'or' not false with two any"
    "contains rules under root AND.",
    "3. utterance 'change KFZ to LKW' -> update matching rule's value to LKW, keeping its"
    "id, field, operator.",
    "4. utterance 'remove the tag filter' -> remove tag rule(s) from parent group children.",
    "5. utterance 'only documents from 2026' with document date -> document_date between"
    "2026-01-01 and 2026-12-31.",
    "",
    "Filler guard (IMPORTANT): pure acknowledgements, filler, or noise such as",
    '"ja", "ok", "okay", "genau", "mhm", "mm", "danke", "yes", "right", "sure", "da", "multumesc"',
    "mean NO search change -> return ast unchanged and no_change true with summary 'No"
    "change — nothing to add'.",
    'Set "no_change": true whenever you did not modify the query, and false when you changed it.',
]


def _build_refine_prompt(
    current_ast: GroupNode,
    utterance: str,
    language: str | None,
    history: list[str] | None,
) -> str:
    lang_hint = {"en": "English", "de": "German", "ro": "Romanian"}.get(
        (language or "").strip().lower()[:2]
    )
    lang_line = (
        f"The user's utterance language hint is {lang_hint}."
        if lang_hint
        else "The user's utterance may be in German, English, or Romanian."
    )
    recent = [str(h)[:300] for h in (history or [])[-4:] if str(h).strip()]
    current_json = json.dumps(ast_to_dict(current_ast), ensure_ascii=False, separators=(",", ":"))
    utterance_json = json.dumps(utterance, ensure_ascii=False)
    recent_json = json.dumps(recent, ensure_ascii=False)
    tail = [
        "",
        lang_line,
        f"Recent user utterances (context only, do not apply them again): {recent_json}",
        f"current_ast (JSON): {current_json}",
        f"utterance (JSON string): {utterance_json}",
        "",
    ]
    return "\n".join([*_PROMPT_LINES, *tail])


@router.post("/query", response_model=SearchQueryResult)
def search_query(
    body: SearchQueryBody,
    tenant: Tenant,
    db: Db,
    history_provider: HistoryProvider,
) -> SearchQueryResult:
    try:
        normalized = normalize_ast(body.ast)
        assert isinstance(normalized, GroupNode)
        result = run_query(
            db,
            tenant.tenant_id,
            normalized,
            limit=body.limit,
            offset=body.offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    principal = history_principal(tenant)
    formula = format_query_formula(normalized).strip()
    if body.record and not body.incognito and principal and formula and formula != "*":
        try:
            repo = history_provider()
            repo.record_search(
                tenant.tenant_id,
                principal,
                formula[:MAX_HISTORY_QUERY_CHARS],
                filters={"kind": "boolean_query", "ast": ast_to_dict(normalized)},
                result_count=int(result["total"]),
            )
        except Exception:  # noqa: BLE001 - history failure must never fail a search
            logger.warning("boolean search history recording failed", exc_info=True)

    return SearchQueryResult(
        items=result["items"], total=int(result["total"]), elapsed_ms=int(result["elapsed_ms"])
    )


@router.post("/refine", response_model=SearchRefineResult)
def search_refine(
    body: SearchRefineBody,
    tenant: Tenant,
    llm: UnderstandModel,
) -> SearchRefineResult:
    utterance = body.utterance.strip()
    if not utterance or len(utterance) > MAX_UTTERANCE_CHARS:
        raise HTTPException(
            status_code=400,
            detail=f"utterance must be 1 to {MAX_UTTERANCE_CHARS} non-blank characters",
        )

    if body.current_ast is None:
        current_raw: dict[str, Any] = {
            "kind": "group",
            "id": "root",
            "combinator": "and",
            "not": False,
            "children": [],
        }
    else:
        current_raw = body.current_ast
    try:
        current = normalize_ast(current_raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    language = body.language if body.language in ("en", "de", "ro") else None
    prompt = _build_refine_prompt(current, utterance, language, body.history)
    current_dict = ast_to_dict(current)

    model_name = getattr(llm, "model", None) or getattr(llm, "model_name", None)
    model_label = model_name if isinstance(model_name, str) else None
    usage: dict[str, Any] | None = None
    next_ast_dict = current_dict
    applied_summary = FALLBACK_SUMMARY
    no_change = True

    try:
        raw_reply = llm.complete(prompt)
        usage_obj = get_usage(llm)
        if usage_obj is not None and hasattr(usage_obj, "model_dump"):
            usage = dict(usage_obj.model_dump())
        parsed = parse_first_json(raw_reply) if isinstance(raw_reply, str) else None
        if not isinstance(parsed, dict) or not isinstance(parsed.get("ast"), dict):
            raise ValueError("LLM reply did not contain an AST object")
        validated_next = normalize_ast(parsed["ast"])
        raw_summary = parsed.get("applied_summary")
        summary_text = (
            str(raw_summary).strip()[:MAX_APPLIED_SUMMARY_CHARS]
            if isinstance(raw_summary, str) and raw_summary.strip()
            else ""
        )
        candidate_dict = ast_to_dict(validated_next)
        claimed_no_change = bool(parsed.get("no_change", False))
        if claimed_no_change or candidate_dict == current_dict:
            next_ast_dict = current_dict
            no_change = True
            applied_summary = summary_text or "No change — nothing to add"
        else:
            next_ast_dict = candidate_dict
            no_change = False
            applied_summary = summary_text or "Updated search query"
    except Exception:  # noqa: BLE001 - LLM failure/invalid AST always falls back cleanly
        logger.warning("search refine LLM step failed; returning unchanged AST", exc_info=True)
        next_ast_dict = current_dict
        no_change = True
        applied_summary = FALLBACK_SUMMARY

    return SearchRefineResult(
        ast=next_ast_dict,
        applied_summary=applied_summary,
        no_change=no_change,
        model=model_label,
        usage=usage,
    )
