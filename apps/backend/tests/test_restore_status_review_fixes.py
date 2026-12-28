"""Restore apply/status single-flight & stale reconciliation tests (#1228).

Runs the FastAPI TestClient against tmp_path status/export dirs with `systemctl` mocked via
`subprocess.run`; never touches systemd or a real restore.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import AppSettingsRepository, AuditLogRepository
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.backup import restore as restore_mod
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_core.settings.inmemory import InMemoryAppSettingsRepository
from fastapi.testclient import TestClient

TOKENS = {"tok-a": "tenant-a"}
AUTH = {"Authorization": "Bearer tok-a"}
_SECRET = "unit-secret"  # pragma: allowlist secret
_REAL_RUN = subprocess.run


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _make_client(tmp_path: Path) -> tuple[TestClient, Path, Path]:
    export_dir = tmp_path / "exports"
    backup_dir = tmp_path / "backups"
    files_root = tmp_path / "files"
    files_root.mkdir(parents=True)
    registry = build_registry()
    registry.register(AppSettingsRepository, InMemoryAppSettingsRepository())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test",
        tenant_tokens=TOKENS,
        files_root=str(files_root),
        backup_dir=str(backup_dir),
        backup_export_dir=str(export_dir),
        secrets_key=_SECRET,
        max_restore_gb=50,
        _env_file=None,
    )
    client = TestClient(create_app(settings=settings, registry=registry))
    return client, export_dir, backup_dir


def _stage_validated(export_dir: Path, staged_id: str = "validated-rev") -> str:
    sdir = restore_mod.staging_dir(export_dir, staged_id)
    (sdir / "extracted").mkdir(parents=True, exist_ok=True)
    restore_mod._mark_validated(sdir, "tenant-a")  # noqa: SLF001
    return staged_id


def _mock_systemctl(monkeypatch: pytest.MonkeyPatch, active: bool) -> None:
    def fake_run(args: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        if isinstance(args, list) and args and args[0] == "systemctl":
            return subprocess.CompletedProcess(
                args, 0 if active else 3, stdout="active\n" if active else "inactive\n", stderr=""
            )
        return _REAL_RUN(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)


def _apply(client: TestClient, staged_id: str) -> Any:
    return client.post(
        f"/api/v1/settings/backup/restore/{staged_id}/apply",
        json={"confirm": True},
        headers=AUTH,
    )


def _write_status(backup_dir: Path, **overrides: Any) -> None:
    sdir = backup_dir / "status"
    sdir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload: dict[str, Any] = {
        "state": "applying",
        "step": "db",
        "detail": "",
        "restore_id": "old-restore",
        "started_at": now,
        "updated_at": now,
        "finished_at": "",
    }
    payload.update(overrides)
    (sdir / "restore.json").write_text(json.dumps(payload), encoding="utf-8")


def test_apply_writes_request_and_status_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_systemctl(monkeypatch, active=False)
    client, export_dir, backup_dir = _make_client(tmp_path)
    staged_id = _stage_validated(export_dir)
    monkeypatch.setenv("DOKTOK_RESTORE_LOCK_FILE", str(tmp_path / "restore.lock"))

    real_replace = os.replace
    replaced: list[Path] = []

    def spy_replace(src: Any, dst: Any) -> None:
        src_p, dst_p = Path(src), Path(dst)
        assert src_p.parent == dst_p.parent  # sibling temp file -> atomic rename on same fs
        replaced.append(dst_p)
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy_replace)
    resp = _apply(client, staged_id)
    assert resp.status_code == 200, resp.text

    req_path = backup_dir / "status" / "requests" / "restore.request"
    status_path = backup_dir / "status" / "restore.json"
    assert req_path in replaced and status_path in replaced
    assert not list(backup_dir.rglob("*.tmp"))  # no leftover temp files

    req = json.loads(req_path.read_text(encoding="utf-8"))
    st = json.loads(status_path.read_text(encoding="utf-8"))
    assert req["staged_id"] == staged_id and req["restore_id"] == resp.json()["restore_id"]
    assert req["request_id"] == req["restore_id"]
    assert st["restore_id"] == req["restore_id"] and st["state"] == "applying"
    assert st["updated_at"] and "passphrase" not in req_path.read_text(encoding="utf-8")
    assert (req_path.stat().st_mode & 0o777) == 0o600
    assert (status_path.stat().st_mode & 0o777) == 0o644

    # Rapid second POST is single-flighted while fresh / request file still pending.
    resp2 = _apply(client, staged_id)
    assert resp2.status_code == 409


def test_active_unit_409s_even_with_old_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_systemctl(monkeypatch, active=True)
    client, export_dir, backup_dir = _make_client(tmp_path)
    staged_id = _stage_validated(export_dir)
    monkeypatch.setenv("DOKTOK_RESTORE_LOCK_FILE", str(tmp_path / "restore.lock"))
    old = (datetime.now(UTC) - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_status(backup_dir, started_at=old, updated_at=old)
    (backup_dir / "status" / "requests").mkdir(parents=True)
    # Even with no request file on disk (ExecStartPre consumed it), active unit blocks.
    resp = _apply(client, staged_id)
    assert resp.status_code == 409
    assert (
        json.loads((backup_dir / "status" / "restore.json").read_text())["restore_id"]
        == "old-restore"
    )


def test_stale_applying_with_inactive_unit_reconciles_and_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_systemctl(monkeypatch, active=False)
    client, export_dir, backup_dir = _make_client(tmp_path)
    staged_id = _stage_validated(export_dir)
    monkeypatch.setenv("DOKTOK_RESTORE_LOCK_FILE", str(tmp_path / "restore.lock"))
    old = (datetime.now(UTC) - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_status(backup_dir, state="applying", step="db", started_at=old, updated_at=old)

    resp = _apply(client, staged_id)
    assert resp.status_code == 200, resp.text
    st = json.loads((backup_dir / "status" / "restore.json").read_text())
    assert st["restore_id"] == resp.json()["restore_id"] and st["restore_id"] != "old-restore"


def test_queued_stale_timeout_shorter_than_applying(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_systemctl(monkeypatch, active=False)
    client, export_dir, backup_dir = _make_client(tmp_path)
    staged_id = _stage_validated(export_dir)
    monkeypatch.setenv("DOKTOK_RESTORE_LOCK_FILE", str(tmp_path / "restore.lock"))

    # 45s old queued state (< 90s applying timeout, > 30s queued timeout) -> stale, retry accepted.
    old45 = (datetime.now(UTC) - timedelta(seconds=45)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_status(backup_dir, state="applying", step="queued", started_at=old45, updated_at=old45)
    assert _apply(client, staged_id).status_code == 200

    # Fresh 5s queued state with unit inactive and lock free -> still within grace -> 409.
    (backup_dir / "status" / "requests" / "restore.request").unlink(missing_ok=True)
    old5 = (datetime.now(UTC) - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_status(backup_dir, state="applying", step="queued", started_at=old5, updated_at=old5)
    assert _apply(client, staged_id).status_code == 409


def test_lock_held_by_live_process_blocks_even_when_stale_and_unit_inactive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_systemctl(monkeypatch, active=False)
    client, export_dir, backup_dir = _make_client(tmp_path)
    staged_id = _stage_validated(export_dir)
    lock_file = tmp_path / "restore.lock"
    monkeypatch.setenv("DOKTOK_RESTORE_LOCK_FILE", str(lock_file))
    old = (datetime.now(UTC) - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_status(backup_dir, state="applying", step="db", started_at=old, updated_at=old)

    fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert _apply(client, staged_id).status_code == 409
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_stale_request_file_without_unit_active_is_overwritten_atomically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_systemctl(monkeypatch, active=False)
    client, export_dir, backup_dir = _make_client(tmp_path)
    staged_id = _stage_validated(export_dir)
    monkeypatch.setenv("DOKTOK_RESTORE_LOCK_FILE", str(tmp_path / "restore.lock"))

    req_dir = backup_dir / "status" / "requests"
    req_dir.mkdir(parents=True)
    req_file = req_dir / "restore.request"
    req_file.write_text('{"staged_id":"stale-old","restore_id":"old1"}', encoding="utf-8")
    old_ts = (datetime.now(UTC) - timedelta(seconds=120)).timestamp()
    os.utime(req_file, (old_ts, old_ts))
    _write_status(
        backup_dir,
        state="applying",
        step="queued",
        started_at="2020-01-01T00:00:00Z",
        updated_at="2020-01-01T00:00:00Z",
    )

    resp = _apply(client, staged_id)
    assert resp.status_code == 200, resp.text
    assert json.loads(req_file.read_text(encoding="utf-8"))["staged_id"] == staged_id
