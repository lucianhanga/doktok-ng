"""Point-in-time recovery preview/apply and restore status extensions (#1348)."""

from __future__ import annotations

import json
import os
import re
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from doktok_api import drp_support
from doktok_api.main import create_app
from doktok_contracts.ports import AppSettingsRepository, AuditLogRepository, TenantRegistry
from doktok_contracts.schemas import Tenant, User
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.backup.fingerprint import secrets_key_fingerprint
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_core.security.inmemory import InMemoryTenantRegistry
from doktok_core.security.sessions import issue_access_token
from doktok_core.settings.inmemory import InMemoryAppSettingsRepository
from fastapi.testclient import TestClient

JWT_SECRET = "drp-recovery-api-test-jwt-secret-32b"  # pragma: allowlist secret
SECRET = "drp-secrets-key-value-0123456789abcdef"  # pragma: allowlist secret
PLATFORM_AUTH = {"Authorization": "Bearer tok-platform"}
PREVIEW_URL = "/api/v1/settings/drp/recovery/preview"
APPLY_URL = "/api/v1/settings/drp/recovery/apply"
STATUS_URL = "/api/v1/settings/backup/restore/status"

LOCAL_ID = "9f3c2a1b" + "1234567890abcdef" * 2
LOCAL_MISMATCH_ID = "c" * 40
LOCAL_NO_FP_ID = "d" * 40
AZURE_ID = "2026-12-30T033012Z"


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


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_index(status_dir: Path) -> None:
    status_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)
    fp = secrets_key_fingerprint(SECRET)
    payload = {
        "updated_at": _iso(now),
        "local": [
            {
                "id": LOCAL_ID,
                "short_id": LOCAL_ID[:8],
                "files_snapshot_id": "e" * 40,
                "created_at": _iso(now - timedelta(hours=1)),
                "size_bytes": 4096,
                "migration_head": "0042",
                "secrets_key_fingerprint": fp,
            },
            {
                "id": LOCAL_MISMATCH_ID,
                "short_id": LOCAL_MISMATCH_ID[:8],
                "created_at": _iso(now - timedelta(hours=2)),
                "size_bytes": 2048,
                "secrets_key_fingerprint": "0" * 64,
            },
            {
                "id": LOCAL_NO_FP_ID,
                "created_at": _iso(now - timedelta(hours=3)),
            },
        ],
        "azure": [
            {
                "id": AZURE_ID,
                "created_at": _iso(now - timedelta(hours=4)),
                "manifest_blob": f"db/manifest-{AZURE_ID}.json",
                "archive_blob": f"db/pg-{AZURE_ID}.pgdump.zst.enc",
                "archive_bytes": 8192,
                "archive_sha256": "f" * 64,
                "migration_head": "0042",
                "secrets_key_fingerprint": fp,
            }
        ],
    }
    (status_dir / "restore-points.json").write_text(json.dumps(payload), encoding="utf-8")


def _build(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[TestClient, Path, InMemoryAuditLogRepository]:
    monkeypatch.setattr(drp_support, "systemd_units_active", lambda *a, **k: False)
    backup_dir = root / "backups"
    status_dir = backup_dir / "status"
    _write_index(status_dir)

    reg = InMemoryTenantRegistry()
    reg.create_tenant(Tenant(id="tenant-a", name="Tenant A"))
    reg.create_user(User(id="u_admin", tenant_id="tenant-a", email="a@x.com", role="admin"))
    registry = build_registry()
    registry.register(AppSettingsRepository, InMemoryAppSettingsRepository())  # type: ignore[type-abstract]
    audit = InMemoryAuditLogRepository()
    registry.register(AuditLogRepository, audit)  # type: ignore[type-abstract]
    registry.register(TenantRegistry, reg)  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={"tok-platform": "tenant-a"},
        backup_dir=str(backup_dir),
        files_root=str(root / "files"),
        secrets_key=SECRET,
        _env_file=None,
    )
    return TestClient(create_app(settings=settings, registry=registry)), status_dir, audit


def test_preview_happy_local_azure_and_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = _build(tmp_path, monkeypatch)
    local = client.post(
        PREVIEW_URL,
        json={"source": "local", "point_id": LOCAL_ID, "scope": "both"},
        headers=PLATFORM_AUTH,
    )
    assert local.status_code == 200, local.text
    body = local.json()
    assert body["ok"] is True and body["secrets_key_match"] is True
    assert body["confirmation"] == f"RESTORE {LOCAL_ID[:8]}"
    assert re.fullmatch(r"[0-9a-f]{64}", body["preview_token"])
    assert body["estimated_bytes"] == 4096
    assert any("database" in s.lower() for s in body["steps"])
    assert any("files" in s.lower() for s in body["steps"])
    assert SECRET not in local.text

    prefixed = client.post(
        PREVIEW_URL,
        json={"source": "local", "point_id": LOCAL_ID[:12], "scope": "database"},
        headers=PLATFORM_AUTH,
    ).json()
    assert prefixed["point_id"] == LOCAL_ID  # canonical full snapshot id
    assert prefixed["confirmation"] == body["confirmation"]
    assert prefixed["preview_token"] != body["preview_token"]  # scope-bound token

    azure = client.post(
        PREVIEW_URL,
        json={"source": "azure", "point_id": AZURE_ID, "scope": "files"},
        headers=PLATFORM_AUTH,
    )
    assert azure.status_code == 200
    abody = azure.json()
    assert abody["confirmation"] == "RESTORE 2026-12-30"
    assert abody["estimated_bytes"] == 8192
    assert any("azcopy" in w for w in abody["warnings"])


def test_preview_404_422_key_mismatch_and_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = _build(tmp_path, monkeypatch)
    assert (
        client.post(
            PREVIEW_URL, json={"source": "local", "point_id": LOCAL_ID}, headers=_jwt("u_admin")
        ).status_code
        == 403
    )
    assert (
        client.post(PREVIEW_URL, json={"source": "local", "point_id": LOCAL_ID}).status_code == 401
    )
    assert (
        client.post(
            PREVIEW_URL, json={"source": "local", "point_id": "../foo"}, headers=PLATFORM_AUTH
        ).status_code
        == 422
    )
    assert (
        client.post(
            PREVIEW_URL, json={"source": "local", "point_id": "ZZZZZZZZ"}, headers=PLATFORM_AUTH
        ).status_code
        == 422
    )
    assert (
        client.post(
            PREVIEW_URL, json={"source": "azure", "point_id": LOCAL_ID}, headers=PLATFORM_AUTH
        ).status_code
        == 422
    )
    missing = client.post(
        PREVIEW_URL, json={"source": "local", "point_id": "deadbeef"}, headers=PLATFORM_AUTH
    )
    assert missing.status_code == 404 and "refresh" in missing.json()["detail"]

    mismatch = client.post(
        PREVIEW_URL, json={"source": "local", "point_id": LOCAL_MISMATCH_ID}, headers=PLATFORM_AUTH
    ).json()
    assert mismatch["ok"] is False and mismatch["secrets_key_match"] is False
    assert any("fingerprint mismatch" in w for w in mismatch["warnings"])

    no_fp = client.post(
        PREVIEW_URL, json={"source": "local", "point_id": LOCAL_NO_FP_ID}, headers=PLATFORM_AUTH
    ).json()
    assert no_fp["ok"] is True and no_fp["secrets_key_match"] is True
    assert any("verify key manually" in w for w in no_fp["warnings"])


def test_apply_happy_local_canonical_request_and_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, status_dir, audit = _build(tmp_path, monkeypatch)
    preview = client.post(
        PREVIEW_URL,
        json={"source": "local", "point_id": LOCAL_ID[:10], "scope": "both"},
        headers=PLATFORM_AUTH,
    ).json()
    applied = client.post(
        APPLY_URL,
        json={
            "source": "local",
            "point_id": LOCAL_ID[:10],
            "scope": "both",
            "preview_token": preview["preview_token"],
            "confirm": True,
            "confirmation": preview["confirmation"],
        },
        headers=PLATFORM_AUTH,
    )
    assert applied.status_code == 200, applied.text
    result = applied.json()
    assert result["accepted"] is True and re.fullmatch(r"[0-9a-f]{32}", result["restore_id"])

    req_file = status_dir / "requests" / "recovery.request"
    payload = json.loads(req_file.read_text())
    assert set(payload) == {
        "request_id",
        "source",
        "point_id",
        "scope",
        "confirm",
        "preview_token",
        "requested_at",
        "actor",
    }
    assert payload["point_id"] == LOCAL_ID
    assert re.fullmatch(r"^[0-9a-f]{8,64}$", payload["point_id"])
    assert payload["confirm"] is True and payload["scope"] == "both"
    assert payload["request_id"] == result["restore_id"]
    assert stat.S_IMODE(req_file.stat().st_mode) == 0o644

    restore_raw = json.loads((status_dir / "restore.json").read_text())
    assert restore_raw["state"] == "applying" and restore_raw["kind"] == "point"
    status = client.get(STATUS_URL, headers=PLATFORM_AUTH)
    assert status.status_code == 200
    sbody = status.json()
    assert sbody["state"] == "applying" and sbody["kind"] == "point" and sbody["progress"] == 0.0

    restore_raw["progress"] = 0.5
    restore_raw["steps"] = [
        {"key": "db", "label": "Restore DB", "state": "running"},
        {"key": "bad", "label": "Bad state", "state": "bogus"},
        "garbage",
    ]
    (status_dir / "restore.json").write_text(json.dumps(restore_raw))
    sbody2 = client.get(STATUS_URL, headers=PLATFORM_AUTH).json()
    assert sbody2["progress"] == 0.5
    assert sbody2["steps"] == [{"key": "db", "label": "Restore DB", "state": "running"}]
    assert len(audit.list_events("tenant-a", limit=10)) >= 1


def test_apply_happy_azure_canonical_ts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, status_dir, _ = _build(tmp_path / "azure-case", monkeypatch)
    preview = client.post(
        PREVIEW_URL,
        json={"source": "azure", "point_id": AZURE_ID, "scope": "database"},
        headers=PLATFORM_AUTH,
    ).json()
    resp = client.post(
        APPLY_URL,
        json={
            "source": "azure",
            "point_id": AZURE_ID,
            "scope": "database",
            "preview_token": preview["preview_token"],
            "confirm": True,
            "confirmation": preview["confirmation"],
        },
        headers=PLATFORM_AUTH,
    )
    assert resp.status_code == 200, resp.text
    payload = json.loads((status_dir / "requests" / "recovery.request").read_text())
    assert payload["point_id"] == AZURE_ID
    assert re.fullmatch(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{6}Z$", payload["point_id"])


def _valid_apply(client: TestClient, point_id: str = LOCAL_ID) -> dict[str, Any]:
    preview = client.post(
        PREVIEW_URL,
        json={"source": "local", "point_id": point_id, "scope": "both"},
        headers=PLATFORM_AUTH,
    ).json()
    return {
        "source": "local",
        "point_id": point_id,
        "scope": "both",
        "preview_token": preview["preview_token"],
        "confirm": True,
        "confirmation": preview["confirmation"],
    }


def test_apply_rejects_unconfirmed_bad_phrase_token_and_string_confirm(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, status_dir, _ = _build(tmp_path, monkeypatch)
    req_file = status_dir / "requests" / "recovery.request"

    unconfirmed = _valid_apply(client)
    unconfirmed["confirm"] = False
    assert client.post(APPLY_URL, json=unconfirmed, headers=PLATFORM_AUTH).status_code == 422

    string_confirm = _valid_apply(client)
    string_confirm["confirm"] = "true"
    assert client.post(APPLY_URL, json=string_confirm, headers=PLATFORM_AUTH).status_code == 422

    bad_phrase = _valid_apply(client)
    bad_phrase["confirmation"] = "RESTORE WRONG"
    assert client.post(APPLY_URL, json=bad_phrase, headers=PLATFORM_AUTH).status_code == 422

    bad_token = _valid_apply(client)
    bad_token["preview_token"] = "0" * 64
    assert client.post(APPLY_URL, json=bad_token, headers=PLATFORM_AUTH).status_code == 422

    wrong_scope = _valid_apply(client)
    wrong_scope["scope"] = "database"
    assert client.post(APPLY_URL, json=wrong_scope, headers=PLATFORM_AUTH).status_code == 422

    assert not req_file.exists()


def test_apply_key_mismatch_pending_maintenance_and_non_platform(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, status_dir, _ = _build(tmp_path, monkeypatch)
    req_file = status_dir / "requests" / "recovery.request"

    mismatch_body = _valid_apply(client, LOCAL_MISMATCH_ID)
    mismatch = client.post(APPLY_URL, json=mismatch_body, headers=PLATFORM_AUTH)
    assert mismatch.status_code == 409 and not req_file.exists()

    non_platform_apply = client.post(APPLY_URL, json=_valid_apply(client), headers=_jwt("u_admin"))
    assert non_platform_apply.status_code == 403
    assert not req_file.exists()

    req_file.parent.mkdir(parents=True, exist_ok=True)
    req_file.write_text('{"keep": true}', encoding="utf-8")
    pending = client.post(APPLY_URL, json=_valid_apply(client), headers=PLATFORM_AUTH)
    assert pending.status_code in (409, 429)
    assert req_file.read_text(encoding="utf-8") == '{"keep": true}'
    req_file.unlink()

    valid_body = _valid_apply(client)
    (status_dir / "maintenance.flag").write_text("", encoding="utf-8")
    # Middleware parks non-GET with 503 before routing; GET status stays readable.
    assert client.post(APPLY_URL, json=valid_body, headers=PLATFORM_AUTH).status_code == 503
    assert client.get(STATUS_URL, headers=PLATFORM_AUTH).status_code == 200
    assert client.get("/api/v1/caller/info", headers=PLATFORM_AUTH).json()["maintenance"] is True

    # Route-level guard is 409 (bypass middleware's 503 to exercise the route branch directly).
    monkeypatch.setattr("doktok_api.main._maintenance_active", lambda *a, **k: False)
    route_guard = client.post(APPLY_URL, json=valid_body, headers=PLATFORM_AUTH)
    assert route_guard.status_code == 409 and not req_file.exists()


def test_restore_status_legacy_defaults_and_recovery_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, status_dir, _ = _build(tmp_path, monkeypatch)
    (status_dir / "restore.json").write_text(
        json.dumps({"state": "done", "step": "verify", "detail": "ok", "restore_id": "r-old"}),
        encoding="utf-8",
    )
    body = client.get(STATUS_URL, headers=PLATFORM_AUTH).json()
    assert (
        body["state"] == "done"
        and body["kind"] == ""
        and body["progress"] is None
        and body["steps"] == []
    )

    def _boom(*args: object, **kwargs: object) -> None:
        raise OSError(f"cannot write {status_dir}/requests/recovery.request")

    monkeypatch.setattr(drp_support, "write_request_file_exclusive", _boom)
    resp = client.post(APPLY_URL, json=_valid_apply(client), headers=PLATFORM_AUTH)
    assert resp.status_code == 503 and str(tmp_path) not in resp.text
