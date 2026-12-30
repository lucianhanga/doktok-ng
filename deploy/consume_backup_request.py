#!/usr/bin/env python3
"""Consume backup.request (delete first, then run backup-local.sh or azure-daily-backup.sh)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

DEPLOY_DIR = Path(__file__).resolve().parent
SCRIPTS_BY_LEG = {
    "local": DEPLOY_DIR / "backup-local.sh",
    "azure": DEPLOY_DIR / "azure-daily-backup.sh",
}


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("usage: consume_backup_request.py <backup.request path>", file=sys.stderr)
        return 2
    req_path = Path(args[0])
    leg: str | None = None
    error: str | None = None
    try:
        raw = req_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("request must be a JSON object")
        candidate = data.get("leg")
        if not isinstance(candidate, str) or candidate not in SCRIPTS_BY_LEG:
            raise ValueError("leg must be 'local' or 'azure'")
        leg = candidate
    except Exception as exc:
        error = type(exc).__name__

    unlink_failed = False
    try:
        req_path.unlink(missing_ok=True)
    except OSError as exc:
        unlink_failed = True
        print(f"error: could not unlink backup request file: {type(exc).__name__}", file=sys.stderr)

    if error is not None or leg is None or unlink_failed:
        print(f"invalid backup request ({error or 'unlinked'})", file=sys.stderr)
        return 2

    script = SCRIPTS_BY_LEG[leg]
    try:
        proc = subprocess.run([str(script)], shell=False, env=dict(os.environ), check=False)
    except OSError as exc:
        print(f"error: failed to launch backup script: {type(exc).__name__}", file=sys.stderr)
        return 1
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
