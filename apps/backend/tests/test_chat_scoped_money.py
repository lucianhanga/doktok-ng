from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Any

import pytest
from doktok_api.main import create_app
from doktok_api.routers import chat as chat_mod
from doktok_contracts.ports import (
    ChatModelProvider,
    ChatThreadRepository,
    DocumentRepository,
    RagAnswerer,
    RecordRepository,
)
from doktok_contracts.schemas import (
    ChatEvent,
    Document,
    DocumentStatus,
    ExtractedRecord,
    RagAnswer,
)
from doktok_core.aggregation.inmemory import InMemoryRecordRepository
from doktok_core.chat.inmemory import InMemoryChatThreadRepository
from doktok_core.config import Settings
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.registry import build_registry
from fastapi.testclient import TestClient

AUTH = {"Authorization": "Bearer tok-a"}
QUESTION = "how much did I pay for the chairs I bought in December there should be two invoices"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _doc(doc_id: str, status: DocumentStatus = DocumentStatus.ACTIVE) -> Document:
    return Document(
        id=doc_id,
        tenant_id="tenant-a",
        sha256=(doc_id + "a" * 64)[:64],
        original_filename=f"{doc_id}.pdf",
        title=f"Hoefner {doc_id}",
        status=status,
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
    )


def _rec(rid: str, doc_id: str, minor: int, day: int, desc: str) -> ExtractedRecord:
    return ExtractedRecord(
        id=rid,
        tenant_id="tenant-a",
        document_id=doc_id,
        raw_text=f"2026-12-{day:02d} {desc} {minor / 100:.2f} EUR",
        occurred_on=date(2026, 12, day),
        amount_minor=minor,
        currency="EUR",
        direction="debit",
        merchant_normalized="hoefner",
        description=desc,
    )


class _ChairModel:
    def __init__(self, plan_payload: dict[str, Any]) -> None:
        self.plan_payload = plan_payload

    def complete(self, prompt: str) -> str:
        if "keep" in prompt and "candidate" in prompt.lower() and "document_id" in prompt:
            return json.dumps({"keep": ["chair-1", "chair-2", "hallucinated"]})
        return json.dumps(self.plan_payload)


class _RagSpy:
    def __init__(self) -> None:
        self.called = False

    def answer_thread(self, *a: Any, **k: Any) -> RagAnswer:
        self.called = True
        return RagAnswer(answer="RAG fallback", citations=[], grounded=True)


def _build_client(
    monkeypatch: pytest.MonkeyPatch,
    plan_payload: dict[str, Any],
    *,
    candidate_ids: list[str],
) -> tuple[TestClient, InMemoryRecordRepository, _RagSpy]:
    plan_json = json.dumps(plan_payload)

    class Model:
        def complete(self, prompt: str) -> str:
            if "keep" in prompt and "candidate" in prompt.lower():
                return json.dumps({"keep": candidate_ids + ["hallucinated"]})
            return plan_json

    doc_repo = InMemoryDocumentRepository()
    for doc_id in ("chair-1", "chair-2"):
        doc_repo.add(_doc(doc_id))
    doc_repo.add(_doc("chair-dup", DocumentStatus.DUPLICATE))
    doc_repo.add(_doc("car-doc"))

    rec_repo = InMemoryRecordRepository(document_repo=doc_repo)
    rec_repo.replace_for_document(
        "tenant-a",
        "chair-1",
        [_rec("r1", "chair-1", 18000, 5, "Lederstuhl"), _rec("r2", "chair-1", 12900, 6, "Stuhl")],
    )
    rec_repo.replace_for_document(
        "tenant-a", "chair-2", [_rec("r3", "chair-2", 1000, 8, "Stuhl cover")]
    )
    rec_repo.replace_for_document(
        "tenant-a", "car-doc", [_rec("r-car", "car-doc", 35_314_369_001_00, 9, "Car")]
    )
    rec_repo.replace_for_document(
        "tenant-a", "chair-dup", [_rec("r-dup", "chair-dup", 88800, 7, "Stuhl duplicate")]
    )

    def fake_scoped_runner(request: Any, timeout_ms: int = 15000) -> Any:
        def _run(sql: str, params: Any) -> list[dict[str, Any]]:
            if "FROM documents d" in sql:
                return [
                    {"document_id": cid, "title": f"Hoefner {cid}", "summary": "chairs"}
                    for cid in candidate_ids
                    if cid in {"chair-1", "chair-2"}
                ]
            if "ROW_NUMBER() OVER" in sql:
                return []
            raise AssertionError(f"unexpected SQL: {sql}")

        return _run

    monkeypatch.setattr(chat_mod, "_scoped_sql_runner", fake_scoped_runner)

    rag = _RagSpy()
    registry = build_registry()
    registry.register(RagAnswerer, rag)
    registry.register(ChatModelProvider, Model())  # type: ignore[type-abstract]
    registry.register(RecordRepository, rec_repo)  # type: ignore[type-abstract]
    registry.register(DocumentRepository, doc_repo)  # type: ignore[type-abstract]
    registry.register(ChatThreadRepository, InMemoryChatThreadRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens={"tok-a": "tenant-a"}, _env_file=None)  # type: ignore[call-arg]
    monkeypatch.setattr(chat_mod, "_maybe_title_thread", lambda *a, **k: None)
    return TestClient(create_app(settings=settings, registry=registry)), rec_repo, rag


def _chair_plan() -> dict[str, Any]:
    return {
        "is_money_aggregate": True,
        "measure": "sum",
        "direction": "debit",
        "merchant": None,
        "currency": "EUR",
        "date_from": "2026-12-01",
        "date_to": "2026-12-31",
        "time_basis": "payment_date",
        "topic_terms": ["chairs", "chair", "Stuhl", "Stühle", "Lederstuhl"],
        "match_scope": "record",
        "expected_document_count": 2,
        "unmapped_terms": [],
        "assumptions": ["Assumed December 2026"],
    }


def test_prod_chair_question_scoped_sum_and_citations(monkeypatch: pytest.MonkeyPatch) -> None:
    client, _, rag = _build_client(monkeypatch, _chair_plan(), candidate_ids=["chair-1", "chair-2"])
    resp = client.post(
        "/api/v1/chat", json={"question": QUESTION, "agent_mode": "deep"}, headers=AUTH
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    # chair-1 has 180+129 = 309.00 EUR + chair-2 10.00 EUR = 319.00 EUR.
    assert "319.00 EUR" in body["answer"]
    assert "353,143,690,010.00" not in body["answer"] and "353143690010" not in body["answer"]
    assert "88.00 EUR" not in body["answer"].split("Notes:")[0]
    assert {c["document_id"] for c in body["citations"]} == {"chair-1", "chair-2"}
    assert all(c["cited"] and c["source_kind"] == "transaction" for c in body["citations"])
    assert body.get("agent_mode") != "agentic"


def test_prod_chair_question_empty_candidates_falls_back_to_rag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, _, _ = _build_client(monkeypatch, _chair_plan(), candidate_ids=[])
    called: list[str] = []

    def fake_level(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        called.append("level")
        yield ChatEvent(type="token", delta="RAG pipeline fallback answer")
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "_level_events", fake_level)
    resp = client.post(
        "/api/v1/chat", json={"question": QUESTION, "agent_mode": "deep"}, headers=AUTH
    )
    assert resp.status_code == 200
    assert resp.json()["answer"] == "RAG pipeline fallback answer"
    assert called == ["level"]


def test_global_debit_only_plan_refused_never_sums(monkeypatch: pytest.MonkeyPatch) -> None:
    plan = _chair_plan()
    plan.update({"topic_terms": [], "date_from": None, "date_to": None, "merchant": None})
    client, repo, _ = _build_client(monkeypatch, plan, candidate_ids=["chair-1", "chair-2"])

    called: list[str] = []

    def fake_agg(tenant_id: str, intent: Any) -> Any:
        called.append(tenant_id)
        raise AssertionError("unguarded aggregate must not run")

    monkeypatch.setattr(repo, "aggregate", fake_agg)

    def fake_level(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        yield ChatEvent(type="token", delta="Safe RAG fallback")
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "_level_events", fake_level)
    resp = client.post(
        "/api/v1/chat", json={"question": QUESTION, "agent_mode": "deep"}, headers=AUTH
    )
    assert resp.status_code == 200 and resp.json()["answer"] == "Safe RAG fallback"
    assert called == []


def test_api_null_direction_spend_defaults_debit_and_neutral_rejected_zero_aggregate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Spend with planner direction null -> debit default -> only debit rows summed.
    plan_spend = _chair_plan()
    plan_spend["direction"] = None
    client, _repo, rag = _build_client(
        monkeypatch, plan_spend, candidate_ids=["chair-1", "chair-2"]
    )
    r = client.post(
        "/api/v1/chat",
        json={"question": QUESTION, "agent_mode": "deep"},
        headers=AUTH,
    )
    assert r.status_code == 200
    assert "319.00 EUR" in r.json()["answer"] and "Total spend (debit)" in r.json()["answer"]

    # Neutral direction with merchant scope and zero topic -> scope gate rejects before SQL sum.
    plan_neutral = {
        "is_money_aggregate": True,
        "measure": "sum",
        "direction": None,
        "merchant": "Hoefner",
        "topic_terms": [],
        "currency": "EUR",
    }
    client2, rec_repo2, _rag2 = _build_client(monkeypatch, plan_neutral, candidate_ids=[])
    agg_calls: list[Any] = []
    orig_aggregate = rec_repo2.aggregate

    def counting_aggregate(tid: str, intent: Any) -> Any:
        agg_calls.append(intent)
        return orig_aggregate(tid, intent)

    monkeypatch.setattr(rec_repo2, "aggregate", counting_aggregate)
    level_called: list[str] = []

    def _fake_level(*a: Any, **k: Any) -> Iterator[ChatEvent]:
        level_called.append("level")
        yield ChatEvent(type="token", delta="Safe RAG fallback")
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "_level_events", _fake_level)
    r2 = client2.post(
        "/api/v1/chat",
        json={"question": "what is the total amount for Hoefner?", "agent_mode": "deep"},
        headers=AUTH,
    )
    assert r2.status_code == 200 and agg_calls == []
    assert r2.json()["answer"] == "Safe RAG fallback" and level_called == ["level"]


def test_try_aggregation_budget_exhaustion_fails_closed_without_sum(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from doktok_core.aggregation.query_executor import JudgeCallBudget
    from doktok_core.aggregation.scoped_plan import ScopedAggregatePlan

    plan = ScopedAggregatePlan(topic_terms=["chairs"], direction="debit")
    monkeypatch.setattr(chat_mod, "plan_scoped_aggregate", lambda *a, **k: plan)
    monkeypatch.setattr(chat_mod, "get_chat_model", lambda r: object())

    def fake_scoped(request: Any, timeout_ms: int = 15000) -> Any:
        def _run(sql: str, params: Any) -> list[Any]:
            if "ROW_NUMBER() OVER" in sql:
                return []
            return [{"document_id": f"d{i}", "title": "c", "summary": "c"} for i in range(180)]

        return _run

    monkeypatch.setattr(chat_mod, "_scoped_sql_runner", fake_scoped)
    judge_model = SimpleNamespace(complete=lambda prompt: '{"keep": []}')
    monkeypatch.setattr(chat_mod, "get_chat_model", lambda r: judge_model)
    agg_calls: list[Any] = []
    monkeypatch.setattr(
        chat_mod,
        "get_record_repository",
        lambda r: SimpleNamespace(aggregate=lambda *a: agg_calls.append(1)),
    )
    req = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                settings=SimpleNamespace(
                    chat_aggregate_statement_timeout_ms=500, chat_aggregate_judge_max_calls=3
                )
            )
        ),
        state=SimpleNamespace(),
    )
    req_any: Any = req
    ans = chat_mod._try_aggregation(
        "how much did I pay for chairs?", req_any, "tenant-a", judge_budget=JudgeCallBudget(3)
    )
    assert ans is None and agg_calls == []


def test_real_pg_money_statement_timeout_cancels_and_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import time
    from types import SimpleNamespace

    import psycopg.errors
    from doktok_core.aggregation.scoped_plan import ScopedAggregatePlan, run_scoped_aggregation
    from doktok_storage_postgres import Database

    dsn = os.environ.get("DOKTOK_TEST_DATABASE_URL") or ""
    if not dsn:
        pytest.skip("DOKTOK_TEST_DATABASE_URL not set")
    assert ":55439/" in dsn

    db = Database(dsn, min_size=1, max_size=2)
    try:
        monkeypatch.setattr("doktok_api.dependencies._get_database", lambda r: db)
        # 1) Real SQL runner with tiny timeout cancels pg_sleep(2) quickly.
        req_any: Any = object()
        runner = chat_mod._scoped_sql_runner(req_any, timeout_ms=50)
        t0 = time.monotonic()
        with pytest.raises(psycopg.errors.QueryCanceled):
            runner("SELECT pg_sleep(2) AS s", ())
        assert time.monotonic() - t0 < 2.0

        # 2) run_scoped_aggregation wraps repo.aggregate in statement_timeout_scope.
        class _SleepRepo:
            def set_document_repository(self, doc_repo: Any) -> None:
                pass

            def aggregate(self, tenant_id: str, intent: Any) -> Any:
                with db.connection() as conn:
                    return conn.execute("SELECT pg_sleep(2)").fetchall()

        plan = ScopedAggregatePlan(merchant="Orange", direction="debit")
        t1 = time.monotonic()
        with pytest.raises(psycopg.errors.QueryCanceled):
            run_scoped_aggregation(
                plan, None, _SleepRepo(), "tenant-a", None, statement_timeout_ms=50
            )
        assert time.monotonic() - t1 < 2.0

        # 3) Full _try_aggregation catches timeout and returns None (fallback, no partial sum).
        monkeypatch.setattr(chat_mod, "plan_scoped_aggregate", lambda *a, **k: plan)
        monkeypatch.setattr(
            chat_mod, "get_chat_model", lambda r: SimpleNamespace(complete=lambda p: "{}")
        )
        monkeypatch.setattr(chat_mod, "get_record_repository", lambda r: _SleepRepo())
        monkeypatch.setattr(chat_mod, "get_document_repository", lambda r: None)
        req = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(
                    settings=SimpleNamespace(
                        chat_aggregate_statement_timeout_ms=50, chat_aggregate_judge_max_calls=12
                    )
                )
            ),
            state=SimpleNamespace(),
        )
        req_any2: Any = req
        assert (
            chat_mod._try_aggregation("how much did I spend at Orange?", req_any2, "tenant-a")
            is None
        )
    finally:
        db.close()
