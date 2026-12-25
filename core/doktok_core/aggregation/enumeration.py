"""Phase 1 exact multilingual document enumeration, counting and listing (#957).

Pure SQL counts over active document titles (umlaut/transliteration regexes + ancillary title
exclusions + optional owner filter), exact body-FTS related count, and numbered listings with
matching citations. Never counts from a top-k retrieval window and never falls back to LLM
guessing on a zero match.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from doktok_contracts.ports import (
    ChatModelProvider,
    DocumentRepository,
    EntityRepository,
)
from doktok_contracts.schemas import Citation, EntityType, RagAnswer

from doktok_core.chat.pipeline_common import parse_first_json
from doktok_core.chat.query_expansion import build_fts_tsquery

_GATE_RE = re.compile(
    r"(\bhow many\b|\bnumber of\b|\bcount of\b|\bcount the\b|\blist all\b"
    r"|\blist every\b|\benumerate\b"
    r"|\bwie viele\b|\banzahl\b|\bliste alle\b|\bzähle\b|\bnumărul\b|\bnumarul\b|\bcâte\b|\bcate\b"
    r"|\blistează\b|\benumera\b)",
    re.IGNORECASE,
)

_BASE_ANCILLARY = [
    "abholschein",
    "quittung",
    "pickup slip",
    "pickup receipt",
    "fee receipt",
]

_TYPE_SYNONYMS: dict[str, list[str]] = {
    "passport": ["passport", "reisepass", "reisepäss", "pașaport"],
    "id_card": ["personalausweis", "id card", "identity card", "carte de identitate", "buletin"],
    "driving_license": [
        "führerschein",
        "driving license",
        "driving licence",
        "permis de conducere",
    ],
    "residence_permit": ["aufenthaltstitel", "residence permit", "permis de ședere"],
    "invoice": ["rechnung", "invoice", "factură"],
    "receipt": ["quittung", "receipt"],
    "bank_statement": ["kontoauszug", "bank statement", "extras de cont"],
    "insurance_policy": ["versicherungsschein", "insurance policy", "poliță de asigurare"],
    "contract": ["vertrag", "contract"],
    "employment_contract": ["arbeitsvertrag", "employment contract"],
    "payslip": ["gehaltsabrechnung", "payslip"],
    "tax_assessment": ["steuerbescheid", "tax assessment", "decizie de impunere"],
}

_TYPE_EXCLUDES: dict[str, list[str]] = {
    "passport": ["antrag auf", "anleitung", "merkblatt", "checkliste", "gebühr"],
}

_SYNONYM_TO_KEY: dict[str, str] = {}
for _k, _vals in _TYPE_SYNONYMS.items():
    _SYNONYM_TO_KEY[_k] = _k
    for _v in _vals:
        _SYNONYM_TO_KEY[_v.lower()] = _k

_ACCENT_MAP = {
    "ü": "(ü|u|ue)",
    "ä": "(ä|a|ae)",
    "ö": "(ö|o|oe)",
    "ß": "(ß|ss)",
    "ă": "(ă|a)",
    "ș": "(ș|ş|s)",
    "ş": "(ş|ș|s)",
    "ț": "(ț|ţ|t)",
    "ţ": "(ţ|ț|t)",
    "î": "(î|i)",
    "â": "(â|a)",
    "é": "(é|e)",
    "è": "(è|e)",
}
_POSIX_SPECIAL = frozenset("\\^$.[ ]()|*+?{}".replace(" ", ""))


def build_posix_term_regex(term: str) -> str:
    """POSIX ERE (Postgres ``~*`` and Python ``re``) for a literal term with umlaut alternatives."""
    s = " ".join(term.strip().lower().split())
    out: list[str] = []
    for ch in s:
        if ch in _ACCENT_MAP:
            out.append(_ACCENT_MAP[ch])
        elif ch in _POSIX_SPECIAL:
            out.append("\\" + ch)
        else:
            out.append(ch)
    return "".join(out)


@dataclass(frozen=True)
class EnumerationPlan:
    is_enumeration: bool
    kind: str = "type"  # "type" | "filtered_type" | "entity"
    doc_type: str | None = None
    type_terms: list[str] = field(default_factory=list)
    entity: str | None = None
    exclude_terms: list[str] = field(default_factory=list)
    wants_list: bool = False


def looks_like_enumeration(question: str) -> bool:
    return bool(_GATE_RE.search(question))


_ENUM_PROMPT = """Classify whether the user asks to COUNT or LIST documents in their knowledge base.
Reply with ONLY a JSON object (no prose):
{{"is_enumeration": true|false, "kind": "type"|"filtered_type"|"entity",
  "doc_type": string|null, "type_terms": [string], "entity": string|null,
  "exclude_terms": [string], "wants_list": true|false}}
Rules:
- is_enumeration=true ONLY when the user asks how many documents of a kind exist, or to list
  documents in their knowledge base ("how many passports are registered", "Wie viele Reisepässe",
  "Câte facturi", "list all invoices").
- Set is_enumeration=false for: page counts of one document, money sums/totals ("how much did I
  spend"), or questions merely containing a number.
- kind: "type" for a document kind ("passport"), "filtered_type" when restricted to a specific
  person/owner ("Viviana's passports"), "entity" when counting documents about a topic/organization.
- doc_type: canonical singular lowercase kind key (e.g. "passport", "invoice"), or null for entity.
- type_terms: 3-6 title keywords for the document kind in German (primary!), English, Romanian
  (e.g. for passport: ["Reisepass", "Passport", "Pașaport"]).
- entity: exact person/org name filter for filtered_type/entity, else null.
- exclude_terms: ancillary title words for documents ABOUT the kind rather than the document
  itself (for passports: Abholschein, Quittung, Gebühr, Antrag).
- wants_list: true only when the user explicitly asks to list/enumerate/show which documents.

Latest user message: {question}

JSON:"""


def parse_enumeration_plan(raw: str, question: str) -> EnumerationPlan | None:
    data = parse_first_json(raw or "")
    if not isinstance(data, dict):
        return None
    if not isinstance(data.get("is_enumeration"), bool):
        return None

    def _strlist(v: object, cap: int = 8) -> list[str]:
        if not isinstance(v, list):
            return []
        out: list[str] = []
        for x in v:
            if isinstance(x, str) and x.strip() and x.strip() not in out:
                out.append(" ".join(x.split()))
        return out[:cap]

    kind = str(data.get("kind") or "type")
    if kind not in ("type", "filtered_type", "entity"):
        kind = "type"
    doc_type = data.get("doc_type")
    ent = data.get("entity")
    return EnumerationPlan(
        is_enumeration=bool(data["is_enumeration"]),
        kind=kind,
        doc_type=doc_type.strip() if isinstance(doc_type, str) and doc_type.strip() else None,
        type_terms=_strlist(data.get("type_terms"), 8),
        entity=ent.strip() if isinstance(ent, str) and ent.strip() else None,
        exclude_terms=_strlist(data.get("exclude_terms"), 10),
        wants_list=bool(data.get("wants_list")),
    )


def _canonical_key(doc_type: str) -> str:
    s = doc_type.strip().lower()
    return _SYNONYM_TO_KEY.get(s, s)


def _owner_doc_ids(entities: EntityRepository | None, tenant_id: str, entity: str) -> list[str]:
    if entities is None:
        return []
    terms = [entity]
    parts = entity.split()
    if len(parts) >= 2 and len(parts[-1]) >= 3:
        terms.append(parts[-1])
    ids: set[str] = set()
    for term in terms:
        try:
            found, _total, _tr = entities.mention_document_ids(
                tenant_id, term, entity_type=EntityType.PERSON
            )
            ids.update(found)
        except Exception:  # noqa: BLE001 - owner NER filter is additive to title regexes
            continue
    return sorted(ids)


def run_enumeration(
    tenant_id: str,
    plan: EnumerationPlan,
    *,
    documents: DocumentRepository,
    entities: EntityRepository | None = None,
) -> RagAnswer | None:
    if not plan.is_enumeration or not plan.doc_type:
        return None
    key = _canonical_key(plan.doc_type)
    terms: list[str] = []
    for t in [*plan.type_terms, plan.doc_type, *_TYPE_SYNONYMS.get(key, [])]:
        s = t.strip()
        if s and s.lower() not in {x.lower() for x in terms}:
            terms.append(s)
    title_regexes = list(dict.fromkeys(build_posix_term_regex(t) for t in terms if t))

    excludes: list[str] = []
    for x in [*_BASE_ANCILLARY, *_TYPE_EXCLUDES.get(key, []), *plan.exclude_terms]:
        s = x.strip()
        if s and s.lower() not in {y.lower() for y in excludes}:
            excludes.append(s)
    exclude_regexes = [build_posix_term_regex(x) for x in excludes]

    owner_regexes: list[str] = []
    owner_ids: list[str] = []
    if plan.entity:
        owner_ids = _owner_doc_ids(entities, tenant_id, plan.entity)
        surname = plan.entity.split()[-1]
        owner_regexes = list(
            dict.fromkeys(
                build_posix_term_regex(x)
                for x in ([plan.entity, surname] if surname != plan.entity else [plan.entity])
            )
        )

    related_tsquery = build_fts_tsquery([plan.doc_type, *terms]) or None
    res = documents.enumerate_documents(
        tenant_id,
        title_regexes=title_regexes,
        exclude_regexes=exclude_regexes,
        related_tsquery=related_tsquery,
        owner_regexes=owner_regexes,
        owner_doc_ids=owner_ids,
        max_items=50,
    )

    ctx = f" for “{plan.entity}”" if plan.entity else ""
    noun = key if key.isascii() and key.isidentifier() else plan.doc_type

    if res.strict_total == 0:
        body = f"I found 0 matching {noun} documents in your knowledge base{ctx} (exact count)."
        if res.related_only_total > 0:
            body += (
                f" {res.related_only_total} other documents mention related "
                f"{noun} terms in their text."
            )
        return RagAnswer(answer=body, citations=[], grounded=True)

    plural = "s" if res.strict_total != 1 else ""
    body = (
        f"I found {res.strict_total} matching {noun} document{plural}{ctx} "
        "(exact database count, title-matched)."
    )

    if len(res.items) == res.strict_total and all(it.owner_names for it in res.items):
        owner_counts: dict[str, int] = {}
        for it in res.items:
            for name in set(it.owner_names):
                disp = name.title() if name.islower() else name
                owner_counts[disp] = owner_counts.get(disp, 0) + 1
        if 1 < len(owner_counts) <= 10:
            summary = ", ".join(
                f"{k} ({v})"
                for k, v in sorted(owner_counts.items(), key=lambda kv: (-kv[1], kv[0]))
            )
            body += f" Breakdown by person: {summary}."

    if res.related_only_total > 0:
        body += (
            f" Additionally, {res.related_only_total} other documents mention related {noun} "
            "terms in their text (e.g. applications, fees or instructions)."
        )

    citations: list[Citation] = []
    if plan.wants_list:
        lines: list[str] = []
        for idx, it in enumerate(res.items[:25], start=1):
            dt = f", {it.document_date.isoformat()}" if it.document_date else ""
            lines.append(
                f"{idx}. {it.title or it.original_filename} ({it.original_filename}{dt}) [{idx}]"
            )
            citations.append(
                Citation(
                    index=idx,
                    document_id=it.document_id,
                    chunk_id=f"{it.document_id}:enum",
                    original_filename=it.original_filename,
                    title=it.title,
                    page_start=None,
                    snippet=(it.title or it.original_filename)[:200],
                    source_kind="document",
                )
            )
        body += "\n\n" + "\n".join(lines)
        if res.strict_total > len(lines):
            body += f"\n\n…and {res.strict_total - len(lines)} more included in the exact count."
    else:
        for idx, it in enumerate(res.items[:10], start=1):
            citations.append(
                Citation(
                    index=idx,
                    document_id=it.document_id,
                    chunk_id=f"{it.document_id}:enum",
                    original_filename=it.original_filename,
                    title=it.title,
                    page_start=None,
                    snippet=(it.title or it.original_filename)[:200],
                    source_kind="document",
                )
            )
    return RagAnswer(answer=body, citations=citations, grounded=True)


def run_enumeration_llm(
    tenant_id: str,
    question: str,
    *,
    model: ChatModelProvider,
    documents: DocumentRepository,
    entities: EntityRepository | None = None,
) -> RagAnswer | None:
    try:
        raw = model.complete(_ENUM_PROMPT.format(question=question))
    except Exception:  # noqa: BLE001 - slot-fill failure falls back to legacy count/RAG
        return None
    plan = parse_enumeration_plan(raw, question)
    if plan is None or not plan.is_enumeration:
        return None
    if plan.kind not in ("type", "filtered_type") or not plan.doc_type:
        return None
    return run_enumeration(tenant_id, plan, documents=documents, entities=entities)


def run_tool_type_enumeration(
    tenant_id: str,
    doc_type: str | None,
    entity: str | None,
    *,
    documents: DocumentRepository,
    entities: EntityRepository | None = None,
) -> RagAnswer | None:
    """Deterministic (no LLM) exact type counter for Agentic's ``count_documents`` tool."""
    if not doc_type or doc_type.strip().lower() in {
        "document",
        "documents",
        "file",
        "files",
        "pdf",
        "pdfs",
    }:
        return None
    key = _canonical_key(doc_type)
    terms = list(dict.fromkeys([doc_type.strip(), *_TYPE_SYNONYMS.get(key, [])]))
    plan = EnumerationPlan(
        is_enumeration=True,
        kind="filtered_type" if entity else "type",
        doc_type=doc_type.strip(),
        type_terms=terms,
        entity=entity,
        exclude_terms=[],
        wants_list=False,
    )
    return run_enumeration(tenant_id, plan, documents=documents, entities=entities)
