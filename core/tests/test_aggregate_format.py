from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from doktok_core.aggregation.format import format_aggregate_answer, format_aggregate_text
from doktok_core.aggregation.query_executor import AggregateDocItem, AggregateResult
from doktok_core.aggregation.query_plan import AggregatePlan
from doktok_core.chat.language import is_refusal_text


def _item(i: int) -> AggregateDocItem:
    return AggregateDocItem(
        document_id=f"doc-{i}",
        title=f"Titel {i}" if i % 2 else None,
        original_filename=f"file-{i}.pdf",
        document_date=date(2026, 1, i),
        created_at=datetime(2026, 2, 1, tzinfo=UTC),
        snippet=f"snippet {i}",
        page_start=1,
        chunk_id=f"chunk-{i}",
    )


def _result(plan: AggregatePlan, items: list[AggregateDocItem]) -> AggregateResult:
    return AggregateResult(
        plan=plan,
        operation=plan.operation,
        total_count=65 if plan.operation == "list" else len(items),
        returned_count=len(items),
        items=items,
        has_more=plan.operation == "list",
        next_cursor="cursor-abc" if plan.operation == "list" else None,
        scope_label="title/filename or full-text kind match",
    )


def test_count_zero_grounded_in_all_languages() -> None:
    for lang, marker in (("en", "0"), ("de", "0"), ("ro", "0")):
        plan = AggregatePlan(is_aggregate=True, operation="count", doc_type="invoice")
        res = _result(plan, [])
        res.total_count = 0
        ans = format_aggregate_answer(plan, res, lang)
        assert ans.grounded is True
        assert marker in ans.answer
        assert not is_refusal_text(ans.answer, lang)
        assert ans.citations == []


def test_list_numbered_lines_citations_and_honest_page_note() -> None:
    plan = AggregatePlan(is_aggregate=True, operation="list", doc_type="invoice", limit=2)
    res = _result(plan, [_item(1), _item(2)])
    ans = format_aggregate_answer(plan, res, "en")
    assert ans.grounded is True
    assert "1. Titel 1 (file-1.pdf, 2026-01-01) [1]" in ans.answer
    assert "2. file-2.pdf (file-2.pdf, 2026-01-02) [2]" in ans.answer
    assert "65" in ans.answer
    assert [c.index for c in ans.citations] == [1, 2]
    assert all(c.cited and c.source_kind == "document" for c in ans.citations)
    assert [c.document_id for c in ans.citations] == ["doc-1", "doc-2"]
    assert ans.citations[0].chunk_id == "chunk-1" and ans.citations[0].page_start == 1


def test_extremum_null_date_note_and_order_labels_de_en_ro() -> None:
    for lang, date_marker, order_word in (
        ("en", "no date on the document", "Latest"),
        ("de", "kein Datum", "Letztes"),
        ("ro", "nu au dată", "Ultimul"),
    ):
        plan = AggregatePlan(
            is_aggregate=True,
            operation="extremum",
            doc_type="invoice",
            order="desc",
            limit=1,
        )
        res = _result(plan, [_item(1)])
        res.total_count = 10
        res.null_date_count = 3
        ans = format_aggregate_answer(plan, res, lang)
        assert date_marker in ans.answer
        assert order_word in ans.answer
        assert "3" in ans.answer and "[1]" in ans.answer

    asc_plan = AggregatePlan(is_aggregate=True, operation="extremum", order="asc", limit=1)
    asc_res = _result(asc_plan, [_item(1)])
    assert "First" in format_aggregate_answer(asc_plan, asc_res, "en").answer


def test_group_count_lines_and_assumptions_and_money_free() -> None:
    plan = AggregatePlan(
        is_aggregate=True,
        operation="group_count",
        group_by="person",
        assumptions=["Follow-up inherited passports"],
    )
    res = AggregateResult(
        plan=plan,
        operation="group_count",
        total_count=6,
        returned_count=0,
        items=[],
        has_more=False,
        next_cursor=None,
        scope_label="passport kind",
        group_counts=[("Lucian", 4), ("Viviana", 2)],
    )
    for lang, label in (("en", "Assumptions"), ("de", "Annahmen"), ("ro", "Presupuneri")):
        ans = format_aggregate_answer(plan, res, lang)
        assert "Lucian: 4" in ans.answer and "Viviana: 2" in ans.answer
        assert label in ans.answer and "Follow-up inherited passports" in ans.answer


@pytest.mark.parametrize("lang", ["en", "de", "ro"])
def test_tier_b_scope_labels_exact_math(lang: str) -> None:
    plan = AggregatePlan(
        is_aggregate=True,
        operation="count",
        doc_type="invoice",
        semantic_criteria="already paid by bank transfer",
    )
    res = AggregateResult(
        plan=plan,
        operation="count",
        total_count=3,
        returned_count=0,
        items=[],
        has_more=False,
        next_cursor=None,
        scope_label="semantic",
        is_tier_b=True,
        candidates_total=35,
        candidates_checked=20,
        candidates_unverified=15,
        all_candidates_checked=False,
    )
    text = format_aggregate_text(plan, res, lang)
    assert all(n in text for n in ("3", "20", "15", "35"))

    res.all_candidates_checked = True
    res.candidates_checked = 35
    res.candidates_unverified = 0
    full_text = format_aggregate_text(plan, res, lang)
    assert "35" in full_text and "3" in full_text
    assert full_text != text


@pytest.mark.parametrize(
    ("lang", "order_word", "label"),
    [
        ("de", "Letztes", "Annahmen"),
        ("en", "Latest", "Assumptions"),
        ("ro", "Ultimul", "Presupuneri"),
    ],
)
def test_tier_b_extremum_lead_header_items_and_coverage_notes(
    lang: str, order_word: str, label: str
) -> None:
    plan = AggregatePlan(
        is_aggregate=True,
        operation="extremum",
        doc_type="Brief",
        type_terms=["Brief"],
        entity="Keilmann",
        semantic_criteria="letter about Daniel",
        order="desc",
        limit=1,
    )
    res = AggregateResult(
        plan=plan,
        operation="extremum",
        total_count=1,
        returned_count=1,
        items=[_item(1)],
        has_more=False,
        next_cursor=None,
        scope_label="semantic",
        is_tier_b=True,
        candidates_total=25,
        candidates_checked=25,
        all_candidates_checked=True,
        assumptions=["Kein passendes Dokument im angefragten Zeitraum gefunden."],
    )
    text = format_aggregate_text(plan, res, lang)
    assert not text.startswith("Es wurden 1 passende Dokumente")
    assert "across all 25" not in text and "unter allen 25" not in text
    assert order_word in text
    assert "1. Titel 1 (file-1.pdf, 2026-01-01) [1]" in text
    assert "25" in text
    assert label in text and "Kein passendes Dokument im angefragten Zeitraum" in text

    from dataclasses import replace

    partial = replace(
        res,
        candidates_total=35,
        candidates_checked=20,
        candidates_unverified=15,
        all_candidates_checked=False,
        rolled_back_steps=["narrowing"],
    )
    ptext = format_aggregate_text(plan, partial, lang)
    assert all(n in ptext for n in ("20", "35", "15"))
    assert order_word in ptext and "1. Titel 1" in ptext
    assert label in ptext

    empty = replace(res, items=[], returned_count=0, total_count=0)
    etext = format_aggregate_text(plan, empty, lang)
    assert "0" in etext and label in etext


def test_tier_b_list_and_count_keep_count_style_header() -> None:
    from typing import Literal

    ops: tuple[Literal["count", "list"], ...] = ("count", "list")
    for op in ops:
        plan = AggregatePlan(
            is_aggregate=True,
            operation=op,
            semantic_criteria="already paid",
            limit=5,
        )
        res = AggregateResult(
            plan=plan,
            operation=op,
            total_count=1,
            returned_count=1,
            items=[_item(1)],
            has_more=False,
            next_cursor=None,
            scope_label="semantic",
            is_tier_b=True,
            candidates_total=4,
            candidates_checked=4,
            all_candidates_checked=True,
        )
        text = format_aggregate_text(plan, res, "en")
        assert text.startswith(
            "Found 1 matching documents across all 4 candidate documents (all verified)."
        )


def test_group_count_citation_refs_display_cap_and_localized_notes() -> None:
    import re

    from doktok_core.aggregation.format import MAX_GROUP_LINES, format_aggregate_answer
    from doktok_core.aggregation.query_executor import AggregateDocItem

    items = [
        AggregateDocItem(
            document_id="itemA", title="Doc A", original_filename="a.pdf", snippet="a"
        ),
        AggregateDocItem(
            document_id="itemC", title="Doc C", original_filename="c.pdf", snippet="c"
        ),
        AggregateDocItem(
            document_id="itemB", title="Doc B", original_filename="b.pdf", snippet="b"
        ),
    ]
    plan = AggregatePlan(is_aggregate=True, operation="group_count", group_by="person")
    res = AggregateResult(
        plan=plan,
        operation="group_count",
        total_count=12,
        returned_count=len(items),
        items=items,
        has_more=False,
        next_cursor=None,
        scope_label="scope",
        group_counts=[("A", 5), ("B", 4), ("C", 3)],
        group_refs=[1, 3, 2],
    )
    ans = format_aggregate_answer(plan, res, "en")
    assert "Breakdown of 12 matching" in ans.answer  # full total in header
    assert "- A: 5 [1]" in ans.answer and "- B: 4 [3]" in ans.answer and "- C: 3 [2]" in ans.answer
    assert [c.index for c in ans.citations] == [1, 2, 3]
    assert all(c.cited for c in ans.citations)
    # Citations referenced by group refs belong to each group's representative item.
    assert ans.citations[0].document_id == "itemA"
    assert ans.citations[2].document_id == "itemB"
    assert ans.citations[1].document_id == "itemC"
    refs_in_text = {int(x) for x in re.findall(r"\[(\d+)\]", ans.answer)}
    assert refs_in_text == {1, 2, 3} and refs_in_text <= {c.index for c in ans.citations}
    assert "multi-person or multi-category" in ans.answer
    assert "Gruppenzählung" in format_aggregate_answer(plan, res, "de").answer
    assert "apartenență" in format_aggregate_answer(plan, res, "ro").answer

    # >100 groups: only first 100 displayed, localized truncation note with real counts.
    many_counts = [(f"G{i:03d}", 1) for i in range(125)]
    many_items = [
        AggregateDocItem(document_id=f"d{i}", title=f"T{i}", original_filename=f"{i}.pdf")
        for i in range(100)
    ]
    many_refs: list[int | None] = [*list(range(1, 101)), *[None] * 25]
    res_many = AggregateResult(
        plan=plan,
        operation="group_count",
        total_count=125,
        returned_count=100,
        items=many_items,
        has_more=False,
        next_cursor=None,
        scope_label="s",
        group_counts=many_counts,
        group_refs=many_refs,
    )
    en = format_aggregate_answer(plan, res_many, "en").answer
    assert "- G000:" in en and "- G099:" in en and "- G100:" not in en
    assert "showing 100 of 125 groups" in en
    assert "zeige 100 von 125 Gruppen" in format_aggregate_answer(plan, res_many, "de").answer
    assert "se afișează 100 din 125 grupuri" in format_aggregate_answer(plan, res_many, "ro").answer
    assert len(res_many.group_counts) == 125  # full data retained on result
    assert MAX_GROUP_LINES == 100


def test_entity_zero_count_format_includes_entity_and_scope() -> None:
    plan = AggregatePlan(is_aggregate=True, operation="count", doc_type="invoice", entity="M-Net")
    res = AggregateResult(
        plan=plan,
        operation="count",
        total_count=0,
        returned_count=0,
        items=[],
        has_more=False,
        next_cursor=None,
        scope_label="invoice",
    )
    for lang in ("en", "de", "ro"):
        ans = format_aggregate_answer(plan, res, lang)
        assert ans.grounded is True and "0" in ans.answer and "M-Net" in ans.answer
        assert ans.citations == []
