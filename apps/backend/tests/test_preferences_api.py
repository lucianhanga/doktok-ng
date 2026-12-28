"""Per-user server-side preferences API (#558): read/write/delete, per-user + local-first scope."""

import os

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import TenantRegistry, UserPreferenceRepository
from doktok_contracts.schemas import Tenant, User
from doktok_core.config import Settings
from doktok_core.preferences.inmemory import InMemoryUserPreferenceRepository
from doktok_core.registry import build_registry
from doktok_core.security.inmemory import InMemoryTenantRegistry
from doktok_core.security.sessions import issue_access_token
from fastapi.testclient import TestClient

JWT_SECRET = "prefs-test-secret"  # pragma: allowlist secret
STATIC_TOKENS = {"tok-a": "tenant-a"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _client() -> TestClient:
    reg = InMemoryTenantRegistry()
    reg.create_tenant(Tenant(id="tenant-a", name="Tenant A"))
    reg.create_user(User(id="u1", tenant_id="tenant-a", email="a@x.com", role="viewer"))
    reg.create_user(User(id="u2", tenant_id="tenant-a", email="b@x.com", role="viewer"))
    registry = build_registry()
    registry.register(TenantRegistry, reg)  # type: ignore[type-abstract]
    registry.register(UserPreferenceRepository, InMemoryUserPreferenceRepository())  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens=STATIC_TOKENS,
        _env_file=None,  # type: ignore[call-arg]
    )
    return TestClient(create_app(settings=settings, registry=registry))


def _bearer(user_id: str) -> dict[str, str]:
    token = issue_access_token(
        tenant_id="tenant-a", user_id=user_id, secret=JWT_SECRET, ttl_seconds=3600
    )
    return {"Authorization": f"Bearer {token}"}


def test_empty_by_default() -> None:
    client = _client()
    assert client.get("/api/v1/preferences", headers=_bearer("u1")).json() == {}


def test_put_merges_and_get_returns_all() -> None:
    client = _client()
    u1 = _bearer("u1")
    r1 = client.put("/api/v1/preferences", json={"docLayout": "grid", "thumbSize": 3}, headers=u1)
    assert r1.status_code == 200
    assert r1.json() == {"docLayout": "grid", "thumbSize": 3}
    # A partial PUT merges (thumbSize preserved) and supports nested JSON values.
    r2 = client.put("/api/v1/preferences", json={"chat": {"mode": "agentic"}}, headers=u1)
    assert r2.json() == {"docLayout": "grid", "thumbSize": 3, "chat": {"mode": "agentic"}}
    assert client.get("/api/v1/preferences", headers=u1).json() == r2.json()


def test_delete_removes_one_key() -> None:
    client = _client()
    u1 = _bearer("u1")
    client.put("/api/v1/preferences", json={"a": 1, "b": 2}, headers=u1)
    assert client.delete("/api/v1/preferences/a", headers=u1).status_code == 204
    assert client.get("/api/v1/preferences", headers=u1).json() == {"b": 2}
    # Deleting a missing key is idempotent.
    assert client.delete("/api/v1/preferences/missing", headers=u1).status_code == 204


def test_preferences_are_per_user() -> None:
    client = _client()
    client.put("/api/v1/preferences", json={"docLayout": "grid"}, headers=_bearer("u1"))
    # A different user has their own empty bucket.
    assert client.get("/api/v1/preferences", headers=_bearer("u2")).json() == {}


def test_local_first_tenant_token_has_its_own_bucket() -> None:
    client = _client()
    static = {"Authorization": "Bearer tok-a"}  # tenant-scoped, no user
    client.put("/api/v1/preferences", json={"insightsTab": "graph"}, headers=static)
    # The login-less operator persists prefs (keyed by tenant), distinct from any user bucket.
    assert client.get("/api/v1/preferences", headers=static).json() == {"insightsTab": "graph"}
    assert client.get("/api/v1/preferences", headers=_bearer("u1")).json() == {}


def test_requires_auth() -> None:
    client = _client()
    assert client.get("/api/v1/preferences").status_code == 401


def _client_with_prefs() -> tuple[TestClient, InMemoryUserPreferenceRepository]:
    reg = InMemoryTenantRegistry()
    reg.create_tenant(Tenant(id="tenant-a", name="Tenant A"))
    reg.create_user(User(id="u1", tenant_id="tenant-a", email="a@x.com", role="viewer"))
    prefs = InMemoryUserPreferenceRepository()
    registry = build_registry()
    registry.register(TenantRegistry, reg)  # type: ignore[type-abstract]
    registry.register(UserPreferenceRepository, prefs)  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens=STATIC_TOKENS,
        _env_file=None,  # type: ignore[call-arg]
    )
    return TestClient(create_app(settings=settings, registry=registry)), prefs


def test_reserved_double_underscore_keys_rejected_and_token_version_untouched() -> None:
    client, prefs = _client_with_prefs()
    # Internal session token_version rows live under reserved subject "__auth_session__:<uid>".
    prefs.set_many("tenant-a", "__auth_session__:u1", {"token_version": {"version": 3}})
    for key in ("__auth_session__foo", "__auth_session__", "__anything"):
        resp = client.put("/api/v1/preferences", json={key: 1}, headers=_bearer("u1"))
        assert resp.status_code == 400
    assert client.get("/api/v1/preferences", headers=_bearer("u1")).json() == {}
    assert prefs.get_all("tenant-a", "__auth_session__:u1") == {"token_version": {"version": 3}}


def test_oversized_value_rejected_and_realistic_favorites_fit() -> None:
    client = _client()
    u1 = _bearer("u1")
    assert (
        client.put(
            "/api/v1/preferences", json={"big": "x" * (64 * 1024 + 1)}, headers=u1
        ).status_code
        == 400
    )

    # 100 favorites with 200-char descriptions + titles + docIds (~25 KB) round-trips cleanly.
    favorites = {
        "favorites": [
            {
                "key": f"fav-{i}",
                "title": f"Favorite bucket {i} " + "t" * 40,
                "description": "d" * 200,
                "docIds": [f"doc-{i}-{j}" for j in range(5)],
                "good": True,
                "createdAt": 1700000000000 + i,
            }
            for i in range(100)
        ]
    }
    import json

    assert len(json.dumps(favorites["favorites"], separators=(",", ":"))) < 64 * 1024
    r = client.put("/api/v1/preferences", json=favorites, headers=u1)
    assert r.status_code == 200 and r.json()["favorites"] == favorites["favorites"]


def test_51_keys_rejected_but_50_accepted_and_key_length_bounded() -> None:
    client = _client()
    u1 = _bearer("u1")
    assert (
        client.put(
            "/api/v1/preferences", json={f"k{i}": i for i in range(51)}, headers=u1
        ).status_code
        == 400
    )
    assert (
        client.put(
            "/api/v1/preferences", json={f"k{i}": i for i in range(50)}, headers=u1
        ).status_code
        == 200
    )
    assert client.put("/api/v1/preferences", json={"k" * 121: 1}, headers=u1).status_code == 400
    assert client.put("/api/v1/preferences", json={"k" * 120: 1}, headers=u1).status_code == 200


def test_total_stored_keys_cap_allows_updates_to_existing() -> None:
    client = _client()
    u1 = _bearer("u1")
    for batch in range(6):
        r = client.put(
            "/api/v1/preferences",
            json={f"key-{batch * 50 + i}": i for i in range(50)},
            headers=u1,
        )
        assert r.status_code == 200
    assert len(client.get("/api/v1/preferences", headers=u1).json()) == 300

    # Updates to existing keys at the 300-key ceiling still succeed and are returned bounded.
    upd = client.put(
        "/api/v1/preferences", json={"key-0": "updated", "key-299": "also"}, headers=u1
    )
    assert upd.status_code == 200 and upd.json()["key-0"] == "updated"
    assert client.put("/api/v1/preferences", json={"new-key-301": 1}, headers=u1).status_code == 400


def test_batch_size_and_nesting_depth_bounded() -> None:
    client = _client()
    u1 = _bearer("u1")
    # 5 values of ~60 KB each are individually under 64 KB but together exceed 256 KB batch cap.
    batch = {f"b{i}": "x" * 60_000 for i in range(5)}
    assert client.put("/api/v1/preferences", json=batch, headers=u1).status_code == 400

    deep9: object = 1
    for _ in range(9):
        deep9 = {"a": deep9}
    assert client.put("/api/v1/preferences", json={"d": deep9}, headers=u1).status_code == 400

    deep8: object = 1
    for _ in range(8):
        deep8 = {"a": deep8}
    assert client.put("/api/v1/preferences", json={"d": deep8}, headers=u1).status_code == 200
