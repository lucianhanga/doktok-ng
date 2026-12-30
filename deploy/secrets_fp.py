#!/usr/bin/env python3
"""Stdlib-only non-reversible DOKTOK_SECRETS_KEY fingerprint (must match doktok_core exactly).

Never prints, logs, or stores the key itself - CLI and functions return only the hex digest.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def secrets_key_fingerprint(key: str) -> str:
    prk = hmac.new(b"doktok-ng-key-separation-v1", key.encode("utf-8"), hashlib.sha256).digest()
    sub = hmac.new(prk, b"fingerprint", hashlib.sha256).digest()
    if not key:
        return ""
    return hmac.new(
        sub, b"doktok-portable-backup-secrets-key-fingerprint-v1", hashlib.sha256
    ).hexdigest()


def _parse_dotenv(path: Path, name: str) -> str:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return ""
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        if key.strip() != name:
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        return val
    return ""


def read_secret_key(name: str, dotenv_path: str | Path | None = None) -> str:
    env_val = os.environ.get(name)
    if env_val:
        return env_val
    if dotenv_path is None:
        dotenv_path = os.environ.get("DOKTOK_DOTENV_FILE") or str(REPO_ROOT / ".env")
    return _parse_dotenv(Path(dotenv_path), name)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Print hex fingerprint of a secret key (never the key)")
    p.add_argument("--name", default="DOKTOK_SECRETS_KEY")
    p.add_argument("--dotenv", default=None)
    args = p.parse_args(argv)
    key = read_secret_key(args.name, args.dotenv)
    sys.stdout.write(secrets_key_fingerprint(key) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
