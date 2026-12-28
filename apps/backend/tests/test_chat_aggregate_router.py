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
    monkeypatch.setattr(chat_mod, "_try_aggregation", lambda q, r, t: None)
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

    def fake_agg(q: str, r: Any, t: str) -> RagAnswer:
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
    monkeypatch.setattr(chat_mod, "passes_aggregate_gate", lambda q: True)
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
    monkeypatch.setattr(chat_mod, "passes_aggregate_gate", lambda q: True)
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
    monkeypatch.setattr(chat_mod, "passes_aggregate_gate", lambda q: True)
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
    monkeypatch.setattr(chat_mod, "passes_aggregate_gate", lambda q: True)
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
    monkeypatch.setattr(chat_mod, "passes_aggregate_gate", lambda q: True)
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
