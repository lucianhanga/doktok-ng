"""DRP-only admin JWT operator policy (DOKTOK_DRP_ALLOW_ADMIN_JWT) tests (#1348)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from doktok_api import drp_support
from doktok_api.main import create_app
from doktok_contracts.ports import AppSettingsRepository, AuditLogRepository, TenantRegistry
from doktok_contracts.schemas import Tenant, User
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_core.security.inmemory import InMemoryTenantRegistry
from doktok_core.security.sessions import issue_access_token
from doktok_core.settings.inmemory import InMemoryAppSettingsRepository
from fastapi.testclient import TestClient

JWT_SECRET = "drp-operator-jwt-test-secret-key-32b"  # pragma: allowlist secret


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_"):
            monkeypatch.delenv(key, raising=False)


def _jwt(user_id: str) -> dict[str, str]:
    token = issue_access_token(
        tenant_id="tenant-a", user_id=user_id, secret=JWT_SECRET, ttl_seconds=3600
    )
    return {"Authorization": f"Bearer {token}"}


def _build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_jwt: bool) -> TestClient:
    monkeypatch.setattr(drp_support, "systemd_units_active", lambda *a, **k: False)
    reg = InMemoryTenantRegistry()
    reg.create_tenant(Tenant(id="tenant-a", name="Tenant A"))
    reg.create_user(User(id="u_admin", tenant_id="tenant-a", email="a@x.com", role="admin"))
    reg.create_user(User(id="u_view", tenant_id="tenant-a", email="v@x.com", role="viewer"))
    registry = build_registry()
    registry.register(AppSettingsRepository, InMemoryAppSettingsRepository())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    registry.register(TenantRegistry, reg)  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={"tok-platform": "tenant-a"},
        backup_dir=str(tmp_path / "backups"),
        files_root=str(tmp_path / "files"),
        drp_allow_admin_jwt=allow_jwt,
        _env_file=None,
    )
    return TestClient(create_app(settings=settings, registry=registry))


def test_flag_off_keeps_jwt_admin_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _build(tmp_path, monkeypatch, allow_jwt=False)
    r = client.post("/api/v1/settings/drp/backup", json={"leg": "local"}, headers=_jwt("u_admin"))
    assert r.status_code == 403
    info = client.get("/api/v1/caller/info", headers=_jwt("u_admin")).json()
    assert info["platform_admin"] is False and info["drp_operator"] is False


def test_flag_on_allows_jwt_admin_on_drp_only_not_platform_surfaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _build(tmp_path, monkeypatch, allow_jwt=True)
    info = client.get("/api/v1/caller/info", headers=_jwt("u_admin")).json()
    assert info["platform_admin"] is False and info["drp_operator"] is True

    r = client.post("/api/v1/settings/drp/backup", json={"leg": "local"}, headers=_jwt("u_admin"))
    assert r.status_code == 200, r.text
    assert (
        client.get("/api/v1/caller/info", headers={"Authorization": "Bearer tok-platform"}).json()[
            "drp_operator"
        ]
        is True
    )

    # DRP + portable endpoints pass the guard (non-403/401 outcomes)
    assert (
        client.post(
            "/api/v1/settings/drp/restore-points/refresh", headers=_jwt("u_admin")
        ).status_code
        != 403
    )
    assert (
        client.post(
            "/api/v1/settings/drp/drill", json={"scope": "local"}, headers=_jwt("u_admin")
        ).status_code
        != 403
    )
    assert (
        client.post(
            "/api/v1/settings/drp/recovery/preview",
            json={"source": "local", "point_id": "a" * 40, "scope": "both"},
            headers=_jwt("u_admin"),
        ).status_code
        != 403
    )
    assert (
        client.get("/api/v1/settings/backup/export/status", headers=_jwt("u_admin")).status_code
        != 403
    )
    # Missing multipart fields -> 422 validation, NOT 403 guard rejection
    assert (
        client.post("/api/v1/settings/backup/restore/preview", headers=_jwt("u_admin")).status_code
        == 422
    )

    # Non-DRP PlatformAdmin surfaces stay closed to JWT admins even with flag on:
    assert client.get("/api/v1/admin/tenants", headers=_jwt("u_admin")).status_code == 403
    assert (
        client.get("/api/v1/settings/ai", headers=_jwt("u_admin")).status_code != 403
    )  # read-only GET policy unchanged


def test_flag_on_still_blocks_viewer_jwt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = _build(tmp_path, monkeypatch, allow_jwt=True)
    info = client.get("/api/v1/caller/info", headers=_jwt("u_view")).json()
    assert info["drp_operator"] is False
    r = client.post("/api/v1/settings/drp/backup", json={"leg": "azure"}, headers=_jwt("u_view"))
    assert r.status_code == 403
