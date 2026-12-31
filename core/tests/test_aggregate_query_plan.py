from __future__ import annotations

import json
from typing import Any

import pytest
from doktok_contracts.schemas import ChatTurn
from doktok_core.aggregation.query_plan import (
    AggregatePlan,
    build_aggregate_prompt,
    parse_aggregate_plan,
    passes_aggregate_gate,
    plan_document_aggregate,
)
from doktok_core.config import Settings
from pydantic import ValidationError


class _RecordingModel:
    def __init__(self, response: str) -> None:
        self.response = response
        self.prompts: list[str] = []

    def complete(self, prompt: str, think: bool | None = None) -> str:
        self.prompts.append(prompt)
        return self.response


@pytest.mark.parametrize(
    "question",
    [
        "How many passports are registered?",
        "List me all the documents which Viviana appears in",
        "Give me the last (and the first) document Lucian signed",
        "how many passports per person",
        "and how many for Viviana?",
        "Wie viele Führerscheine habe ich?",
        "Liste alle Rechnungen von Rewe",
        "Gib mir den letzten Vertrag",
        "Welches ist das älteste Dokument?",
        "Câte facturi am?",
        "Listează toate contractele",
        "Care este ultimul document încărcat?",
    ],
)
def test_aggregate_gate_accepts_corpus_aggregate_questions(question: str) -> None:
    assert passes_aggregate_gate(question) is True


@pytest.mark.parametrize(
    "question",
    [
        "How many pages are in invoice 123?",
        "When is the first installment due?",
        "What is the last payment amount?",
        "How much did I spend at Rewe?",
        "Wie viel habe ich bei Rewe ausgegeben?",
        "Cât am cheltuit luna trecută?",
        "Wie viele Seiten hat Rechnung 123?",
        "Wann ist die erste Rate fällig?",
        "Câte pagini are factura 123?",
        "When does the contract expire?",
        "What is the first name on invoice 42?",
    ],
)
def test_aggregate_gate_rejects_false_positives(question: str) -> None:
    assert passes_aggregate_gate(question) is False


def test_plan_validation_and_limits() -> None:
    plan = AggregatePlan(is_aggregate=True, operation="extremum")
    assert plan.limit == 50
    assert plan.entity_role == "mention"
    with pytest.raises(ValidationError):
        AggregatePlan(is_aggregate=True, operation="sum")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        AggregatePlan(is_aggregate=True, operation="count", date_from="2024-13-99")
    with pytest.raises(ValidationError):
        AggregatePlan(is_aggregate=True, operation="list", limit=201)
    with pytest.raises(ValidationError):
        AggregatePlan(is_aggregate=True, operation="list", limit=0)


def test_parse_aggregate_plan_json_fences_defaults_and_validation() -> None:
    raw = (
        'Sure! ```json\n{"is_aggregate": true, "operation": "extremum", '
        '"doc_type": "contract", "type_terms": ["Vertrag", "contract", "contract"], '
        '"order": "desc", "time_field": "created_at", "limit": 500, '
        '"semantic_criteria": "  ", "exclude_terms": ["Antrag"]}\n``` done'
    )
    plan = parse_aggregate_plan(raw, question="Give me the last contract I uploaded")
    assert plan is not None
    assert plan.operation == "extremum"
    assert plan.limit == 200  # clamped to maximum page limit
    assert plan.order == "desc" and plan.time_field == "created_at"
    assert plan.semantic_criteria is None
    assert plan.type_terms == ["Vertrag", "contract"]
    assert parse_aggregate_plan("no json here", question="list all invoices") is None
    assert (
        parse_aggregate_plan('{"is_aggregate": false, "operation": "count"}', "how many invoices")
        is None
    )
    assert (
        parse_aggregate_plan('{"is_aggregate": "yes", "operation": "count"}', "how many invoices")
        is None
    )

    default_ext = parse_aggregate_plan(
        '{"is_aggregate": true, "operation": "extremum"}', "Give me the first invoice"
    )
    assert default_ext is not None and default_ext.limit == 1 and default_ext.order == "asc"
    group = parse_aggregate_plan(
        '{"is_aggregate": true, "operation": "group_count", "doc_type": "passport"}',
        "how many passports per person",
    )
    assert group is not None and group.group_by == "person" and group.operation == "group_count"


@pytest.mark.parametrize(
    ("question", "raw"),
    [
        (
            "How many pages are in invoice 123?",
            '{"is_aggregate": true, "operation": "count", "doc_type": "invoice"}',
        ),
        (
            "When is the first installment due?",
            '{"is_aggregate": true, "operation": "extremum", "order": "asc"}',
        ),
        (
            "How much did I spend at Rewe?",
            '{"is_aggregate": true, "operation": "count", "entity": "Rewe"}',
        ),
    ],
)
def test_parse_aggregate_plan_deterministic_false_positive_guard(question: str, raw: str) -> None:
    assert parse_aggregate_plan(raw, question=question) is None


def test_prompt_contains_compact_history_and_language_and_rejections() -> None:
    history = [ChatTurn(role="user", content=f"turn-{i}") for i in range(8)]
    prompt = build_aggregate_prompt("and last year?", history, answer_language="ro")
    for i in range(2, 8):
        assert f"turn-{i}" in prompt
    assert "turn-0" not in prompt and "turn-1" not in prompt
    assert "Romanian" in prompt or "ro" in prompt
    for marker in ("page count", "installment", "money", "semantic_criteria", "created_at"):
        assert marker in prompt


def test_planner_uses_quick_model_only_after_gate_and_resolves_followup() -> None:
    model = _RecordingModel(
        '{"is_aggregate": true, "operation": "count", "doc_type": "passport", '
        '"type_terms": ["Reisepass", "passport", "pașaport"], "entity": "Viviana", '
        '"assumptions": ["Follow-up inherits passport kind"]}'
    )
    history = [
        ChatTurn(role="user", content="How many passports are registered?"),
        ChatTurn(role="assistant", content="There are 5 passports."),
    ]
    plan = plan_document_aggregate(
        "and how many for Viviana?",
        model,
        history=history,
        answer_language="en",
    )
    assert plan is not None
    assert plan.entity == "Viviana" and plan.operation == "count"
    assert len(model.prompts) == 1 and "How many passports are registered?" in model.prompts[0]

    model2 = _RecordingModel("{}")
    assert (
        plan_document_aggregate(
            "How much did I spend at Rewe?",
            model2,
        )
        is None
    )
    assert model2.prompts == []


def test_aggregate_settings_defaults() -> None:
    s = Settings(env="test", _env_file=None)  # type: ignore[call-arg]
    assert s.chat_aggregate_candidate_cap == 400
    assert s.chat_aggregate_judge_batch_size == 20
    assert s.chat_aggregate_judge_max_calls == 12
    data: dict[str, Any] = json.loads('{"is_aggregate": true, "operation": "list"}')
    assert AggregatePlan.model_validate(data).operation == "list"


def test_extremum_passport_planner_populates_semantic_criteria_and_country_excludes() -> None:
    model = _RecordingModel(
        json.dumps(
            {
                "is_aggregate": True,
                "operation": "extremum",
                "doc_type": "passport",
                "type_terms": ["passport", "Reisepass", "pasaport"],
                "entity": "Viviana Cotirlea",
                "semantic_criteria": None,
            }
        )
    )
    plan = plan_document_aggregate("find me the last romanian passport of viviana cotirlea", model)
    # Deterministic-first: planner left semantic_criteria None -> never synthesize it.
    assert plan is not None and plan.semantic_criteria is None
    assert any("arrival card" in e.lower() for e in plan.exclude_terms)
    assert any(
        "german passport" in e.lower() or "deutscher" in e.lower() for e in plan.exclude_terms
    )
    # Planner-supplied non-empty criteria still enriches label and merges country context.
    model2 = _RecordingModel(
        '{"is_aggregate": true, "operation": "extremum", "doc_type": "passport", '
        '"type_terms": ["passport"], "semantic_criteria": "valid biometric passport"}'
    )
    plan2 = plan_document_aggregate(
        "find me the last romanian passport of viviana cotirlea", model2
    )
    assert plan2 is not None and plan2.semantic_criteria is not None
    assert "Romanian passport" in plan2.semantic_criteria
    assert "valid biometric passport" in plan2.semantic_criteria


def test_extremum_generic_document_does_not_force_semantic_criteria() -> None:
    model = _RecordingModel(
        '{"is_aggregate": true, "operation": "extremum", "doc_type": "document", '
        '"type_terms": [], "semantic_criteria": null}'
    )
    plan = plan_document_aggregate("last document uploaded", model)
    assert plan is not None and plan.semantic_criteria is None


def test_aggregate_prompt_guides_honorific_omission_and_stt_normalization() -> None:
    prompt = build_aggregate_prompt(
        "suche mich für die letzte Brief für Herr Keilmann dieser Monat"
    )
    assert "honorific" in prompt.lower() or "Herr Keilmann" in prompt
    assert "Herr" in prompt and "Dr." in prompt
    assert "STT" in prompt or "voice" in prompt.lower()


def test_aggregate_prompt_guides_topic_criteria_and_combined_honorifics() -> None:
    prompt = build_aggregate_prompt("suche mich letzte Brief über Daniel für Herr Dr Keilmann")
    assert "Herr Dr" in prompt
    assert "Prof. Dr." in prompt
    assert "letter about Daniel" in prompt
    assert 'operation="extremum"' in prompt or 'operation="extremum"' in prompt
    assert "assumptions" in prompt
    assert "Herr Dr Keilmann" in prompt


def test_has_valid_count_scope_specific_vs_generic() -> None:
    from doktok_core.aggregation.query_plan import has_valid_count_scope

    for dt in ("document", "documents", "file", "files", "pdf", "PDF", " Dokument "):
        assert not has_valid_count_scope(
            AggregatePlan(is_aggregate=True, operation="count", doc_type=dt)
        )
    for terms in (["files", "pdf"], ["document"], ["documents"]):
        assert not has_valid_count_scope(
            AggregatePlan(is_aggregate=True, operation="count", type_terms=list(terms))
        )
    assert not has_valid_count_scope(AggregatePlan(is_aggregate=True, operation="count"))

    assert has_valid_count_scope(
        AggregatePlan(is_aggregate=True, operation="count", doc_type="invoice")
    )
    assert has_valid_count_scope(
        AggregatePlan(is_aggregate=True, operation="count", type_terms=["files", "Rechnung"])
    )
    assert has_valid_count_scope(
        AggregatePlan(is_aggregate=True, operation="count", entity="Daniel")
    )
    assert has_valid_count_scope(
        AggregatePlan(is_aggregate=True, operation="count", tags=["finanzen"])
    )
    assert has_valid_count_scope(
        AggregatePlan(is_aggregate=True, operation="count", category="Rechnungen")
    )
    assert has_valid_count_scope(
        AggregatePlan(is_aggregate=True, operation="count", date_from="2025-01-01")
    )
    assert has_valid_count_scope(
        AggregatePlan(is_aggregate=True, operation="count", date_to="2025-12-31")
    )


def test_passes_aggregate_gate_with_history_followups_and_false_positives() -> None:
    from doktok_core.aggregation.query_plan import passes_aggregate_gate_with_history

    hist = [
        ChatTurn(role="user", content="How many invoices did I receive in 2024?"),
        ChatTurn(role="assistant", content="Found exactly 12 matching documents."),
    ]
    assert passes_aggregate_gate_with_history("and last year?", hist)
    assert passes_aggregate_gate_with_history("and for Daniel?", hist)
    assert passes_aggregate_gate_with_history("What about last month?", hist)
    # No prior aggregate user turn -> follow-up rejected.
    assert not passes_aggregate_gate_with_history(
        "and last year?", [ChatTurn(role="user", content="Hello there")]
    )
    # Main-spec false-positive patterns always rejected even right after aggregate turn.
    for bad in (
        "how much did I spend",
        "how many pages does this invoice have",
        "when is the last installment due",
    ):
        assert not passes_aggregate_gate_with_history(bad, hist)


class _HistorySpyModel:
    def __init__(self, reply: str) -> None:
        self.reply = reply
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.reply


def test_plan_document_aggregate_ellipsis_uses_history_and_negative_zero_calls() -> None:
    from doktok_core.aggregation.query_plan import plan_document_aggregate

    hist = [
        ChatTurn(role="user", content="How many invoices in 2024?"),
        ChatTurn(role="assistant", content="Found exactly 12."),
    ]
    model = _HistorySpyModel(
        json.dumps(
            {
                "is_aggregate": True,
                "operation": "count",
                "doc_type": "invoice",
                "type_terms": ["invoice"],
                "date_from": "2025-01-01",
                "date_to": "2025-12-31",
            }
        )
    )
    plan = plan_document_aggregate("and last year?", model, history=hist)
    assert plan is not None and plan.doc_type == "invoice"
    assert plan.date_from == "2025-01-01" and plan.date_to == "2025-12-31"
    assert len(model.prompts) == 1 and "How many invoices in 2024?" in model.prompts[0]

    for bad in (
        "how much did I spend",
        "how many pages does this invoice have",
        "when is the last installment due",
    ):
        m = _HistorySpyModel('{"is_aggregate": true}')
        assert plan_document_aggregate(bad, m, history=hist) is None
        assert m.prompts == []
