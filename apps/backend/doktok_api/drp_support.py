"""Pure helpers for the DRP status, backup-trigger, and point-recovery endpoints (#1348).

Only stdlib + contract models are used. All readers are defensive against partial/corrupt host
sentinels and never raise OSError/ValueError to callers; request writers never overwrite an existing
request file (``os.link`` gives atomic create-if-absent semantics).
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from doktok_contracts.schemas import RestoreStepStatus

_MAX_JSON_BYTES = 4 * 1024 * 1024
ACTIVE_BACKUP_MAX_AGE_SECONDS = 3 * 3600.0

_LOCAL_POINT_RE = re.compile(r"^[0-9a-f]{8,64}$")
_AZURE_POINT_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{6}Z$")
_RESTORE_STEP_STATES = frozenset({"pending", "running", "done", "failed"})


def status_dir_for(backup_dir: str) -> Path:
    return Path(f"{backup_dir.rstrip('/')}/status")


def maintenance_active(backup_dir: str) -> bool:
    try:
        return (status_dir_for(backup_dir) / "maintenance.flag").is_file()
    except OSError:
        return False


def read_json_object(path: Path, *, max_bytes: int = _MAX_JSON_BYTES) -> dict[str, Any] | None:
    try:
        with path.open("rb") as fh:
            data = fh.read(max_bytes + 1)
        if len(data) > max_bytes:
            return None
        parsed = json.loads(data.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    if not isinstance(parsed, dict):
        return None
    return cast(dict[str, Any], parsed)


def load_restore_points_index(status_dir: Path) -> dict[str, Any] | None:
    data = read_json_object(status_dir / "restore-points.json")
    if data is None:
        return None
    if not isinstance(data.get("local"), list) or not isinstance(data.get("azure"), list):
        return None
    return data


def parse_iso_dt(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def age_seconds(created_at: datetime | None, now: datetime) -> int | None:
    if created_at is None:
        return None
    return max(0, int((now - created_at).total_seconds()))


def active_backup_leg(
    status_dir: Path,
    *,
    max_age_seconds: float = ACTIVE_BACKUP_MAX_AGE_SECONDS,
    now: datetime | None = None,
) -> str | None:
    """Leg from a fresh active-backup.json, ignoring stale files left by a crashed host (>3h)."""
    path = status_dir / "active-backup.json"
    raw = read_json_object(path)
    if raw is None:
        return None
    leg = raw.get("leg")
    if leg not in ("local", "azure"):
        return None
    now_dt = now or datetime.now(UTC)
    ts = parse_iso_dt(raw.get("started_at"))
    if ts is not None:
        if (now_dt - ts).total_seconds() > max_age_seconds:
            return None
    else:
        try:
            mtime_age = now_dt.timestamp() - path.stat().st_mtime
        except OSError:
            return None
        if mtime_age > max_age_seconds:
            return None
    return cast(str, leg)


def next_local_run(now: datetime) -> datetime:
    """Next 00:10/04:10/08:10/12:10/16:10/20:10 occurrence strictly after ``now`` (now's tz)."""
    for hour in (0, 4, 8, 12, 16, 20):
        candidate = now.replace(hour=hour, minute=10, second=0, microsecond=0)
        if candidate > now:
            return candidate
    tomorrow = now + timedelta(days=1)
    return tomorrow.replace(hour=0, minute=10, second=0, microsecond=0)


def next_azure_run(now: datetime) -> datetime:
    """Next daily 03:30 occurrence strictly after ``now`` (now's tz)."""
    today = now.replace(hour=3, minute=30, second=0, microsecond=0)
    if today > now:
        return today
    tomorrow = now + timedelta(days=1)
    return tomorrow.replace(hour=3, minute=30, second=0, microsecond=0)


def human_bytes(value: object) -> str:
    if not isinstance(value, int | float) or isinstance(value, bool) or value < 0:
        return ""
    amount = float(value)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if amount < 1024.0 or unit == "TiB":
            return f"{int(amount)} {unit}" if unit == "B" else f"{amount:.1f} {unit}"
        amount /= 1024.0
    return ""


def write_request_file_exclusive(
    requests_dir: Path,
    filename: str,
    payload: dict[str, Any],
    *,
    tmp_prefix: str = ".drp-req-",
) -> None:
    """Atomically create ``requests_dir/filename`` mode 0644, failing if it already exists.

    A concurrent writer can never overwrite or partially observe another request: content is
    written and fsynced to a temp file in the same directory, then hard-linked into place
    (link fails with EEXIST when the target already exists).
    """
    requests_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(requests_dir), prefix=tmp_prefix, suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload))
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.link(tmp, requests_dir / filename)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def write_json_atomic(path: Path, payload: dict[str, Any], *, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".restore-", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload))
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def sign_preview_token(secret_material: str, source: str, point_id: str, scope: str) -> str:
    key = (secret_material or "doktok-drp-preview-fallback").encode()
    msg = f"{source}:{point_id}:{scope}".encode()
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def valid_point_id(source: str, point_id: str) -> bool:
    if source == "local":
        return _LOCAL_POINT_RE.fullmatch(point_id) is not None
    if source == "azure":
        return _AZURE_POINT_RE.fullmatch(point_id) is not None
    return False


def find_restore_point(
    index: dict[str, Any] | None, source: str, point_id: str
) -> tuple[dict[str, Any], str] | None:
    """Find a point by exact id (or unique local hex prefix); return (entry, canonical full id)."""
    if index is None or not valid_point_id(source, point_id):
        return None
    entries = index.get(source)
    if not isinstance(entries, list):
        return None
    candidates = [e for e in entries if isinstance(e, dict) and isinstance(e.get("id"), str)]
    for entry in candidates:
        if entry["id"] == point_id:
            return entry, str(entry["id"])
    if source == "local":
        prefixed = [e for e in candidates if str(e["id"]).startswith(point_id)]
        if len(prefixed) == 1:
            return prefixed[0], str(prefixed[0]["id"])
    return None


def systemd_units_active(units: tuple[str, ...], *, timeout: float = 3.0) -> bool:
    """Best-effort systemctl is-active probe; False where systemctl is unavailable or errors."""
    if shutil.which("systemctl") is None:
        return False
    for unit in units:
        try:
            proc = subprocess.run(
                ["systemctl", "is-active", unit],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0 and proc.stdout.strip() in ("active", "activating"):
            return True
    return False


def restore_progress(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    result = float(value)
    return result if 0.0 <= result <= 1.0 else None


def restore_steps(value: object) -> list[RestoreStepStatus]:
    if not isinstance(value, list):
        return []
    steps: list[RestoreStepStatus] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        key = item.get("key", "")
        label = item.get("label", "")
        state = item.get("state", "pending")
        if (
            not isinstance(key, str)
            or not isinstance(label, str)
            or not isinstance(state, str)
            or state not in _RESTORE_STEP_STATES
        ):
            continue
        steps.append(RestoreStepStatus(key=key, label=label, state=state))
    return steps
