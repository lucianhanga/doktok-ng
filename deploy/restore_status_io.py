#!/usr/bin/env python3
"""Shared atomic writer for <STATUS_DIR>/restore.json (stdlib only).

Used by recover-point.sh, validate_recovery_request.py and portable status writers so the
backend GET /api/v1/settings/backup/restore/status endpoint always reads valid JSON with a
bounded, secret-free detail and an exact state vocabulary (idle|validating|applying|done|failed).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

VALID_STATES = frozenset({"idle", "validating", "applying", "done", "failed"})
VALID_STEP_STATES = frozenset({"pending", "running", "done", "failed"})
STEP_LABELS = {
    "precheck": "Precheck",
    "snapshot": "Safety snapshot",
    "quiesce": "Quiesce services",
    "db": "Database restore",
    "files": "Files restore",
    "verify": "Verify restore",
    "finish": "Finish",
    "rollback": "Rollback",
}
_SECRET_ENV_KEYS = (
    "DOKTOK_AZURE_SAS",
    "DOKTOK_AZURE_SAS_PRUNE",
    "DOKTOK_RESTIC_PASSWORD",
    "RESTIC_PASSWORD",
    "DOKTOK_ARCHIVE_KEY",
    "ARCHIVE_PASS",
)


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sanitize_detail(text: object, max_len: int = 200) -> str:
    s = "" if text is None else str(text)
    for key in _SECRET_ENV_KEYS:
        val = os.environ.get(key, "")
        if val and len(val) >= 4:
            s = s.replace(val, "***")
            bare = val[1:] if val.startswith("?") else ""
            if bare:
                s = s.replace(bare, "***")
    s = re.sub(r"sig=[^&\s]+", "sig=***", s)
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", s)
    return s.strip()[:max_len]


def normalize_steps(steps: list[dict[str, Any]] | None) -> list[dict[str, str]] | None:
    if steps is None:
        return None
    out: list[dict[str, str]] = []
    for item in steps:
        key = str(item.get("key", ""))[:40]
        state = str(item.get("state", "pending"))
        if state not in VALID_STEP_STATES:
            state = "pending"
        label = str(item.get("label") or STEP_LABELS.get(key, key))[:80]
        out.append({"key": key, "label": label, "state": state})
    return out


def make_steps(step_states: dict[str, str]) -> list[dict[str, str]]:
    return normalize_steps([{"key": k, "state": v} for k, v in step_states.items()]) or []


def write_restore_status(
    status_dir: str | Path,
    *,
    state: str,
    step: str = "",
    detail: str = "",
    restore_id: str = "",
    kind: str = "point",
    progress: float | None = None,
    steps: list[dict[str, Any]] | None = None,
    started_at: str | None = None,
    finished_at: str | None = None,
) -> None:
    if state not in VALID_STATES:
        raise ValueError(f"invalid restore state: {state}")
    sdir = Path(status_dir)
    sdir.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(sdir, 0o755)

    target = sdir / "restore.json"
    norm_steps = normalize_steps(steps)
    now = utc_now_iso()

    if started_at is None and restore_id:
        try:
            prev = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(prev, dict) and prev.get("restore_id") == restore_id:
                prev_start = prev.get("started_at")
                if isinstance(prev_start, str) and prev_start:
                    started_at = prev_start
        except (OSError, ValueError):
            pass

    if finished_at is None and state in ("done", "failed"):
        finished_at = now

    if progress is None:
        if norm_steps:
            done_n = sum(1 for s in norm_steps if s["state"] == "done")
            progress = done_n / len(norm_steps) if norm_steps else 0.0
        else:
            progress = 1.0 if state == "done" else 0.0
    progress = round(max(0.0, min(1.0, float(progress))), 4)

    payload: dict[str, Any] = {
        "state": state,
        "step": str(step)[:40],
        "detail": sanitize_detail(detail),
        "restore_id": str(restore_id or "")[:64],
        "kind": str(kind or "point")[:24],
        "progress": progress,
        "started_at": started_at or None,
        "finished_at": finished_at or None,
        "updated_at": now,
    }
    if norm_steps is not None:
        payload["steps"] = norm_steps

    fd, tmp_name = tempfile.mkstemp(dir=str(sdir), prefix=".restore.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=True, separators=(",", ":"))
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
        os.chmod(target, 0o644)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--status-dir", default=None)
    p.add_argument("--state", required=True)
    p.add_argument("--step", default="")
    p.add_argument("--detail", default="")
    p.add_argument("--restore-id", default="")
    p.add_argument("--kind", default="point")
    p.add_argument("--progress", type=float, default=None)
    p.add_argument("--started-at", default=None)
    p.add_argument("--finished-at", default=None)
    p.add_argument("--step-state", action="append", default=[])
    args = p.parse_args(argv)

    steps: list[dict[str, str]] | None = None
    if args.step_state:
        steps = []
        for entry in args.step_state:
            key, sep, st = entry.partition(":")
            if not sep:
                raise SystemExit(f"--step-state expects key:state, got {entry!r}")
            steps.append({"key": key, "state": st, "label": STEP_LABELS.get(key, key)})

    sdir = args.status_dir or str(
        Path(os.environ.get("DOKTOK_BACKUP_DIR") or "./backups") / "status"
    )
    write_restore_status(
        sdir,
        state=args.state,
        step=args.step,
        detail=args.detail,
        restore_id=args.restore_id,
        kind=args.kind,
        progress=args.progress,
        steps=steps,
        started_at=args.started_at,
        finished_at=args.finished_at,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
