"""Deterministic localized DE/EN/RO text templates for aggregate results.

Numbers and counts are formatted by Python from SQL / verified sets — an LLM never rewrites them.
Exact SQL zero matches are grounded answers (``grounded=True``), never refusals.
"""

from __future__ import annotations

from doktok_contracts.schemas import Citation, RagAnswer

from doktok_core.aggregation.query_executor import AggregateDocItem, AggregateResult
from doktok_core.aggregation.query_plan import AggregatePlan
from doktok_core.chat.language import normalize_lang_code

_LABELS: dict[str, dict[str, str]] = {
    "en": {
        "found_count": "Found exactly {total} matching {kind}{entity} ({scope}).",
        "list_header": "Found {total} matching {kind}{entity} ({scope}).",
        "all_listed": "All {total} matching documents are listed.",
        "more_pages": (
            "Showing {returned} of {total} matching documents on this page; "
            "more pages are available via next_cursor."
        ),
        "extremum_line": (
            "{order_word} matching {kind}{entity} ({scope}); {total} matching documents in total."
        ),
        "null_date": "{n} matching documents have no date on the document and were placed last.",
        "group_header": "Breakdown of {total} matching {kind}{entity} by {gb} ({scope}):",
        "no_date_group": "No date",
        "assumptions": "Assumptions",
        "kind_default": "documents",
        "invalid_cursor": "The supplied cursor was invalid and was ignored.",
        "semantic_unavailable": (
            "Semantic content verification was unavailable; "
            "results reflect structured/text filters only."
        ),
        "rolled_back": "A narrowing filter step eliminated all candidates and was rolled back.",
        "by_person": "person",
        "by_month": "month",
        "by_year": "year",
        "by_category": "category",
        "for_entity": " for {entity}",
        "kind_label": "kind '{kind}'",
        "entity_label": "entity '{entity}'",
        "method_kind": "title/filename or full-text kind match",
        "method_all": "all active documents",
        "relax_date_note": (
            "No matching document found in the requested date range — "
            "showing result without the date filter."
        ),
        "relax_narrow_note": (
            "No match with the additional category/tag/type filters — "
            "showing result without those filters."
        ),
        "group_membership_basis": (
            "group counts per membership; multi-person or multi-category documents can appear "
            "in several groups"
        ),
        "group_display_truncated": "showing {shown} of {total} groups",
    },
    "de": {
        "found_count": "Es gibt genau {total} passende Dokumente ({kind}{entity}, {scope}).",
        "list_header": "Es wurden {total} passende Dokumente gefunden ({kind}{entity}, {scope}).",
        "all_listed": "Alle {total} passenden Dokumente sind aufgelistet.",
        "more_pages": (
            "Zeige {returned} von {total} passenden Dokumenten auf dieser Seite; "
            "weitere Seiten sind über next_cursor verfügbar."
        ),
        "extremum_line": (
            "{order_word} passendes Dokument ({kind}{entity}, {scope}); "
            "insgesamt {total} passende Dokumente."
        ),
        "null_date": (
            "{n} passende Dokumente haben kein Datum auf dem Dokument "
            "und wurden zuletzt einsortiert."
        ),
        "group_header": (
            "Aufschlüsselung von {total} passenden Dokumenten ({kind}{entity}) nach {gb} ({scope}):"
        ),
        "no_date_group": "Ohne Datum",
        "assumptions": "Annahmen",
        "kind_default": "Dokumente",
        "invalid_cursor": "Der angegebene Cursor war ungültig und wurde ignoriert.",
        "semantic_unavailable": (
            "Semantische Inhaltsprüfung war nicht verfügbar; "
            "Ergebnis beruht nur auf strukturierten/Text-Filtern."
        ),
        "rolled_back": "Ein Filter-Schritt ergab 0 Kandidaten und wurde zurückgenommen.",
        "by_person": "Person",
        "by_month": "Monat",
        "by_year": "Jahr",
        "by_category": "Kategorie",
        "for_entity": " für {entity}",
        "kind_label": "Art '{kind}'",
        "entity_label": "Person/Entität '{entity}'",
        "method_kind": "Titel-/Dateinamen- oder Volltext-Treffer",
        "method_all": "alle aktiven Dokumente",
        "relax_date_note": (
            "Kein passendes Dokument im angefragten Zeitraum gefunden — Ergebnis ohne Datumsfilter."
        ),
        "relax_narrow_note": (
            "Kein Treffer mit den Zusatzfiltern (Kategorie/Schlagwort/Art) — "
            "Ergebnis ohne diese Filter."
        ),
        "group_membership_basis": (
            "Gruppenzählung je Mitgliedschaft; Dokumente mit mehreren Personen oder Kategorien "
            "können in mehreren Gruppen erscheinen"
        ),
        "group_display_truncated": "zeige {shown} von {total} Gruppen",
    },
    "ro": {
        "found_count": "Există exact {total} documente potrivite ({kind}{entity}, {scope}).",
        "list_header": "Am găsit {total} documente potrivite ({kind}{entity}, {scope}).",
        "all_listed": "Toate cele {total} documente potrivite sunt enumerate.",
        "more_pages": (
            "Se afișează {returned} din {total} documente potrivite pe această pagină; "
            "pagini suplimentare sunt disponibile prin next_cursor."
        ),
        "extremum_line": (
            "{order_word} document potrivit ({kind}{entity}, {scope}); "
            "în total {total} documente potrivite."
        ),
        "null_date": (
            "{n} documente potrivite nu au dată pe document și au fost plasate la sfârșit."
        ),
        "group_header": (
            "Defalcare a celor {total} documente potrivite ({kind}{entity}) după {gb} ({scope}):"
        ),
        "no_date_group": "Fără dată",
        "assumptions": "Presupuneri",
        "kind_default": "documente",
        "invalid_cursor": "Cursorul furnizat era invalid și a fost ignorat.",
        "semantic_unavailable": (
            "Verificarea semantică nu a fost disponibilă; "
            "rezultatul reflectă doar filtrele structurate/text."
        ),
        "rolled_back": "Un pas de filtrare a eliminat toți candidații și a fost anulat (rollback).",
        "by_person": "persoană",
        "by_month": "lună",
        "by_year": "an",
        "by_category": "categorie",
        "for_entity": " pentru {entity}",
        "kind_label": "tip '{kind}'",
        "entity_label": "entitate '{entity}'",
        "method_kind": "potrivire titlu/nume fișier sau text integral",
        "method_all": "toate documentele active",
        "relax_date_note": (
            "Niciun document găsit în intervalul cerut — rezultat afișat fără filtrul de dată."
        ),
        "relax_narrow_note": (
            "Niciun rezultat cu filtrele suplimentare (categorie/etichetă/tip) — "
            "rezultat fără acele filtre."
        ),
        "group_membership_basis": (
            "numărare pe grup după apartenență; documentele cu mai multe persoane sau categorii "
            "pot apărea în mai multe grupuri"
        ),
        "group_display_truncated": "se afișează {shown} din {total} grupuri",
    },
}

_TIER_B_FULL: dict[str, str] = {
    "en": "Found {k} matching documents across all {t} candidate documents (all verified).",
    "de": "Es wurden {k} passende Dokumente unter allen {t} Kandidaten gefunden (alle geprüft).",
    "ro": (
        "S-au găsit {k} documente potrivite din toate cele {t} documente candidate "
        "(toate verificate)."
    ),
}

_TIER_B_PARTIAL: dict[str, str] = {
    "en": (
        "Verified {k} matching documents out of {m} checked candidates "
        "({u} of {t} candidate documents not checked due to budget)."
    ),
    "de": (
        "{k} passende Dokumente aus {m} geprüften Kandidaten bestätigt "
        "({u} von {t} Kandidatendokumenten aufgrund des Budgets nicht geprüft)."
    ),
    "ro": (
        "{k} documente potrivite verificate din {m} candidați verificați "
        "({u} din {t} documente candidate neverificate din cauza bugetului)."
    ),
}

_TIER_B_EXTREMUM_HEADER: dict[str, str] = {
    "en": "{order_word} matching document ({kind}{entity}); verified matches: {total}.",
    "de": "{order_word} passendes Dokument ({kind}{entity}); bestätigte Treffer: {total}.",
    "ro": "{order_word} document potrivit ({kind}{entity}); potriviri verificate: {total}.",
}

_TIER_B_CANDIDATES_FULL: dict[str, str] = {
    "en": "Candidates checked: {m} of {t} (all verified).",
    "de": "Kandidatenprüfung: {m} von {t} vollständig geprüft.",
    "ro": "Candidați verificați: {m} din {t} (toți verificați).",
}

_EXT_TITLE = {
    "en": {"desc": "Latest", "asc": "First"},
    "de": {"desc": "Letztes", "asc": "Erstes"},
    "ro": {"desc": "Ultimul", "asc": "Primul"},
}


def _kind_phrase(plan: AggregatePlan) -> str:
    dt = (plan.doc_type or "").strip()
    if dt and dt.lower() not in {
        "document",
        "documents",
        "dokument",
        "dokumente",
        "documente",
        "file",
        "files",
    }:
        return dt
    if plan.type_terms:
        return plan.type_terms[0]
    return ""


def _scope_text(plan: AggregatePlan, result: AggregateResult, lang: str) -> str:
    L = _LABELS[lang]
    parts: list[str] = []
    kind = _kind_phrase(plan)
    if kind:
        parts.append(L["kind_label"].format(kind=kind))
        parts.append(L["method_kind"])
    else:
        parts.append(L["method_all"])
    if plan.entity:
        parts.append(L["entity_label"].format(entity=plan.entity))
    if result.plan.exclude_terms:
        parts.append(f"exclude: {', '.join(result.plan.exclude_terms[:4])}")
    return ", ".join(parts)


def _item_line(idx: int, it: AggregateDocItem) -> str:
    title = it.title or it.original_filename or it.document_id
    fname = it.original_filename or title
    dt = f", {it.document_date.isoformat()}" if it.document_date else ""
    return f"{idx}. {title} ({fname}{dt}) [{idx}]"


MAX_GROUP_LINES = 100


def _group_lines(group_counts: list[tuple[str, int]], group_refs: list[int | None]) -> list[str]:
    out: list[str] = []
    for i, (name, n) in enumerate(group_counts[:MAX_GROUP_LINES]):
        ref = group_refs[i] if i < len(group_refs) else None
        suffix = f" [{ref}]" if isinstance(ref, int) else ""
        out.append(f"- {name}: {n}{suffix}")
    return out


def _notes_block(plan: AggregatePlan, result: AggregateResult, lang: str) -> str:
    L = _LABELS[lang]
    items: list[str] = []
    for code in result.note_codes:
        if code == "invalid_cursor":
            items.append(L["invalid_cursor"])
        elif code == "semantic_unavailable":
            items.append(L["semantic_unavailable"])
    if result.rolled_back_steps:
        items.append(L["rolled_back"])
    for a in [*result.assumptions, *plan.assumptions]:
        clean = str(a).strip()
        if clean and clean not in items:
            items.append(clean)
    if plan.operation == "group_count" and result.group_counts:
        if (plan.group_by or "person") in ("person", "category"):
            mb = L["group_membership_basis"]
            if mb not in items:
                items.append(mb)
        if len(result.group_counts) > MAX_GROUP_LINES:
            trunc = L["group_display_truncated"].format(
                shown=MAX_GROUP_LINES, total=len(result.group_counts)
            )
            if trunc not in items:
                items.append(trunc)
    if not items:
        return ""
    return f"\n\n{L['assumptions']}: " + "; ".join(items)


def format_aggregate_text(
    plan: AggregatePlan, result: AggregateResult, answer_language: str = "en"
) -> str:
    lang = normalize_lang_code(answer_language) or "en"
    L = _LABELS[lang]
    scope = _scope_text(plan, result, lang)
    ent = L["for_entity"].format(entity=plan.entity) if plan.entity else ""
    kind = _kind_phrase(plan) or L["kind_default"]

    if result.is_tier_b and plan.semantic_criteria:
        k = result.total_count
        m = result.candidates_checked
        t = result.candidates_total
        u = max(0, t - m)
        if plan.operation == "extremum" and result.items:
            order_word = _EXT_TITLE[lang]["asc" if plan.order == "asc" else "desc"]
            body = _TIER_B_EXTREMUM_HEADER[lang].format(
                order_word=order_word, kind=kind, entity=ent, total=k
            )
            lines = [_item_line(i, it) for i, it in enumerate(result.items, start=1)]
            body += "\n\n" + "\n".join(lines)
            if result.has_more:
                body += "\n\n" + L["more_pages"].format(returned=result.returned_count, total=k)
            if result.all_candidates_checked and m >= t and u == 0:
                body += "\n\n" + _TIER_B_CANDIDATES_FULL[lang].format(m=m, t=t)
            else:
                body += "\n\n" + _TIER_B_PARTIAL[lang].format(k=k, m=m, u=u, t=t)
            if plan.time_field == "document_date" and result.null_date_count:
                body += "\n\n" + L["null_date"].format(n=result.null_date_count)
            return body + _notes_block(plan, result, lang)
        if result.all_candidates_checked and m >= t and u == 0:
            body = _TIER_B_FULL[lang].format(k=k, t=t)
        else:
            body = _TIER_B_PARTIAL[lang].format(k=k, m=m, u=u, t=t)
        if plan.operation in ("list", "extremum") and result.items:
            lines = [_item_line(i, it) for i, it in enumerate(result.items, start=1)]
            body += "\n\n" + "\n".join(lines)
            if result.has_more:
                body += "\n\n" + L["more_pages"].format(returned=result.returned_count, total=k)
        elif plan.operation == "group_count" and result.group_counts:
            body += "\n\n" + "\n".join(_group_lines(result.group_counts, result.group_refs))
        return body + _notes_block(plan, result, lang)

    op = plan.operation
    if op == "count":
        body = L["found_count"].format(total=result.total_count, kind=kind, entity=ent, scope=scope)
    elif op == "list":
        body = L["list_header"].format(total=result.total_count, kind=kind, entity=ent, scope=scope)
        if result.items:
            lines = [_item_line(i, it) for i, it in enumerate(result.items, start=1)]
            body += "\n\n" + "\n".join(lines)
        if result.has_more:
            body += "\n\n" + L["more_pages"].format(
                returned=result.returned_count, total=result.total_count
            )
        else:
            body += "\n\n" + L["all_listed"].format(total=result.total_count)
    elif op == "extremum":
        order_word = _EXT_TITLE[lang]["asc" if plan.order == "asc" else "desc"]
        body = L["extremum_line"].format(
            order_word=order_word, kind=kind, entity=ent, scope=scope, total=result.total_count
        )
        if result.items:
            body += "\n\n" + "\n".join(
                _item_line(i, it) for i, it in enumerate(result.items, start=1)
            )
        if plan.time_field == "document_date" and result.null_date_count:
            body += "\n\n" + L["null_date"].format(n=result.null_date_count)
    else:
        gb_label = L[f"by_{plan.group_by or 'person'}"]
        body = L["group_header"].format(
            total=result.total_count, kind=kind, entity=ent, gb=gb_label, scope=scope
        )
        lines = _group_lines(result.group_counts, result.group_refs)
        if result.null_group_count:
            lines.append(f"- {L['no_date_group']}: {result.null_group_count}")
        if lines:
            body += "\n\n" + "\n".join(lines)
    return body + _notes_block(plan, result, lang)


def relaxed_filter_assumption(code: str, answer_language: str = "en") -> str:
    lang = normalize_lang_code(answer_language) or "en"
    return _LABELS[lang][code]


def format_aggregate_answer(
    plan: AggregatePlan, result: AggregateResult, answer_language: str = "en"
) -> RagAnswer:
    lang = normalize_lang_code(answer_language) or "en"
    text = format_aggregate_text(plan, result, lang)
    citations: list[Citation] = []
    for idx, it in enumerate(result.items[:200], start=1):
        snippet = (it.snippet or it.title or it.original_filename or "(document)").strip()[:500]
        citations.append(
            Citation(
                index=idx,
                document_id=it.document_id,
                chunk_id=it.chunk_id or f"document:{it.document_id}",
                original_filename=it.original_filename,
                title=it.title,
                page_start=it.page_start,
                snippet=snippet or "(document)",
                source_kind="document",
                cited=True,
            )
        )
    return RagAnswer(answer=text, citations=citations, grounded=True)
