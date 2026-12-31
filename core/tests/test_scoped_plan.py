from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Any

import pytest
from doktok_contracts.schemas import (
    AggregationIntent,
    Document,
    DocumentStatus,
    ExtractedRecord,
)
from doktok_core.aggregation.inmemory import InMemoryRecordRepository
from doktok_core.aggregation.records import parse_amount_checked, parse_amount_minor
from doktok_core.aggregation.scoped_plan import (
    DEFAULT_ROW_BUDGET,
    ScopedAggregatePlan,
    build_candidate_doc_sql,
    find_and_verify_candidate_docs,
    looks_like_money_aggregation,
    passes_scope_gate,
    plan_scoped_aggregate,
    run_scoped_aggregation,
)
from doktok_core.documents.inmemory import InMemoryDocumentRepository


class FakeChatModel:
    def __init__(self, reply: str | Exception) -> None:
        self.reply = reply
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class FakeDocRepo:
    def __init__(self, docs: dict[str, Document]) -> None:
        self._docs = docs

    def get(self, tenant_id: str, document_id: str) -> Document | None:
        d = self._docs.get(document_id)
        return d if d is not None and d.tenant_id == tenant_id else None


def _doc(
    doc_id: str,
    *,
    status: DocumentStatus = DocumentStatus.ACTIVE,
    title: str = "Doc",
    document_date: date | None = None,
) -> Document:
    return Document(
        id=doc_id,
        tenant_id="t1",
        sha256=(doc_id + "0" * 64)[:64],
        original_filename=f"{doc_id}.pdf",
        title=title,
        status=status,
        document_date=document_date,
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
    )


def _rec(
    rec_id: str,
    doc_id: str,
    minor: int,
    *,
    day: int = 10,
    desc: str = "Chair",
    merchant: str = "Hoefner",
    currency: str = "EUR",
    direction: str = "debit",
) -> ExtractedRecord:
    return ExtractedRecord(
        id=rec_id,
        tenant_id="t1",
        document_id=doc_id,
        raw_text=f"2026-12-{day:02d} {desc} {minor / 100:.2f} {currency}",
        occurred_on=date(2026, 12, day),
        amount_minor=minor,
        currency=currency,
        direction=direction,
        merchant_raw=merchant,
        merchant_normalized=merchant.lower(),
        description=desc,
    )


# --- Decimal amount parser ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "minor", "suspect"),
    [
        ("45,5", 4550, None),
        ("45,50", 4550, None),
        ("155,0250", 15503, "non-standard fractional digits"),
        ("1,200", 120000, None),
        ("1,200.50", 120050, None),
        ("1.200,50", 120050, None),
        ("12,34,56", None, "irregular number grouping"),
        ("1,23.45", None, "irregular number grouping"),
        ("1,234,567", 123456700, None),
        ("-45,5 EUR", -4550, None),
        ("45.00", 4500, None),
        ("1.200,50", 120050, None),
    ],
)
def test_decimal_amount_parser(raw: str, minor: int | None, suspect: str | None) -> None:
    got_minor, got_reason = parse_amount_checked(raw)
    assert got_minor == minor
    if suspect is None:
        assert got_reason is None
    else:
        assert got_reason is not None and suspect in got_reason
    assert parse_amount_minor(raw) == minor


# --- Scope gate & keyword gate -------------------------------------------------------------------


def test_looks_like_money_aggregation_multilingual_and_false_positives() -> None:
    assert looks_like_money_aggregation(
        "how much did I pay for the chairs I bought in December there should be two invoices"
    )
    assert looks_like_money_aggregation("Wie viel habe ich im Dezember ausgegeben?")
    assert looks_like_money_aggregation("Cât am cheltuit pe scaune?")
    assert not looks_like_money_aggregation("How many documents are in my library?")
    assert not looks_like_money_aggregation("How many passports do I have?")
    assert not looks_like_money_aggregation("How many pages are in invoice 123?")
    assert not looks_like_money_aggregation("When is the first installment due?")
    assert not looks_like_money_aggregation("What is the last payment amount?")


def test_passes_scope_gate_narrowing_rules() -> None:
    ok, reason = passes_scope_gate(
        ScopedAggregatePlan(direction="debit", merchant=None, topic_terms=[], currency="EUR")
    )
    assert not ok and reason
    assert not passes_scope_gate(ScopedAggregatePlan(currency="EUR"))[0]
    assert not passes_scope_gate(
        ScopedAggregatePlan(merchant="Rewe", unmapped_terms=["near the office"])
    )[0]
    assert not passes_scope_gate(
        ScopedAggregatePlan(date_from=date(2025, 1, 1), date_to=date(2026, 6, 1))
    )[0]
    assert passes_scope_gate(ScopedAggregatePlan(merchant="Block House", direction="debit"))[0]
    assert passes_scope_gate(
        ScopedAggregatePlan(topic_terms=["chairs", "Stühle"], direction="debit")
    )[0]
    assert passes_scope_gate(
        ScopedAggregatePlan(
            date_from=date(2026, 12, 1), date_to=date(2026, 12, 31), direction="credit"
        )
    )[0]
    # Missing direction fails closed even with merchant/topic narrowing.
    assert not passes_scope_gate(ScopedAggregatePlan(merchant="Block House"))[0]
    assert not passes_scope_gate(ScopedAggregatePlan(topic_terms=["chairs"]))[0]
    assert not passes_scope_gate(ScopedAggregatePlan(is_money_aggregate=False, merchant="X"))[0]


# --- Planner parsing ----------------------------------------------------------------------------


def test_plan_scoped_aggregate_parses_new_shape_and_dedups_topics() -> None:
    payload = {
        "is_money_aggregate": True,
        "measure": "sum",
        "direction": "debit",
        "merchant": None,
        "currency": "eur",
        "date_from": "2026-12-01",
        "date_to": "2026-12-31",
        "time_basis": "payment_date",
        "topic_terms": ["chairs", "Chairs", " chair ", "Stuhl", "Stühle"],
        "expected_document_count": 2,
        "assumptions": ["Assumed December 2026"],
        "unmapped_terms": [],
    }
    model = FakeChatModel("```json\n" + json.dumps(payload) + "\n```")
    plan = plan_scoped_aggregate(
        "how much did I pay for the chairs I bought in December there should be two invoices",
        model,
        today=date(2026, 12, 30),
    )
    assert plan is not None
    assert plan.currency == "EUR"
    assert plan.direction == "debit"
    assert plan.merchant is None
    assert plan.date_from == date(2026, 12, 1) and plan.date_to == date(2026, 12, 31)
    assert plan.topic_terms == ["chairs", "chair", "Stuhl", "Stühle"]
    assert plan.expected_document_count == 2
    assert plan.assumptions == ["Assumed December 2026"]
    assert "chairs" not in (plan.merchant or "")


def test_plan_scoped_aggregate_parses_legacy_shape_and_false_flag() -> None:
    legacy = {
        "is_aggregation": True,
        "operation": "sum",
        "merchant": "Block House",
        "direction": "debit",
        "currency": "EUR",
        "date_from": None,
        "date_to": None,
    }
    plan = plan_scoped_aggregate(
        "how much did I spend at Block House?",
        FakeChatModel(json.dumps(legacy)),
        today=date(2026, 12, 30),
    )
    assert plan is not None and plan.merchant == "Block House" and plan.measure == "sum"
    assert plan.topic_terms == []

    assert (
        plan_scoped_aggregate(
            "how much did I spend?",
            FakeChatModel(json.dumps({"is_aggregation": False})),
            today=date(2026, 12, 30),
        )
        is None
    )
    assert (
        plan_scoped_aggregate(
            "how much did I spend?", FakeChatModel("not json"), today=date(2026, 12, 30)
        )
        is None
    )
    assert (
        plan_scoped_aggregate(
            "how much did I spend?",
            FakeChatModel(RuntimeError("model down")),
            today=date(2026, 12, 30),
        )
        is None
    )


# --- Candidate SQL + verification ---------------------------------------------------------------


def test_build_candidate_doc_sql_is_parameterized_and_active_only() -> None:
    plan = ScopedAggregatePlan(
        direction="debit",
        topic_terms=["chairs", "Stühle"],
        date_from=date(2026, 12, 1),
        date_to=date(2026, 12, 31),
        time_basis="payment_date",
    )
    sql, params = build_candidate_doc_sql(plan, 300, "t1")
    assert "chairs" not in sql and "Stühle" not in sql and "t1" not in sql
    assert "d.status = 'active'" in sql
    assert "document_chunks" in sql and "c.text" in sql
    assert "doktok_fold(c.text)" in sql
    assert "er.occurred_on >= %s" in sql and "er.occurred_on <= %s" in sql
    assert params[0] == "t1" and params[-1] == 301

    sql_doc_date, _ = build_candidate_doc_sql(
        plan.model_copy(update={"time_basis": "document_date"}), 50, "t1"
    )
    assert "d.document_date >= %s" in sql_doc_date and "er.occurred_on >= %s" not in sql_doc_date


def test_find_and_verify_candidate_docs_truncation_and_judge_filter() -> None:
    plan = ScopedAggregatePlan(topic_terms=["chairs"], match_scope="record")
    rows = [{"document_id": f"d{i}", "title": f"Doc {i}", "summary": "chairs"} for i in range(1, 6)]

    def run_sql(sql: str, params: Any) -> list[dict[str, Any]]:
        if "ROW_NUMBER() OVER" in sql:
            return []
        return rows[:4]

    chat = FakeChatModel(json.dumps({"keep": ["d2", "d4", "hallucinated-id"]}))
    ids, truncated = find_and_verify_candidate_docs(plan, run_sql, chat, "t1", cap=10)
    assert ids == ["d2", "d4"] and truncated is False

    def run_many(sql: str, params: Any) -> list[dict[str, Any]]:
        return rows

    _, truncated_many = find_and_verify_candidate_docs(plan, run_many, chat, "t1", cap=3)
    assert truncated_many is True

    # Judge failure fails CLOSED: no unverified batch IDs retained, truncated=True.
    ids_fail, tr_fail = find_and_verify_candidate_docs(
        plan, run_sql, FakeChatModel(RuntimeError("boom")), "t1", cap=10
    )
    assert ids_fail == [] and tr_fail is True
    # Malformed judge JSON also fails closed.
    ids_bad, tr_bad = find_and_verify_candidate_docs(
        plan, run_sql, FakeChatModel('{"nope": 1}'), "t1", cap=10
    )
    assert ids_bad == [] and tr_bad is True


# --- run_scoped_aggregation ---------------------------------------------------------------------


def test_run_scoped_aggregation_scopes_outliers_citations_and_trace() -> None:
    docs = InMemoryDocumentRepository()
    doc_repo_map = {
        "d-chair-1": _doc("d-chair-1", title="Hoefner chair invoice 1"),
        "d-chair-2": _doc("d-chair-2", title="Hoefner chair invoice 2"),
        "d-unrelated": _doc("d-unrelated", title="Car purchase"),
        "d-dup": _doc("d-dup", status=DocumentStatus.DUPLICATE, title="Dup chair invoice"),
    }
    for d in doc_repo_map.values():
        docs.add(d)
    repo = InMemoryRecordRepository(document_repo=docs)
    repo.replace_for_document(
        "t1",
        "d-chair-1",
        [
            _rec("r1", "d-chair-1", 18000, day=5, desc="Chair leather"),
            _rec("r2", "d-chair-1", 14900, day=6, desc="Chair oak"),
            # Extreme suspect amount inside candidate doc — must be quarantined, not summed.
            _rec(
                "r-outlier",
                "d-chair-1",
                3_531_436_900_100,
                day=7,
                desc="PAYPAL*WALLENREITESG chair",
            ),
        ],
    )
    repo.replace_for_document(
        "t1", "d-chair-2", [_rec("r3", "d-chair-2", 2900, day=8, desc="Chair cushion")]
    )
    # 35 billion EUR-scale row outside candidate docs (35,314,369,001.00 EUR).
    repo.replace_for_document(
        "t1",
        "d-unrelated",
        [_rec("r-huge", "d-unrelated", 3_531_436_900_100, day=9, desc="Fridge")],
    )
    repo.replace_for_document(
        "t1", "d-dup", [_rec("r-dup", "d-dup", 999900, day=10, desc="Chair dup")]
    )

    plan = ScopedAggregatePlan(
        direction="debit",
        currency="EUR",
        date_from=date(2026, 12, 1),
        date_to=date(2026, 12, 31),
        topic_terms=["chairs", "chair"],
        expected_document_count=3,
        assumptions=["Assumed December 2026"],
    )
    ans = run_scoped_aggregation(
        plan,
        ["d-chair-1", "d-chair-2"],
        repo,
        "t1",
        FakeDocRepo(doc_repo_map),
    )
    assert ans is not None and ans.grounded
    assert "358.00 EUR" in ans.answer
    assert "35,314,369,001.00 EUR" not in ans.answer.split("Notes:")[0]
    assert "3,531,436,900,100" not in ans.answer
    cited_ids = [c.document_id for c in ans.citations]
    assert set(cited_ids) == {"d-chair-1", "d-chair-2"}
    assert all(c.cited and c.source_kind == "transaction" for c in ans.citations)
    for c in ans.citations:
        assert f"[{c.index}]" in ans.answer
    assert "Expected 3 documents mentioned, found 2 contributing documents" in ans.answer
    assert "Assumed December 2026" in ans.answer
    assert "Excluded 1 anomalous/suspect amount row(s)" in ans.answer
    steps = getattr(ans, "steps", [])
    assert len(steps) >= 2 and all(st.label != "Exact document query (SQL)" for st in steps)


def test_run_scoped_aggregation_direction_none_and_empty_and_truncation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    docs = InMemoryDocumentRepository()
    doc_repo_map = {"d1": _doc("d1")}
    docs.add(doc_repo_map["d1"])
    repo = InMemoryRecordRepository(document_repo=docs)
    repo.replace_for_document("t1", "d1", [_rec("r1", "d1", 4250, desc="Chair")])

    plan = ScopedAggregatePlan(topic_terms=["chair"], direction=None)
    ans = run_scoped_aggregation(plan, ["d1"], repo, "t1", FakeDocRepo(doc_repo_map))
    assert ans is not None and "42.50 EUR" in ans.answer and "Total amount" in ans.answer

    assert run_scoped_aggregation(plan, [], repo, "t1", FakeDocRepo(doc_repo_map)) is None
    assert run_scoped_aggregation(plan, ["d-other"], repo, "t1", FakeDocRepo(doc_repo_map)) is None

    import doktok_core.aggregation.scoped_plan as sp

    monkeypatch.setattr(sp, "DEFAULT_ROW_BUDGET", 1)
    repo.replace_for_document("t1", "d1", [_rec("r1", "d1", 4250), _rec("r2", "d1", 500, day=11)])
    assert run_scoped_aggregation(plan, ["d1"], repo, "t1", FakeDocRepo(doc_repo_map)) is None


def test_run_scoped_aggregation_multicurrency_and_relative_mad_outlier() -> None:
    doc_repo_map = {f"d{i}": _doc(f"d{i}") for i in range(1, 8)}
    repo = InMemoryRecordRepository()
    for i in range(1, 6):
        repo.replace_for_document(
            "t1", f"d{i}", [_rec(f"r{i}", f"d{i}", 1000 + i * 10, currency="EUR")]
        )
    # 1050.00 EUR -> below 10M units absolute cap but > 20*median -> MAD relative outlier.
    repo.replace_for_document("t1", "d6", [_rec("r6", "d6", 105000, day=12, currency="EUR")])
    doc_repo_map["d8"] = _doc("d8")
    repo.replace_for_document("t1", "d7", [_rec("r7", "d7", 9000, day=12, currency="EUR")])
    repo.replace_for_document("t1", "d8", [_rec("r8", "d8", 50000, day=12, currency="RON")])

    plan = ScopedAggregatePlan(direction="debit", topic_terms=["chair"])
    ans = run_scoped_aggregation(plan, None, repo, "t1", FakeDocRepo(doc_repo_map))
    assert ans is not None
    # Clean EUR sum: 1010+1020+1030+1040+1050+9000 = 14150 minor = 141.50 EUR.
    assert "141.50 EUR" in ans.answer
    assert "500.00 RON" in ans.answer
    assert "1050.00" not in ans.answer.split("Notes:")[0]
    assert "Excluded 1 anomalous/suspect amount row(s)" in ans.answer


def test_run_scoped_aggregation_legacy_non_materializing_repo_shape() -> None:
    from doktok_contracts.schemas import AggregationBucket, AggregationResult

    class LegacyRepo:
        def aggregate(self, tenant_id: str, intent: AggregationIntent) -> AggregationResult:
            return AggregationResult(
                operation="sum",
                count=2,
                by_currency=[AggregationBucket(currency="EUR", total_minor=8500, count=2)],
                samples=[_rec("r1", "d1", 4250, desc="BLOCK HOUSE")],
            )

    doc_repo_map = {"d1": _doc("d1", title="Block House receipt")}
    plan = ScopedAggregatePlan(merchant="Block House", direction="debit")
    ans = run_scoped_aggregation(plan, None, LegacyRepo(), "t1", FakeDocRepo(doc_repo_map))
    assert ans is not None and "85.00 EUR" in ans.answer
    assert ans.citations and ans.citations[0].document_id == "d1" and ans.citations[0].cited


def test_inmemory_aggregate_new_filters_and_materialization() -> None:
    docs = InMemoryDocumentRepository()
    d_active = _doc("d-active", title="Active", document_date=date(2026, 11, 20))
    d_dup = _doc("d-dup", status=DocumentStatus.DUPLICATE, document_date=date(2026, 12, 20))
    docs.add(d_active)
    docs.add(d_dup)
    repo = InMemoryRecordRepository(document_repo=docs)
    r1 = _rec("r1", "d-active", 1000, day=5, desc="Lederstuhl braun")
    r2 = _rec("r2", "d-dup", 2000, day=6, desc="Stuhl schwarz")
    r3 = _rec("r3", "d-active", 3000, day=7, desc="Tisch Holz")
    repo.replace_for_document("t1", "d-active", [r1, r3])
    repo.replace_for_document("t1", "d-dup", [r2])

    assert repo.aggregate("t1", AggregationIntent(document_ids=[])).count == 0
    res_terms = repo.aggregate(
        "t1",
        AggregationIntent(document_ids=["d-active"], text_terms=["stuhl", "chair"], currency="EUR"),
    )
    assert res_terms.count == 1 and res_terms.samples[0].id == "r1"
    res_excl = repo.aggregate(
        "t1",
        AggregationIntent(document_ids=["d-active"], text_terms=["stuhl"], exclude_terms=["leder"]),
    )
    assert res_excl.count == 0

    doc_date_res = repo.aggregate(
        "t1",
        AggregationIntent(
            date_from=date(2026, 11, 1), date_to=date(2026, 11, 30), time_basis="document_date"
        ),
    )
    assert doc_date_res.count == 2  # both rows belong to d-active dated 2026-11-20

    mat = repo.aggregate("t1", AggregationIntent(materialize_limit=10, direction="debit"))
    assert mat.rows_truncated is False
    assert {r.document_id for r in mat.materialized_rows} == {"d-active"}
    assert mat.by_currency[0].total_minor == 4000 and mat.count == 2

    trunc = repo.aggregate("t1", AggregationIntent(materialize_limit=1, document_ids=["d-active"]))
    assert trunc.rows_truncated is True and len(trunc.materialized_rows) == 1
    assert trunc.by_currency[0].total_minor == 4000 and trunc.by_currency[0].count == 2


def test_default_row_budget_is_300() -> None:
    assert DEFAULT_ROW_BUDGET == 300


@pytest.mark.parametrize(
    "question,expected_dir",
    [
        ("how much did I spend on office chairs?", "debit"),
        ("how much did I pay for electricity in March?", "debit"),
        ("wie viel habe ich für Büroausstattung ausgegeben?", "debit"),
        ("wie hoch sind die kosten für Miete?", "debit"),
        ("cât am cheltuit pe facturi de curent?", "debit"),
        ("cât am plătit pentru internet luna aceasta?", "debit"),
        ("how much income did I receive in December?", "credit"),
        ("total revenue received from consulting invoices", "credit"),
        ("wie viel einnahmen erhalten in Januar?", "credit"),
        ("ce venit am primit în decembrie?", "credit"),
    ],
)
def test_normalize_money_direction_phrases(question: str, expected_dir: str) -> None:
    from doktok_core.aggregation.scoped_plan import normalize_money_direction

    plan = ScopedAggregatePlan(merchant="Acme", direction=None)
    normalized = normalize_money_direction(plan, question)
    assert normalized.direction == expected_dir
    assert passes_scope_gate(normalized)[0] is True
    # Explicit planner direction is never overwritten.
    explicit = ScopedAggregatePlan(merchant="Acme", direction="credit")
    assert normalize_money_direction(explicit, question).direction == "credit"


def test_plan_scoped_aggregate_normalizes_null_direction_and_gate_rejects_neutral() -> None:
    payload = {
        "is_money_aggregate": True,
        "measure": "sum",
        "direction": None,
        "merchant": "Rewe",
        "currency": "EUR",
    }
    plan = plan_scoped_aggregate(
        "how much did I spend at Rewe last month?",
        FakeChatModel(json.dumps(payload)),
        today=date(2026, 12, 30),
    )
    assert plan is not None and plan.direction == "debit" and passes_scope_gate(plan)[0]

    neutral = plan_scoped_aggregate(
        "what is the total amount for Rewe?",
        FakeChatModel(json.dumps(payload)),
        today=date(2026, 12, 30),
    )
    assert neutral is not None and neutral.direction is None
    ok, reason = passes_scope_gate(neutral)
    assert ok is False and reason and "direction" in reason


class _BatchKeepModel:
    def __init__(self, keep_fraction: float = 1.0, error: Exception | None = None) -> None:
        self.keep_fraction = keep_fraction
        self.error = error
        self.calls = 0

    def complete(self, prompt: str) -> str:
        self.calls += 1
        if self.error is not None:
            raise self.error
        import re as _re

        ids = _re.findall(r'"document_id":\s*"([^"]+)"', prompt)
        keep_n = int(len(ids) * self.keep_fraction)
        return json.dumps({"keep": ids[:keep_n]})


def test_screen_all_180_candidates_budget_and_stats_and_trace_basis() -> None:
    from doktok_core.aggregation.query_executor import JudgeCallBudget
    from doktok_core.aggregation.scoped_plan import (
        CandidateScreenResult,
        screen_and_verify_candidate_docs,
    )

    plan = ScopedAggregatePlan(topic_terms=["chairs"], direction="debit", match_scope="document")

    def run_sql(sql: str, params: Any) -> list[dict[str, Any]]:
        if "ROW_NUMBER() OVER" in sql:
            return []
        return [
            {"document_id": f"d{i:03d}", "title": f"Chair doc {i}", "summary": "chair"}
            for i in range(180)
        ]

    # 180 candidates = 9 batches -> fits budget 12 and all are screened.
    model = _BatchKeepModel(keep_fraction=0.5)
    budget = JudgeCallBudget(12)
    res = screen_and_verify_candidate_docs(plan, run_sql, model, "t1", judge_budget=budget)
    assert model.calls == 9 and res.truncated is False
    assert res.candidate_total == 180 and res.screened_total == 180
    assert len(res.verified_ids) == 90 and budget.used == 9

    # run_scoped_aggregation trace and Scope basis report exact verified vs screened totals.
    docs = InMemoryDocumentRepository()
    for did in res.verified_ids[:2]:
        docs.add(_doc(did, title=f"Doc {did}"))
    repo = InMemoryRecordRepository(document_repo=docs)
    # Use proper tenant "t1" seeding:
    repo.replace_for_document(
        "t1", res.verified_ids[0], [_rec("r1", res.verified_ids[0], 1000, day=5, desc="chair")]
    )
    ans = run_scoped_aggregation(
        plan.model_copy(update={"match_scope": "document"}),
        res.verified_ids,
        repo,
        "t1",
        None,
        screen_result=CandidateScreenResult(res.verified_ids, False, 180, 180),
    )
    assert ans is not None
    assert "90 verified candidate document(s) out of 180 screened candidate(s)" in ans.answer
    steps = getattr(ans, "steps", [])
    cand_steps = [s for s in steps if s.label == "Candidate documents"]
    assert cand_steps and "90" in cand_steps[0].detail and "180" in cand_steps[0].detail

    # Merchant-only plan basis never claims verified candidates.
    m_plan = ScopedAggregatePlan(
        direction="debit",
        topic_terms=[],
        date_from=date(2026, 12, 1),
        date_to=date(2026, 12, 31),
    )
    m_ans = run_scoped_aggregation(m_plan, None, repo, "t1", None)
    assert m_ans is not None and "verified candidate" not in m_ans.answer
    assert "without topical candidate verification" in m_ans.answer
    m_detail = [s.detail for s in getattr(m_ans, "steps", []) if s.label == "Candidate documents"][
        0
    ]
    assert "verified candidate" not in m_detail and "direction debit" in m_detail


def test_screen_180_with_budget_3_and_241_candidates_fail_closed() -> None:
    from doktok_core.aggregation.query_executor import JudgeCallBudget
    from doktok_core.aggregation.scoped_plan import screen_and_verify_candidate_docs

    plan = ScopedAggregatePlan(topic_terms=["chairs"], direction="debit")

    def run_180(sql: str, params: Any) -> list[dict[str, Any]]:
        if "ROW_NUMBER() OVER" in sql:
            return []
        return [{"document_id": f"d{i:03d}", "title": "c", "summary": "c"} for i in range(180)]

    m3 = _BatchKeepModel(1.0)
    r3 = screen_and_verify_candidate_docs(plan, run_180, m3, "t1", judge_budget=JudgeCallBudget(3))
    assert r3.truncated is True and m3.calls == 3 and r3.verified_ids == []

    # 241 candidates at default budget 12 exhaust budget on batch 13 -> fail closed.
    def run_241(sql: str, params: Any) -> list[dict[str, Any]]:
        if "ROW_NUMBER() OVER" in sql:
            return []
        return [{"document_id": f"d{i:03d}", "title": "c", "summary": "c"} for i in range(241)]

    m241 = _BatchKeepModel(1.0)
    r241 = screen_and_verify_candidate_docs(
        plan, run_241, m241, "t1", judge_budget=JudgeCallBudget(12)
    )
    assert r241.truncated is True and m241.calls == 12 and r241.candidate_total == 241

    # Above cap (cap=240, 241 rows) fails closed with zero judge calls.
    mcap = _BatchKeepModel(1.0)
    rcap = screen_and_verify_candidate_docs(plan, run_241, mcap, "t1", cap=240)
    assert rcap.truncated is True and mcap.calls == 0


def test_run_scoped_aggregation_statement_timeout_scope_applied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from doktok_core.db_statement_timeout import current_statement_timeout_ms

    docs = InMemoryDocumentRepository()
    docs.add(_doc("d1"))
    repo = InMemoryRecordRepository(document_repo=docs)
    repo.replace_for_document("t1", "d1", [_rec("r1", "d1", 4250, desc="Chair")])
    seen_ms: list[int | None] = []
    orig_agg = repo.aggregate

    def spy_agg(tid: str, intent: Any) -> Any:
        seen_ms.append(current_statement_timeout_ms())
        return orig_agg(tid, intent)

    monkeypatch.setattr(repo, "aggregate", spy_agg)
    plan = ScopedAggregatePlan(topic_terms=["chair"], direction="debit")
    ans = run_scoped_aggregation(
        plan, ["d1"], repo, "t1", FakeDocRepo({"d1": _doc("d1")}), statement_timeout_ms=4321
    )
    assert ans is not None and seen_ms == [4321]
