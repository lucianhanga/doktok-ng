#!/usr/bin/env python3
"""Safely consume an on-demand drill request file (stdlib only, never shell-evaluates).

Usage: consume_drill_request.py <STATUS_DIR>/requests/drill.request /run/doktok-drill-current.json

Unlinks only <parent=='requests'>/drill.request, always in finally so the .path unit cannot loop.
Whitelists scope in {local,azure,all} (default 'all') and optional date (YYYY-MM-DD or
YYYY-MM-DDTHHMMSSZ). Writes dest_json atomically with 0600 permissions. Always exits 0 so a
missing/malformed request still runs a safe default drill and never wedges the path unit.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

SCOPE_WHITELIST = frozenset({"local", "azure", "all"})
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
TS_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{6}Z$")
SNAP_RE = re.compile(r"^[0-9a-f]{8,64}$")


def sanitize_request(raw: Any) -> dict[str, str]:
    out: dict[str, str] = {"scope": "all"}
    if not isinstance(raw, dict):
        return out
    scope = raw.get("scope")
    if isinstance(scope, str) and scope in SCOPE_WHITELIST:
        out["scope"] = scope
    date = raw.get("date")
    if isinstance(date, str):
        try:
            if DATE_RE.fullmatch(date):
                datetime.strptime(date, "%Y-%m-%d")
                out["date"] = date
            elif TS_RE.fullmatch(date):
                datetime.strptime(date, "%Y-%m-%dT%H%M%SZ")
                out["date"] = date
        except ValueError:
            pass
    lsnap = raw.get("local_snapshot")
    if isinstance(lsnap, str) and (lsnap == "latest" or SNAP_RE.fullmatch(lsnap)):
        out["local_snapshot"] = lsnap
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("request_file")
    p.add_argument("dest_json")
    args = p.parse_args(argv)

    req = Path(args.request_file)
    dest = Path(args.dest_json)
    safe_unlink = req.name == "drill.request" and req.parent.name == "requests"

    raw: Any = None
    try:
        try:
            text = req.read_text(encoding="utf-8")
            raw = json.loads(text) if text.strip() else None
        except (OSError, ValueError):
            raw = None
    finally:
        if safe_unlink:
            with contextlib.suppress(OSError):
                req.unlink(missing_ok=True)

    payload = sanitize_request(raw)
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(dest.parent), prefix=".drill-req-", suffix=".tmp")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=True, sort_keys=True)
                fh.write("\n")
            os.chmod(tmp, 0o600)
            os.replace(tmp, dest)
            os.chmod(dest, 0o600)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
