"""Endpoint integration tests for /api/v1/search/query and /api/v1/search/refine (#1259).

Runs against real scratch Postgres (``DOKTOK_TEST_DATABASE_URL``) for query + history recording,
with a fake ``get_quick_model`` understand LLM override for refinement tests (never touches an
external LLM provider).
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Any

import psycopg
import pytest
from doktok_api.dependencies import get_quick_model
from doktok_api.main import create_app
from doktok_contracts.ports import TenantRegistry
from doktok_contracts.schemas import (
    Document,
    DocumentStatus,
    Tenant,
    User,
)
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_core.security.sessions import issue_access_token
from doktok_storage_postgres import (
    Database,
    PostgresDocumentRepository,
    PostgresSearchHistoryRepository,
    PostgresTenantRegistry,
    migrate,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg import sql

DSN = (
    os.environ.get("DOKTOK_TEST_DATABASE_URL")
    or os.environ.get("DOKTOK_DATABASE_URL")
    or "postgresql://doktok:doktok@127.0.0.1:5528/doktok"  # pragma: allowlist secret
)
JWT_SECRET = "search-query-pg-test-secret-32-bytes-long"  # pragma: allowlist secret
TENANT_A = "test-sqa-api"
TENANT_B = "test-sqb-api"
USER_A = "u-sq-alice"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _clean(database: Database) -> None:
    with database.connection() as conn:
        for table in (
            "user_search_history",
            "document_chunks",
            "document_entities",
            "document_tags",
            "tags",
            "documents",
            "api_tokens",
            "users",
            "tenants",
        ):
            col = "id" if table == "tenants" else "tenant_id"
            conn.execute(
                sql.SQL("DELETE FROM {} WHERE {} LIKE 'test-sq%api'").format(
                    sql.Identifier(table), sql.Identifier(col)
                )
            )


@pytest.fixture
def db() -> Iterator[Database]:
    try:
        with psycopg.connect(DSN, connect_timeout=3):
            pass
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"scratch postgres not reachable: {exc}")
    database = Database(DSN)
    migrate(database)
    _clean(database)
    yield database
    _clean(database)
    database.close()


class FakeModel:
    model = "fake-understand-model"

    def __init__(self, reply: str = "", exc: Exception | None = None) -> None:
        self.reply = reply
        self.exc = exc
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if self.exc is not None:
            raise self.exc
        return self.reply


@pytest.fixture
def env(db: Database) -> Iterator[tuple[FastAPI, TestClient]]:
    reg = PostgresTenantRegistry(db)
    reg.create_tenant(Tenant(id=TENANT_A, name="SQ Tenant A"))
    reg.create_tenant(Tenant(id=TENANT_B, name="SQ Tenant B"))
    reg.create_user(User(id=USER_A, tenant_id=TENANT_A, email="alice@sq.test", role="viewer"))
    reg.create_user(
        User(id="u-sq-charlie", tenant_id=TENANT_B, email="charlie@sq.test", role="admin")
    )

    PostgresDocumentRepository(db).add(
        Document(
            id="sq-api-doc1",
            tenant_id=TENANT_A,
            sha256=hashlib.sha256(b"sq-api-doc1").hexdigest(),
            original_filename="kfz.pdf",
            title="KFZ Versicherung Lucian",
            summary="Haftpflicht Police",
            status=DocumentStatus.ACTIVE,
            created_at=datetime(2026, 2, 1, tzinfo=UTC),
            document_date=date(2026, 1, 20),
        )
    )
    PostgresDocumentRepository(db).add(
        Document(
            id="sq-api-doc-b",
            tenant_id=TENANT_B,
            sha256=hashlib.sha256(b"sq-api-doc-b").hexdigest(),
            original_filename="other.pdf",
            title="KFZ Versicherung Other",
            summary="Other tenant",
            status=DocumentStatus.ACTIVE,
            created_at=datetime(2026, 2, 1, tzinfo=UTC),
        )
    )

    registry = build_registry()
    registry.register(TenantRegistry, reg)  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={},
        _env_file=None,  # type: ignore[call-arg]
    )
    app = create_app(settings=settings, registry=registry)
    app.state.database = Database(DSN)
    fake = FakeModel(reply="{}")
    app.dependency_overrides[get_quick_model] = lambda: fake
    with TestClient(app) as client:
        client.fake_llm = fake  # type: ignore[attr-defined]
        yield app, client


def _auth(user_id: str = USER_A, tenant_id: str = TENANT_A) -> dict[str, str]:
    tok = issue_access_token(
        tenant_id=tenant_id, user_id=user_id, secret=JWT_SECRET, ttl_seconds=3600
    )
    return {"Authorization": f"Bearer {tok}"}


def _title_rule(value: str) -> dict[str, Any]:
    return {
        "kind": "group",
        "combinator": "and",
        "not": False,
        "children": [{"kind": "rule", "field": "title", "operator": "contains", "value": value}],
    }


def test_requires_auth(env: tuple[FastAPI, TestClient]) -> None:
    _, client = env
    assert (
        client.post("/api/v1/search/query", json={"ast": _title_rule("Lucian")}).status_code == 401
    )
    assert (
        client.post(
            "/api/v1/search/refine",
            json={"utterance": "title contains Lucian"},
        ).status_code
        == 401
    )


def test_query_happy_path_and_tenant_isolation(env: tuple[FastAPI, TestClient]) -> None:
    _, client = env
    r = client.post(
        "/api/v1/search/query",
        json={"ast": _title_rule("Lucian"), "record": False},
        headers=_auth(),
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["total"] == 1
    assert [i["document_id"] for i in data["items"]] == ["sq-api-doc1"]
    assert "elapsed_ms" in data


def test_query_validation_and_invalid_regex_return_400(
    env: tuple[FastAPI, TestClient],
) -> None:
    _, client = env
    deep: dict[str, Any] = _title_rule("x")
    for _ in range(7):
        deep = {"kind": "group", "combinator": "and", "not": False, "children": [deep]}
    assert (
        client.post("/api/v1/search/query", json={"ast": deep}, headers=_auth()).status_code == 400
    )
    bad_op = {
        "kind": "group",
        "combinator": "and",
        "children": [{"kind": "rule", "field": "tag", "operator": "regex", "value": "abc"}],
    }
    assert (
        client.post("/api/v1/search/query", json={"ast": bad_op}, headers=_auth()).status_code
        == 400
    )
    bad_re = _title_rule("x")
    bad_re["children"][0] = {
        "kind": "rule",
        "field": "title",
        "operator": "regex",
        "value": "[A-Z",
    }
    r = client.post("/api/v1/search/query", json={"ast": bad_re}, headers=_auth())
    assert r.status_code == 400
    detail = r.json()["detail"]
    assert "regular expression" in detail.lower()
    assert "psycopg" not in detail.lower() and "position" not in detail.lower()


def test_history_recording_gates_and_boolean_ast_roundtrip(
    env: tuple[FastAPI, TestClient], db: Database
) -> None:
    _, client = env
    repo = PostgresSearchHistoryRepository(db)
    ast = _title_rule("Lucian")

    r1 = client.post("/api/v1/search/query", json={"ast": ast, "record": True}, headers=_auth())
    assert r1.status_code == 200
    rows = repo.list_searches(TENANT_A, USER_A)
    assert len(rows) == 1
    assert rows[0].query == 'title:"Lucian"'
    assert rows[0].result_count == 1
    assert rows[0].filters["kind"] == "boolean_query"
    assert rows[0].filters["ast"]["children"][0]["value"] == "Lucian"

    client.post("/api/v1/search/query", json={"ast": ast, "record": False}, headers=_auth())
    client.post(
        "/api/v1/search/query",
        json={"ast": ast, "record": True, "incognito": True},
        headers=_auth(),
    )
    assert repo.count_searches(TENANT_A, USER_A) == 1

    hist = client.get("/api/v1/me/history", headers=_auth()).json()["searches"]
    assert len(hist) == 1
    assert hist[0]["filters"]["ast"] == rows[0].filters["ast"]


def _current_group_with_r1() -> dict[str, Any]:
    return {
        "kind": "group",
        "id": "root",
        "combinator": "and",
        "not": False,
        "children": [
            {
                "kind": "rule",
                "id": "r1",
                "field": "title",
                "operator": "contains",
                "value": "Lucian",
            }
        ],
    }


def test_refine_success_preserves_prior_rules_and_passes_bounded_prompt(
    env: tuple[FastAPI, TestClient],
) -> None:
    _, client = env
    fake = FakeModel(
        reply=json.dumps(
            {
                "ast": {
                    "kind": "group",
                    "id": "root",
                    "combinator": "and",
                    "not": False,
                    "children": [
                        _current_group_with_r1()["children"][0],
                        {
                            "kind": "group",
                            "id": "u1",
                            "combinator": "or",
                            "not": True,
                            "children": [
                                {
                                    "kind": "rule",
                                    "id": "u2",
                                    "field": "title",
                                    "operator": "contains",
                                    "value": "daniel",
                                }
                            ],
                        },
                    ],
                },
                "applied_summary": "Added NOT (daniel)",
                "no_change": False,
            }
        )
    )
    client.app.dependency_overrides[get_quick_model] = lambda: fake  # type: ignore[attr-defined]
    r = client.post(
        "/api/v1/search/refine",
        json={
            "current_ast": _current_group_with_r1(),
            "utterance": "but does not contain daniel",
            "language": "en",
            "history": ["title contains Lucian"],
        },
        headers=_auth(),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["no_change"] is False
    assert body["applied_summary"] == "Added NOT (daniel)"
    rules = body["ast"]["children"]
    assert rules[0]["id"] == "r1" and rules[0]["value"] == "Lucian"
    assert len(rules) == 2
    assert len(fake.prompts) == 1
    prompt = fake.prompts[0]
    assert "daniel" in prompt and "title" in prompt and "ingestion_date" in prompt
    assert "NOT (title:" in prompt or '"Lucian"' in prompt


@pytest.mark.parametrize(
    "reply",
    [
        "not json at all, sorry",
        json.dumps(
            {
                "ast": {
                    "kind": "group",
                    "children": [
                        {"kind": "rule", "field": "evil", "operator": "contains", "value": "x"}
                    ],
                }
            }
        ),
        json.dumps({"no_change": True, "applied_summary": "No change"}),
    ],
)
def test_refine_invalid_llm_outputs_fall_back_200_unchanged(
    env: tuple[FastAPI, TestClient], reply: str
) -> None:
    _, client = env
    fake = FakeModel(reply=reply)
    client.app.dependency_overrides[get_quick_model] = lambda: fake  # type: ignore[attr-defined]
    cur = _current_group_with_r1()
    r = client.post(
        "/api/v1/search/refine",
        json={"current_ast": cur, "utterance": "something"},
        headers=_auth(),
    )
    assert r.status_code == 200
    body = r.json()
    assert body["no_change"] is True
    assert body["ast"]["children"][0]["value"] == "Lucian"
    assert body["ast"]["children"][0]["id"] == "r1"


def test_refine_filler_and_llm_exception_return_unchanged(
    env: tuple[FastAPI, TestClient],
) -> None:
    _, client = env
    cur = _current_group_with_r1()
    filler = FakeModel(
        reply=json.dumps(
            {"ast": cur, "applied_summary": "No change — nothing to add", "no_change": True}
        )
    )
    client.app.dependency_overrides[get_quick_model] = lambda: filler  # type: ignore[attr-defined]
    r = client.post(
        "/api/v1/search/refine",
        json={"current_ast": cur, "utterance": "ja genau"},
        headers=_auth(),
    )
    assert r.status_code == 200 and r.json()["no_change"] is True

    boom = FakeModel(exc=RuntimeError("LLM down"))
    client.app.dependency_overrides[get_quick_model] = lambda: boom  # type: ignore[attr-defined]
    r2 = client.post(
        "/api/v1/search/refine",
        json={"current_ast": cur, "utterance": "add tag Versicherung"},
        headers=_auth(),
    )
    assert r2.status_code == 200
    assert r2.json()["no_change"] is True
    assert r2.json()["applied_summary"] == "Couldn't apply refinement — kept previous query"
    assert ast_to_dict_keys_match(r2.json()["ast"], cur)


def ast_to_dict_keys_match(got: dict[str, Any], expected: dict[str, Any]) -> bool:
    return bool(
        got["combinator"] == expected["combinator"]
        and got["not"] == expected["not"]
        and got["children"][0]["value"] == expected["children"][0]["value"]
        and got["children"][0]["field"] == expected["children"][0]["field"]
    )


def test_refine_input_bounds_and_ast_validation_before_llm(
    env: tuple[FastAPI, TestClient],
) -> None:
    _, client = env
    fake = FakeModel(reply="{}")
    client.app.dependency_overrides[get_quick_model] = lambda: fake  # type: ignore[attr-defined]
    assert (
        client.post("/api/v1/search/refine", json={"utterance": "   "}, headers=_auth()).status_code
        == 400
    )
    assert (
        client.post(
            "/api/v1/search/refine", json={"utterance": "x" * 501}, headers=_auth()
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/v1/search/refine", json={"utterance": "x" * 500}, headers=_auth()
        ).status_code
        == 200
    )
    huge = {
        "kind": "group",
        "combinator": "and",
        "not": False,
        "children": [
            {"kind": "rule", "field": "title", "operator": "contains", "value": f"v{i}"}
            for i in range(61)
        ],
    }
    assert (
        client.post(
            "/api/v1/search/refine",
            json={"current_ast": huge, "utterance": "hello"},
            headers=_auth(),
        ).status_code
        == 400
    )
    assert fake.prompts == ["x" * 500] or len(fake.prompts) == 1
