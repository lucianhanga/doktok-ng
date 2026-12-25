from __future__ import annotations

import json
from datetime import UTC, date, datetime

from doktok_contracts.schemas import Document, DocumentStatus
from doktok_core.aggregation.enumeration import (
    EnumerationPlan,
    build_posix_term_regex,
    looks_like_enumeration,
    parse_enumeration_plan,
    run_enumeration,
    run_enumeration_llm,
    run_tool_type_enumeration,
)
from doktok_core.documents.inmemory import InMemoryDocumentRepository


def _doc(did: str, title: str, dt: date | None = None) -> Document:
    return Document(
        id=did,
        tenant_id="t1",
        sha256=(did * 16)[:64],
        original_filename=f"{did}.pdf",
        title=title,
        status=DocumentStatus.ACTIVE,
        created_at=datetime(2024, 1, 1, tzinfo=UTC),
        document_date=dt,
    )


def _seed_repo() -> InMemoryDocumentRepository:
    r = InMemoryDocumentRepository()
    r.add(_doc("d1", "Deutscher Reisepass von Daniel Hanga", date(2021, 5, 1)))
    r.add(_doc("d2", "Deutscher Reisepass von Lucian Hanga", date(2020, 3, 2)))
    r.add(_doc("d3", "Deutscher Reisepass von Viviana Cornelia Cotirlea", date(2018, 2, 6)))
    r.add(_doc("p1", "Abholschein für einen beantragten Reisepass"))
    r.add(_doc("p2", "Quittung für einen ermäßigten Reisepass"))
    r.add(_doc("inv1", "Rechnung über Strom und Gas"))
    # Non-active docs must never be counted.
    processing = _doc("proc1", "Deutscher Reisepass von Nobody")
    processing.status = DocumentStatus.PROCESSING
    r.add(processing)
    return r


def test_gate_broad_multilingual_enumeration_not_content_questions() -> None:
    assert looks_like_enumeration("how many passport are registered in this kowledge base ?")
    assert looks_like_enumeration("how many passports do I have?")
    assert looks_like_enumeration("Wie viele Reisepässe habe ich?")
    assert looks_like_enumeration("Liste alle Reisepässe auf")
    assert looks_like_enumeration("Câte pașapoarte sunt în baza de date?")
    assert not looks_like_enumeration("what is my passport number?")
    assert not looks_like_enumeration("when did Viviana become a citizen?")


def test_posix_regex_umlaut_and_no_noncapturing_groups() -> None:
    rx = build_posix_term_regex("Reisepäss")
    assert "(?" not in rx  # POSIX ERE forbids (?:...) and (?i)
    import re

    assert re.search(rx, "Deutscher Reisepass von X", re.IGNORECASE)
    assert re.search(rx, "Liste der Reisepässe", re.IGNORECASE)
    assert re.search(rx, "Liste der Reisepaesse", re.IGNORECASE)


def test_parse_plan_and_llm_slotfill() -> None:
    raw = json.dumps(
        {
            "is_enumeration": True,
            "kind": "type",
            "doc_type": "passport",
            "type_terms": ["Reisepass"],
            "entity": None,
            "exclude_terms": [],
            "wants_list": True,
        }
    )
    p = parse_enumeration_plan(raw, "list all passports")
    assert p is not None and p.is_enumeration and p.wants_list and p.doc_type == "passport"

    class _M:
        def complete(self, prompt: str) -> str:
            return raw

    ans = run_enumeration_llm(
        "t1",
        "list all passports",
        model=_M(),
        documents=_seed_repo(),
    )
    assert ans is not None and ans.grounded
    # Lists 3 passports with matching [k] indices; excludes pickup slip & receipt.
    assert "3" in ans.answer and "Deutscher Reisepass" in ans.answer
    assert "Abholschein" not in ans.answer and "Quittung" not in ans.answer
    assert len(ans.citations) == 3
    assert [c.index for c in ans.citations] == [1, 2, 3]

    class _NotEnum:
        def complete(self, prompt: str) -> str:
            return '{"is_enumeration": false}'

    assert (
        run_enumeration_llm(
            "t1",
            "how many pages does document X have?",
            model=_NotEnum(),
            documents=_seed_repo(),
        )
        is None
    )


def test_exact_strict_count_ancillary_exclusion_and_zero_never_falls_back() -> None:
    repo = _seed_repo()
    p = EnumerationPlan(
        is_enumeration=True,
        kind="type",
        doc_type="passport",
        type_terms=["Reisepass", "Passport"],
        exclude_terms=[],
    )
    ans = run_enumeration("t1", p, documents=repo)
    assert ans is not None and ans.grounded is True
    assert "3" in ans.answer  # exact 3 real passports, not 5 Reisepass titles

    # Zero match -> explicit 0 answer (never None -> never RAG guessing), related note if any.
    p0 = EnumerationPlan(
        is_enumeration=True,
        kind="type",
        doc_type="driving_license",
        type_terms=[],
        exclude_terms=[],
    )
    ans0 = run_enumeration("t1", p0, documents=repo)
    assert ans0 is not None and "0" in ans0.answer and ans0.citations == []


def test_filtered_type_by_owner_and_tool_deterministic_runner() -> None:
    repo = _seed_repo()
    pf = EnumerationPlan(
        is_enumeration=True,
        kind="filtered_type",
        doc_type="passport",
        type_terms=["Reisepass"],
        entity="Viviana Cotirlea",
        exclude_terms=[],
    )
    ans = run_enumeration("t1", pf, documents=repo)
    assert ans is not None and "1" in ans.answer

    # Deterministic tool path (no LLM) with just doc_type="passport" -> exact 3 strict.
    t_ans = run_tool_type_enumeration("t1", "passport", None, documents=repo)
    assert t_ans is not None and "3" in t_ans.answer and "Abholschein" not in t_ans.answer
    t_ent = run_tool_type_enumeration("t1", "passport", "Daniel", documents=repo)
    assert t_ent is not None and "1" in t_ent.answer
