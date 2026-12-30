"""Read-only DRP (Disaster Recovery Plan) settings endpoint (#368)."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import AppSettingsRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_core.settings.inmemory import InMemoryAppSettingsRepository
from fastapi.testclient import TestClient

TOKENS = {"tok-a": "tenant-a"}
AUTH = {"Authorization": "Bearer tok-a"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _client(repo: InMemoryAppSettingsRepository, **settings_kw: object) -> TestClient:
    registry = build_registry()
    registry.register(AppSettingsRepository, repo)  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None, **settings_kw)  # type: ignore[arg-type,call-arg]
    return TestClient(create_app(settings=settings, registry=registry))


def test_drp_requires_auth() -> None:
    assert _client(InMemoryAppSettingsRepository()).get("/api/v1/settings/drp").status_code == 401


def test_unknown_when_no_status_source() -> None:
    body = _client(InMemoryAppSettingsRepository()).get("/api/v1/settings/drp", headers=AUTH).json()
    assert body["read_only"] is True
    assert body["status"]["status_source_available"] is False
    assert body["status"]["files"]["state"] == "unknown"


def test_states_derived_from_sentinels() -> None:
    now = datetime.now(UTC)
    repo = InMemoryAppSettingsRepository()
    repo.backup_status = {
        "files": {"ok": True, "last_run_at": _iso(now), "detail": "restic"},
        "pg": {"ok": False, "last_run_at": _iso(now), "detail": "failed"},
        "offsite": {"ok": True, "last_run_at": _iso(now - timedelta(hours=80)), "detail": "sync"},
    }
    body = _client(repo).get("/api/v1/settings/drp", headers=AUTH).json()
    s = body["status"]
    assert s["status_source_available"] is True
    assert s["files"]["state"] == "ok"
    assert s["pg"]["state"] == "failed"
    assert s["offsite"]["state"] == "stale"  # 80h > 3x the 24h daily offsite RPO
    assert s["drill"]["state"] == "unknown"  # absent leg


def test_backup_metrics_surfaced_from_sentinel() -> None:
    """size/file_count/backup_id captured by the backup scripts pass through to the DRP (#380)."""
    now = datetime.now(UTC)
    repo = InMemoryAppSettingsRepository()
    repo.backup_status = {
        "files": {
            "ok": True,
            "last_run_at": _iso(now),
            "detail": "restic snapshot",
            "size": "662 MiB",
            "file_count": 287,
            "backup_id": "a1b2c3d4e5f60718",
        },
        "pg": {
            "ok": True,
            "last_run_at": _iso(now),
            "detail": "pgbackrest full",
            "size": "1.2 GiB",
            "backup_id": "20260625-120000F",
        },
    }
    s = _client(repo).get("/api/v1/settings/drp", headers=AUTH).json()["status"]
    assert s["files"]["size"] == "662 MiB"
    assert s["files"]["file_count"] == 287
    assert s["files"]["backup_id"] == "a1b2c3d4e5f60718"
    assert s["pg"]["size"] == "1.2 GiB"
    assert s["pg"]["file_count"] is None  # pg has no file count
    assert s["pg"]["backup_id"] == "20260625-120000F"


def test_config_booleans_no_secret_values() -> None:
    repo = InMemoryAppSettingsRepository()
    client = _client(
        repo,
        backup_dir="/var/lib/doktok/backups",
        deploy_mode="compose",
        azure_container="doktok-backups",
        azure_immutable=True,
        restic_password="rp",  # pragma: allowlist secret
        pgbackrest_cipher_pass="pp",
        azure_sas="sas-value",
    )
    resp = client.get("/api/v1/settings/drp", headers=AUTH)
    body = resp.json()
    cfg = body["config"]
    assert cfg["repo_location"] == "/var/lib/doktok/backups"
    assert cfg["deploy_mode"] == "compose"
    assert cfg["azure_container"] == "doktok-backups" and cfg["immutability_enabled"] is True
    assert cfg["encryption_keys_configured"] is True and cfg["azure_credentials_configured"] is True
    # The actual secret value must never appear anywhere in the response - only the boolean.
    assert "sas-value" not in resp.text


def test_offsite_sublegs_keys_and_schedule_from_new_sentinels(tmp_path: Path) -> None:
    now = datetime.now(UTC)
    repo = InMemoryAppSettingsRepository()
    repo.backup_status = {
        "files": {"ok": True, "last_run_at": _iso(now), "detail": "restic"},
        "pg": {"ok": True, "last_run_at": _iso(now), "detail": "restic pg"},
        "offsite": {
            "ok": False,
            "last_run_at": _iso(now),
            "detail": "db archive upload failed",
            "files_sync_ok": True,
            "files_sync_at": _iso(now),
            "files_synced_bytes": 2 * 1024**3,
            "db_archive_ok": False,
            "db_archive_at": _iso(now),
            "restic_key_configured": True,
            "archive_key_configured": True,
            "versioning_enabled": True,
            "recovery_kit_ok": False,
        },
    }
    client = _client(repo, backup_dir=str(tmp_path), azure_sas="sas", pgbackrest_cipher_pass="")
    body = client.get("/api/v1/settings/drp", headers=AUTH).json()
    s, cfg = body["status"], body["config"]
    assert s["offsite"]["state"] == "failed"
    assert s["offsite_files"]["state"] == "ok"
    assert s["offsite_files"]["size"] != ""
    assert s["offsite_db"]["state"] == "failed"
    assert "failed" in s["offsite_db"]["detail"]
    assert cfg["encryption_keys_configured"] is True
    assert cfg["versioning_enabled"] is True
    assert cfg["local_schedule_label"] == "Every 4 hours"
    assert cfg["azure_schedule_label"] == "Daily 03:30"
    assert s["recovery_kit_ok"] is False
    for field in ("next_local_at", "next_azure_at"):
        ts = datetime.fromisoformat(s[field].replace("Z", "+00:00"))
        assert ts > now
    next_local = datetime.fromisoformat(s["next_local_at"].replace("Z", "+00:00"))
    assert next_local.minute == 10 and next_local.hour % 4 == 0

    # Legacy offsite sentinel without split keys falls back to offsite leg status.
    repo.backup_status = {
        "offsite": {"ok": True, "last_run_at": _iso(now), "detail": "legacy"}
    }
    legacy = client.get("/api/v1/settings/drp", headers=AUTH).json()["status"]
    assert legacy["offsite_files"]["state"] == legacy["offsite"]["state"]
    assert legacy["offsite_db"]["state"] == legacy["offsite"]["state"]


def test_maintenance_and_active_backup_guard(tmp_path: Path) -> None:
    status_dir = tmp_path / "status"
    status_dir.mkdir(parents=True)
    (status_dir / "maintenance.flag").write_text("", encoding="utf-8")
    (status_dir / "active-backup.json").write_text(
        f'{{"leg": "local", "started_at": "{_iso(datetime.now(UTC))}"}}', encoding="utf-8"
    )
    client = _client(InMemoryAppSettingsRepository(), backup_dir=str(tmp_path))
    s = client.get("/api/v1/settings/drp", headers=AUTH).json()["status"]
    assert s["maintenance"] is True and s["active_backup"] == "local"

    stale = (datetime.now(UTC) - timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
    (status_dir / "active-backup.json").write_text(
        f'{{"leg": "azure", "started_at": "{stale}"}}', encoding="utf-8"
    )
    s2 = client.get("/api/v1/settings/drp", headers=AUTH).json()["status"]
    assert s2["maintenance"] is True and s2["active_backup"] is None


def test_restore_points_index_listing_filter_limit_and_key_match(tmp_path: Path) -> None:
    import json

    from doktok_core.backup.fingerprint import secrets_key_fingerprint

    secret = "restore-points-secret-key-0123456789"
    fp = secrets_key_fingerprint(secret)
    now = datetime.now(UTC)
    status_dir = tmp_path / "status"
    status_dir.mkdir(parents=True)
    index_path = status_dir / "restore-points.json"
    client = _client(InMemoryAppSettingsRepository(), backup_dir=str(tmp_path), secrets_key=secret)

    missing = client.get("/api/v1/settings/drp/restore-points", headers=AUTH)
    assert missing.status_code == 200 and missing.json()["source_available"] is False

    local_id_1 = "a" * 40
    local_id_2 = "b" * 40
    index_path.write_text(
        json.dumps(
            {
                "updated_at": _iso(now),
                "local": [
                    {
                        "id": local_id_1,
                        "short_id": "aaaaaaaa",
                        "created_at": _iso(now - timedelta(minutes=5)),
                        "size_bytes": 1234,
                        "migration_head": "0042",
                        "secrets_key_fingerprint": fp,
                    },
                    {
                        "id": local_id_2,
                        "short_id": "bbbbbbbb",
                        "created_at": _iso(now - timedelta(minutes=1)),
                        "secrets_key_fingerprint": "0" * 64,
                    },
                ],
                "azure": [
                    {
                        "id": "2026-12-30T033012Z",
                        "created_at": _iso(now - timedelta(hours=2)),
                        "archive_bytes": 555,
                        "secrets_key_fingerprint": fp,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    resp = client.get("/api/v1/settings/drp/restore-points", headers=AUTH)
    assert resp.status_code == 200
    body = resp.json()
    assert body["source_available"] is True and body["updated_at"] is not None
    assert [p["id"] for p in body["local"]] == [local_id_1, local_id_2]
    assert body["local"][0]["secrets_key_match"] is True
    assert body["local"][1]["secrets_key_match"] is False
    assert 0 <= body["local"][0]["age_seconds"] < 600
    assert body["azure"][0]["archive_bytes"] == 555
    assert secret not in resp.text and fp not in resp.text

    only_local = client.get(
        "/api/v1/settings/drp/restore-points?source=local&limit=1", headers=AUTH
    ).json()
    assert len(only_local["local"]) == 1 and only_local["azure"] == []
    assert (
        client.get(
            "/api/v1/settings/drp/restore-points?source=bogus", headers=AUTH
        ).status_code
        == 422
    )
    assert (
        client.get("/api/v1/settings/drp/restore-points?limit=0", headers=AUTH).status_code == 422
    )

    index_path.write_text("not json", encoding="utf-8")
    assert (
        client.get("/api/v1/settings/drp/restore-points", headers=AUTH).json()["source_available"]
        is False
    )
