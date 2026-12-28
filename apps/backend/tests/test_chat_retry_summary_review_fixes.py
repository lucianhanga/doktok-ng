"""Regression tests for #1215 retry targeting, exclusion scope and summary reset."""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any, cast

import psycopg
import pytest
from doktok_api.main import create_app
from doktok_api.routers import chat as chat_mod
from doktok_contracts.ports import AuditLogRepository, ChatModelProvider, ChatThreadRepository
from doktok_contracts.schemas import ChatEvent, ChatTurn, Citation
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.chat.inmemory import InMemoryChatThreadRepository
from doktok_core.chat.summary import prepare_context
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_storage_postgres import Database, PostgresChatThreadRepository, migrate
from fastapi.testclient import TestClient

AUTH = {"Authorization": "Bearer tok-a"}


class _FakeChat:
    def complete(self, prompt: str) -> str:
        return "FOLDED SUMMARY"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _make_client(
    monkeypatch: pytest.MonkeyPatch, threads: Any
) -> tuple[TestClient, list[dict[str, Any]]]:
    reg = build_registry()
    reg.register(ChatThreadRepository, threads)
    reg.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        tenant_tokens={"tok-a": "tenant-a"},
        _env_file=None,  # type: ignore[call-arg]
    )
    client = TestClient(create_app(settings=settings, registry=reg))
    captured: list[dict[str, Any]] = []

    def fake_level_events(level: str, *args: Any, **kwargs: Any) -> Iterator[ChatEvent]:
        captured.append(
            {
                "level": level,
                "question": args[3],
                "history": args[4],
                "exclude_document_ids": list(kwargs.get("exclude_document_ids") or ()),
                "feedback_notes": list(kwargs.get("feedback_notes") or ()),
            }
        )
        yield ChatEvent(type="token", delta=f"fresh answer to {args[3]}")
        yield ChatEvent(
            type="sources",
            citations=[Citation(index=1, document_id="doc-new", chunk_id="c-new", snippet="s")],
        )
        yield ChatEvent(type="done", grounded=True)

    monkeypatch.setattr(chat_mod, "_level_events", fake_level_events)
    monkeypatch.setattr(chat_mod, "get_chat_model", lambda r: _FakeChat())
    monkeypatch.setattr(chat_mod, "get_quick_model", lambda r: _FakeChat())
    monkeypatch.setattr(
        chat_mod,
        "_try_structured",
        lambda *a, **k: None,
    )
    return client, captured


def test_retry_unanswered_u1_keeps_later_a2_and_appends_new_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    threads = InMemoryChatThreadRepository()
    client, captured = _make_client(monkeypatch, threads)
    tid = threads.create_thread("tenant-a", title="T").id
    u1 = threads.append_message("tenant-a", tid, "user", "Question one")
    u2 = threads.append_message("tenant-a", tid, "user", "Question two")
    a2 = threads.append_message("tenant-a", tid, "assistant", "Original answer two")

    resp = client.post(
        "/api/v1/chat/stream",
        json={
            "question": "ignored",
            "thread_id": tid,
            "target_user_message_id": u1.id,
        },
        headers=AUTH,
    )
    assert resp.status_code == 200, resp.text
    msgs = threads.get_messages("tenant-a", tid)
    assert [m.id for m in msgs[:3]] == [u1.id, u2.id, a2.id]
    assert msgs[2].content == "Original answer two"
    assert len(msgs) == 4
    assert msgs[3].role == "assistant" and msgs[3].content == "fresh answer to Question one"
    assert captured[0]["question"] == "Question one"


def test_retry_adjacent_answer_replaced_in_place_only(monkeypatch: pytest.MonkeyPatch) -> None:
    threads = InMemoryChatThreadRepository()
    client, _ = _make_client(monkeypatch, threads)
    tid = threads.create_thread("tenant-a", title="T").id
    u1 = threads.append_message("tenant-a", tid, "user", "Question one")
    a1 = threads.append_message("tenant-a", tid, "assistant", "Old answer one")
    u2 = threads.append_message("tenant-a", tid, "user", "Question two")
    a2 = threads.append_message("tenant-a", tid, "assistant", "Answer two")

    resp = client.post(
        "/api/v1/chat/stream",
        json={"question": "ignored", "thread_id": tid, "target_user_message_id": u1.id},
        headers=AUTH,
    )
    assert resp.status_code == 200, resp.text
    msgs = threads.get_messages("tenant-a", tid)
    assert [m.id for m in msgs] == [u1.id, a1.id, u2.id, a2.id]
    assert msgs[1].content == "fresh answer to Question one"
    assert [v.content for v in msgs[1].previous_answers] == ["Old answer one"]
    assert msgs[3].content == "Answer two"


def test_retry_exclusions_and_feedback_notes_only_from_prior_rejections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    threads = InMemoryChatThreadRepository()
    client, captured = _make_client(monkeypatch, threads)
    tid = threads.create_thread("tenant-a", title="T").id
    threads.append_message("tenant-a", tid, "user", "Earlier question")
    threads.append_message(
        "tenant-a",
        tid,
        "assistant",
        "Earlier answer",
        citations=[Citation(index=1, document_id="doc-prior", chunk_id="c-p", snippet="s")],
    )
    threads.append_message("tenant-a", tid, "user", "this is wrong")
    threads.append_message("tenant-a", tid, "assistant", "Rejected answer")
    target = threads.append_message("tenant-a", tid, "user", "Target question")
    threads.append_message(
        "tenant-a",
        tid,
        "assistant",
        "Target previous answer",
        citations=[Citation(index=1, document_id="doc-needed", chunk_id="c-need", snippet="s")],
    )
    threads.append_message("tenant-a", tid, "user", "Unrelated follow-up about invoices?")
    threads.append_message(
        "tenant-a",
        tid,
        "assistant",
        "Later invoice answer",
        citations=[
            Citation(
                index=1,
                document_id="doc-later-invoice",
                chunk_id="c-later",
                snippet="s",
            )
        ],
    )

    resp = client.post(
        "/api/v1/chat/stream",
        json={"question": "ignored", "thread_id": tid, "target_user_message_id": target.id},
        headers=AUTH,
    )
    assert resp.status_code == 200, resp.text
    call = captured[-1]
    assert "doc-needed" not in call["exclude_document_ids"]
    assert "doc-later-invoice" not in call["exclude_document_ids"]
    assert set(call["exclude_document_ids"]) <= {"doc-prior"}
    assert call["feedback_notes"] == ["this is wrong"]
    assert "Unrelated follow-up about invoices?" not in call["feedback_notes"]


def test_truncate_endpoint_resets_summary_and_next_turn_includes_retained(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    threads = InMemoryChatThreadRepository()
    client, captured = _make_client(monkeypatch, threads)
    tid = threads.create_thread("tenant-a", title="T").id
    for i in range(16):
        role = "user" if i % 2 == 0 else "assistant"
        threads.append_message("tenant-a", tid, role, f"turn-{i}")
    threads.update_summary("tenant-a", tid, "STALE SUMMARY", 12)
    msgs = threads.get_messages("tenant-a", tid)

    resp = client.delete(f"/api/v1/chat/threads/{tid}/messages/{msgs[6].id}/after", headers=AUTH)
    assert resp.status_code == 204
    assert threads.get_summary("tenant-a", tid) == ("", 0)
    assert len(threads.get_messages("tenant-a", tid)) == 6

    r2 = client.post(
        "/api/v1/chat/stream",
        json={"question": "brand new question after edit", "thread_id": tid},
        headers=AUTH,
    )
    assert r2.status_code == 200, r2.text
    hist: list[ChatTurn] = captured[-1]["history"]
    contents = [t.content for t in hist]
    assert "turn-0" in contents and "turn-5" in contents
    assert captured[-1]["question"] == "brand new question after edit"
    assert all("STALE SUMMARY" not in t.content for t in hist)
    stored = [m.content for m in threads.get_messages("tenant-a", tid)]
    assert "brand new question after edit" in stored


@pytest.fixture()
def pg_db() -> Iterator[Database]:
    dsn = os.environ.get("DOKTOK_TEST_DATABASE_URL") or os.environ.get("DOKTOK_DATABASE_URL")
    if not dsn:
        pytest.skip("DOKTOK_TEST_DATABASE_URL not set")
    try:
        with psycopg.connect(dsn, connect_timeout=2):
            pass
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"postgres not reachable: {exc}")
    database = Database(dsn)
    migrate(database)

    def _clean() -> None:
        with database.connection() as conn:
            conn.execute("DELETE FROM audit_events WHERE tenant_id LIKE 'test-rv1215%'")
            conn.execute("DELETE FROM chat_messages WHERE tenant_id LIKE 'test-rv1215%'")
            conn.execute("DELETE FROM chat_threads WHERE tenant_id LIKE 'test-rv1215%'")

    _clean()
    yield database
    _clean()
    database.close()


def test_pg_truncate_compact_thread_resets_watermark_and_refolds(pg_db: Database) -> None:
    tenant = "test-rv1215-pg"
    repo = PostgresChatThreadRepository(pg_db)
    t = repo.create_thread(tenant, "PG summary thread")
    for i in range(16):
        role = "user" if i % 2 == 0 else "assistant"
        repo.append_message(tenant, t.id, role, f"pg-m{i}")
    repo.update_summary(tenant, t.id, "PG OLD SUMMARY", 12)
    msgs = repo.get_messages(tenant, t.id)

    assert repo.delete_messages_from(tenant, t.id, msgs[6].id) == 10
    assert repo.get_summary(tenant, t.id) == ("", 0)
    with pg_db.connection() as conn:
        row = conn.execute(
            "SELECT summary, summary_through FROM chat_threads WHERE id=%s AND tenant_id=%s",
            (t.id, tenant),
        ).fetchone()
    assert row is not None and tuple(row) == ("", 0)

    for i in range(4):
        repo.append_message(tenant, t.id, "user", f"pg-new-q{i}")
        repo.append_message(tenant, t.id, "assistant", f"pg-new-a{i}")
    retained = [ChatTurn(role=m.role, content=m.content) for m in repo.get_messages(tenant, t.id)]
    out = prepare_context(
        cast(ChatThreadRepository, repo),
        cast(ChatModelProvider, _FakeChat()),
        tenant,
        t.id,
        retained,
        keep_recent=8,
    )
    assert repo.get_summary(tenant, t.id) == ("FOLDED SUMMARY", len(retained) - 8)
    contents = [turn.content for turn in out]
    assert "pg-new-q3" in contents and "pg-new-a3" in contents


def test_pg_router_retry_unanswered_u1_keeps_later_a2(
    pg_db: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = "test-rv1215-router"
    repo = PostgresChatThreadRepository(pg_db)
    t = repo.create_thread(tenant, "PG retry thread")
    u1 = repo.append_message(tenant, t.id, "user", "PG question one")
    u2 = repo.append_message(tenant, t.id, "user", "PG question two")
    a2 = repo.append_message(tenant, t.id, "assistant", "PG original answer two")

    reg = build_registry()
    reg.register(ChatThreadRepository, repo)  # type: ignore[type-abstract]
    reg.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        tenant_tokens={"tok-a": tenant},
        _env_file=None,  # type: ignore[call-arg]
    )
    client = TestClient(create_app(settings=settings, registry=reg))

    def fake_level_events(level: str, *args: Any, **kwargs: Any) -> Iterator[ChatEvent]:
        yield ChatEvent(type="token", delta="PG fresh answer one")

    monkeypatch.setattr(chat_mod, "_level_events", fake_level_events)
    monkeypatch.setattr(chat_mod, "get_chat_model", lambda r: _FakeChat())
    monkeypatch.setattr(chat_mod, "get_quick_model", lambda r: _FakeChat())

    resp = client.post(
        "/api/v1/chat/stream",
        json={"question": "ignored", "thread_id": t.id, "target_user_message_id": u1.id},
        headers=AUTH,
    )
    assert resp.status_code == 200, resp.text
    msgs = repo.get_messages(tenant, t.id)
    assert [m.id for m in msgs[:3]] == [u1.id, u2.id, a2.id]
    assert msgs[2].content == "PG original answer two"
    assert len(msgs) == 4 and msgs[-1].content == "PG fresh answer one"
