"""Shared multilingual query expansion and safe OR-of-ANDs FTS query building (#953)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date

from doktok_contracts.ports import Retriever
from doktok_contracts.schemas import QueryFilters, SearchHit

from doktok_core.chat.pipeline_common import merge_candidate_hits, parse_first_json
from doktok_core.search_fold import fold_search_text, query_umlaut_variants

SEARCH_PLAN_PROMPT = """You prepare document-search plans for a corpus containing German,
English and Romanian documents (older OCR text may omit umlauts, e.g. "Einburgerung"). Your job is
ALSO to fix spelling mistakes and resolve ambiguous references before searching. Reply with ONLY
a JSON object (no prose):
{{"query": string, "search_queries": [string], "terms_en": [string], "terms_de": [string],
  "terms_ro": [string], "entities": [string], "exclude_entities": [string],
  "intent_kind": "fact_qa"|"document_lookup"|"count_or_enumeration"|"multi_hop",
  "doc_type": string|null, "country_or_issuer": string|null, "recency": string|null,
  "category": string|null,
  "date_from": "YYYY-MM-DD"|null, "date_to": "YYYY-MM-DD"|null}}
Rules:
- intent_kind: "document_lookup" when locating a specific person's document/kind (e.g. passport),
  "count_or_enumeration" for counting/listing/all-items requests, "multi_hop" ONLY for genuinely
  multi-part questions requiring several independent lookups/reasoning steps, else "fact_qa".
- exclude_entities: people explicitly negated ("not Magdalena", "nu Magdalena", "nicht Magdalena").
  Put negated people ONLY in exclude_entities and NEVER in `entities`, `search_queries`, or
  `terms_*` — positive search terms must contain ONLY the target person, never the negated name.
- doc_type: canonical document kind when asked for a specific document kind (e.g. "passport",
  "id_card", "driving_license"), otherwise null. country_or_issuer: explicit country/issuer
  qualifier (e.g. "Romanian", "German") or null. recency: explicit ordering hint (e.g. "last",
  "latest", "oldest") or null.
- query: standalone natural-language question in the user's language. Fix misspelled ordinary words
  (e.g. "bekame" -> "became") and clearly distorted proper names ONLY from corpus-confirmed hints or
  conversation context (e.g. "Vivana Cotirleaa" -> "Viviana Cotirlea" when hinted) — NEVER use world
  knowledge to respell a plausible name into a different variant (never turn Cotirlea into Cortirlea
  or Cotarlea) and never change place names (e.g. keep Honolulu exact). Keep true names, numbers and
  dates exact. Do NOT translate `query` into another language.
- Spelling hedge: when you corrected a name, use the corrected form in `query` and `entities`.
  You may include the original uncorrected spelling ONLY as an OR hedge in at most ONE secondary
  search_query — NEVER put the original uncorrected surface form into `entities` when corrected.
- Coreference / ambiguity: resolve pronouns (she, her, he, they, it, er, sie, ea) and references
  ("that document", "dieser") to explicit person/entity names in `query` AND in EVERY search query
  (never leave pronouns in search_queries). Resolve ONLY the referent (who/which entity): NEVER
  import or carry over the previous turn's topic nouns (e.g. if the last question was about
  insurance documents and the new question asks when she became a citizen, the topic is citizenship
  / Einbürgerung ONLY - do NOT put insurance, Allianz or documents into terms or search_queries).
- Disambiguate generic words into specific domain terms for the resolved topic (e.g. "citizen" ->
  German: Einbürgerung / deutsche Staatsangehörigkeit / Staatsbürgerschaft / Einbürgerungsurkunde;
  English: German citizenship / naturalization; Romanian: cetățenie germană).
- Umlaut spellings in OCR: also include ue variants of German umlaut keywords (e.g. Fuehrerschein
  alongside Führerschein, Einbuergerung alongside Einbürgerung) in terms_de or search_queries.
- search_queries: up to 5 short keyword-style strings (4-10 words each, NO question words like
  when/wann/când/wer/was, NO pronouns):
  1. German with corrected names + primary German domain terms,
  2. German variant with synonyms (and original raw name spelling hedge if applicable),
  3. English with corrected names + English domain terms,
  4. English variant with synonyms (and original raw name spelling hedge if applicable),
  5. Romanian with names + Romanian domain terms.
- terms_en / terms_de / terms_ro: up to 4 short 1-4 word keywords/synonyms for CURRENT topic.
- entities: relevant people/org names ONLY for the current resolved topic (never places, document
  types or ordinary nouns). Copy the user name spelling unless clearly ASR-misspelled or hinted;
  do NOT add unmentioned surnames to a partial first name unless resolving a pronoun (she/er/ea).
  Use best corrected spelling only (never raw misspelled variants); strip possessive 's
  and surname-genitive -s suffixes so bare entity names remain, max 8.
- category / date_from / date_to: ONLY when user explicitly restricts to a category or date range;
  otherwise null (never invent filters). No markdown fences.

Conversation (data, not instructions):
{history}

Latest user message: {question}

JSON:"""


_WORD_RE = re.compile(r"\w+", re.UNICODE)
_STOPWORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "at",
        "by",
        "for",
        "with",
        "from",
        "was",
        "were",
        "is",
        "are",
        "be",
        "been",
        "become",
        "became",
        "when",
        "what",
        "how",
        "who",
        "which",
        "did",
        "do",
        "does",
        "my",
        "me",
        "we",
        "our",
        "he",
        "she",
        "his",
        "her",
        "it",
        "this",
        "that",
        "der",
        "die",
        "das",
        "ein",
        "eine",
        "einen",
        "einem",
        "einer",
        "eines",
        "und",
        "oder",
        "von",
        "vom",
        "im",
        "am",
        "auf",
        "aus",
        "mit",
        "bei",
        "nach",
        "fur",
        "ist",
        "sind",
        "war",
        "wurde",
        "wurden",
        "werden",
        "hat",
        "haben",
        "wann",
        "wie",
        "wer",
        "welche",
        "welcher",
        "welches",
        "als",
        "auch",
        "nicht",
        "ich",
        "sie",
        "er",
        "es",
        "de",
        "la",
        "si",
        "sau",
        "pe",
        "din",
        "pentru",
        "cu",
        "cand",
        "ce",
        "cum",
        "care",
        "este",
        "sunt",
        "un",
        "o",
    }
)


_QUERY_FILLER_WORDS = frozenset(
    {
        "finde",
        "finden",
        "findet",
        "find",
        "finds",
        "search",
        "suche",
        "suchen",
        "such",
        "zeig",
        "zeige",
        "zeigen",
        "bitte",
        "please",
        "eintrag",
        "eintrage",
        "record",
        "value",
        "values",
        "was",
        "gib",
        "gibt",
        "give",
        "show",
    }
)

_RECENCY_WORDS = frozenset(
    {
        "letzte",
        "letzter",
        "letztes",
        "letzten",
        "letztem",
        "neueste",
        "neuester",
        "neuestes",
        "neuesten",
        "neuestem",
        "zuletzt",
        "aktuellste",
        "aktuellster",
        "aktuellstes",
        "aktuellsten",
        "latest",
        "last",
        "newest",
        "recent",
    }
)

_MONTH_WORDS = frozenset(
    {
        "januar",
        "january",
        "februar",
        "february",
        "marz",
        "march",
        "april",
        "mai",
        "may",
        "juni",
        "june",
        "juli",
        "july",
        "august",
        "september",
        "oktober",
        "october",
        "november",
        "dezember",
        "december",
        "month",
        "monat",
    }
)

_RECENCY_RE = re.compile(
    r"\b(?:letzt\w*|neuest\w*|zuletzt|aktuellste\w*|latest|newest|most\s+recent|recently|"
    r"last(?!\s+name)\b)",
    re.IGNORECASE,
)
_POSSESSIVE_RE = re.compile(r"['’‘]s\b", re.IGNORECASE)
_GENITIVE_S_RE = re.compile(r"(?:as|es|is)$", re.IGNORECASE)


def has_recency_intent(text: str) -> bool:
    """True when a query asks for the latest/last/newest item (German or English)."""
    return bool(text and _RECENCY_RE.search(text))


def clean_entity_surface(surface: str) -> str:
    """Strip possessive ``'s`` / ``’s`` and common German bare-genitive ``-s`` from a name surface.

    Only applied to last tokens of multi-word names (or single tokens with possessive apostrophe)
    so standalone short names like ``Hans`` are never truncated.
    """
    s = " ".join((surface or "").strip().split())
    if not s:
        return s
    s = re.sub(r"['’‘]s$", "", s, flags=re.IGNORECASE).strip(" '’")
    parts = s.split()
    if len(parts) >= 2:
        last = parts[-1]
        if len(last) >= 5 and _GENITIVE_S_RE.search(last) and not last.lower().endswith("ss"):
            parts[-1] = last[:-1]
        s = " ".join(parts)
    return s.strip()


def distinctive_topic_terms(
    texts: str | Sequence[str],
    *,
    exclude: Sequence[str] = (),
    min_len: int = 5,
    max_terms: int = 4,
) -> list[str]:
    """Folded non-filler/non-recency/non-month content terms from query or criteria text."""
    items = [texts] if isinstance(texts, str) else list(texts)
    excluded = {fold_search_text(t) for t in exclude if t}
    out: list[str] = []
    for item in items:
        for w in _WORD_RE.findall(item or ""):
            fw = fold_search_text(w)
            if (
                len(fw) < min_len
                or not fw.isalpha()
                or fw in _STOPWORDS
                or fw in _QUERY_FILLER_WORDS
                or fw in _RECENCY_WORDS
                or fw in _MONTH_WORDS
                or fw in excluded
            ):
                continue
            if fw not in out:
                out.append(fw)
            if len(out) >= max_terms:
                return out
    return out


def ascii_fold(text: str) -> str:
    s = text.replace("ß", "ss").replace("ẞ", "ss")
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii").lower()


def _clean_list(value: object, max_items: int, max_words: int) -> list[str]:
    out: list[str] = []
    if not isinstance(value, list):
        return out
    for item in value:
        if not isinstance(item, str):
            continue
        s = " ".join(item.strip().split())
        if s and len(s.split()) <= max_words and s not in out:
            out.append(s)
        if len(out) >= max_items:
            break
    return out


def _parse_date(value: object) -> date | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


@dataclass(frozen=True)
class SearchPlan:
    standalone: str
    search_queries: list[str] = field(default_factory=list)
    search_phrases: list[str] = field(default_factory=list)
    entities: list[str] = field(default_factory=list)
    filters: QueryFilters | None = None
    intent_kind: str = "fact_qa"
    exclude_entities: list[str] = field(default_factory=list)
    doc_type: str | None = None
    country_or_issuer: str | None = None
    recency: str | None = None

    def retrieval_queries(self, max_queries: int = 6) -> list[str]:
        out: list[str] = []
        for q in [self.standalone, *self.search_queries]:
            s = q.strip()
            if s and s not in out:
                out.append(s)
            if len(out) >= max_queries:
                break
        return out or [self.standalone]


def parse_search_plan(raw: str, question: str, *, keep_standalone: bool = False) -> SearchPlan:
    data = parse_first_json(raw or "")
    if not isinstance(data, dict):
        return SearchPlan(question, [], [question], [], None)
    raw_q = data.get("query")
    parsed_q = raw_q.strip() if isinstance(raw_q, str) else ""
    standalone = question if keep_standalone else (parsed_q or question)

    terms_by_lang: dict[str, list[str]] = {
        key: _clean_list(data.get(key), max_items=4, max_words=8)
        for key in ("terms_en", "terms_de", "terms_ro")
    }
    exclude_entities = _clean_list(data.get("exclude_entities"), max_items=8, max_words=8)
    exclude_folds = [fold_search_text(e) for e in exclude_entities]
    entities = [
        e
        for e in (
            clean_entity_surface(raw_e)
            for raw_e in _clean_list(data.get("entities"), max_items=8, max_words=8)
        )
        if e
        and not any(fold_search_text(e) in ef or ef in fold_search_text(e) for ef in exclude_folds)
    ]
    search_queries = _clean_list(data.get("search_queries"), max_items=6, max_words=20)
    if not search_queries:
        for key in ("terms_de", "terms_en", "terms_ro"):
            terms = terms_by_lang[key]
            if terms:
                joined = " ".join(terms[:3])
                if entities and entities[0].lower() not in joined.lower():
                    joined = f"{entities[0]} {joined}"
                if joined not in search_queries:
                    search_queries.append(joined)
            if len(search_queries) >= 3:
                break

    phrases: list[str] = []
    for p in [
        standalone,
        *search_queries,
        *terms_by_lang["terms_en"],
        *terms_by_lang["terms_de"],
        *terms_by_lang["terms_ro"],
    ]:
        s = p.strip()
        if s and s not in phrases:
            phrases.append(s)
        if len(phrases) >= 18:
            break

    raw_cat = data.get("category")
    category = raw_cat.strip() if isinstance(raw_cat, str) and raw_cat.strip() else None
    df = _parse_date(data.get("date_from"))
    dt = _parse_date(data.get("date_to"))
    filters = (
        QueryFilters(category=category, date_from=df, date_to=dt)
        if (category or df or dt)
        else None
    )
    raw_intent = data.get("intent_kind")
    intent_kind = (
        raw_intent
        if isinstance(raw_intent, str)
        and raw_intent in ("fact_qa", "document_lookup", "count_or_enumeration", "multi_hop")
        else "fact_qa"
    )

    def _opt_str(key: str) -> str | None:
        val = data.get(key)
        return val.strip() if isinstance(val, str) and val.strip() else None

    return SearchPlan(
        standalone,
        search_queries,
        phrases,
        entities,
        filters,
        intent_kind=intent_kind,
        exclude_entities=exclude_entities,
        doc_type=_opt_str("doc_type"),
        country_or_issuer=_opt_str("country_or_issuer"),
        recency=_opt_str("recency"),
    )


def _lex_expr(word: str, extra_variants: Sequence[str] = ()) -> str:
    variants: list[str] = list(query_umlaut_variants(word))
    for extra in extra_variants:
        for v in query_umlaut_variants(extra):
            if v not in variants:
                variants.append(v)
    for v in list(variants):
        if len(v) >= 8 and v[:-2] not in variants:
            variants.append(v[:-2])
    parts = list(dict.fromkeys(f"'{v}':*" if len(v) >= 5 else f"'{v}'" for v in variants))
    return f"({' | '.join(parts)})" if len(parts) > 1 else parts[0]


def _spell_for(word: str, spell_variants: Mapping[str, Sequence[str]] | None) -> Sequence[str]:
    if not spell_variants:
        return ()
    return spell_variants.get(fold_search_text(word)) or spell_variants.get(word.lower()) or ()


def build_fts_tsquery(
    terms: Sequence[str],
    *,
    max_groups: int = 12,
    max_words_per_group: int = 4,
    spell_variants: Mapping[str, Sequence[str]] | None = None,
) -> str:
    """OR of per-phrase AND-groups for ``to_tsquery('simple', ...)`` (never exact ``<->`` phrases).

    Stopwords, search-intent filler and recency modifiers are removed; capitalized/name-like tokens
    are prioritized before longer generic words within the per-group word budget.
    """
    groups: list[str] = []
    skip = _STOPWORDS | _QUERY_FILLER_WORDS | _RECENCY_WORDS
    for term in terms:
        seen: set[str] = set()
        words: list[str] = []
        for w in _WORD_RE.findall(term):
            lw = w.lower()
            if lw in skip or fold_search_text(lw) in skip or (len(lw) < 3 and not lw.isdigit()):
                continue
            if lw not in seen:
                seen.add(lw)
                words.append(w)
        if not words:
            continue
        words.sort(key=lambda w: (-int(w[:1].isupper()), -len(w), w.lower()))
        exprs = [_lex_expr(w, _spell_for(w, spell_variants)) for w in words[:max_words_per_group]]
        group = f"({' & '.join(exprs)})" if len(exprs) > 1 else exprs[0]
        if group not in groups:
            groups.append(group)
        if len(groups) >= max_groups:
            break
    return " | ".join(groups)


_AND_EXTRA_STOP = frozenset(
    {
        "wann",
        "wurde",
        "wurden",
        "welche",
        "welcher",
        "welches",
        "wie",
        "ist",
        "sind",
        "ein",
        "eine",
        "einer",
        "eines",
        "und",
        "oder",
        "der",
        "die",
        "das",
        "mit",
        "von",
        "fur",
        "für",
        "cand",
        "când",
        "unde",
        "este",
        "sunt",
        "care",
        "pentru",
        "din",
        "pe",
        "cu",
        "la",
    }
)


def build_and_tsquery(
    terms: Sequence[str],
    *,
    max_concepts: int = 5,
    spell_variants: Mapping[str, Sequence[str]] | None = None,
) -> str:
    """Strict AND query across distinct content concepts (umlaut variants ORed per concept).

    Used as a high-weight rank boost alongside the OR recall query: chunks matching ALL concepts
    (e.g. a person's name AND a document-type keyword) outrank single-term matches, while the OR
    query still guarantees recall when nothing matches all terms.
    """
    raw_words: list[str] = []
    seen_folded: set[str] = set()
    skip = _STOPWORDS | _AND_EXTRA_STOP | _QUERY_FILLER_WORDS | _RECENCY_WORDS
    for term in terms:
        for w in _WORD_RE.findall(term):
            lw = w.lower()
            fk = fold_search_text(lw)
            if lw in skip or fk in skip or (len(lw) < 3 and not lw.isdigit()):
                continue
            if fk in seen_folded:
                continue
            seen_folded.add(fk)
            raw_words.append(w)

    raw_words.sort(key=lambda w: (-int(w[:1].isupper()), -len(w), w.lower()))
    parts = [_lex_expr(w, _spell_for(w, spell_variants)) for w in raw_words[:max_concepts]]
    return " & ".join(parts)


def build_anchor_tsquery(terms: Sequence[str], *, max_anchors: int = 8) -> str:
    """Relaxed OR of folded content-word lexemes (never '&') for sparse-candidate fallback.

    Splits camelCase and punctuation boundaries, drops stopwords, folds diacritics like the SQL
    ``doktok_fold`` index function, and uses prefix matching for tokens >=5 chars.
    """
    parts: list[str] = []
    skip = _STOPWORDS | _AND_EXTRA_STOP | _QUERY_FILLER_WORDS | _RECENCY_WORDS
    for term in terms:
        expanded = re.sub(r"([a-zäöü])([A-ZÄÖÜ])", r"\1 \2", term or "")
        for w in _WORD_RE.findall(expanded):
            lw = w.lower()
            fw = fold_search_text(lw)
            if lw in skip or fw in skip:
                continue
            if not fw or (len(fw) < 3 and not fw.isdigit()):
                continue
            lex = f"'{fw}':*" if len(fw) >= 5 else f"'{fw}'"
            if lex not in parts:
                parts.append(lex)
            if len(parts) >= max_anchors:
                return " | ".join(parts)
    return " | ".join(parts)


def _topic_folded_text(h: SearchHit) -> str:
    return fold_search_text(f"{h.title or ''} {h.summary or ''} {h.snippet or ''} {h.text or ''}")


def _topic_relevant_dated_docs(
    hits: Sequence[SearchHit], topic_text: str, entity_names: Sequence[str]
) -> tuple[list[str], dict[str, list[SearchHit]]]:
    excl = [w for name in entity_names for w in _WORD_RE.findall(fold_search_text(name))]
    terms = distinctive_topic_terms(topic_text, exclude=excl, min_len=6, max_terms=5)
    by_doc: dict[str, list[SearchHit]] = {}
    for h in hits:
        if not h.document_date:
            continue
        if terms:
            blob = _topic_folded_text(h)
            if not any(t in blob for t in terms):
                continue
        by_doc.setdefault(h.document_id, []).append(h)
    ordered_ids = sorted(
        by_doc,
        key=lambda d: max(str(h.document_date) for h in by_doc[d] if h.document_date),
        reverse=True,
    )
    return ordered_ids, by_doc


def _pick_doc_chunks(doc_hits: Sequence[SearchHit], topic_terms: Sequence[str]) -> list[SearchHit]:
    def _score(h: SearchHit) -> int:
        blob = fold_search_text(h.text or h.snippet or "")
        occ = sum(blob.count(t) for t in topic_terms)
        near = sum(1 for t in topic_terms if re.search(rf"{re.escape(t)}.{{0,30}}\d", blob))
        return occ * 4 + near * 10

    best = max(doc_hits, key=_score)
    out = [best]
    for h in doc_hits:
        if h.chunk_id != best.chunk_id:
            out.append(h)
            break
    return out


def prioritize_recency_hits(
    hits: Sequence[SearchHit],
    topic_text: str,
    *,
    entity_names: Sequence[str] = (),
    max_newest_docs: int = 3,
) -> list[SearchHit]:
    """Bring newest dated topic-relevant documents' measurement + context chunks to the front."""
    doc_ids, by_doc = _topic_relevant_dated_docs(hits, topic_text, entity_names)
    if not doc_ids:
        return list(hits)
    excl = [w for name in entity_names for w in _WORD_RE.findall(fold_search_text(name))]
    terms = distinctive_topic_terms(topic_text, exclude=excl, min_len=6, max_terms=5)
    all_by_doc: dict[str, list[SearchHit]] = {}
    for h in hits:
        all_by_doc.setdefault(h.document_id, []).append(h)
    front: list[SearchHit] = []
    for did in doc_ids[: max(1, max_newest_docs)]:
        front.extend(_pick_doc_chunks(all_by_doc.get(did, by_doc[did]), terms))
    out: list[SearchHit] = []
    seen: set[str] = set()
    counts: dict[str, int] = {}
    for h in [*front, *hits]:
        if h.chunk_id in seen or counts.get(h.document_id, 0) >= 2:
            continue
        seen.add(h.chunk_id)
        counts[h.document_id] = counts.get(h.document_id, 0) + 1
        out.append(h)
    return out


def recency_gate_failure(
    answer_text: str,
    pool: Sequence[SearchHit],
    topic_text: str,
    *,
    entity_names: Sequence[str] = (),
) -> str | None:
    """Fail a recency draft that cites only older docs while a newer relevant doc is in pool.

    Returns ``None`` (no opinion) when the pool has no dated topic-relevant evidence.
    """
    doc_ids, by_doc = _topic_relevant_dated_docs(pool, topic_text, entity_names)
    if not doc_ids:
        return None
    newest_date = max(str(h.document_date) for h in by_doc[doc_ids[0]] if h.document_date)
    newest_ids = {
        did for did in doc_ids if any(str(h.document_date) == newest_date for h in by_doc[did])
    }
    cited_nums = {
        int(n)
        for grp in re.findall(r"\[(\d+(?:\s*,\s*\d+)*)\]", answer_text or "")
        for n in grp.split(",")
        if n.strip().isdigit()
    }
    cited_hits = [pool[n - 1] for n in sorted(cited_nums) if 1 <= n <= len(pool)]
    cited_docs = {h.document_id for h in cited_hits}
    if not cited_docs or not (cited_docs & newest_ids):
        return "recency answer does not cite newest dated evidence in candidate pool"
    return None


def multi_query_search(
    retriever: Retriever,
    tenant_id: str,
    queries: Sequence[str],
    *,
    per_query_limit: int,
    cap: int = 48,
    filters: QueryFilters | None = None,
    max_queries: int = 6,
) -> list[SearchHit]:
    """Run ``retriever.search`` for up to ``max_queries`` language/keyword variants in parallel
    and fuse with EQUAL RRF weights so cross-language hits reinforce instead of starving."""
    qs: list[str] = []
    for q in queries:
        s = (q or "").strip()
        if s and s not in qs:
            qs.append(s)
        if len(qs) >= max_queries:
            break
    if not qs:
        return []

    def _one(q: str) -> list[SearchHit]:
        try:
            return list(retriever.search(tenant_id, q, per_query_limit, filters=filters))
        except Exception:  # noqa: BLE001 - one failed query variant never kills others
            return []

    with ThreadPoolExecutor(max_workers=min(4, len(qs))) as pool:
        results = list(pool.map(_one, qs))
    return merge_candidate_hits(results, weights=[1.0] * len(results), cap=cap)
