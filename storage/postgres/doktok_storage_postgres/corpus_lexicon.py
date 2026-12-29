"""Targeted confirmed-entity candidates for Understand-stage LLM entity correction (#1274).

Uses ONLY canonical (deduplicated) PERSON/ORG entities in ``kg_entities`` plus their mention doc
counts in ``kg_entity_mentions`` — never raw OCR ``document_entities`` counts for name protection.

Protection rule is exact: a question word is "already a confirmed name" only when it IS an exact
whole-token of a canonical PERSON/ORG label with >= 5 mention docs (e.g. ``Cotarlea`` inside
``Cotarlea Ioan``). A random English word like ``hunger`` found in 4 noisy OCR values is NOT a
confirmed person name, so it is offered candidates (including context candidates from an adjacent
confirmed first name such as ``Lucian`` -> ``Lucian Hanga``) for the Understand LLM to weigh.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence

from doktok_core.caching import BoundedTtlCache
from doktok_core.chat.corpus_asr import (
    CandidateName,
    CorpusHints,
    build_corpus_hints,
    edit_distance_within_budget,
    extract_suspect_words,
)
from doktok_core.search_fold import fold_search_text
from psycopg.rows import dict_row

from doktok_storage_postgres.db import Database

logger = logging.getLogger(__name__)

_LOOKUP_RESULT_CACHE: BoundedTtlCache[CorpusHints] = BoundedTtlCache(20.0, max_entries=256)
_ALPHA_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿĀ-ž]+", re.UNICODE)
_BAD_LABEL_WORDS = {"und", "and", "cu", "si", "sau"}
_NAME_TOKEN_MIN_DC = 5


def _clean_entity_label(raw: str) -> str | None:
    label = " ".join((raw or "").split()).strip()
    if not label or len(label) > 55:
        return None
    toks = _ALPHA_RE.findall(label)
    if not toks or len(toks) > 4:
        return None
    for t in toks:
        if len(t) < 2 or len(t) > 24 or t.lower() in _BAD_LABEL_WORDS:
            return None
    # Reject labels containing digits or heavy punctuation besides space/apostrophe/hyphen
    if re.search(r"[^A-Za-zÀ-ÖØ-öø-ÿĀ-ž '\-]", label):
        return None
    return label


def _label_tok_pairs(label: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for t in _ALPHA_RE.findall(label or ""):
        ft = fold_search_text(t)
        if len(ft) >= 3 and ft not in seen:
            seen.add(ft)
            out.append((ft, t))
    return out


def _lookup_uncached(
    db: Database,
    tenant_id: str,
    question: str,
    q_words: list[str],
) -> CorpusHints:
    candidates: list[CandidateName] = []
    keep_exact: list[tuple[str, str]] = []

    with db.connection() as conn, conn.transaction():
        cur = conn.cursor(row_factory=dict_row)
        cur.execute("SELECT set_config('statement_timeout', '1200', true)")
        cur.execute("SELECT set_config('pg_trgm.strict_word_similarity_threshold', '0.32', true)")

        search_words = [w for w in q_words if len(w) >= 3][:8]
        # rows_by_id: eid -> (clean_label, kind, pairs)
        rows_by_id: dict[str, tuple[str, str, list[tuple[str, str]]]] = {}
        word_direct_toks: dict[str, set[str]] = {w: set() for w in search_words}

        for w in search_words:
            rows = cur.execute(
                "SELECT id, entity_type, display_name, normalized_value FROM kg_entities "
                "WHERE tenant_id = %s AND entity_type IN ('PERSON', 'ORG') "
                "AND (canonical_id IS NULL OR canonical_id = id) "
                "AND (%s <<%% doktok_fold(normalized_value) "
                "OR doktok_fold(normalized_value) LIKE %s) LIMIT 160",
                (tenant_id, w, f"%{w[:4]}%"),
            ).fetchall()
            for r in rows:
                label = _clean_entity_label(str(r["display_name"] or "")) or _clean_entity_label(
                    str(r["normalized_value"] or "")
                )
                if label is None:
                    continue
                kind = "kg_person" if str(r["entity_type"]).upper() == "PERSON" else "kg_org"
                pairs = _label_tok_pairs(label)
                eid = str(r["id"])
                rows_by_id.setdefault(eid, (label, kind, pairs))
                for ft, _disp in pairs:
                    if w != ft and edit_distance_within_budget(w, ft) is not None:
                        word_direct_toks[w].add(ft)

        mention_dc: dict[str, int] = {}
        if rows_by_id:
            m_rows = cur.execute(
                "SELECT canonical_entity_id AS eid, COUNT(DISTINCT document_id) AS dc "
                "FROM kg_entity_mentions "
                "WHERE tenant_id = %s AND canonical_entity_id = ANY(%s) GROUP BY 1",
                (tenant_id, list(rows_by_id.keys())),
            ).fetchall()
            mention_dc = {str(r["eid"]): int(r["dc"]) for r in m_rows}

    # Token stats across matched confirmed canonical labels (max mention dc per token).
    tok_best: dict[str, tuple[int, str, str]] = {}  # ft -> (dc, clean_disp, full_label)
    for eid, (label, kind, pairs) in rows_by_id.items():
        dc = mention_dc.get(eid, 0)
        if dc < 1:
            continue
        for ft, disp in pairs:
            clean_disp = (
                disp[:1].upper() + disp[1:] if kind == "kg_person" and disp.islower() else disp
            )
            prev = tok_best.get(ft)
            if prev is None or dc > prev[0]:
                tok_best[ft] = (dc, clean_disp, label)

    protected_words: set[str] = set()
    for w in q_words:
        info = tok_best.get(w)
        if info is not None and info[0] >= _NAME_TOKEN_MIN_DC:
            protected_words.add(w)
            keep_exact.append((w, info[2]))

    # Direct candidates per non-protected word
    cand_toks_by_word: dict[str, set[str]] = {}
    for w in search_words:
        if w in protected_words:
            continue
        cand_toks_by_word[w] = {ft for ft in word_direct_toks.get(w, set()) if ft in tok_best}

    # Context-anchor candidates: a non-protected word next to a confirmed name token (e.g.
    # "Lucian" next to "hunger") inherits surname/other tokens from high-mention labels containing
    # that confirmed anchor token.
    seq = [fold_search_text(t) for t in _ALPHA_RE.findall(question or "")]
    for w in search_words:
        if w in protected_words or w not in seq:
            continue
        idx = seq.index(w)
        pool = cand_toks_by_word.setdefault(w, set())
        for nidx in (idx - 1, idx + 1):
            if not (0 <= nidx < len(seq)):
                continue
            anchor = seq[nidx]
            if anchor not in protected_words and len(anchor) < 3:
                continue
            # gather tokens from labels containing anchor as whole token (highest mention dc first)
            anchor_labels = [
                (mention_dc.get(eid, 0), label, pairs)
                for eid, (label, _kind, pairs) in rows_by_id.items()
                if any(ft == anchor for ft, _ in pairs) and mention_dc.get(eid, 0) >= 20
            ]
            anchor_labels.sort(key=lambda item: -item[0])
            added = 0
            for _dc, _label, pairs in anchor_labels[:5]:
                for ft, _disp in pairs:
                    if (
                        ft != anchor
                        and ft not in q_words
                        and ft not in protected_words
                        and len(ft) >= 3
                    ):
                        pool.add(ft)
                        added += 1
                        if added >= 4:
                            break
                if added >= 4:
                    break

    # Emit top candidates per non-protected word
    for w, tok_set in cand_toks_by_word.items():
        # Prefer direct close-edit matches above context co-tokens unless context has strong support
        direct_toks = [ft for ft in tok_set if edit_distance_within_budget(w, ft) is not None]
        ctx_toks = [ft for ft in tok_set if ft not in direct_toks]
        direct_toks.sort(key=lambda ft: -tok_best[ft][0])
        ctx_toks.sort(key=lambda ft: -tok_best[ft][0])
        chosen_toks = (direct_toks[:3] + ctx_toks[:2])[:4] if direct_toks else ctx_toks[:3]
        for ft in chosen_toks:
            dc, clean_disp, label = tok_best[ft]
            candidates.append(CandidateName(w, clean_disp, label, dc))

    return build_corpus_hints(question, candidates, keep_exact=keep_exact)


def lookup_corpus_hints_for_query(
    db: Database,
    tenant_id: str,
    question: str,
    *,
    asr_alternatives: Sequence[str] = (),
) -> CorpusHints:
    del asr_alternatives  # ASR alternatives are appended by build_understand_prompt
    q_words = extract_suspect_words(question, max_words=8)
    if not q_words:
        return CorpusHints("", {})

    key = (tenant_id, tuple(q_words), question.strip().casefold())
    return _LOOKUP_RESULT_CACHE.get_or_compute(
        key, lambda: _lookup_uncached(db, tenant_id, question, q_words)
    )
