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
    asr_token_score,
    build_corpus_hints,
    extract_suspect_words,
    is_stopword,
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


_CANDIDATE_MIN_DC = 2
_PHRASE_MIN_LABEL_DC = 10
_PHRASE_MIN_PAIR_SCORE = 12.0
_PHRASE_MARGIN = 1.15
_WORD_FIX_MIN_SCORE = 11.0
_WORD_FIX_MARGIN = 1.3


def _label_score_pair(
    w1: str, w2: str, t1: str, t2: str, tok_best: dict[str, tuple[int, str, str]]
) -> float:
    dc1 = tok_best.get(t1, (1, "", ""))[0]
    dc2 = tok_best.get(t2, (1, "", ""))[0]
    s1 = asr_token_score(w1, t1, dc1)
    s2 = asr_token_score(w2, t2, dc2)
    if s1 <= 0 or s2 <= 0:
        return 0.0
    return s1 + s2


def _best_label_pair_score(
    w1: str,
    w2: str,
    toks: list[str],
    tok_best: dict[str, tuple[int, str, str]],
    protected_words: set[str],
) -> float:
    best_for_label = 0.0
    for ia, t1 in enumerate(toks):
        if w1 in protected_words and w1 != t1:
            continue
        for ib, t2 in enumerate(toks):
            if ia == ib or (w2 in protected_words and w2 != t2):
                continue
            sc = _label_score_pair(w1, w2, t1, t2, tok_best)
            if sc <= 0:
                continue
            sc += 0.5 if ia < ib else 0.0
            if sc > best_for_label:
                best_for_label = sc
    return best_for_label


def _find_joint_phrase_matches(
    question: str,
    rows_by_id: dict[str, tuple[str, str, list[tuple[str, str]]]],
    mention_dc: dict[str, int],
    tok_best: dict[str, tuple[int, str, str]],
    protected_words: set[str],
) -> list[tuple[str, str, int]]:
    """Adjacent non-stopword pairs jointly matching two tokens of one canonical person."""
    matches = list(_ALPHA_RE.finditer(question or ""))
    folded = [fold_search_text(m.group()) for m in matches]
    # Candidates keyed by start word position -> (score, raw_phrase, label, dc)
    by_pos: dict[int, tuple[float, str, str, int]] = {}

    for i in range(len(matches) - 1):
        w1, w2 = folded[i], folded[i + 1]
        if len(w1) < 3 or len(w2) < 3 or is_stopword(w1) or is_stopword(w2):
            continue
        if w1 in protected_words and w2 in protected_words:
            continue
        raw_phrase = question[matches[i].start() : matches[i + 1].end()]
        # identity = folded canonical label so duplicate rows for the same name do not mask margin
        scores_by_ident: dict[str, tuple[float, str, int]] = {}
        for eid, (label, kind, pairs) in rows_by_id.items():
            if kind != "kg_person":
                continue
            label_dc = mention_dc.get(eid, 0)
            if label_dc < _PHRASE_MIN_LABEL_DC:
                continue
            best_for_label = _best_label_pair_score(
                w1, w2, [ft for ft, _ in pairs], tok_best, protected_words
            )
            if best_for_label <= 0:
                continue
            ident = fold_search_text(label)
            prev = scores_by_ident.get(ident)
            if prev is None or best_for_label > prev[0]:
                scores_by_ident[ident] = (best_for_label, label, label_dc)
        ranked = sorted(
            ((sc, label, dc) for sc, label, dc in scores_by_ident.values()),
            key=lambda x: -x[0],
        )
        if not ranked:
            continue
        best_sc, label, dc = ranked[0]
        runner_sc = ranked[1][0] if len(ranked) > 1 else 0.0
        if best_sc >= _PHRASE_MIN_PAIR_SCORE and best_sc >= _PHRASE_MARGIN * runner_sc:
            by_pos[i] = (best_sc, raw_phrase, label, dc)

    # Greedy non-overlapping selection by score
    selected: list[tuple[int, str, str, int]] = []
    used_positions: set[int] = set()
    for i in sorted(by_pos, key=lambda pos: -by_pos[pos][0]):
        if i in used_positions or (i + 1) in used_positions:
            continue
        _sc, raw, label, dc = by_pos[i]
        selected.append((i, raw, label, dc))
        used_positions.update((i, i + 1))
    selected.sort(key=lambda item: item[0])
    return [(raw, label, dc) for _i, raw, label, dc in selected]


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
        cur.execute("SELECT set_config('pg_trgm.similarity_threshold', '0.25', true)")

        search_words = [w for w in q_words if len(w) >= 3][:8]
        rows_by_id: dict[str, tuple[str, str, list[tuple[str, str]]]] = {}
        word_matched_toks: dict[str, set[str]] = {w: set() for w in search_words}

        for w in search_words:
            rows = cur.execute(
                "SELECT id, entity_type, display_name, normalized_value FROM kg_entities "
                "WHERE tenant_id = %s AND entity_type IN ('PERSON', 'ORG') "
                "AND (canonical_id IS NULL OR canonical_id = id) "
                "AND (%s %% doktok_fold(COALESCE(NULLIF(display_name, ''), normalized_value)) "
                "OR doktok_fold(COALESCE(NULLIF(display_name, ''), normalized_value)) LIKE %s) "
                "ORDER BY (CASE WHEN entity_type = 'PERSON' THEN 0 ELSE 1 END), "
                "similarity(doktok_fold(COALESCE(NULLIF(display_name, ''), normalized_value)), %s) "
                "DESC "
                "LIMIT 80",
                (tenant_id, w, f"%{w[:3]}%", w),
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
                    if ft != w:
                        word_matched_toks[w].add(ft)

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
    tok_best: dict[str, tuple[int, str, str]] = {}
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

    cand_toks_by_word: dict[str, set[str]] = {}
    for w in search_words:
        if w in protected_words:
            continue
        pool: set[str] = set()
        for ft in word_matched_toks.get(w, set()):
            if ft not in tok_best or tok_best[ft][0] < _CANDIDATE_MIN_DC:
                continue
            if asr_token_score(w, ft, tok_best[ft][0]) > 0:
                pool.add(ft)
        cand_toks_by_word[w] = pool

    # Context-anchor propagation: neighbor anchor can be a protected exact name OR the top
    # candidate token of an adjacent suspect word (e.g. "luchean" -> candidate "lucian" anchors
    # neighbor "hunger" toward "hanga"). Co-tokens must still be phonetically/fuzzy plausible for
    # the neighbor word so verbs like "finde" never inherit a surname.
    seq = [fold_search_text(t) for t in _ALPHA_RE.findall(question or "")]
    for w in search_words:
        if w in protected_words or w not in seq:
            continue
        idx = seq.index(w)
        pool = cand_toks_by_word.setdefault(w, set())
        for nidx in (idx - 1, idx + 1):
            if not (0 <= nidx < len(seq)):
                continue
            anchor_w = seq[nidx]
            if anchor_w in protected_words:
                anchor_toks = {anchor_w}
            else:
                cand_scored = sorted(
                    (
                        (
                            asr_token_score(anchor_w, ft, tok_best[ft][0]),
                            ft,
                        )
                        for ft in cand_toks_by_word.get(anchor_w, set())
                        if ft in tok_best
                    ),
                    key=lambda item: (-item[0], item[1]),
                )
                anchor_toks = {ft for _s, ft in cand_scored[:2]}
            if not anchor_toks:
                continue
            anchor_labels = [
                (mention_dc.get(eid, 0), pairs)
                for eid, (_label, _kind, pairs) in rows_by_id.items()
                if mention_dc.get(eid, 0) >= _PHRASE_MIN_LABEL_DC
                and any(ft in anchor_toks for ft, _ in pairs)
            ]
            anchor_labels.sort(key=lambda item: -item[0])
            for _dc, pairs in anchor_labels[:6]:
                for ft, _disp in pairs:
                    if (
                        ft not in anchor_toks
                        and ft not in q_words
                        and ft not in protected_words
                        and ft in tok_best
                        and tok_best[ft][0] >= _CANDIDATE_MIN_DC
                        and asr_token_score(w, ft, tok_best[ft][0]) > 0
                    ):
                        pool.add(ft)

    phrase_matches = _find_joint_phrase_matches(
        question, rows_by_id, mention_dc, tok_best, protected_words
    )
    phrase_raw_words = {
        tok for raw_p, _lbl, _dc in phrase_matches for tok in fold_search_text(raw_p).split()
    }

    word_fixes: dict[str, str] = {}
    for w, tok_set in cand_toks_by_word.items():
        scored = sorted(
            ((asr_token_score(w, ft, tok_best[ft][0]), ft) for ft in tok_set),
            key=lambda item: (-item[0], item[1]),
        )
        chosen = [ft for _s, ft in scored[:4]]
        for ft in chosen:
            dc, clean_disp, label = tok_best[ft]
            candidates.append(CandidateName(w, clean_disp, label, dc))
        if w not in protected_words and w not in phrase_raw_words and scored:
            s1, ft1 = scored[0]
            s2 = scored[1][0] if len(scored) > 1 else 0.0
            if s1 >= _WORD_FIX_MIN_SCORE and s1 >= _WORD_FIX_MARGIN * s2:
                word_fixes[w] = tok_best[ft1][1]

    return build_corpus_hints(
        question,
        candidates,
        keep_exact=keep_exact,
        phrase_matches=phrase_matches,
        word_fixes=word_fixes,
    )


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
