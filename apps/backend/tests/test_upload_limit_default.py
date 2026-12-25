from __future__ import annotations

from pathlib import Path

from doktok_api.main import create_app
from doktok_contracts.ports import AppSettingsRepository, AuditLogRepository
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_core.settings.inmemory import InMemoryAppSettingsRepository
from fastapi.testclient import TestClient

TOKENS = {"tok-a": "tenant-a"}
AUTH = {"Authorization": "Bearer tok-a"}


def test_default_per_file_cap_is_40mb_and_39mb_file_uploads(tmp_path: Path) -> None:
    registry = build_registry()
    registry.register(AppSettingsRepository, InMemoryAppSettingsRepository())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test", tenant_tokens=TOKENS, files_root=str(tmp_path), _env_file=None
    )
    assert settings.max_request_mb == 40
    assert settings.max_upload_mb >= settings.max_upload_files * settings.max_request_mb

    client = TestClient(create_app(settings=settings, registry=registry))
    payload = b"x" * (39 * 1024 * 1024)  # 39 MiB < 40 MiB cap
    resp = client.post(
        "/api/v1/ingestion/upload",
        files=[("files", ("large39.pdf", payload, "application/pdf"))],
        headers=AUTH,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] == ["large39.pdf"] and body["rejected"] == []
