#!/usr/bin/env python3
"""Atomic, lock-serialized updater for the pg freshness sentinels (#1229).

Every writer of ``pg.json`` (`lib.sh:update_pg_base_status` and `pg-wal-freshness.sh`) and any
key-patch caller routes through this single stdlib helper. It holds an exclusive ``fcntl.flock``
on ``<status_dir>/.pg.lock`` around the ENTIRE read -> compute/merge -> fsync + os.replace cycle,
using a unique ``tempfile.mkstemp`` path (never a fixed ``.tmp`` filename) so concurrent writers
never crash with FileNotFoundError or clobber each other's disjoint fields.

Modes (env ``PG_UPDATE_MODE``):
  patch (default): merge JSON object patch from ``PG_STATUS_PATCH`` env or stdin.
  base:            apply base-backup attempt fields (BASE_OK, BASE_DETAIL, BASE_NOW, BASE_EXTRA).
  wal:             apply WAL + base health fields (PG_TS, PG_LAG, ... , PG_INFO_JSON) computed
                   from the freshly-locked `pg.json`, and also write `pg_base.json`.
"""

from __future__ import annotations

import contextlib
import datetime
import fcntl
import json
import os
import sys
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any


@contextlib.contextmanager
def _locked(path: Path) -> Iterator[int]:
    lock_path = path.parent / ".pg.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield fd
    finally:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _read_dict(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".pg.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def _epoch_from_iso(val: str) -> int:
    try:
        return int(datetime.datetime.fromisoformat(val.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def _iso_from_epoch(ep: int) -> str:
    return datetime.datetime.fromtimestamp(int(ep), datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _apply_base(data: dict[str, Any], env: dict[str, str]) -> dict[str, Any]:
    now = env["BASE_NOW"]
    base_ok = env["BASE_OK"] == "true"
    data["leg"] = "pg"
    data.setdefault("last_run_at", now)
    data["detail"] = env["BASE_DETAIL"]
    data["base_backup_ok"] = base_ok
    if base_ok:
        data["base_backup_at"] = now
        data["base_backup_error_at"] = ""
    else:
        data["base_backup_error_at"] = now
        data["ok"] = False
    extra_raw = env.get("BASE_EXTRA") or ""
    if extra_raw:
        with contextlib.suppress(ValueError):
            frag = json.loads("{" + extra_raw + "}")
            if isinstance(frag, dict):
                data.update(frag)
    return data


def _apply_wal(data: dict[str, Any], env: dict[str, str]) -> tuple[dict[str, Any], dict[str, Any]]:
    now_s = int(time.time())
    lag = int(env["PG_LAG"])
    failed_count = int(env["PG_FAILED_COUNT"])
    failed_age = int(env["PG_FAILED_AGE"])
    wal_ok = not (failed_count > 0 and failed_age < lag)

    raw_base_at = data.get("base_backup_at")
    base_at = raw_base_at if isinstance(raw_base_at, str) else ""
    raw_err_at = data.get("base_backup_error_at")
    base_error_at = raw_err_at if isinstance(raw_err_at, str) else ""
    prev_base_ok = data.get("base_backup_ok", True)
    base_ok = prev_base_ok if isinstance(prev_base_ok, bool) else True
    base_note = "base backup recorded"

    raw_info = env.get("PG_INFO_JSON") or ""
    if raw_info.strip():
        with contextlib.suppress(Exception):
            stanzas = json.loads(raw_info)
            stanza = stanzas[0] if isinstance(stanzas, list) and stanzas else {}
            status = stanza.get("status") or {}
            code = status.get("code", 0)
            backups = stanza.get("backup") or []
            if backups:
                ts_stop = (backups[-1].get("timestamp") or {}).get("stop")
                if ts_stop is not None:
                    base_at = _iso_from_epoch(int(ts_stop))
            if code not in (0, None):
                base_ok = False
                base_note = f"pgBackRest stanza status error: {status.get('message', code)}"
            elif not backups:
                base_ok = False
                base_note = "pgBackRest reports no base backup"

    if base_error_at and _epoch_from_iso(base_error_at) > _epoch_from_iso(base_at):
        base_ok = False
        base_note = "last pg base backup attempt failed"

    base_age = now_s - _epoch_from_iso(base_at) if base_at else None
    max_base_age = int(env["PG_BASE_MAX_AGE"])
    if base_at and base_age is not None and base_age > max_base_age:
        base_ok = False
        base_note = f"base backup stale ({base_age}s > {max_base_age}s)"
    elif not base_at:
        base_ok = False
        base_note = "no successful base backup timestamp recorded"

    prev_size = data.get("size") if isinstance(data.get("size"), str) else ""
    prev_id = data.get("backup_id") if isinstance(data.get("backup_id"), str) else ""
    detail = f"WAL archiving (base: {prev_id or 'unknown'}, base_ok={str(base_ok).lower()})"
    if not base_ok:
        detail = f"{detail} - {base_note}"

    out = dict(data)
    out.update(
        {
            "leg": "pg",
            "ok": wal_ok and base_ok,
            "wal_ok": wal_ok,
            "last_run_at": env["PG_TS"],
            "wal_lag_s": lag,
            "detail": detail,
            "size": prev_size,
            "backup_id": prev_id,
            "base_backup_at": base_at,
            "base_backup_ok": base_ok,
            "base_backup_age_s": base_age,
            "base_backup_error_at": base_error_at,
        }
    )
    base_sentinel = {
        "leg": "pg_base",
        "ok": base_ok,
        "last_run_at": base_at,
        "base_backup_age_s": base_age,
        "detail": base_note,
    }
    return out, base_sentinel


def update(path: Path, mode: str, env: dict[str, str], stdin_text: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _locked(path):
        data = _read_dict(path)
        if mode == "patch":
            raw = (
                env.get("PG_STATUS_PATCH") if env.get("PG_STATUS_PATCH") is not None else stdin_text
            )
            patch = json.loads(raw or "{}")
            if not isinstance(patch, dict):
                raise SystemExit("patch must be a JSON object")
            data.update(patch)
            _atomic_write(path, data)
        elif mode == "base":
            _atomic_write(path, _apply_base(data, env))
        elif mode == "wal":
            out, base_sentinel = _apply_wal(data, env)
            _atomic_write(path, out)
            base_path = Path(env.get("PG_BASE_SENTINEL") or str(path.parent / "pg_base.json"))
            _atomic_write(base_path, base_sentinel)
        else:
            raise SystemExit(f"unknown PG_UPDATE_MODE: {mode}")


def main() -> None:
    args = sys.argv[1:]
    if not args:
        raise SystemExit("usage: update_pg_status.py <pg.json path>")
    mode = os.environ.get("PG_UPDATE_MODE", "patch")
    stdin_text = sys.stdin.read() if not sys.stdin.isatty() else ""
    update(Path(args[0]), mode, dict(os.environ), stdin_text)


if __name__ == "__main__":
    main()
