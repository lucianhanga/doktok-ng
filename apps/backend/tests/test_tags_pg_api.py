"""Tag CRUD HTTP behavior against real Postgres (#1208): merged-name reuse and 409 mapping."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import AuditLogRepository, TagRepository
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_storage_postgres import Database, PostgresTagRepository, migrate
from fastapi.testclient import TestClient

PG_DSN = os.environ.get("DOKTOK_TEST_DATABASE_URL") or os.environ.get("DOKTOK_DATABASE_URL") or ""
TENANT = "test-tags-pg-1208"
AUTH = {"Authorization": "Bearer tok-tags-pg-1208"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def pg_client(tmp_path: Path) -> Iterator[TestClient]:
    if not PG_DSN:
        pytest.skip("DOKTOK_TEST_DATABASE_URL not set")
    try:
        with psycopg.connect(PG_DSN, connect_timeout=2):
            pass
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"test Postgres not reachable: {exc}")
    db = Database(PG_DSN)
    migrate(db)
    with db.connection() as conn:
        conn.execute("DELETE FROM tags WHERE tenant_id=%s", (TENANT,))
    repo = PostgresTagRepository(db)
    registry = build_registry()
    registry.register(TagRepository, repo)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test",
        tenant_tokens={"tok-tags-pg-1208": TENANT},
        files_root=str(tmp_path),
        _env_file=None,
    )
    client = TestClient(
        create_app(settings=settings, registry=registry), raise_server_exceptions=False
    )
    try:
        yield client
    finally:
        with db.connection() as conn:
            conn.execute("DELETE FROM tags WHERE tenant_id=%s", (TENANT,))
        db.close()


def _create(client: TestClient, name: str) -> dict[str, Any]:
    resp = client.post("/api/v1/tags", json={"name": name}, headers=AUTH)
    assert resp.status_code == 201, resp.text
    body: dict[str, Any] = resp.json()
    return body


def test_create_after_merge_and_rename_to_merged_name_on_pg(pg_client: TestClient) -> None:
    loser = _create(pg_client, "Lease")
    survivor = _create(pg_client, "Contract")
    other = _create(pg_client, "Insurance")

    merged = pg_client.post(
        f"/api/v1/tags/{loser['id']}/merge",
        json={"survivor_id": survivor["id"]},
        headers=AUTH,
    )
    assert merged.status_code == 204, merged.text

    # Creating a fresh active tag reusing the merged loser's name succeeds with a new id.
    fresh = _create(pg_client, "lease")
    assert fresh["id"] != loser["id"] and fresh["normalized"] == "lease"

    # Renaming another active tag onto a merged tag's name also succeeds (rename 'other' after
    # merging the fresh tag away so its name is only held by a loser).
    pg_client.post(
        f"/api/v1/tags/{fresh['id']}/merge",
        json={"survivor_id": survivor["id"]},
        headers=AUTH,
    )
    renamed = pg_client.patch(f"/api/v1/tags/{other['id']}", json={"name": "Lease"}, headers=AUTH)
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["normalized"] == "lease" and renamed.json()["id"] == other["id"]

    listed = pg_client.get("/api/v1/tags", headers=AUTH).json()
    lease_active = [t for t in listed if t["normalized"] == "lease"]
    assert len(lease_active) == 1 and lease_active[0]["id"] == other["id"]


def test_duplicate_active_and_rename_collision_return_409_on_pg(
    pg_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = _create(pg_client, "Alpha")
    _create(pg_client, "Beta")

    dup = pg_client.post("/api/v1/tags", json={"name": "ALPHA"}, headers=AUTH)
    assert dup.status_code == 409
    assert dup.json()["detail"]["code"] == "duplicate"

    clash = pg_client.patch(f"/api/v1/tags/{first['id']}", json={"name": "beta"}, headers=AUTH)
    assert clash.status_code == 409

    # Simulate a race where a concurrent writer inserts the active name between the router's
    # pre-check and its INSERT/UPDATE: DB UniqueViolation must still map to 409, never 500.
    monkeypatch.setattr(PostgresTagRepository, "find_by_normalized", lambda self, tid, norm: None)
    race_create = pg_client.post(
        "/api/v1/tags", json={"name": "beta", "allow_similar": True}, headers=AUTH
    )
    assert race_create.status_code == 409, race_create.text
    assert race_create.json()["detail"]["code"] == "duplicate"

    race_rename = pg_client.patch(
        f"/api/v1/tags/{first['id']}", json={"name": "Beta"}, headers=AUTH
    )
    assert race_rename.status_code == 409, race_rename.text
    assert race_rename.json()["detail"]["code"] == "duplicate"
