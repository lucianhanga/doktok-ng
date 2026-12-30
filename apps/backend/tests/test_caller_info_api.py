"""Caller info endpoint (#1223): any authenticated caller (JWT user, static operator token, or
role-scoped userless API token) can read their resolved role, audit actor id, and no-egress flag."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import AppSettingsRepository, TenantRegistry
from doktok_contracts.schemas import Tenant, TenantAiSettings, User
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_core.security.inmemory import InMemoryTenantRegistry
from doktok_core.security.sessions import issue_access_token
from doktok_core.settings.inmemory import InMemoryAppSettingsRepository
from fastapi.testclient import TestClient

JWT_SECRET = "caller-info-test-secret"  # pragma: allowlist secret
URL = "/api/v1/caller/info"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _bearer_jwt(user_id: str) -> dict[str, str]:
    token = issue_access_token(
        tenant_id="tenant-a", user_id=user_id, secret=JWT_SECRET, ttl_seconds=3600
    )
    return {"Authorization": f"Bearer {token}"}


def _client(
    tmp_path: Path,
    *,
    repo: InMemoryAppSettingsRepository | None = None,
    no_egress: bool = True,
    no_egress_lock: bool = False,
) -> TestClient:
    reg = InMemoryTenantRegistry()
    reg.create_tenant(Tenant(id="tenant-a", name="Tenant A"))
    for uid, role in (("u_admin", "admin"), ("u_edit", "editor"), ("u_view", "viewer")):
        reg.create_user(User(id=uid, tenant_id="tenant-a", email=f"{uid}@x.com", role=role))
    registry = build_registry()
    registry.register(TenantRegistry, reg)  # type: ignore[type-abstract]
    settings_repo = repo or InMemoryAppSettingsRepository()
    registry.register(AppSettingsRepository, settings_repo)  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={"tok-admin": "tenant-a"},
        files_root=str(tmp_path),
        backup_dir=str(tmp_path / "backups"),
        no_egress=no_egress,
        no_egress_lock=no_egress_lock,
        _env_file=None,
    )
    return TestClient(create_app(settings=settings, registry=registry))


def test_jwt_users_get_their_role_user_id_and_actor_id(tmp_path: Path) -> None:
    client = _client(tmp_path)
    for uid, role in (("u_admin", "admin"), ("u_edit", "editor"), ("u_view", "viewer")):
        resp = client.get(URL, headers=_bearer_jwt(uid))
        assert resp.status_code == 200, resp.text
        assert resp.json() == {
            "user_id": uid,
            "actor_id": uid,
            "role": role,
            "no_egress": True,
            "platform_admin": False,
            "drp_operator": False,
            "maintenance": False,
        }


def test_static_token_resolves_admin_with_tenant_actor_id(tmp_path: Path) -> None:
    client = _client(tmp_path)
    resp = client.get(URL, headers={"Authorization": "Bearer tok-admin"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["user_id"] is None
    assert body["actor_id"] == "tenant-a"
    assert body["role"] == "admin"


def test_userless_api_token_uses_token_role_scope(tmp_path: Path) -> None:
    client = _client(tmp_path)
    for scope_role in ("viewer", "editor"):
        minted = client.post(
            "/api/v1/admin/tokens",
            json={"name": f"tok-{scope_role}", "role": scope_role},
            headers=_bearer_jwt("u_admin"),
        )
        assert minted.status_code == 201, minted.text
        token = minted.json()["token"]
        resp = client.get(URL, headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["user_id"] is None
        assert body["actor_id"] == "tenant-a"
        assert body["role"] == scope_role


def test_no_egress_reflects_override_and_global_lock(tmp_path: Path) -> None:
    repo = InMemoryAppSettingsRepository()
    repo.set_tenant_ai_settings("tenant-a", TenantAiSettings(no_egress=False))
    client = _client(tmp_path, repo=repo, no_egress=True)
    assert client.get(URL, headers=_bearer_jwt("u_view")).json()["no_egress"] is False

    locked_client = _client(tmp_path, repo=repo, no_egress=True, no_egress_lock=True)
    assert locked_client.get(URL, headers=_bearer_jwt("u_view")).json()["no_egress"] is True


def test_unauthenticated_rejected(tmp_path: Path) -> None:
    client = _client(tmp_path)
    assert client.get(URL).status_code == 401


def test_platform_admin_and_maintenance_flags(tmp_path: Path) -> None:
    client = _client(tmp_path)
    jwt_admin = client.get(URL, headers=_bearer_jwt("u_admin")).json()
    assert jwt_admin["role"] == "admin" and jwt_admin["platform_admin"] is False

    static_body = client.get(URL, headers={"Authorization": "Bearer tok-admin"}).json()
    assert static_body["platform_admin"] is True and static_body["maintenance"] is False

    status_dir = tmp_path / "backups" / "status"
    status_dir.mkdir(parents=True)
    (status_dir / "maintenance.flag").write_text("", encoding="utf-8")
    resp = client.get(URL, headers={"Authorization": "Bearer tok-admin"})
    assert resp.status_code == 200
    assert resp.json()["maintenance"] is True and resp.json()["platform_admin"] is True
