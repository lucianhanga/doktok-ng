"""Index-assisted corpus lexicon lookup for Understand-stage ASR hints (#1269).

Uses the ``doktok_fold(normalized_value)`` GIN trigram index (migration 0065) and
``text_pattern_ops``
btree prefix index rather than SQL ``regexp_split_to_table`` scans. Document frequency semantics:
- ``query_word_dfs`` (``own_dc``): distinct documents carrying a whole-word match for the suspect
  token in ``document_entities.normalized_value`` (conservative sum of distinct doc counts of the
  matched normalized values, so surnames inside multi-word names like ``Viviana Hanga`` attest
  ``hanga`` and real names like ``Cotarlea`` are never overwritten).
- ``kg_*`` candidates: distinct documents mentioning the KG entity in ``kg_entity_mentions``
  (minimum 1 for an existing KG node with zero mention rows so newly resolved entities work).
- ``document_entities`` / ``tag`` candidates: ``COUNT(DISTINCT document_id)`` over entity rows or
  ``document_tags`` respectively.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence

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

_ALPHA_TOKEN_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿĀ-ž]+", re.UNICODE)


def _label_tokens(label: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for tok in _ALPHA_TOKEN_RE.findall(label or ""):
        ft = fold_search_text(tok)
        if len(ft) >= 3 and ft not in seen:
            seen.add(ft)
            out.append((ft, tok))
    return out


def _matches_any_suspect(ctok: str, suspect_words: Sequence[str]) -> bool:
    return any(edit_distance_within_budget(w, ctok) is not None for w in suspect_words)


def _kg_kind(entity_type: str) -> str:
    et = (entity_type or "").upper()
    if et == "PERSON":
        return "kg_person"
    if et == "ORG":
        return "kg_org"
    return "kg_other"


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
    lookup_words = [*q_words, *alt_words][:10]

    candidates: dict[tuple[str, str, str], CorpusCandidate] = {}
    query_word_dfs: dict[str, int] = dict.fromkeys(q_words, 0)

    # Index-friendly candidate conditions: trigram similarity (GIN) + prefix (btree) + 4-char
    # substring (GIN trigram LIKE) to catch surnames inside multi-word normalized values.
    de_conds: list[str] = []
    de_params: list[object] = [tenant_id]
    for w in lookup_words:
        de_conds.append(
            "(doktok_fold(normalized_value) %% %s OR doktok_fold(normalized_value) LIKE %s "
            "OR doktok_fold(normalized_value) LIKE %s)"
        )
        de_params.extend([w, f"{w}%", f"%{w[:4]}%"])
    de_where = " OR ".join(de_conds)

    own_conds: list[str] = []
    own_params: list[object] = [tenant_id]
    own_patterns: dict[str, re.Pattern[str]] = {}
    for w in q_words:
        own_conds.append("doktok_fold(normalized_value) ~ %s")
        own_params.append(f"(^|[^a-z0-9]){re.escape(w)}($|[^a-z0-9])")
        own_patterns[w] = re.compile(rf"(^|[^a-z0-9]){re.escape(w)}($|[^a-z0-9])")

    kg_conds: list[str] = []
    kg_params: list[object] = [tenant_id]
    for w in lookup_words:
        kg_conds.append(
            "(doktok_fold(normalized_value) %% %s OR doktok_fold(normalized_value) LIKE %s)"
        )
        kg_params.extend([w, f"%{w[:4]}%"])

    with db.connection() as conn, conn.transaction():
        cur = conn.cursor(row_factory=dict_row)
        cur.execute("SELECT set_config('pg_trgm.similarity_threshold', '0.4', true)")
        cur.execute("SELECT set_config('statement_timeout', '800', true)")

        # 1) Exact whole-word corpus attestation (one grouped pass).
        own_rows = cur.execute(
            "SELECT doktok_fold(normalized_value) AS fv, "
            "COUNT(DISTINCT document_id) AS dc "
            "FROM document_entities "
            f"WHERE tenant_id = %s AND ({' OR '.join(own_conds)}) "
            "GROUP BY 1",
            tuple(own_params),
        ).fetchall()
        for r in own_rows:
            fv = str(r["fv"])
            dc = int(r["dc"])
            for w, pat in own_patterns.items():
                if pat.search(fv):
                    query_word_dfs[w] = query_word_dfs.get(w, 0) + dc

        # 2) document_entities candidate labels via GIN/btree indexes.
        de_rows = cur.execute(
            "SELECT doktok_fold(normalized_value) AS fv, MIN(normalized_value) AS sample_label, "
            "MIN(entity_text) AS sample_text, COUNT(DISTINCT document_id) AS dc "
            "FROM document_entities "
            f"WHERE tenant_id = %s AND length(doktok_fold(normalized_value)) BETWEEN 3 AND 80 "
            f"AND ({de_where}) "
            "GROUP BY 1 ORDER BY dc DESC LIMIT 400",
            tuple(de_params),
        ).fetchall()
        for r in de_rows:
            dc = int(r["dc"])
            labels = {str(r["sample_text"] or ""), str(r["sample_label"] or "")}
            for label in labels:
                for ft, disp in _label_tokens(label):
                    if not _matches_any_suspect(ft, q_words):
                        continue
                    key = (ft, "entity", "")
                    prev = candidates.get(key)
                    if prev is None or dc > prev.doc_count:
                        candidates[key] = CorpusCandidate(ft, disp, dc, "entity")

        # 3) kg_entities candidates via fold trigram index + mention doc frequency in one query.
        kg_rows = cur.execute(
            "SELECT id, entity_type, display_name, normalized_value FROM kg_entities "
            f"WHERE tenant_id = %s AND ({' OR '.join(kg_conds)}) LIMIT 300",
            tuple(kg_params),
        ).fetchall()
        scored_kg: list[tuple[float, dict[str, object]]] = []
        for r in kg_rows:
            label = str(r["display_name"] or r["normalized_value"] or "")
            toks = [
                (ft, disp) for ft, disp in _label_tokens(label) if _matches_any_suspect(ft, q_words)
            ]
            if not toks:
                continue
            dists = [
                d
                for ft, _ in toks
                for w in q_words
                for d in [edit_distance_within_budget(w, ft)]
                if d is not None
            ]
            best_d = min(dists) if dists else 99
            kind = _kg_kind(str(r["entity_type"]))
            scored_kg.append((best_d - (0.5 if kind == "kg_person" else 0.0), r))

        scored_kg.sort(key=lambda item: item[0])
        top_kg = scored_kg[:80]
        kg_ids = [str(r["id"]) for _s, r in top_kg]
        mention_dc: dict[str, int] = {}
        if kg_ids:
            m_rows = cur.execute(
                "SELECT canonical_entity_id AS eid, COUNT(DISTINCT document_id) AS dc "
                "FROM kg_entity_mentions WHERE tenant_id = %s AND canonical_entity_id = ANY(%s) "
                "GROUP BY 1",
                (tenant_id, kg_ids),
            ).fetchall()
            mention_dc = {str(r["eid"]): int(r["dc"]) for r in m_rows}

        for _s, r in top_kg:
            eid = str(r["id"])
            kind = _kg_kind(str(r["entity_type"]))
            label = " ".join(str(r["display_name"] or r["normalized_value"] or "").split())
            dc = mention_dc.get(eid, 0) or 1
            for ft, disp in _label_tokens(label):
                if not _matches_any_suspect(ft, q_words):
                    continue
                full_label = label if kind == "kg_person" else ""
                candidates[(ft, kind, full_label)] = CorpusCandidate(
                    ft, disp, dc, kind, full_label=full_label
                )

        # 4) Tenant tags (capped at 100 per tenant by DB trigger) + document_tags counts.
        tag_rows = cur.execute(
            "SELECT id, name FROM tags WHERE tenant_id = %s AND status = 'active' LIMIT 100",
            (tenant_id,),
        ).fetchall()
        matched_tags: list[tuple[str, str, list[tuple[str, str]]]] = []
        for tr in tag_rows:
            toks = [
                (ft, disp)
                for ft, disp in _label_tokens(str(tr["name"] or ""))
                if _matches_any_suspect(ft, q_words)
            ]
            if toks:
                matched_tags.append((str(tr["id"]), str(tr["name"]), toks))
        tag_dc: dict[str, int] = {}
        if matched_tags:
            t_rows = cur.execute(
                "SELECT tag_id, COUNT(DISTINCT document_id) AS dc FROM document_tags "
                "WHERE tenant_id = %s AND tag_id = ANY(%s) GROUP BY 1",
                (tenant_id, [t[0] for t in matched_tags]),
            ).fetchall()
            tag_dc = {str(r["tag_id"]): int(r["dc"]) for r in t_rows}
        for tid, name, toks in matched_tags:
            dc = tag_dc.get(tid, 0)
            if dc < 1:
                continue
            clean_name = " ".join(name.split())
            for ft, disp in toks:
                candidates[(ft, "tag", "")] = CorpusCandidate(
                    ft,
                    disp,
                    dc,
                    "tag",
                    full_label=clean_name if len(clean_name.split()) > 1 else "",
                )

    return build_corpus_hints(
        question,
        query_word_dfs,
        list(candidates.values()),
        asr_alternatives=asr_alternatives,
    )
