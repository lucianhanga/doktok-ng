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
import math
import re
from collections import Counter
from collections.abc import Sequence
from typing import Any

from doktok_core.caching import BoundedTtlCache
from doktok_core.chat.corpus_asr import (
    CandidateName,
    CorpusHints,
    EntityLabelCandidate,
    asr_token_score,
    build_corpus_hints,
    compute_entity_token_fixes,
    extract_suspect_words,
    is_stopword,
)
from doktok_core.search_fold import fold_search_text
from psycopg import Cursor
from psycopg.rows import dict_row

from doktok_storage_postgres.db import Database

logger = logging.getLogger(__name__)

_LOOKUP_RESULT_CACHE: BoundedTtlCache[CorpusHints] = BoundedTtlCache(20.0, max_entries=256)
_LINK_CACHE: BoundedTtlCache[tuple[dict[str, str], dict[str, str]]] = BoundedTtlCache(
    20.0, max_entries=256
)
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
    s1 = (7.5 + math.log10(dc1 + 1)) if w1 == t1 else asr_token_score(w1, t1, dc1)
    s2 = (7.5 + math.log10(dc2 + 1)) if w2 == t2 else asr_token_score(w2, t2, dc2)
    if s1 <= 0 or s2 <= 0:
        return 0.0
    return s1 + s2


_PERSON_MARKERS = frozenset({"von", "herr", "herrn", "frau", "dr", "lui", "numele"})


def _pretty_person_label(label: str) -> str:
    if not label:
        return label
    if label.islower():
        return " ".join(w[:1].upper() + w[1:] if w else w for w in label.split())
    return label


def _cap_person_word(disp: str, kind: str) -> str:
    if kind == "kg_person" and disp.islower():
        return disp[:1].upper() + disp[1:]
    return disp


def _fetch_dominant_mention_labels(
    cur: Cursor[Any], tenant_id: str, eids: list[str]
) -> dict[str, str]:
    """Dominant clean mention label per canonical entity (majority by doc count).

    A merged canonical display_name can carry a typo (e.g. 'Viviana Cortirlea' while >1,200 mention
    documents spell 'viviana cotirlea'); majority mention spelling is the attested name (#1325).
    """
    if not eids:
        return {}
    rows = cur.execute(
        "SELECT canonical_entity_id AS eid, norm, doc_id FROM ("
        "  SELECT canonical_entity_id, lower(trim(normalized_value)) AS norm,"
        " document_id AS doc_id,"
        "         ROW_NUMBER() OVER (PARTITION BY canonical_entity_id ORDER BY document_id) AS rn"
        "  FROM kg_entity_mentions WHERE tenant_id = %s AND canonical_entity_id = ANY(%s)"
        ") sub WHERE rn <= 600",
        (tenant_id, eids),
    ).fetchall()
    counts: dict[str, Counter[str]] = {}
    seen_docs: dict[tuple[str, str], set[str]] = {}
    for r in rows:
        eid = str(r["eid"])
        norm = str(r["norm"] or "")
        cleaned = _clean_entity_label(norm)
        if cleaned is None:
            continue
        did = str(r["doc_id"])
        pair = (eid, cleaned.lower())
        s_docs = seen_docs.setdefault(pair, set())
        if did in s_docs:
            continue
        s_docs.add(did)
        counts.setdefault(eid, Counter())[cleaned.lower()] += 1
    best_norm: dict[str, str] = {}
    for eid, cnt in counts.items():
        if cnt:
            best_norm[eid] = cnt.most_common(1)[0][0]
    # Reconstruct clean display casing from the chosen lower label
    out: dict[str, str] = {}
    for eid, low in best_norm.items():
        # Find a cleaned label whose lower() matches (preserves umlaut casing if present)
        chosen = None
        for r in rows:
            if str(r["eid"]) == eid:
                c = _clean_entity_label(str(r["norm"] or ""))
                if c and c.lower() == low:
                    chosen = c
                    break
        out[eid] = _pretty_person_label(chosen or low)
    return out


def _is_capitalized_raw_tokens(question: str) -> dict[str, bool]:
    out: dict[str, bool] = {}
    for m in _ALPHA_RE.finditer(question or ""):
        surf = m.group()
        f = fold_search_text(surf)
        if f not in out:
            out[f] = bool(surf[:1].isupper())
    return out


def _next_to_protected_person(
    seq: Sequence[str], w: str, protected_words: set[str], person_tokens: set[str]
) -> bool:
    """Lowercase surname-position neighbor: immediately AFTER a confirmed person token."""
    anchors = protected_words & person_tokens
    return any(tok == w and idx > 0 and seq[idx - 1] in anchors for idx, tok in enumerate(seq))


def _after_person_marker(seq: Sequence[str], w: str) -> bool:
    for idx, tok in enumerate(seq):
        if tok == w and idx > 0 and seq[idx - 1] in _PERSON_MARKERS:
            return True
    return False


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
        matched_eids_by_word: dict[str, list[str]] = {w: [] for w in search_words}

        for w in search_words:
            rows = cur.execute(
                "SELECT id, entity_type, display_name, normalized_value FROM kg_entities "
                "WHERE tenant_id = %s AND entity_type IN ('PERSON', 'GPE') "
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
                eid = str(r["id"])
                if eid in rows_by_id:
                    continue
                disp_label = _clean_entity_label(
                    str(r["display_name"] or "")
                ) or _clean_entity_label(str(r["normalized_value"] or ""))
                if disp_label is None:
                    continue
                etype = str(r["entity_type"]).upper()
                kind = (
                    "kg_person" if etype == "PERSON" else ("kg_gpe" if etype == "GPE" else "kg_org")
                )
                rows_by_id[eid] = (disp_label, kind, _label_tok_pairs(disp_label))
                matched_eids_by_word[w].append(eid)

        mention_dc: dict[str, int] = {}
        mention_labels: dict[str, str] = {}
        if rows_by_id:
            m_rows = cur.execute(
                "SELECT canonical_entity_id AS eid, COUNT(DISTINCT document_id) AS dc "
                "FROM kg_entity_mentions "
                "WHERE tenant_id = %s AND canonical_entity_id = ANY(%s) GROUP BY 1",
                (tenant_id, list(rows_by_id.keys())),
            ).fetchall()
            mention_dc = {str(r["eid"]): int(r["dc"]) for r in m_rows}
            mention_labels = _fetch_dominant_mention_labels(cur, tenant_id, list(rows_by_id.keys()))

    # Prefer dominant mention label & its tokens over a possibly mistyped display_name (#1325)
    clean_rows: dict[str, tuple[str, str, list[tuple[str, str]]]] = {}
    for eid, (disp_label, kind, _pairs) in rows_by_id.items():
        label = mention_labels.get(eid) or disp_label
        if kind == "kg_person":
            label = _pretty_person_label(label)
        clean_rows[eid] = (label, kind, _label_tok_pairs(label))
    rows_by_id = clean_rows
    word_matched_toks: dict[str, set[str]] = {
        w: {
            ft
            for eid in matched_eids_by_word.get(w, [])
            for ft, _d in rows_by_id[eid][2]
            if ft != w
        }
        for w in search_words
    }

    # Token stats across matched confirmed canonical labels (max mention dc per token).
    tok_best: dict[str, tuple[int, str, str]] = {}
    for eid, (label, kind, pairs) in rows_by_id.items():
        dc = mention_dc.get(eid, 0)
        if dc < 1:
            continue
        for ft, disp in pairs:
            clean_disp = _cap_person_word(disp, kind)
            prev = tok_best.get(ft)
            if prev is None or dc > prev[0]:
                tok_best[ft] = (dc, clean_disp, label)

    protected_words: set[str] = set()
    protected_exact: dict[str, str] = {}
    for w in q_words:
        info = tok_best.get(w)
        if info is not None and info[0] >= _NAME_TOKEN_MIN_DC:
            protected_words.add(w)
            protected_exact[w] = info[1]
            keep_exact.append((w, info[2]))

    person_token_fts = {
        ft
        for _label, kind, pairs in rows_by_id.values()
        if kind == "kg_person"
        for ft, _disp in pairs
    }
    raw_cap = _is_capitalized_raw_tokens(question)
    seq = [fold_search_text(t) for t in _ALPHA_RE.findall(question or "")]

    # Compute joint phrase matches FIRST so joint phrase tokens are always considered name-like
    phrase_matches = _find_joint_phrase_matches(
        question, rows_by_id, mention_dc, tok_best, protected_words
    )
    phrase_raw_words = {
        tok for raw_p, _lbl, _dc in phrase_matches for tok in fold_search_text(raw_p).split()
    }

    # Pre-LLM candidate gating: ONLY name-like words (capitalized in raw text, adjacent to a person
    # title marker, or part of a joint phrase match). Ordinary lowercase verbs/nouns/time words are
    # never offered as name replacements (#1325).
    suspect_pre = {
        w
        for w in search_words
        if w not in protected_words
        and (
            raw_cap.get(w, False)
            or w in phrase_raw_words
            or _after_person_marker(seq, w)
            or _next_to_protected_person(seq, w, protected_words, person_token_fts)
        )
    }

    cand_toks_by_word: dict[str, set[str]] = {}
    for w in search_words:
        pool: set[str] = set()
        if w in suspect_pre:
            for ft in word_matched_toks.get(w, set()):
                if ft not in person_token_fts:
                    continue
                if ft not in tok_best or tok_best[ft][0] < _CANDIDATE_MIN_DC:
                    continue
                if asr_token_score(w, ft, tok_best[ft][0]) > 0:
                    pool.add(ft)
        cand_toks_by_word[w] = pool

    # Context-anchor propagation restricted to name-like suspect words only, and anchors from
    # PERSON labels only (places/GPE labels never contribute surname candidates).
    for w in suspect_pre:
        if w not in seq:
            continue
        idx = seq.index(w)
        pool = cand_toks_by_word[w]
        for nidx in (idx - 1, idx + 1):
            if not (0 <= nidx < len(seq)):
                continue
            anchor_w = seq[nidx]
            if anchor_w in protected_words and anchor_w in person_token_fts:
                anchor_toks = {anchor_w}
            elif anchor_w in suspect_pre:
                cand_scored = sorted(
                    (
                        (asr_token_score(anchor_w, ft, tok_best[ft][0]), ft)
                        for ft in cand_toks_by_word.get(anchor_w, set())
                        if ft in tok_best and ft in person_token_fts
                    ),
                    key=lambda item: (-item[0], item[1]),
                )
                anchor_toks = {ft for _s, ft in cand_scored[:2]}
            else:
                continue
            if not anchor_toks:
                continue
            anchor_labels = [
                (mention_dc.get(eid, 0), pairs)
                for eid, (_label, kind, pairs) in rows_by_id.items()
                if kind == "kg_person"
                and mention_dc.get(eid, 0) >= _PHRASE_MIN_LABEL_DC
                and any(ft in anchor_toks for ft, _ in pairs)
            ]
            anchor_labels.sort(key=lambda item: -item[0])
            for _dc, pairs in anchor_labels[:6]:
                for ft, _disp in pairs:
                    if (
                        ft not in anchor_toks
                        and ft not in q_words
                        and ft not in protected_words
                        and ft in person_token_fts
                        and ft in tok_best
                        and tok_best[ft][0] >= _CANDIDATE_MIN_DC
                        and asr_token_score(w, ft, tok_best[ft][0]) > 0
                    ):
                        pool.add(ft)

    word_fixes: dict[str, str] = {}
    for w in suspect_pre:
        tok_set = cand_toks_by_word.get(w, set())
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
        protected_exact=protected_exact,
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


def _lookup_entity_link_uncached(
    db: Database, tenant_id: str, question: str, entities: tuple[str, ...]
) -> tuple[dict[str, str], dict[str, str]]:
    del (
        question
    )  # context anchors come from entities themselves + protected_exact passed separately
    ent_words: list[str] = []
    for ent in entities:
        for t in _ALPHA_RE.findall(ent):
            ft = fold_search_text(t)
            if len(ft) >= 3 and not is_stopword(ft) and ft not in ent_words:
                ent_words.append(ft)
    ent_words = ent_words[:20]
    if not ent_words:
        return {}, {}

    rows_by_id: dict[str, tuple[str, str, list[tuple[str, str]]]] = {}
    with db.connection() as conn, conn.transaction():
        cur = conn.cursor(row_factory=dict_row)
        cur.execute("SELECT set_config('statement_timeout', '1200', true)")
        cur.execute("SELECT set_config('pg_trgm.similarity_threshold', '0.25', true)")
        for w in ent_words:
            rows = cur.execute(
                "SELECT id, entity_type, display_name, normalized_value FROM kg_entities "
                "WHERE tenant_id = %s AND entity_type IN ('PERSON', 'GPE') "
                "AND (canonical_id IS NULL OR canonical_id = id) "
                "AND %s %% doktok_fold(COALESCE(NULLIF(display_name, ''), normalized_value)) "
                "ORDER BY similarity("
                "doktok_fold(COALESCE(NULLIF(display_name, ''), normalized_value)), %s"
                ") DESC "
                "LIMIT 40",
                (tenant_id, w, w),
            ).fetchall()
            for r in rows:
                eid = str(r["id"])
                if eid in rows_by_id:
                    continue
                disp_label = _clean_entity_label(
                    str(r["display_name"] or "")
                ) or _clean_entity_label(str(r["normalized_value"] or ""))
                if disp_label is None:
                    continue
                etype = str(r["entity_type"]).upper()
                kind = "kg_person" if etype == "PERSON" else "kg_gpe"
                rows_by_id[eid] = (disp_label, kind, _label_tok_pairs(disp_label))

        mention_dc: dict[str, int] = {}
        mention_labels: dict[str, str] = {}
        if rows_by_id:
            m_rows = cur.execute(
                "SELECT canonical_entity_id AS eid, COUNT(DISTINCT document_id) AS dc "
                "FROM kg_entity_mentions "
                "WHERE tenant_id = %s AND canonical_entity_id = ANY(%s) GROUP BY 1",
                (tenant_id, list(rows_by_id.keys())),
            ).fetchall()
            mention_dc = {str(r["eid"]): int(r["dc"]) for r in m_rows}
            mention_labels = _fetch_dominant_mention_labels(cur, tenant_id, list(rows_by_id.keys()))

    label_cands: list[EntityLabelCandidate] = []
    protected_exact: dict[str, str] = {}
    for eid, (disp_label, kind, _p) in rows_by_id.items():
        label = mention_labels.get(eid) or disp_label
        if kind == "kg_person":
            label = _pretty_person_label(label)
        pairs = _label_tok_pairs(label)
        dc = mention_dc.get(eid, 0)
        if kind == "kg_person":
            label_cands.append(
                EntityLabelCandidate(
                    label=label,
                    tokens=tuple(ft for ft, _ in pairs),
                    displays=tuple(_cap_person_word(disp, kind) for _ft, disp in pairs),
                    doc_count=dc,
                )
            )
        # Exact protection on tokens of high-mention labels (PERSON or GPE places like Honolulu)
        if dc >= _NAME_TOKEN_MIN_DC:
            for ft, disp in pairs:
                if ft in ent_words and ft not in protected_exact:
                    protected_exact[ft] = _cap_person_word(disp, kind)

    fixes = compute_entity_token_fixes(entities, label_cands, protected_exact)
    return fixes, protected_exact


def lookup_entity_link_fixes(
    db: Database, tenant_id: str, question: str, entities: Sequence[str]
) -> tuple[dict[str, str], dict[str, str]]:
    ent_tuple = tuple(e.strip() for e in entities if e and e.strip())[:12]
    if not ent_tuple:
        return {}, {}
    key = (tenant_id, ent_tuple)
    return _LINK_CACHE.get_or_compute(
        key, lambda: _lookup_entity_link_uncached(db, tenant_id, question, ent_tuple)
    )
