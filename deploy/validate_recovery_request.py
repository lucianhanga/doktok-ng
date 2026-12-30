#!/usr/bin/env python3
"""Validate and consume a point-in-time recovery request file (stdlib only).

Invoked by doktok-recovery-ondemand.service ExecStartPre with:
  request_file  (<STATUS_DIR>/requests/recovery.request)
  dest_json     (/run/doktok-recovery-current.json)

Security invariants:
  - Only unlinks request_file when its basename is exactly 'recovery.request' and its parent
    directory basename is exactly 'requests' (never unlinks arbitrary files).
  - ALWAYS unlinks that validated request path in a finally block, on success and on any failure,
    so the .path unit can never loop re-triggering a poisoned request.
  - Strict field validation (hex/ISO regexes + literal boolean confirm=True). Shell-safe output.
  - On invalid input: writes restore.json (state=failed, kind=point, step=precheck) via
    restore_status_io.py and exits 1 without writing dest_json.
  - On valid input: writes validated JSON to dest_json atomically with mode 0600 and exits 0.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import re
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("restore_status_io", _HERE / "restore_status_io.py")
assert _spec is not None and _spec.loader is not None
status_io: Any = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(status_io)

REQUEST_ID_RE = re.compile(r"^[0-9a-f]{32}$")
LOCAL_POINT_RE = re.compile(r"^[0-9a-f]{8,64}$")
AZURE_POINT_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{6}Z$")
PREVIEW_TOKEN_RE = re.compile(r"^[0-9a-fA-F]{0,128}$")
ISO_SAFE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]{8}[0-9:.+Z-]{0,10}$")
VALID_SOURCES = frozenset({"local", "azure"})
VALID_SCOPES = frozenset({"database", "files", "both"})


def _valid_calendar(ts: str) -> bool:
    try:
        datetime.strptime(ts, "%Y-%m-%dT%H%M%SZ")
        return True
    except ValueError:
        return False


def validate_payload(raw: Any) -> tuple[dict[str, Any] | None, str]:
    """Return (validated_dict, "") on success or (None, short_reason) on failure."""
    if not isinstance(raw, dict):
        return None, "payload is not a JSON object"

    request_id = raw.get("request_id")
    if not (isinstance(request_id, str) and REQUEST_ID_RE.fullmatch(request_id)):
        return None, "request_id must be 32 lowercase hex characters"

    source = raw.get("source")
    if source not in VALID_SOURCES:
        return None, "source must be 'local' or 'azure'"

    point_id = raw.get("point_id")
    if not isinstance(point_id, str):
        return None, "point_id must be a string"
    if source == "local":
        if not LOCAL_POINT_RE.fullmatch(point_id):
            return None, "local point_id must be 8..64 lowercase hex characters"
    else:
        if not AZURE_POINT_RE.fullmatch(point_id) or not _valid_calendar(point_id):
            return None, "azure point_id must be YYYY-MM-DDTHHMMSSZ timestamp"

    scope = raw.get("scope")
    if scope not in VALID_SCOPES:
        return None, "scope must be database, files, or both"

    if raw.get("confirm") is not True:
        return None, "confirm must be literal boolean true"

    clean: dict[str, Any] = {
        "request_id": request_id,
        "source": source,
        "point_id": point_id,
        "scope": scope,
        "confirm": True,
    }

    if "preview_token" in raw and raw["preview_token"] is not None:
        tok = raw["preview_token"]
        if not (isinstance(tok, str) and PREVIEW_TOKEN_RE.fullmatch(tok)):
            return None, "preview_token must be hex (0..128 chars)"
        clean["preview_token"] = tok

    if "actor" in raw and raw["actor"] is not None:
        actor = raw["actor"]
        if not isinstance(actor, str):
            return None, "actor must be a string"
        clean["actor"] = re.sub(r"[\x00-\x1f\x7f]+", " ", actor)[:120]

    if "files_snapshot_id" in raw and raw["files_snapshot_id"] is not None:
        fsnap = raw["files_snapshot_id"]
        if not (isinstance(fsnap, str) and LOCAL_POINT_RE.fullmatch(fsnap)):
            return None, "files_snapshot_id must be 8..64 lowercase hex characters"
        clean["files_snapshot_id"] = fsnap

    requested_at = raw.get("requested_at")
    if (
        isinstance(requested_at, str)
        and len(requested_at) <= 40
        and ISO_SAFE_RE.fullmatch(requested_at)
    ):
        clean["requested_at"] = requested_at
    else:
        clean["requested_at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    return clean, ""


def write_json_atomic_0600(dest: Path, payload: dict[str, Any]) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(dest.parent), prefix=".recovery-req-", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=True, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, dest)
        os.chmod(dest, 0o600)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _status_dir_for(request_file: Path, explicit: str | None) -> Path:
    if explicit:
        return Path(explicit)
    if request_file.parent.name == "requests":
        return request_file.parent.parent
    backup_dir = os.environ.get("DOKTOK_BACKUP_DIR") or "./backups"
    return Path(backup_dir) / "status"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("request_file")
    p.add_argument("dest_json")
    p.add_argument("--status-dir", default=None)
    args = p.parse_args(argv)

    req_path = Path(args.request_file)
    dest_path = Path(args.dest_json)
    sdir = _status_dir_for(req_path, args.status_dir)
    safe_unlink = req_path.name == "recovery.request" and req_path.parent.name == "requests"

    clean: dict[str, Any] | None = None
    reason = ""
    restore_id = ""
    try:
        try:
            raw = json.loads(req_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = None
            reason = "request file missing or malformed JSON"
        if raw is not None:
            if (
                isinstance(raw, dict)
                and isinstance(raw.get("request_id"), str)
                and REQUEST_ID_RE.fullmatch(raw["request_id"])
            ):
                restore_id = raw["request_id"]
            clean, vreason = validate_payload(raw)
            if vreason:
                reason = vreason
    finally:
        if safe_unlink:
            with contextlib.suppress(OSError):
                req_path.unlink(missing_ok=True)

    if not safe_unlink:
        clean = None
        if not reason:
            reason = "request path must be <status>/requests/recovery.request"

    if clean is None:
        detail = "Invalid recovery request rejected before any change"
        if reason:
            detail = f"{detail}: {reason}"
        with contextlib.suppress(OSError):
            status_io.write_restore_status(
                sdir,
                state="failed",
                kind="point",
                step="precheck",
                detail=detail,
                restore_id=restore_id,
                progress=0.0,
                steps=[{"key": "precheck", "state": "failed"}],
            )
        return 1

    write_json_atomic_0600(dest_path, clean)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
