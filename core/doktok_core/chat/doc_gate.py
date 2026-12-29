"""Document-level relevance gate before chunk reranking (#1306).

Cross-references RAG candidate chunks back to their parent documents so a small fast LLM scores
each candidate document ONCE using title + document_date + summary + best matching snippet (the
page-1 identity/date and the page-N value context that individual chunks lack), then expands the
surviving documents back to their best chunks for downstream chunk reranking.

Reliability invariants:
- Used in Deep / Agentic paths (Fast stays extra-LLM-call-free).
- Fail-open on timeout, provider error, malformed JSON, or an empty selection: the original
  candidate pool is returned unchanged rather than producing a false refusal.
- Pool size <= keep_docs skips the LLM call entirely.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from dataclasses import dataclass, field

from doktok_contracts.ports import ChatModelProvider
from doktok_contracts.schemas import SearchHit

from doktok_core.chat.pipeline_common import parse_first_json

_RRF_K = 60


@dataclass(frozen=True)
class DocCard:
    document_id: str
    title: str
    summary: str
    document_date: str
    snippet: str
    hits: tuple[SearchHit, ...] = field(repr=False)
    rrf_score: float = 0.0


@dataclass(frozen=True)
class DocGateResult:
    hits: list[SearchHit]
    kept_doc_ids: list[str]
    applied: bool
    reason: str


def _clean(value: object) -> str:
    return " ".join(str(value or "").split())


@dataclass
class _Group:
    rrf: float
    rep: SearchHit
    hits: list[SearchHit] = field(default_factory=list)


def group_doc_candidates(hits: Sequence[SearchHit], max_candidates: int = 24) -> list[DocCard]:
    """Group chunks by document_id, ranked by RRF of each doc's best 2 chunks (ties by first
    appearance). Capping RRF accumulation at 2 chunks stops duplicate-heavy docs crowding others."""
    grouped: dict[str, _Group] = {}
    order_index: dict[str, int] = {}
    for idx, h in enumerate(hits):
        did = h.document_id or f"chunk:{h.chunk_id}"
        grp = grouped.get(did)
        if grp is None:
            grp = _Group(rrf=0.0, rep=h)
            grouped[did] = grp
            order_index[did] = idx
        if len(grp.hits) < 2:
            grp.hits.append(h)
            grp.rrf += 1.0 / (_RRF_K + idx + 1)

    ordered = sorted(grouped.items(), key=lambda kv: (-kv[1].rrf, order_index[kv[0]]))[
        : max(1, max_candidates)
    ]
    cards: list[DocCard] = []
    for did, grp in ordered:
        best_chunk = grp.hits[0] if grp.hits else grp.rep
        body = _clean(best_chunk.text or best_chunk.snippet)[:180]
        date_val = getattr(grp.rep, "document_date", None)
        cards.append(
            DocCard(
                document_id=did,
                title=_clean(grp.rep.title or grp.rep.original_filename or "Untitled")[:140],
                summary=_clean(grp.rep.summary)[:320],
                document_date=_clean(date_val) or "unknown",
                snippet=body or _clean(best_chunk.snippet)[:180],
                hits=tuple(grp.hits),
                rrf_score=grp.rrf,
            )
        )
    return cards


def build_doc_gate_prompt(
    question: str,
    cards: Sequence[DocCard],
    entities: Sequence[str] = (),
    keep_docs: int = 12,
) -> str:
    ent_line = ", ".join(_clean(e) for e in entities if _clean(e)) or "none specified"
    lines = [
        "You are filtering candidate documents BEFORE passage reranking for a document QA system.",
        "Candidate documents follow with title, date, summary, and best matching passage excerpt.",
        "Pick the documents that can genuinely contain evidence answering the question.",
        "Rules:",
        "- Judge topic fit on ALL fields (summary and excerpt matter; titles can be generic).",
        "- Respect people/entities: do not keep a different person with same surname context.",
        f"- Entities of interest: {ent_line}.",
        "- Respect exclusions ('not X' / 'nicht X' in question -> exclude X-only docs).",
        "- For recency ('latest', 'letzte', 'neueste'), score newer dated matching docs higher.",
        f"- Return at most {max(1, keep_docs)} documents, best first.",
        '- Output ONLY JSON {"docs":[{"id":1,"score":0.95}]} with integer ids, no fences.',
        "",
        f"Question: {question.strip()}",
        "",
        "Candidate documents:",
    ]
    for i, c in enumerate(cards, start=1):
        lines.append(
            f"{i}. [id={i}] title={json.dumps(c.title, ensure_ascii=False)}"
            f" | date={c.document_date}"
            f" | summary={json.dumps(c.summary, ensure_ascii=False)}"
            f" | excerpt={json.dumps(c.snippet, ensure_ascii=False)}"
        )
    return "\n".join(lines)


def parse_doc_gate_selection(raw: str, cards: Sequence[DocCard]) -> list[tuple[str, float]] | None:
    """Parse model JSON into [(document_id, score)] sorted by score desc (stable). Returns None when
    malformed/unparseable; returns [] for a valid explicit empty list (caller fail-opens on [])."""
    text = raw or ""
    data = parse_first_json(text)
    items: object = None
    if isinstance(data, dict) and isinstance(data.get("docs"), list):
        items = data["docs"]
    elif isinstance(data, list):
        items = data
    else:
        # Only accept a bare JSON array when the response itself starts with '[' (after fences/ws),
        # never mine nested arrays out of an unrelated JSON object.
        cleaned = text.replace("```json", "").replace("```", "").strip()
        if cleaned.startswith("["):
            try:
                arr, _end = json.JSONDecoder().raw_decode(cleaned, 0)
                if isinstance(arr, list):
                    items = arr
            except ValueError:
                pass
    if not isinstance(items, list):
        return None

    seen: set[str] = set()
    parsed: list[tuple[str, float, int]] = []
    for pos, item in enumerate(items):
        doc_id: object = None
        score: object = 0.5
        if isinstance(item, dict):
            doc_id = item.get("id")
            score = item.get("score", 0.5)
        else:
            doc_id = item
        if isinstance(doc_id, str) and doc_id.strip().isdigit():
            doc_id = int(doc_id.strip())
        if not isinstance(doc_id, int) or isinstance(doc_id, bool):
            continue
        if doc_id < 1 or doc_id > len(cards):
            continue
        did = cards[doc_id - 1].document_id
        if did in seen:
            continue
        seen.add(did)
        try:
            s = float(score)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            s = 0.5
        s = max(0.0, min(1.0, s))
        parsed.append((did, s, pos))

    parsed.sort(key=lambda t: (-t[1], t[2]))
    return [(did, s) for did, s, _ in parsed]


def apply_doc_gate(
    hits: Sequence[SearchHit],
    kept_doc_ids: Sequence[str],
    max_chunks_per_doc: int = 3,
) -> list[SearchHit]:
    """Filter original candidate chunks to surviving documents, preserving each document's original
    chunk order, capped at max_chunks_per_doc chunks per surviving document. Pure / non-mutating."""
    by_doc: dict[str, list[SearchHit]] = {}
    for h in hits:
        did = h.document_id or f"chunk:{h.chunk_id}"
        by_doc.setdefault(did, []).append(h)
    out: list[SearchHit] = []
    for did in kept_doc_ids:
        out.extend(by_doc.get(did, [])[: max(1, max_chunks_per_doc)])
    return out


def run_doc_gate(
    hits: Sequence[SearchHit],
    *,
    question: str,
    model: ChatModelProvider,
    entities: Sequence[str] = (),
    max_candidates: int = 24,
    keep_docs: int = 12,
    max_chunks_per_doc: int = 3,
    timeout_seconds: float = 6.0,
) -> DocGateResult:
    """Run one bounded batched doc-level gate call; fail-open to original hits on any failure."""
    pool = list(hits)
    if not pool or not question.strip():
        return DocGateResult(
            hits=pool, kept_doc_ids=[], applied=False, reason="empty pool or question"
        )

    cards = group_doc_candidates(pool, max_candidates=max_candidates)
    threshold_skip = max(2, keep_docs)
    if len(cards) <= threshold_skip:
        return DocGateResult(
            hits=pool,
            kept_doc_ids=list(dict.fromkeys(c.document_id for c in cards)),
            applied=False,
            reason=f"pool {len(cards)} docs <= keep {keep_docs}: gate skipped",
        )

    prompt = build_doc_gate_prompt(question, cards, entities=entities, keep_docs=keep_docs)
    ex = ThreadPoolExecutor(max_workers=1, thread_name_prefix="doc-gate")
    try:
        fut = ex.submit(model.complete, prompt)
        raw = fut.result(timeout=timeout_seconds)
    except FuturesTimeoutError:
        return DocGateResult(
            hits=pool,
            kept_doc_ids=[],
            applied=False,
            reason=f"gate timeout {timeout_seconds:.1f}s: fail-open",
        )
    except Exception as exc:  # noqa: BLE001 - fail-open is a hard invariant for pre-rerank gate
        return DocGateResult(
            hits=pool,
            kept_doc_ids=[],
            applied=False,
            reason=f"gate error ({type(exc).__name__}): fail-open",
        )
    finally:
        ex.shutdown(wait=False, cancel_futures=True)

    selection = parse_doc_gate_selection(raw if isinstance(raw, str) else "", cards)
    if selection is None:
        return DocGateResult(
            hits=pool, kept_doc_ids=[], applied=False, reason="malformed gate JSON: fail-open"
        )
    if not selection:
        return DocGateResult(
            hits=pool, kept_doc_ids=[], applied=False, reason="gate selected 0 docs: fail-open"
        )

    kept_ids = [did for did, _ in selection[: max(1, keep_docs)]]
    filtered = apply_doc_gate(pool, kept_ids, max_chunks_per_doc=max_chunks_per_doc)
    reason = (
        f"doc gate kept {len(kept_ids)}/{len(cards)} docs ({len(pool)} -> {len(filtered)} chunks)"
    )
    return DocGateResult(hits=filtered, kept_doc_ids=kept_ids, applied=True, reason=reason)
