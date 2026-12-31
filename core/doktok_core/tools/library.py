"""The concrete tool set for agentic chat (ADR-0022 Phase 2a).

Each tool is a thin wrapper over an existing port, deterministic and read-only. The headline one is
``count_documents`` - exact SQL counts so "how many X" is never the LLM counting a retrieval window.
``build_default_registry`` wires them with the tenant's repositories (called from composition).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Literal

from doktok_contracts.ports import (
    CategoryRepository,
    ChatModelProvider,
    DocumentRepository,
    EntityRepository,
    FileStorage,
    GraphRetriever,
    RecordRepository,
    Reranker,
    Retriever,
    StatsRepository,
)
from doktok_contracts.schemas import AggregationIntent, Citation, RagAnswer, SearchHit
from pydantic import BaseModel, Field, field_validator

from doktok_core.aggregation.counting import CountIntent, count_answer, count_documents
from doktok_core.aggregation.format import format_aggregate_answer, format_aggregate_text
from doktok_core.aggregation.query_executor import (
    AggregateResult,
    JudgeCallBudget,
    use_judge_budget,
)
from doktok_core.aggregation.query_plan import AggregatePlan
from doktok_core.aggregation.router import aggregation_answer
from doktok_core.chat.doc_gate import run_doc_gate
from doktok_core.chat.pipeline_common import merge_candidate_hits
from doktok_core.chat.query_expansion import clean_entity_surface
from doktok_core.knowledge_graph.retrieval import looks_relational
from doktok_core.tools.base import Tool, ToolRegistry, ToolResult
from doktok_core.tools.web_search import InternetSearchTool, WebSearchHit

logger = logging.getLogger("doktok.tools.library")


def _escape_text_brackets(text: str) -> str:
    """Neutralize numeric citation-like brackets in raw text so renumbering never rewrites them."""
    return re.sub(r"\[(\d+(?:\s*,\s*\d+)*)\]", r"(\1)", text)


class _NoArgs(BaseModel):
    pass


# --- count_documents -----------------------------------------------------------------------------


class CountArgs(BaseModel):
    entity: str | None = Field(
        default=None,
        description="Entity/name to count documents about, e.g. 'm-net'. Null = the whole corpus.",
    )
    doc_type: str | None = Field(
        default=None,
        description="Document kind to filter by (e.g. 'passport', 'invoice') — exact type count.",
    )


class CountDocumentsTool:
    name = "count_documents"
    description = (
        "Count documents in the corpus, optionally about a named entity. Use for 'how many "
        "documents/invoices/letters ...'. Returns EXACT counts (by title and by mention), never an "
        "estimate. Counts documents, not transactions."
    )
    args_model: type[BaseModel] = CountArgs

    def __init__(
        self,
        documents: DocumentRepository,
        entities: EntityRepository,
        *,
        enumerator: Callable[[str, str, str | None], RagAnswer | None] | None = None,
    ) -> None:
        self._documents = documents
        self._entities = entities
        self._enumerator = enumerator

    def run(self, tenant_id: str, args: CountArgs) -> ToolResult:
        if (
            self._enumerator is not None
            and args.doc_type
            and args.doc_type.strip().lower()
            not in {"document", "documents", "file", "files", "pdf", "pdfs"}
        ):
            exact = self._enumerator(tenant_id, args.doc_type, args.entity)
            if exact is not None:
                return ToolResult(
                    tool=self.name,
                    summary=exact.answer,
                    data={"exact_enumeration": True},
                    citations=exact.citations,
                )
        intent = CountIntent(entity=args.entity, doc_type=args.doc_type)
        report = count_documents(
            tenant_id, intent, documents=self._documents, entities=self._entities
        )
        answer = count_answer(report, self._documents, tenant_id)
        data: dict[str, object] = {
            "entity": report.entity,
            "doc_type": report.doc_type,
            "lenses": [
                {"label": lens.label, "count": lens.count, "truncated": lens.truncated}
                for lens in report.lenses
            ],
            "total_count": report.lenses[0].count if report.lenses else 0,
            "totals": [{"count": lens.count} for lens in report.lenses],
        }
        if answer is None:
            return ToolResult(self.name, summary="No matching documents found.", data=data)
        return ToolResult(self.name, summary=answer.answer, data=data, citations=answer.citations)


# --- query_documents -----------------------------------------------------------------------------

AggregateRunnerFn = Callable[[str, AggregatePlan], AggregateResult]


class QueryDocumentsArgs(BaseModel):
    operation: Literal["count", "list", "extremum", "group_count"] = Field(
        default="count",
        description=("count exact total; list documents; extremum first/last/top-N; group_count."),
    )
    doc_type: str | None = Field(default=None, description="Canonical kind e.g. invoice, passport.")
    type_terms: list[str] = Field(
        default_factory=list,
        max_length=12,
        description=(
            "Kind/subject keywords across DE/EN/RO (e.g. Rechnung, invoice, Muskelmasse). ALWAYS "
            "pass topic/kind keywords here alongside semantic_criteria so SQL prefilter narrows "
            "candidates; [] ONLY for truly unrestricted all-document queries."
        ),
    )
    exclude_terms: list[str] = Field(
        default_factory=list, max_length=12, description="Ancillary title terms to exclude."
    )
    entity: str | None = Field(
        default=None,
        description=(
            "Person/org name filter (bare name without possessive 's). ALWAYS pass the named "
            "person/org here when known, never only inside semantic_criteria."
        ),
    )
    entity_role: str = Field(
        default="mention", description="mention (default, untyped) vs person/owner/holder or org."
    )
    date_from: str | None = Field(
        default=None,
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description=(
            "Inclusive YYYY-MM-DD lower date bound. Set from explicit month/year/date in the "
            "request or semantic_criteria (e.g. Dezember 2026 -> 2026-12-01) when known."
        ),
    )
    date_to: str | None = Field(
        default=None,
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description=(
            "Inclusive YYYY-MM-DD upper date bound (e.g. Dezember 2026 -> 2026-12-31) when known."
        ),
    )
    category: str | None = None
    tags: list[str] = Field(default_factory=list, max_length=10)
    time_field: Literal["document_date", "created_at"] = Field(
        default="document_date",
        description="document_date for date on paper; created_at for uploaded/imported/added.",
    )
    order: Literal["asc", "desc"] = Field(
        default="desc", description="asc for first/oldest, desc for last/latest/newest."
    )
    limit: int = Field(
        default=50, ge=1, le=200, description="Page size (1 for single first/last, <=200 max)."
    )
    group_by: Literal["person", "month", "year", "category"] | None = None
    cursor: str | None = Field(
        default=None, description="next_cursor from previous response to fetch the next page."
    )
    offset: int = Field(default=0, ge=0)
    semantic_criteria: str | None = Field(
        default=None,
        max_length=300,
        description=(
            "Content-meaning criterion (e.g. 'already paid by bank transfer') triggering budgeted "
            "Tier B candidate verification. Leave null for pure structured/keyword filters."
        ),
    )

    @field_validator("date_from", "date_to")
    @classmethod
    def _valid_date(cls, v: str | None) -> str | None:
        if v is None:
            return None
        date.fromisoformat(v)
        return v


class QueryDocumentsTool:
    name = "query_documents"
    description = (
        "Exact corpus document queries: how-many counts, exhaustive lists, first/last or top-N "
        "documents, group counts, and semantic criteria checks. NEVER estimate counts from "
        "passages. Paginate full lists with cursor=next_cursor until has_more is false. "
        "time_field='created_at' means upload/import date, 'document_date' means date on paper."
    )
    args_model: type[BaseModel] = QueryDocumentsArgs

    def __init__(
        self,
        *,
        runner: AggregateRunnerFn,
        judge_budget: JudgeCallBudget | None = None,
    ) -> None:
        self._runner = runner
        self.judge_budget = judge_budget

    def run(self, tenant_id: str, args: QueryDocumentsArgs) -> ToolResult:
        payload = args.model_dump()
        if args.entity:
            payload["entity"] = clean_entity_surface(args.entity)
        plan = AggregatePlan.model_validate({"is_aggregate": True, **payload})
        if plan.operation == "extremum" and "limit" not in args.model_fields_set:
            plan = plan.model_copy(update={"limit": 1})
        with use_judge_budget(self.judge_budget):
            result = self._runner(tenant_id, plan)
        summary = format_aggregate_text(plan, result, "en")
        if result.has_more and result.next_cursor:
            summary += (
                f"\nPagination required for full coverage: has_more=true, "
                f"next_cursor={result.next_cursor}. Call query_documents again with "
                "cursor=<next_cursor> and the same filters/limit until has_more=false; "
                "do not present only the first page as the complete list."
            )
        items_data = [
            {
                "document_id": it.document_id,
                "title": it.title,
                "original_filename": it.original_filename,
                "document_date": it.document_date.isoformat() if it.document_date else None,
                "created_at": it.created_at.isoformat() if it.created_at else None,
                "snippet": it.snippet[:300],
            }
            for it in result.items
        ]
        data: dict[str, object] = {
            "operation": plan.operation,
            "total_count": result.total_count,
            "returned_count": result.returned_count,
            "has_more": result.has_more,
            "next_cursor": result.next_cursor,
            "items": items_data,
            "group_counts": [{"group": g, "count": n} for g, n in result.group_counts],
            "assumptions": [*result.assumptions, *plan.assumptions],
            "scope_note": summary.split("\n\n")[0],
            "scope_label": result.scope_label,
            "is_tier_b": result.is_tier_b,
            "candidates_total": result.candidates_total,
            "candidates_checked": result.candidates_checked,
            "candidates_unverified": result.candidates_unverified,
            "all_candidates_checked": result.all_candidates_checked,
            "rolled_back_steps": result.rolled_back_steps,
            "note_codes": result.note_codes,
        }
        citations = format_aggregate_answer(plan, result, "en").citations
        return ToolResult(tool=self.name, summary=summary, data=data, citations=citations, ok=True)


# --- retrieve_passages ---------------------------------------------------------------------------


class RetrieveArgs(BaseModel):
    query: str = Field(description="The search query to find supporting passages for.")
    limit: int = Field(default=8, ge=1, le=20, description="Maximum passages to return.")


def _diversify_hits(hits: list[SearchHit], limit: int, per_doc: int = 2) -> list[SearchHit]:
    """Cap chunks per document so several relevant files aren't crowded out by one file's chunks;
    fill remaining slots in rank order if pool is small (single-doc queries unaffected)."""
    out: list[SearchHit] = []
    counts: dict[str, int] = {}
    chosen: set[int] = set()
    for idx, h in enumerate(hits):
        if len(out) >= limit:
            break
        if counts.get(h.document_id, 0) < per_doc:
            counts[h.document_id] = counts.get(h.document_id, 0) + 1
            chosen.add(idx)
            out.append(h)
    if len(out) < limit:
        for idx, h in enumerate(hits):
            if len(out) >= limit:
                break
            if idx not in chosen:
                out.append(h)
    return out


def _rerank_input_hit(h: SearchHit) -> SearchHit:
    """Copy of a hit carrying clean title + summary ahead of noisy OCR body for the reranker."""
    ctx = f"Document title: {h.title or ''}\nSummary: {h.summary or ''}\nPassage text: "
    return h.model_copy(update={"text": ctx + (h.text or h.snippet)})


class RetrievePassagesTool:
    name = "retrieve_passages"
    description = (
        "Semantic + keyword search over the documents; returns the most relevant passages with "
        "citations. For best recall, include the document-type words in the language they appear "
        "in the documents alongside names or numbers (not only English translations)."
    )
    args_model: type[BaseModel] = RetrieveArgs

    def __init__(
        self,
        retriever: Retriever,
        *,
        reranker: Reranker | None = None,
        graph_retriever: GraphRetriever | None = None,
        doc_gate_model: ChatModelProvider | None = None,
    ) -> None:
        self._retriever = retriever
        self._reranker = reranker
        self._graph = graph_retriever
        self._doc_gate_model = doc_gate_model

    def run(self, tenant_id: str, args: RetrieveArgs) -> ToolResult:
        # Combine hybrid vector search with title/summary-aware lexical phrase search (#1240
        # follow-up): agents often pass an English query for non-English documents, where a single
        # strict AND-group misses documents that title_tsv / fts_or_search surfaces.
        wide = max(args.limit * 4, 30)
        primary = self._retriever.search(tenant_id, args.query, wide)
        lex_hits: list[SearchHit] = []
        fts_fn = getattr(self._retriever, "fts_or_search", None)
        if callable(fts_fn):
            try:
                lex_hits = list(fts_fn(tenant_id, [args.query], wide))
            except Exception:  # noqa: BLE001 - lexical lane is additive; never break tool
                logger.debug("fts_or_search lane failed in retrieve_passages", exc_info=True)
        graph_hits: list[SearchHit] = []
        # Graph linking loads the full entity/alias dictionary (seconds on 12k+ nodes) and pollutes
        # top-k when reranker is passthrough; use only for relational queries (graph_lookup exists).
        if self._graph is not None and looks_relational(args.query):
            try:
                graph_hits = list(
                    self._graph.retrieve(tenant_id, args.query, limit=args.limit).hits
                )
            except Exception:  # noqa: BLE001 - graph signal is additive
                logger.debug("graph retrieval failed in retrieve_passages", exc_info=True)
        pool = merge_candidate_hits([primary, lex_hits, graph_hits], cap=max(wide, 48))
        if not pool:
            return ToolResult(self.name, summary=f"No passages found for '{args.query}'.")
        if self._doc_gate_model is not None:
            try:
                gres = run_doc_gate(
                    pool, question=args.query, model=self._doc_gate_model, keep_docs=12
                )
                if gres.applied:
                    pool = gres.hits
            except Exception:  # noqa: BLE001 - pre-rerank gate is additive and fail-open
                logger.debug("doc gate failed in retrieve_passages; keeping pool", exc_info=True)
        reranked = (
            self._reranker.rerank(
                args.query,
                [_rerank_input_hit(h) for h in pool],
                top_k=max(args.limit * 3, args.limit),
            )
            if self._reranker is not None
            else pool[:wide]
        )
        by_chunk = {h.chunk_id: h for h in pool}
        ordered = [by_chunk.get(h.chunk_id, h) for h in reranked]
        hits = _diversify_hits(ordered, args.limit, per_doc=2)
        if not hits:
            return ToolResult(self.name, summary=f"No passages found for '{args.query}'.")
        citations = [
            Citation(
                index=i + 1,
                document_id=h.document_id,
                chunk_id=h.chunk_id,
                original_filename=h.original_filename,
                title=h.title,
                page_start=h.page_start,
                page_end=h.page_end,
                snippet=h.snippet,
                source_kind="passage",
            )
            for i, h in enumerate(hits)
        ]
        lines = []
        for i, h in enumerate(hits):
            body = _escape_text_brackets((h.text or h.snippet)[:900])
            src = h.original_filename or h.title or h.document_id
            pg = f", p.{h.page_start}" if h.page_start else ""
            tpart = f", title={_escape_text_brackets(h.title[:100])}" if h.title else ""
            lines.append(f"[{i + 1}] ({src}{pg}, id={h.document_id}{tpart}) {body}")
        summary = "\n".join(lines)
        return ToolResult(
            self.name, summary=summary, data={"count": len(hits)}, citations=citations
        )


# --- aggregate_transactions ----------------------------------------------------------------------


class AggregateArgs(BaseModel):
    operation: str = Field(
        default="sum", description="'sum' of amounts or 'count' of transactions."
    )
    merchant: str | None = Field(default=None, description="Merchant/payee name, fuzzy-matched.")
    direction: str | None = Field(default=None, description="'debit' (spend) or 'credit' (income).")
    currency: str | None = Field(default=None, description="ISO 4217 currency, exact.")
    date_from: date | None = None
    date_to: date | None = None


class AggregateTransactionsTool:
    name = "aggregate_transactions"
    description = (
        "Sum or count financial transactions (bank/card-statement line-items), optionally filtered "
        "by merchant/direction/currency/date. NOTE: counts transactions, NOT documents - for a "
        "document count use count_documents."
    )
    args_model: type[BaseModel] = AggregateArgs

    def __init__(self, records: RecordRepository, documents: DocumentRepository) -> None:
        self._records = records
        self._documents = documents

    def run(self, tenant_id: str, args: AggregateArgs) -> ToolResult:
        merchant_ok = bool(args.merchant and args.merchant.strip())
        bounded_dates = bool(
            args.date_from and args.date_to and 0 <= (args.date_to - args.date_from).days <= 366
        )
        if not merchant_ok and not bounded_dates:
            return ToolResult(
                self.name,
                summary=(
                    "Unfiltered global transaction sums are disabled. Provide a merchant/payee "
                    "or an explicit date range spanning at most 366 days, or use document search "
                    "tools to find the relevant invoices first."
                ),
                data={"count": 0, "operation": args.operation, "refused": True},
                citations=[],
                ok=False,
            )
        intent = AggregationIntent(
            operation="count" if args.operation == "count" else "sum",
            merchant=args.merchant,
            direction=args.direction if args.direction in ("debit", "credit") else None,
            currency=args.currency,
            date_from=args.date_from,
            date_to=args.date_to,
        )
        result = self._records.aggregate(tenant_id, intent)
        answer = aggregation_answer(intent, result, self._documents, tenant_id)
        data: dict[str, object] = {
            "count": result.count,
            "operation": result.operation,
            "totals": [
                {"currency": b.currency, "amount_minor": b.total_minor, "count": b.count}
                for b in result.by_currency
            ],
            "direction": intent.direction,
            "merchant": intent.merchant,
            "date_from": intent.date_from.isoformat() if intent.date_from else None,
            "date_to": intent.date_to.isoformat() if intent.date_to else None,
        }
        if intent.operation == "count":
            data["total_count"] = result.count
        return ToolResult(
            self.name,
            summary=answer.answer,
            data=data,
            citations=answer.citations,
        )


# --- graph_lookup --------------------------------------------------------------------------------


class GraphArgs(BaseModel):
    question: str = Field(description="The relational question, e.g. 'who is Stefan employed by'.")
    limit: int = Field(default=10, ge=1, le=20)


class GraphLookupTool:
    name = "graph_lookup"
    description = (
        "Look up relationships between entities in the knowledge graph (who is X employed by, how "
        "is X connected to Y). Returns relationship triples plus the supporting passages."
    )
    args_model: type[BaseModel] = GraphArgs

    def __init__(self, graph_retriever: GraphRetriever) -> None:
        self._graph = graph_retriever

    def run(self, tenant_id: str, args: GraphArgs) -> ToolResult:
        retrieval = self._graph.retrieve(tenant_id, args.question, limit=args.limit)
        if not retrieval.hits and not retrieval.triples:
            return ToolResult(self.name, summary="No relationships found in the knowledge graph.")
        triples = [
            _escape_text_brackets(f"{t.subject} {t.predicate} {t.object}")
            for t in retrieval.triples
        ]
        citations = [
            Citation(
                index=i + 1,
                document_id=h.document_id,
                chunk_id=h.chunk_id,
                original_filename=h.original_filename,
                title=h.title,
                page_start=h.page_start,
                page_end=h.page_end,
                snippet=h.snippet,
                source_kind="graph",
            )
            for i, h in enumerate(retrieval.hits)
        ]
        parts: list[str] = []
        if triples:
            parts.append("Relationships:\n" + "\n".join(triples))
        if citations:
            parts.append(
                "\n".join(f"[{c.index}] {_escape_text_brackets(c.snippet)}" for c in citations)
            )
        return ToolResult(
            self.name,
            summary="\n\n".join(parts),
            data={"triples": len(triples), "hits": len(citations)},
            citations=citations,
        )


# --- corpus_stats --------------------------------------------------------------------------------


class CorpusStatsTool:
    name = "corpus_stats"
    description = (
        "Overall corpus statistics: total documents and distinct entities. Use for 'how many "
        "documents do I have in total'."
    )
    args_model: type[BaseModel] = _NoArgs

    def __init__(self, stats: StatsRepository) -> None:
        self._stats = stats

    def run(self, tenant_id: str, args: _NoArgs) -> ToolResult:
        summary = self._stats.summary(tenant_id)
        return ToolResult(
            self.name,
            summary=f"{summary.documents} documents and {summary.entities} distinct entities.",
            data={"documents": summary.documents, "entities": summary.entities},
        )


# --- list_categories -----------------------------------------------------------------------------


class ListCategoriesTool:
    name = "list_categories"
    description = "List the document categories and how many documents each one has."
    args_model: type[BaseModel] = _NoArgs

    def __init__(self, categories: CategoryRepository) -> None:
        self._categories = categories

    def run(self, tenant_id: str, args: _NoArgs) -> ToolResult:
        cats = self._categories.list_summary(tenant_id)
        if not cats:
            return ToolResult(self.name, summary="No categories are configured.")
        summary = "; ".join(f"{c.name} ({c.document_count})" for c in cats)
        return ToolResult(
            self.name,
            summary=summary,
            data={"categories": [{"name": c.name, "count": c.document_count} for c in cats]},
        )


# --- read_document_pages -----------------------------------------------------------------------

_PAGE_RE = re.compile(r"^## Page (\d+)\s*$", re.MULTILINE)


class ReadPagesArgs(BaseModel):
    document_id: str = Field(
        description="Document id (hex) OR original filename (e.g. 0000367.pdf) to read pages from."
    )
    page_start: int | None = Field(default=None, ge=1, description="First page (1-based).")
    page_end: int | None = Field(default=None, ge=1, description="Last page inclusive.")
    query: str | None = Field(
        default=None, description="Keywords to find the most relevant pages when range is omitted."
    )
    max_chars: int = Field(
        default=4000, ge=500, le=12000, description="Maximum characters returned."
    )


class ReadDocumentPagesTool:
    name = "read_document_pages"
    description = (
        "Read full page text of a document by page range or keywords. Use to inspect "
        "tables, clauses, or surrounding context beyond search snippets."
    )
    args_model: type[BaseModel] = ReadPagesArgs

    def __init__(
        self,
        documents: DocumentRepository,
        *,
        read_bytes: Callable[[str], bytes] | None = None,
        files: FileStorage | None = None,
    ) -> None:
        self._documents = documents
        if read_bytes is not None:
            self._read_bytes = read_bytes
        elif files is not None:
            self._read_bytes = files.read_bytes
        else:
            self._read_bytes = lambda p: Path(p).read_bytes()

    def run(self, tenant_id: str, args: ReadPagesArgs) -> ToolResult:
        doc = self._documents.get(tenant_id, args.document_id)
        if doc is None:
            try:
                candidates, _tot, _cur = self._documents.list_documents(
                    tenant_id, limit=10, q=args.document_id
                )
                wanted = args.document_id.strip().lower()
                exact = [d for d in candidates if (d.original_filename or "").lower() == wanted]
                if exact:
                    doc = exact[0]
            except Exception:  # noqa: BLE001 - filename fallback is best-effort
                doc = None
        if doc is None:
            return ToolResult(
                self.name,
                summary=(
                    f"Document {args.document_id} not found. Use document_id or original_filename "
                    "from retrieve_passages results."
                ),
                ok=False,
            )
        if not doc.storage_path:
            return ToolResult(
                self.name, summary=f"Document {args.document_id} has no files.", ok=False
            )
        try:
            raw = self._read_bytes(str(Path(doc.storage_path) / "content.md")).decode("utf-8")
        except Exception:  # noqa: BLE001 - missing artifact handled as tool failure
            return ToolResult(
                self.name, summary="Document text (content.md) is unavailable.", ok=False
            )
        matches = list(_PAGE_RE.finditer(raw))
        pages: list[tuple[int, str]] = []
        for i, m in enumerate(matches):
            end = matches[i + 1].start() if i + 1 < len(matches) else len(raw)
            pages.append((int(m.group(1)), raw[m.end() : end].strip()))
        if not pages and raw.strip():
            pages = [(1, raw.strip())]

        chosen: list[tuple[int, str]]
        if args.page_start is not None or args.page_end is not None:
            lo = args.page_start if args.page_start is not None else 1
            hi = args.page_end if args.page_end is not None else 10**9
            chosen = [(n, body) for n, body in pages if lo <= n <= hi]
        elif args.query:
            words = [w.lower() for w in re.findall(r"\w+", args.query) if len(w) >= 3]
            scored = [
                (sum(1 for w in words if w in body.lower()), idx, n, body)
                for idx, (n, body) in enumerate(pages)
            ]
            scored.sort(key=lambda x: (-x[0], x[1]))
            best_idx = scored[0][1] if scored and scored[0][0] > 0 else 0
            chosen = pages[max(0, best_idx) : max(0, best_idx) + 3]
        else:
            chosen = pages[:10]

        if not chosen:
            return ToolResult(self.name, summary="No pages matched the requested range.", ok=True)
        blocks: list[str] = []
        actual_start = chosen[0][0]
        actual_end = actual_start
        total = 0
        for n, body in chosen:
            block = f"## Page {n}\n{_escape_text_brackets(body)}\n"
            if total >= args.max_chars:
                break
            blocks.append(block)
            actual_end = n
            total += len(block)
        text = "\n".join(blocks)
        snippet_text = text[:300]
        summary = f"Read pages from document [1] (pages {actual_start}-{actual_end}):\n{text}"[
            : args.max_chars
        ]
        return ToolResult(
            tool=self.name,
            summary=summary,
            data={"page_start": actual_start, "page_end": actual_end},
            citations=[
                Citation(
                    index=1,
                    document_id=doc.id,
                    chunk_id=f"{doc.id}:pages:{actual_start}-{actual_end}",
                    original_filename=doc.original_filename,
                    title=doc.title,
                    page_start=actual_start,
                    page_end=actual_end,
                    snippet=snippet_text,
                    source_kind="document",
                )
            ],
        )


# --- memory_search -------------------------------------------------------------------------------


class MemorySearchArgs(BaseModel):
    query: str = Field(description="What to recall about the user's preferences or past facts.")
    limit: int = Field(default=5, ge=1, le=10)


class MemorySearchTool:
    name = "memory_search"
    description = (
        "Recall durable facts and preferences the user stated in earlier conversations. Results "
        "are personal context, never cited document evidence."
    )
    args_model: type[BaseModel] = MemorySearchArgs

    def __init__(self, recall_fn: Callable[[str, str, int], list[str]]) -> None:
        self._recall = recall_fn

    def run(self, tenant_id: str, args: MemorySearchArgs) -> ToolResult:
        try:
            items = self._recall(tenant_id, args.query, args.limit)
        except Exception:  # noqa: BLE001 - memory tool failure never breaks loop
            items = []
        if not items:
            return ToolResult(self.name, summary="No relevant memories.")
        summary = "Memories:\n" + "\n".join(f"- {m}" for m in items)
        return ToolResult(self.name, summary=summary, citations=[])


def build_default_registry(
    *,
    documents: DocumentRepository,
    entities: EntityRepository,
    retriever: Retriever,
    records: RecordRepository,
    graph_retriever: GraphRetriever,
    stats: StatsRepository,
    categories: CategoryRepository,
    reranker: Reranker | None = None,
    memory_recall: Callable[[str, str, int], list[str]] | None = None,
    files: FileStorage | None = None,
    read_bytes: Callable[[str], bytes] | None = None,
    document_enumerator: Callable[[str, str, str | None], RagAnswer | None] | None = None,
    aggregate_query_runner: AggregateRunnerFn | None = None,
    web_searcher: Callable[[str, int], list[WebSearchHit]] | None = None,
    doc_gate_model: ChatModelProvider | None = None,
) -> ToolRegistry:
    """Wire the standard read-only tool set with a tenant's repositories (from composition)."""
    tools: list[Tool] = [
        CountDocumentsTool(documents, entities, enumerator=document_enumerator),
        RetrievePassagesTool(
            retriever,
            reranker=reranker,
            graph_retriever=graph_retriever,
            doc_gate_model=doc_gate_model,
        ),
        ReadDocumentPagesTool(documents, read_bytes=read_bytes, files=files),
        AggregateTransactionsTool(records, documents),
        GraphLookupTool(graph_retriever),
        CorpusStatsTool(stats),
        ListCategoriesTool(categories),
    ]
    if aggregate_query_runner is not None:
        tools.append(QueryDocumentsTool(runner=aggregate_query_runner))
    if memory_recall is not None:
        tools.append(MemorySearchTool(memory_recall))
    if web_searcher is not None:
        tools.append(InternetSearchTool(web_searcher))
    return ToolRegistry(tools)
