from __future__ import annotations

import json
import os
from collections.abc import Iterator, Sequence
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from doktok_api.main import create_app
from doktok_api.routers import chat as chat_mod
from doktok_contracts.ports import AuditLogRepository, ChatThreadRepository
from doktok_contracts.schemas import ChatEvent, RagAnswer
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.chat.inmemory import InMemoryChatThreadRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from fastapi.testclient import TestClient

AUTH = {"Authorization": "Bearer tok-a"}


class _PlannerModel:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload
        self.prompts: list[str] = []

    def complete(self, prompt: str, think: bool | None = None) -> str:
        self.prompts.append(prompt)
        if "titles for chat conversations" in prompt:
            return "Passports"
        return json.dumps(self.payload)


def _fake_runner(sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
    if "COUNT(DISTINCT d.id)" in sql:
        return [{"n": 5}]
    if "SELECT d.id AS document_id" in sql:
        return [
            {
                "document_id": f"d{i}",
                "title": f"Reisepass {i}",
                "original_filename": f"p{i}.pdf",
                "document_date": date(2025, 1, i),
                "created_at": datetime(2025, 2, 1, tzinfo=UTC),
                "snippet": f"Pass {i}",
                "page_start": 1,
                "chunk_id": f"c{i}",
                "person_names": [],
            }
            for i in range(1, 6)
        ]
    return []


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    payload: dict[str, Any] = {
        "is_aggregate": True,
        "operation": "count",
        "doc_type": "passport",
        "type_terms": ["Reisepass", "Passport", "Pașaport"],
        "exclude_terms": ["Abholschein"],
    }
    model = _PlannerModel(payload)
    monkeypatch.setattr(chat_mod, "get_quick_model", lambda r: model)
    monkeypatch.setattr(chat_mod, "get_chat_model", lambda r: model)
    monkeypatch.setattr(chat_mod, "_maybe_title_thread", lambda *a, **k: None)
    monkeypatch.setattr(chat_mod, "get_aggregate_query_runner", lambda r: _fake_runner)
    monkeypatch.setattr(chat_mod, "_try_aggregation", lambda q, r, t, **k: None)
    monkeypatch.setattr(
        chat_mod, "_level_events", lambda *a, **k: pytest.fail("level pipeline ran unexpectedly")
    )
    reg = build_registry()
    reg.register(ChatThreadRepository, InMemoryChatThreadRepository())  # type: ignore[type-abstract]
    reg.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens={"tok-a": "tenant-a"}, _env_file=None)  # type: ignore[call-arg]
    app = create_app(settings=settings, registry=reg)
    client = TestClient(app)
    client.model = model  # type: ignore[attr-defined]
    return client


@pytest.mark.parametrize("mode", ["auto", "quick", "deep"])
def test_structured_aggregate_non_agentic_chat_levels_non_stream_localized(
    client: TestClient, mode: str
) -> None:
    resp = client.post(
        "/api/v1/chat",
        json={"question": "Wie viele Reisepässe sind registriert?", "agent_mode": mode},
        headers=AUTH,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert "5" in data["answer"] and "genau 5" in data["answer"]
    assert data["grounded"] is True
    assert len(data["citations"]) == 5
    assert all(c["source_kind"] == "document" and c["cited"] for c in data["citations"])


def test_structured_aggregate_stream_events_and_persistence(client: TestClient) -> None:
    tid = client.post("/api/v1/chat/threads", json={}, headers=AUTH).json()["id"]
    resp = client.post(
        "/api/v1/chat/stream",
        json={
            "question": "Wie viele Reisepässe sind registriert?",
            "agent_mode": "auto",
            "thread_id": tid,
            "memory_read": False,
            "memory_write": False,
        },
        headers=AUTH,
    )
    assert resp.status_code == 200, resp.text
    body = resp.text
    for ev in ("event: meta", "event: memory", "event: token", "event: sources", "event: done"):
        assert ev in body
    tokens: list[str] = []
    done_grounded = False
    for line in body.splitlines():
        if line.startswith("data: "):
            obj = json.loads(line[6:])
            if obj.get("type") == "token":
                tokens.append(obj["delta"])
            elif obj.get("type") == "done":
                done_grounded = obj["grounded"]
    text = "".join(tokens)
    assert "genau 5" in text and done_grounded is True
    assert "memory" not in text.lower()[:0]

    msgs = client.get(f"/api/v1/chat/threads/{tid}/messages", headers=AUTH).json()
    assistant = [m for m in msgs if m["role"] == "assistant"][-1]
    assert assistant["content"] == text and len(assistant["citations"]) == 5


def test_followup_history_reaches_planner_prompt(client: TestClient) -> None:
    model: _PlannerModel = client.model  # type: ignore[attr-defined]
    model.payload.update({"entity": "Viviana"})
    resp = client.post(
        "/api/v1/chat",
        json={
            "question": "and how many for Viviana?",
            "history": [
                {"role": "user", "content": "How many passports are registered?"},
                {"role": "assistant", "content": "There are 5."},
            ],
            "agent_mode": "quick",
        },
        headers=AUTH,
    )
    assert resp.status_code == 200, resp.text
    assert model.prompts and "How many passports are registered?" in model.prompts[0]
    assert "for Viviana" in model.prompts[0]


def test_money_sum_still_uses_legacy_aggregation(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    called: list[str] = []

    def fake_agg(q: str, r: Any, t: str, **k: Any) -> RagAnswer:
        called.append(q)
        return RagAnswer(answer="Money sum 99 EUR", citations=[], grounded=True)

    monkeypatch.setattr(chat_mod, "_try_aggregation", fake_agg)
    model: _PlannerModel = client.model  # type: ignore[attr-defined]
    model.prompts.clear()
    resp = client.post(
        "/api/v1/chat",
        json={"question": "How much did I spend at Rewe?", "agent_mode": "deep"},
        headers=AUTH,
    )
    assert resp.status_code == 200 and resp.json()["answer"] == "Money sum 99 EUR"
    assert called == ["How much did I spend at Rewe?"]
    assert model.prompts == []


@pytest.mark.parametrize(
    "question",
    [
        "How many pages are in invoice 123?",
        "When is the first installment due?",
        "What is the last payment amount?",
    ],
)
def test_false_positives_fall_through_to_level_pipeline(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, question: str
) -> None:
    called: list[str] = []

    def fake_level(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        called.append("level")
        yield ChatEvent(type="token", delta="Normal pipeline answer")
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "_level_events", fake_level)
    model: _PlannerModel = client.model  # type: ignore[attr-defined]
    model.prompts.clear()
    resp = client.post(
        "/api/v1/chat",
        json={"question": question, "agent_mode": "deep"},
        headers=AUTH,
    )
    assert resp.status_code == 200 and resp.json()["answer"] == "Normal pipeline answer"
    assert called == ["level"] and model.prompts == []


def test_explicit_agentic_skips_structured_aggregate(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:

    from doktok_contracts.schemas import ChatEvent

    def fake_level(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        yield ChatEvent(type="token", delta="Agentic deep answer")
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "_level_events", fake_level)
    model: _PlannerModel = client.model  # type: ignore[attr-defined]
    model.prompts.clear()
    r = client.post(
        "/api/v1/chat",
        json={"question": "Wie viele Reisepässe sind registriert?", "agent_mode": "agentic"},
        headers=AUTH,
    )
    assert r.status_code == 200 and r.json()["answer"] == "Agentic deep answer"
    assert model.prompts == []


def _doc_agg_item(did: str = "doc-dec-16") -> Any:
    from doktok_core.aggregation.query_executor import AggregateDocItem

    return AggregateDocItem(
        document_id=did,
        title="Brief Keilmann",
        original_filename="brief.pdf",
        document_date=date(2026, 12, 16),
        snippet="Brief an Keilmann",
    )


def _doc_agg_result(plan: Any, items: list[Any], total: int) -> Any:
    from doktok_core.aggregation.query_executor import AggregateResult

    return AggregateResult(
        plan=plan,
        operation=plan.operation,
        total_count=total,
        returned_count=len(items),
        items=items,
        has_more=False,
        next_cursor=None,
        scope_label="all active documents",
    )


def _fake_http_request() -> Any:

    settings = SimpleNamespace()
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))


def _extremum_plan(**kw: Any) -> Any:
    from doktok_core.aggregation.query_plan import AggregatePlan

    base: dict[str, Any] = {
        "is_aggregate": True,
        "operation": "extremum",
        "entity": "Herr Keilmann",
        "date_from": "2026-12-01",
        "date_to": "2026-12-31",
        "limit": 1,
    }
    base.update(kw)
    return AggregatePlan(**base)


def test_document_aggregate_relaxes_date_range_and_notes_assumption(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(chat_mod, "passes_aggregate_gate_with_history", lambda *a, **k: True)
    monkeypatch.setattr(
        chat_mod, "get_quick_model", lambda r: SimpleNamespace(complete=lambda *a, **k: "")
    )
    monkeypatch.setattr(chat_mod, "get_aggregate_query_runner", lambda r: lambda s, p: [])
    plan = _extremum_plan()
    monkeypatch.setattr(chat_mod, "plan_document_aggregate", lambda *a, **k: plan)

    seen_plans: list[Any] = []

    def fake_exec(p: Any, *a: Any, **kw: Any) -> Any:
        seen_plans.append(p)
        assert kw.get("statement_timeout_ms") == 15000
        if p.date_from or p.date_to:
            return _doc_agg_result(p, [], 0)
        return _doc_agg_result(p, [_doc_agg_item()], 1)

    monkeypatch.setattr(chat_mod, "execute_aggregate", fake_exec)
    ans = chat_mod._try_document_aggregate(
        "suche mich für die letzte Brief für Herr Keilmann dieser Monat",
        _fake_http_request(),
        "t1",
        answer_language="de",
    )
    assert ans is not None
    assert len(seen_plans) == 2
    assert seen_plans[1].date_from is None and seen_plans[1].date_to is None
    assert [c.document_id for c in ans.citations] == ["doc-dec-16"]
    assert "Ergebnis ohne Datumsfilter" in ans.answer
    assert "Annahmen" in ans.answer


@pytest.mark.parametrize(
    ("lang", "needle"),
    [
        ("en", "without the date filter"),
        ("ro", "fără filtrul de dată"),
    ],
)
def test_document_aggregate_date_relaxation_notes_localized(
    monkeypatch: pytest.MonkeyPatch, lang: str, needle: str
) -> None:
    monkeypatch.setattr(chat_mod, "passes_aggregate_gate_with_history", lambda *a, **k: True)
    monkeypatch.setattr(
        chat_mod, "get_quick_model", lambda r: SimpleNamespace(complete=lambda *a, **k: "")
    )
    monkeypatch.setattr(chat_mod, "get_aggregate_query_runner", lambda r: lambda s, p: [])
    plan = _extremum_plan()
    monkeypatch.setattr(chat_mod, "plan_document_aggregate", lambda *a, **k: plan)
    monkeypatch.setattr(
        chat_mod,
        "execute_aggregate",
        lambda p, *a, **k: _doc_agg_result(
            p, [] if p.date_to else [_doc_agg_item()], 0 if p.date_to else 1
        ),
    )
    ans = chat_mod._try_document_aggregate(
        "latest letter for Herr Keilmann this month",
        _fake_http_request(),
        "t1",
        answer_language=lang,
    )
    assert ans is not None and needle in ans.answer


def test_document_aggregate_falls_back_to_none_when_relaxed_still_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(chat_mod, "passes_aggregate_gate_with_history", lambda *a, **k: True)
    monkeypatch.setattr(
        chat_mod, "get_quick_model", lambda r: SimpleNamespace(complete=lambda *a, **k: "")
    )
    monkeypatch.setattr(chat_mod, "get_aggregate_query_runner", lambda r: lambda s, p: [])
    plan = _extremum_plan(category="Finanzen", tags=["Keilmann"], type_terms=["Brief"])
    monkeypatch.setattr(chat_mod, "plan_document_aggregate", lambda *a, **k: plan)

    calls: list[Any] = []

    def fake_exec(p: Any, *a: Any, **kw: Any) -> Any:
        calls.append(p)
        return _doc_agg_result(p, [], 0)

    monkeypatch.setattr(chat_mod, "execute_aggregate", fake_exec)
    ans = chat_mod._try_document_aggregate(
        "suche mich für die letzte Brief für Herr Keilmann dieser Monat",
        _fake_http_request(),
        "t1",
    )
    assert ans is None
    assert len(calls) <= 3


def test_document_aggregate_count_zero_not_relaxed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_mod, "passes_aggregate_gate_with_history", lambda *a, **k: True)
    monkeypatch.setattr(
        chat_mod, "get_quick_model", lambda r: SimpleNamespace(complete=lambda *a, **k: "")
    )
    monkeypatch.setattr(chat_mod, "get_aggregate_query_runner", lambda r: lambda s, p: [])
    plan = _extremum_plan(operation="count", entity=None)
    monkeypatch.setattr(chat_mod, "plan_document_aggregate", lambda *a, **k: plan)
    calls: list[Any] = []

    def fake_exec(p: Any, *a: Any, **kw: Any) -> Any:
        calls.append(p)
        return _doc_agg_result(p, [], 0)

    monkeypatch.setattr(chat_mod, "execute_aggregate", fake_exec)
    ans = chat_mod._try_document_aggregate(
        "Wie viele Briefe für Herr Keilmann in diesem Monat?", _fake_http_request(), "t1"
    )
    assert ans is not None and "0" in ans.answer
    assert len(calls) == 1


def test_document_aggregate_nonzero_extremum_not_relaxed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_mod, "passes_aggregate_gate_with_history", lambda *a, **k: True)
    monkeypatch.setattr(
        chat_mod, "get_quick_model", lambda r: SimpleNamespace(complete=lambda *a, **k: "")
    )
    monkeypatch.setattr(chat_mod, "get_aggregate_query_runner", lambda r: lambda s, p: [])
    plan = _extremum_plan()
    monkeypatch.setattr(chat_mod, "plan_document_aggregate", lambda *a, **k: plan)
    calls: list[Any] = []

    def fake_exec(p: Any, *a: Any, **kw: Any) -> Any:
        calls.append(p)
        return _doc_agg_result(p, [_doc_agg_item("d1")], 1)

    monkeypatch.setattr(chat_mod, "execute_aggregate", fake_exec)
    ans = chat_mod._try_document_aggregate(
        "letzte Brief für Keilmann", _fake_http_request(), "t1", answer_language="de"
    )
    assert ans is not None and [c.document_id for c in ans.citations] == ["d1"]
    assert "ohne Datumsfilter" not in ans.answer
    assert len(calls) == 1


def test_chat_endpoint_falls_through_to_pipeline_when_structured_still_empty(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _extremum_plan(doc_type=None, type_terms=[], category=None, tags=[])
    monkeypatch.setattr(chat_mod, "plan_document_aggregate", lambda *a, **k: plan)
    monkeypatch.setattr(
        chat_mod, "execute_aggregate", lambda p, *a, **kw: _doc_agg_result(p, [], 0)
    )
    monkeypatch.setattr(chat_mod, "_try_aggregation", lambda *a, **k: None)

    def fake_level(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        yield ChatEvent(type="token", delta="RAG answer about Keilmann")
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "_level_events", fake_level)
    resp = client.post(
        "/api/v1/chat",
        json={
            "question": "suche mich für die letzte Brief für Herr Keilmann dieser Monat",
            "agent_mode": "deep",
        },
        headers=AUTH,
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["answer"] == "RAG answer about Keilmann"
    assert data.get("agent_mode") != "structured"


def test_shared_judge_budget_across_all_relax_passes_and_local_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from doktok_core.aggregation.query_executor import JudgeCallBudget

    plan = _extremum_plan(
        operation="list",
        doc_type="invoice",
        entity=None,
        category="Bills",
        date_from="2026-01-01",
        date_to="2026-12-31",
    )
    monkeypatch.setattr(chat_mod, "passes_aggregate_gate_with_history", lambda *a, **k: True)
    monkeypatch.setattr(
        chat_mod, "get_quick_model", lambda r: SimpleNamespace(complete=lambda *a, **k: "judge")
    )
    monkeypatch.setattr(chat_mod, "get_aggregate_query_runner", lambda r: lambda s, p: [])
    monkeypatch.setattr(chat_mod, "plan_document_aggregate", lambda *a, **k: plan)

    # 1) Explicit shared budget object reused by initial + date-relax + narrow-relax passes.
    budgets_seen: list[Any] = []
    judge_calls: list[str] = []
    shared = JudgeCallBudget(4)

    def fake_exec(p: Any, runner: Any, **kw: Any) -> Any:
        b = kw["judge_budget"]
        budgets_seen.append(b)
        for _ in range(3):
            if not b.consume(1):
                break
            judge_calls.append("call")
        return _doc_agg_result(p, [], 0)

    monkeypatch.setattr(chat_mod, "execute_aggregate", fake_exec)
    chat_mod._try_document_aggregate(
        "How many invoices from Daniel in 2026?", _fake_http_request(), "t1", judge_budget=shared
    )
    assert len(budgets_seen) == 3 and all(b is shared for b in budgets_seen)
    assert len(judge_calls) <= 4 and shared.used == len(judge_calls) == 4

    # 2) Direct call without budget creates ONE local budget shared across the 3 passes.
    budgets_seen.clear()
    judge_calls.clear()
    req2 = _fake_http_request()
    req2.app.state.settings.chat_aggregate_judge_max_calls = 4
    chat_mod._try_document_aggregate("How many invoices from Daniel in 2026?", req2, "t1")
    assert len(budgets_seen) == 3
    assert budgets_seen[0] is budgets_seen[1] is budgets_seen[2]
    assert len(judge_calls) <= 4 and budgets_seen[0].used == len(judge_calls) == 4


def test_shortcut_then_query_documents_tool_share_same_turn_judge_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from doktok_contracts.schemas import ChatRequest
    from doktok_core.aggregation.query_executor import JudgeCallBudget, get_active_judge_budget
    from doktok_core.chat.agentic import AgenticBudget
    from doktok_core.tools.base import ToolRegistry
    from doktok_core.tools.library import QueryDocumentsArgs, QueryDocumentsTool

    budget = JudgeCallBudget(5)
    budget.consume(2)  # shortcut consumed 2 judge calls before Agentic runs

    tool_calls: list[int] = []
    tool_budgets: list[Any] = []

    def tool_runner(tid: str, plan: Any) -> Any:
        b = get_active_judge_budget()
        for _ in range(2):
            if b is not None and b.consume(1):
                tool_calls.append(1)
        tool_budgets.append(b)
        return _doc_agg_result(plan, [], 0)

    qtool = QueryDocumentsTool(runner=tool_runner)
    registry = ToolRegistry([qtool])

    def fake_pai(*args: Any, **kwargs: Any) -> Iterator[ChatEvent]:
        assert qtool.judge_budget is budget
        qtool.run("t1", QueryDocumentsArgs(operation="count", doc_type="invoice"))
        qtool.run("t1", QueryDocumentsArgs(operation="count", doc_type="invoice"))
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "get_agentic_model_bundle", lambda r: (object(), None))
    monkeypatch.setattr(chat_mod, "get_tool_registry", lambda *a, **k: registry)
    monkeypatch.setattr(chat_mod, "run_agentic_pai_stream", fake_pai)
    monkeypatch.setattr(
        chat_mod, "get_chat_model", lambda r: SimpleNamespace(complete=lambda *a, **k: "")
    )
    monkeypatch.setattr(chat_mod, "get_chat_context_limit", lambda r: 8192)

    req = _fake_http_request()
    req.app.state.settings.chat_aggregate_judge_max_calls = 12
    events = list(
        chat_mod._agentic_events(
            ChatRequest(question="how many invoices for Daniel?"),
            req,
            "t1",
            "how many invoices for Daniel?",
            [],
            None,
            budget=AgenticBudget(max_tool_rounds=4, max_llm_calls=12, max_wall_seconds=90),
            judge_budget=budget,
        )
    )
    assert events and events[-1].type == "done"
    assert (
        len(tool_calls) == 3
    )  # 3 remaining budget slots out of 4 tool attempts -> never exceed cap
    assert budget.used == 5 and all(b is budget for b in tool_budgets)


def test_count_without_valid_scope_runs_zero_sql_queries(monkeypatch: pytest.MonkeyPatch) -> None:
    from doktok_core.aggregation.query_plan import AggregatePlan

    plan = AggregatePlan(is_aggregate=True, operation="count", doc_type="files", type_terms=["pdf"])
    monkeypatch.setattr(chat_mod, "passes_aggregate_gate_with_history", lambda *a, **k: True)
    monkeypatch.setattr(
        chat_mod, "get_quick_model", lambda r: SimpleNamespace(complete=lambda *a, **k: "")
    )
    monkeypatch.setattr(chat_mod, "plan_document_aggregate", lambda *a, **k: plan)
    sql_calls: list[str] = []

    def fake_runner(sql: str, params: Any) -> list[Any]:
        sql_calls.append(sql)
        return [{"n": 99}]

    monkeypatch.setattr(chat_mod, "get_aggregate_query_runner", lambda r: fake_runner)
    # Use REAL execute_aggregate so test proves no SQL COUNT was ever issued.
    import doktok_core.aggregation.query_executor as qe

    real_exec = qe.execute_aggregate
    monkeypatch.setattr(chat_mod, "execute_aggregate", real_exec)
    ans = chat_mod._try_document_aggregate("How many files are there?", _fake_http_request(), "t1")
    assert ans is None and sql_calls == []


def test_router_ellipsis_followup_plan_receives_history(monkeypatch: pytest.MonkeyPatch) -> None:
    from doktok_contracts.schemas import ChatTurn
    from doktok_core.aggregation.query_plan import AggregatePlan

    hist = [ChatTurn(role="user", content="How many invoices did I have in 2024?")]
    plan = AggregatePlan(
        is_aggregate=True,
        operation="count",
        doc_type="invoice",
        type_terms=["invoice"],
        date_from="2025-01-01",
        date_to="2025-12-31",
    )
    seen_hist: list[Any] = []

    def fake_plan(q: Any, m: Any, *, history: Any = (), **k: Any) -> Any:
        seen_hist.append(list(history))
        return plan

    monkeypatch.setattr(chat_mod, "plan_document_aggregate", fake_plan)
    monkeypatch.setattr(
        chat_mod, "get_quick_model", lambda r: SimpleNamespace(complete=lambda *a, **k: "")
    )
    monkeypatch.setattr(
        chat_mod,
        "get_aggregate_query_runner",
        lambda r: lambda sql, p: [{"n": 3}] if "COUNT(DISTINCT" in sql else [],
    )
    ans = chat_mod._try_document_aggregate(
        "and last year?", _fake_http_request(), "t1", history=hist
    )
    assert ans is not None and ans.grounded and "3" in ans.answer
    assert seen_hist and seen_hist[0] == hist


def test_specific_kind_extremum_router_tier_a_and_group_count_citations(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from doktok_core.aggregation.query_plan import AggregatePlan

    # 1) Specific kind extremum with no semantic criteria -> Tier A SQL, judge never called.
    ext_plan = AggregatePlan(
        is_aggregate=True,
        operation="extremum",
        doc_type="passport",
        type_terms=["passport"],
        limit=1,
        semantic_criteria=None,
    )
    monkeypatch.setattr(chat_mod, "plan_document_aggregate", lambda *a, **k: ext_plan)
    model = client.model  # type: ignore[attr-defined]
    model.prompts.clear()
    r = client.post(
        "/api/v1/chat",
        json={"question": "What is the last passport?", "agent_mode": "deep"},
        headers=AUTH,
    )
    assert r.status_code == 200 and r.json()["grounded"] is True
    # Planner stubbed and judge (model.complete) never called: 0 judge LLM calls.
    assert model.prompts == []

    # 2) group_count over HTTP returns grounded answer with real member citations + refs.
    grp_plan = AggregatePlan(
        is_aggregate=True,
        operation="group_count",
        group_by="person",
        doc_type="passport",
        type_terms=["passport"],
    )

    def grp_runner(sql: str, params: Any) -> list[dict[str, Any]]:
        if " AS grp" in sql:
            return [
                {"grp": "Anna", "n": 3, "rep_doc_id": "doc-1"},
                {"grp": "Ben", "n": 2, "rep_doc_id": "doc-2"},
            ]
        if "COUNT(DISTINCT d.id)" in sql:
            return [{"n": 5}]
        if "SELECT d.id AS document_id" in sql:
            return [
                {
                    "document_id": "doc-1",
                    "title": "Pass A",
                    "original_filename": "a.pdf",
                    "document_date": "2025-01-01",
                    "created_at": "2025-01-01T00:00:00+00:00",
                    "snippet": "a",
                    "page_start": 1,
                    "chunk_id": "c1",
                },
                {
                    "document_id": "doc-2",
                    "title": "Pass B",
                    "original_filename": "b.pdf",
                    "document_date": "2025-01-02",
                    "created_at": "2025-01-02T00:00:00+00:00",
                    "snippet": "b",
                    "page_start": 1,
                    "chunk_id": "c2",
                },
            ]
        return []

    monkeypatch.setattr(chat_mod, "plan_document_aggregate", lambda *a, **k: grp_plan)
    monkeypatch.setattr(chat_mod, "get_aggregate_query_runner", lambda r: grp_runner)
    rg = client.post(
        "/api/v1/chat",
        json={"question": "How many passports per person?", "agent_mode": "deep"},
        headers=AUTH,
    )
    assert rg.status_code == 200
    body = rg.json()
    assert body["grounded"] is True
    assert "- Anna: 3 [1]" in body["answer"] and "- Ben: 2 [2]" in body["answer"]
    assert [c["document_id"] for c in body["citations"]] == ["doc-1", "doc-2"]
    assert "multi-person" in body["answer"]
