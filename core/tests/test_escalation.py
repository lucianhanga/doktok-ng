from __future__ import annotations

import pytest
from doktok_contracts.schemas import ChatTurn, SearchHit
from doktok_core.chat.escalation import (
    draft_gate_failure,
    is_rejection_feedback,
    rejection_streak,
)


@pytest.mark.parametrize(
    "text",
    [
        "this is wrong",
        "Not that",
        "this is the german one",
        "This passport belongs to Magdalena and not Viviana",
        "not the romanian one",
        "analyze again",
        "analyse again",
        "try again",
        "still wrong",
        "wrong person",
        "this is not Magdalena, I want Viviana",
        "that's not her passport",
        "that is not the right document",
        "it's not what I want",
        "I want the Romanian one not this",
        "das ist falsch",
        "nicht Magdalena sondern Viviana",
        "gehört nicht zu Viviana",
        "gehoert nicht",
        "Das ist nicht richtig",
        "e greșit",
        "e gresit",
        "nu asta",
        "nu e al Vivianei",
        "nu aparține Vivianei",
        "nu apartine",
        "încearcă din nou",
        "incearca din nou",
    ],
)
def test_rejection_patterns_multilingual(text: str) -> None:
    assert is_rejection_feedback(text) is True


@pytest.mark.parametrize(
    "text",
    [
        "Where is the Romanian passport of Magdalena?",
        "find me the last romanian passport of viviana cotirlea",
        "When did Viviana become a German citizen?",
        "What is the passport number of Viviana?",
        "I want the passport expiry date",
    ],
)
def test_rejection_false_positives(text: str) -> None:
    assert is_rejection_feedback(text) is False


def test_rejection_streak_counts_consecutive_rejections_skipping_assistants() -> None:
    q1 = "Find the Romanian passport of Viviana"
    h1 = [ChatTurn(role="user", content=q1), ChatTurn(role="assistant", content="wrong A1")]
    assert rejection_streak("this is the german one", h1) == 1

    h2 = [
        *h1,
        ChatTurn(role="user", content="this is the german one"),
        ChatTurn(role="assistant", content="wrong A2"),
    ]
    assert rejection_streak("this is not Magdalena, I want Viviana", h2) == 2

    h3 = [
        *h2,
        ChatTurn(role="user", content="still wrong"),
        ChatTurn(role="assistant", content="A3"),
    ]
    assert rejection_streak("nu asta", h3) == 3
    assert rejection_streak("What is the expiry date?", h2) == 0
    assert rejection_streak("this is wrong", []) == 0
    assert rejection_streak("this is wrong", [ChatTurn(role="user", content="hi")]) == 0


def _hit(text: str, cid: str = "c1") -> SearchHit:
    return SearchHit(
        document_id="doc-1",
        chunk_id=cid,
        snippet=text[:100],
        text=text,
        score=1.0,
    )


def test_gate_numeric_identifier_verbatim_and_citation_requirement() -> None:
    passport = _hit("ROMANIA PASSPORT Nr. 601709740516 Holder COTIRLEA VIVIANA")
    # Wrong social insurance number even when model says SUFFICIENT:yes.
    bad = draft_gate_failure(
        "Viviana's passport number is 198405123456 [1].",
        [passport],
        target_person_terms=["viviana"],
    )
    assert bad == "identifier not found verbatim in cited source"

    ok = draft_gate_failure(
        "Viviana's Romanian passport number is 601.709.740.516 [1].",
        [passport],
        target_person_terms=["viviana"],
        require_doc_kind=["passport", "reisepass", "pasaport"],
    )
    assert ok is None

    no_cite = draft_gate_failure(
        "The passport number is 601709740516.",
        [],
        target_person_terms=["viviana"],
    )
    assert no_cite == "answer cites no valid sources"
    # Non-factual short answer without numbers and without citations is not failed by this check.
    assert draft_gate_failure("I could not find it.", [], target_person_terms=[]) is None


def test_gate_owner_and_doc_kind_and_passing_cases() -> None:
    magdalena = _hit("ROMANIA PASAPORT Magdalena Cotirlea Nr 745821309 issued 2020")
    reason = draft_gate_failure(
        "Her passport was issued on 12.05.2020 [1].",
        [magdalena],
        target_person_terms=["viviana"],
        exclude_person_terms=["magdalena"],
    )
    assert reason == "cited span is about a different person"

    arrival = _hit("Malaysia Digital Arrival Card Viviana Cotirlea arrival 12.05.2024")
    kind_reason = draft_gate_failure(
        "Viviana's entry date was 12.05.2024 [1].",
        [arrival],
        target_person_terms=["viviana"],
        require_doc_kind=["passport", "reisepass", "pasaport", "passeport"],
    )
    assert kind_reason == "cited span is not a passport document"

    assert (
        draft_gate_failure(
            "Viviana's passport number is 745821309.",
            [],
            target_person_terms=[],
            require_doc_kind=["passport"],
        )
        == "answer cites no valid sources"
    )
    viviana_pass = _hit("ROMANIA PASSPORT COTIRLEA VIVIANA Nr 601709740516 expires 14.05.2034")
    assert (
        draft_gate_failure(
            "Viviana Cotirlea's Romanian passport expires on 14.05.2034 [1].",
            [viviana_pass],
            target_person_terms=["viviana"],
            exclude_person_terms=["magdalena"],
            require_doc_kind=["passport"],
        )
        is None
    )
