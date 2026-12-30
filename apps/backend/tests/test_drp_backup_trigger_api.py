"""On-demand backup, restore-point refresh, and scoped drill triggers (#1348)."""

from __future__ import annotations

import json
import os
import re
import stat
from datetime import UTC, datetime, timedelta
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

JWT_SECRET = "drp-backup-trigger-test-jwt-secret-32b"
PLATFORM_AUTH = {"Authorization": "Bearer tok-platform"}
BACKUP_URL = "/api/v1/settings/drp/backup"
REFRESH_URL = "/api/v1/settings/drp/restore-points/refresh"
DRILL_URL = "/api/v1/settings/drp/drill"


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_"):
            monkeypatch.delenv(key, raising=False)


def _tenant_admin_jwt(user_id: str = "u_admin") -> dict[str, str]:
    token = issue_access_token(
        tenant_id="tenant-a", user_id=user_id, secret=JWT_SECRET, ttl_seconds=3600
    )
    return {"Authorization": f"Bearer {token}"}


def _build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, Path, InMemoryAuditLogRepository]:
    monkeypatch.setattr(drp_support, "systemd_units_active", lambda *a, **k: False)
    backup_dir = tmp_path / "backups"
    reg = InMemoryTenantRegistry()
    reg.create_tenant(Tenant(id="tenant-a", name="Tenant A"))
    reg.create_user(User(id="u_admin", tenant_id="tenant-a", email="a@x.com", role="admin"))
    registry = build_registry()
    settings_repo = InMemoryAppSettingsRepository()
    registry.register(AppSettingsRepository, settings_repo)  # type: ignore[type-abstract]
    audit = InMemoryAuditLogRepository()
    registry.register(AuditLogRepository, audit)  # type: ignore[type-abstract]
    registry.register(TenantRegistry, reg)  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={"tok-platform": "tenant-a"},
        backup_dir=str(backup_dir),
        files_root=str(tmp_path / "files"),
        _env_file=None,
    )
    client = TestClient(create_app(settings=settings, registry=registry))
    return client, backup_dir / "status", audit


def test_backup_auth_and_platform_admin_required(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, status_dir, _ = _build(tmp_path, monkeypatch)
    assert client.post(BACKUP_URL, json={"leg": "local"}).status_code == 401
    non_platform = client.post(
        BACKUP_URL, json={"leg": "local"}, headers=_tenant_admin_jwt()
    )
    assert non_platform.status_code == 403
    assert not (status_dir / "requests" / "backup.request").exists()


def test_backup_writes_exact_request_and_rejects_second_without_overwrite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, status_dir, audit = _build(tmp_path, monkeypatch)
    first = client.post(BACKUP_URL, json={"leg": "local"}, headers=PLATFORM_AUTH)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["accepted"] is True and body["leg"] == "local"
    assert re.fullmatch(r"[0-9a-f]{32}", body["request_id"])

    req_file = status_dir / "requests" / "backup.request"
    original_text = req_file.read_text(encoding="utf-8")
    payload = json.loads(original_text)
    assert set(payload) == {"leg", "request_id", "requested_at", "actor"}
    assert payload["leg"] == "local" and payload["request_id"] == body["request_id"]
    assert payload["actor"] == "tenant-a"
    assert payload["requested_at"].endswith("Z")
    assert stat.S_IMODE(req_file.stat().st_mode) == 0o644

    second = client.post(BACKUP_URL, json={"leg": "azure"}, headers=PLATFORM_AUTH)
    assert second.status_code == 429
    assert req_file.read_text(encoding="utf-8") == original_text
    assert len(audit.list_events("tenant-a", limit=10)) == 1


def test_backup_active_sentinel_units_and_bad_leg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, status_dir, _ = _build(tmp_path, monkeypatch)
    bad = client.post(BACKUP_URL, json={"leg": "offsite"}, headers=PLATFORM_AUTH)
    assert bad.status_code == 422
    assert not (status_dir / "requests" / "backup.request").exists()

    status_dir.mkdir(parents=True)
    active_path = status_dir / "active-backup.json"
    active_path.write_text(
        json.dumps({"leg": "azure", "started_at": datetime.now(UTC).isoformat()}),
        encoding="utf-8",
    )
    running = client.post(BACKUP_URL, json={"leg": "local"}, headers=PLATFORM_AUTH)
    assert running.status_code == 429 and "running" in running.json()["detail"]

    stale_ts = (datetime.now(UTC) - timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
    active_path.write_text(
        json.dumps({"leg": "local", "started_at": stale_ts}), encoding="utf-8"
    )
    stale_ok = client.post(BACKUP_URL, json={"leg": "azure"}, headers=PLATFORM_AUTH)
    assert stale_ok.status_code == 200 and stale_ok.json()["leg"] == "azure"
    (status_dir / "requests" / "backup.request").unlink()

    monkeypatch.setattr(drp_support, "systemd_units_active", lambda *a, **k: True)
    assert client.post(BACKUP_URL, json={"leg": "local"}, headers=PLATFORM_AUTH).status_code == 429


def test_backup_oserror_returns_503_without_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, status_dir, _ = _build(tmp_path, monkeypatch)

    def _boom(*args: object, **kwargs: object) -> None:
        raise OSError(f"permission denied on {status_dir}/requests")

    monkeypatch.setattr(drp_support, "write_request_file_exclusive", _boom)
    resp = client.post(BACKUP_URL, json={"leg": "local"}, headers=PLATFORM_AUTH)
    assert resp.status_code == 503
    assert str(tmp_path) not in resp.text and "permission denied" not in resp.text


def test_exclusive_writer_never_overwrites_existing_target(tmp_path: Path) -> None:
    drp_support.write_request_file_exclusive(tmp_path, "x.request", {"n": 1})
    with pytest.raises(FileExistsError):
        drp_support.write_request_file_exclusive(tmp_path, "x.request", {"n": 2})
    assert json.loads((tmp_path / "x.request").read_text()) == {"n": 1}
    assert list(tmp_path.glob("*.tmp")) == []


def test_restore_points_refresh_pending_and_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, status_dir, _ = _build(tmp_path, monkeypatch)
    assert (
        client.post(REFRESH_URL, headers=_tenant_admin_jwt()).status_code == 403
    )
    first = client.post(REFRESH_URL, headers=PLATFORM_AUTH)
    assert first.status_code == 200 and first.json()["accepted"] is True
    req_file = status_dir / "requests" / "refresh-points.request"
    payload = json.loads(req_file.read_text())
    assert set(payload) == {"requested_at"} and payload["requested_at"].endswith("Z")
    original = req_file.read_text()
    second = client.post(REFRESH_URL, headers=PLATFORM_AUTH)
    assert second.status_code == 429
    assert req_file.read_text() == original


def test_scoped_drill_default_and_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, status_dir, _ = _build(tmp_path, monkeypatch)
    assert client.post(DRILL_URL, json={"scope": "bogus"}, headers=PLATFORM_AUTH).status_code == 422
    assert (
        client.post(DRILL_URL, json={"scope": "azure"}, headers=_tenant_admin_jwt()).status_code
        == 403
    )

    no_body = client.post(DRILL_URL, headers=PLATFORM_AUTH)
    assert no_body.status_code == 200
    req_file = status_dir / "requests" / "drill.request"
    payload = json.loads(req_file.read_text())
    assert payload["scope"] == "all" and payload["actor"] == "tenant-a"
    req_file.unlink()

    scoped = client.post(DRILL_URL, json={"scope": "azure"}, headers=PLATFORM_AUTH)
    assert scoped.status_code == 200
    assert json.loads(req_file.read_text())["scope"] == "azure"
