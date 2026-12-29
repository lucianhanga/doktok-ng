"""Index-assisted confirmed-entity lookup for Understand-stage ASR hints (#1269, #1274).

Fetches confirmed (canonical, deduplicated) PERSON/ORG entities from ``kg_entities`` and their
document mention counts, plus exact per-word attestation counts from ``document_entities``:
- Raw word attestation: exact ``=`` btree probes on ``doktok_fold(normalized_value)`` with
  ``LIMIT 12`` (~0.2 ms/word; 12 means 12+ docs). Words with >= ``min_docs`` docs are reported to
  the Understand LLM as attested so real names like ``Cotarlea`` are never rewritten.
- Candidate confirmed entities: ``pg_trgm`` strict word similarity (``w <<% label``) on the small
  ``kg_entities`` table using the GIN index ``idx_kg_entities_fold_trgm`` (~1.5 ms/word), restricted
  to canonical PERSON/ORG rows, then filtered to whole-token edit distance in Python.
- Mention doc counts: ``kg_entity_mentions`` grouped only for matched candidate ids via
  ``canonical_entity_id = ANY(...)`` (~2 ms).
Results are cached per tenant/word-set for 20s in a bounded TTL cache.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence

from doktok_core.caching import BoundedTtlCache
from doktok_core.chat.corpus_asr import (
    CorpusCandidate,
    CorpusHints,
    build_corpus_hints,
    edit_distance_within_budget,
    extract_suspect_words,
)
from doktok_core.search_fold import fold_search_text
from psycopg.rows import dict_row

from doktok_storage_postgres.db import Database

logger = logging.getLogger(__name__)

_LOOKUP_CACHE: BoundedTtlCache[CorpusHints] = BoundedTtlCache(20.0, max_entries=256)
_ALPHA_TOKEN_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿĀ-ž]+", re.UNICODE)
_WORDS_DC_CAP = 12
_MIN_DOCS = 3


def _label_tokens(label: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw_tok in _ALPHA_TOKEN_RE.findall(label or ""):
        ft = fold_search_text(raw_tok)
        if len(ft) >= 3 and ft not in seen:
            seen.add(ft)
            out.append((ft, raw_tok))
    return out


def _kg_kind(entity_type: str) -> str:
    return "kg_person" if (entity_type or "").upper() == "PERSON" else "kg_org"


def _lookup_uncached(
    db: Database,
    tenant_id: str,
    question: str,
    q_words: list[str],
    alt_words: list[str],
    asr_alternatives: Sequence[str],
) -> CorpusHints:
    query_word_dfs: dict[str, int] = {}
    candidates: list[CorpusCandidate] = []

    with db.connection() as conn, conn.transaction():
        cur = conn.cursor(row_factory=dict_row)
        cur.execute("SELECT set_config('statement_timeout', '1200', true)")

        for w in q_words:
            rows = cur.execute(
                "SELECT document_id FROM document_entities "
                "WHERE tenant_id = %s AND doktok_fold(normalized_value) = %s LIMIT %s",
                (tenant_id, w, _WORDS_DC_CAP),
            ).fetchall()
            query_word_dfs[w] = len(rows)

        cand_words: list[str] = []
        for w in [*q_words, *alt_words]:
            if len(w) < 4 or w in cand_words:
                continue
            own = query_word_dfs.get(w, 0)
            if (len(w) == 4 and own != 0) or own >= _MIN_DOCS:
                continue
            cand_words.append(w)
            if len(cand_words) >= 6:
                break

        if cand_words:
            cur.execute(
                "SELECT set_config('pg_trgm.strict_word_similarity_threshold', '0.45', true)"
            )
            matched_by_id: dict[str, tuple[dict[str, object], list[tuple[str, str]]]] = {}
            for w in cand_words:
                rows = cur.execute(
                    "SELECT id, entity_type, "
                    "COALESCE(NULLIF(btrim(display_name), ''), normalized_value) AS label "
                    "FROM kg_entities "
                    "WHERE tenant_id = %s AND entity_type IN ('PERSON', 'ORG') "
                    "AND (canonical_id IS NULL OR canonical_id = id) "
                    "AND %s <<%% doktok_fold(normalized_value) LIMIT 80",
                    (tenant_id, w),
                ).fetchall()
                for r in rows:
                    label = str(r["label"] or "")
                    toks = [
                        (ft, disp)
                        for ft, disp in _label_tokens(label)
                        if edit_distance_within_budget(w, ft) is not None
                    ]
                    if not toks:
                        continue
                    eid = str(r["id"])
                    if eid in matched_by_id:
                        prev_row, prev_toks = matched_by_id[eid]
                        merged = list(prev_toks)
                        for t in toks:
                            if t[0] not in {x[0] for x in merged}:
                                merged.append(t)
                        matched_by_id[eid] = (prev_row, merged)
                    else:
                        matched_by_id[eid] = (dict(r), toks)

            mention_dc: dict[str, int] = {}
            if matched_by_id:
                m_rows = cur.execute(
                    "SELECT canonical_entity_id AS eid, COUNT(DISTINCT document_id) AS dc "
                    "FROM kg_entity_mentions "
                    "WHERE tenant_id = %s AND canonical_entity_id = ANY(%s) GROUP BY 1",
                    (tenant_id, list(matched_by_id.keys())),
                ).fetchall()
                mention_dc = {str(r["eid"]): int(r["dc"]) for r in m_rows}

            for eid, (r, toks) in matched_by_id.items():
                dc = mention_dc.get(eid, 0)
                if dc < 1:
                    continue
                kind = _kg_kind(str(r["entity_type"]))
                for ft, disp in toks:
                    clean_disp = (
                        disp[:1].upper() + disp[1:]
                        if kind == "kg_person" and disp.islower()
                        else disp
                    )
                    candidates.append(CorpusCandidate(ft, clean_disp, dc, kind))

    return build_corpus_hints(
        question,
        query_word_dfs,
        candidates,
        asr_alternatives=asr_alternatives,
    )


def lookup_corpus_hints_for_query(
    db: Database,
    tenant_id: str,
    question: str,
    *,
    asr_alternatives: Sequence[str] = (),
) -> CorpusHints:
    q_words = extract_suspect_words(question, max_words=8)
    if not q_words:
        return CorpusHints("", {})

    alt_words: list[str] = []
    for alt in asr_alternatives:
        if not isinstance(alt, str):
            continue
        for w in extract_suspect_words(alt, max_words=4):
            if w not in q_words and w not in alt_words:
                alt_words.append(w)
            if len(alt_words) >= 4:
                break
        if len(alt_words) >= 4:
            break

    key = (tenant_id, tuple(q_words), tuple(alt_words))
    return _LOOKUP_CACHE.get_or_compute(
        key,
        lambda: _lookup_uncached(db, tenant_id, question, q_words, alt_words, asr_alternatives),
    )
