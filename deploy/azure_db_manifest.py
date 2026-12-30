#!/usr/bin/env python3
"""Build and upload the daily Azure DB archive manifest (stdlib only)."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "azure_blob_io", Path(__file__).resolve().with_name("azure_blob_io.py")
)
assert _spec is not None and _spec.loader is not None
bio: Any = importlib.util.module_from_spec(_spec)
sys.modules["azure_blob_io"] = bio
_spec.loader.exec_module(bio)

TABLES = (
    "documents",
    "tags",
    "document_tags",
    "chat_threads",
    "chat_messages",
    "user_document_favorites",
    "document_activity",
    "users",
)


def _psql(
    psql_cmd: list[str] | tuple[str, ...],
    sql: str,
    *,
    env_override: dict[str, str] | None = None,
    pg_user: str = "doktok",
    pg_db: str = "doktok",
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*psql_cmd, "-U", pg_user, "-d", pg_db, "-tAc", sql],
        input="",
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=env_override if env_override is not None else os.environ,
    )


def existing_tables(
    psql_cmd: list[str] | tuple[str, ...],
    *,
    env_override: dict[str, str] | None = None,
    pg_user: str = "doktok",
    pg_db: str = "doktok",
) -> list[str]:
    in_list = ", ".join(f"'{t}'" for t in TABLES)
    sql = (
        "SELECT table_name FROM information_schema.tables "
        f"WHERE table_schema = 'public' AND table_name IN ({in_list})"
    )
    proc = _psql(psql_cmd, sql, env_override=env_override, pg_user=pg_user, pg_db=pg_db)
    if proc.returncode != 0:
        raise RuntimeError(f"information_schema query failed (rc={proc.returncode})")
    found = {line.strip() for line in proc.stdout.splitlines() if line.strip()}
    return [t for t in TABLES if t in found]


def query_table_counts(
    psql_cmd: list[str] | tuple[str, ...],
    *,
    env_override: dict[str, str] | None = None,
    pg_user: str = "doktok",
    pg_db: str = "doktok",
) -> dict[str, int]:
    tables = existing_tables(psql_cmd, env_override=env_override, pg_user=pg_user, pg_db=pg_db)
    if not tables:
        return {}
    sql = " UNION ALL ".join(
        f"SELECT '{t}' AS table_name, count(*)::text AS row_count FROM {t}" for t in tables
    )
    proc = _psql(psql_cmd, sql, env_override=env_override, pg_user=pg_user, pg_db=pg_db)
    if proc.returncode != 0:
        raise RuntimeError(f"table count query failed (rc={proc.returncode})")
    counts: dict[str, int] = {}
    for line in proc.stdout.splitlines():
        if "|" not in line:
            continue
        name, _, val = line.partition("|")
        name = name.strip()
        if name in tables:
            counts[name] = int(val.strip())
    return counts


def compare_table_counts(
    restored: dict[str, int],
    expected: dict[str, int],
    *,
    strict: bool = False,
    tolerance_pct: float = 0.05,
) -> list[str]:
    """Return a list of discrepancy strings (empty = OK).

    In non-strict mode counts of 0 are still allowed (small/empty tables); non-zero expected
    counts must be within tolerance_pct of restored counts. In strict mode exact equality.
    """
    issues: list[str] = []
    for tbl, exp in expected.items():
        got = restored.get(tbl)
        if got is None:
            issues.append(f"{tbl}: missing from restored DB counts")
            continue
        if strict:
            if got != exp:
                issues.append(f"{tbl}: restored={got} expected={exp}")
        elif exp > 0:
            max_diff = max(2, int(exp * tolerance_pct))
            if abs(got - exp) > max_diff:
                issues.append(f"{tbl}: restored={got} differs from expected={exp} by >{max_diff}")
    return issues


def query_migration_head(
    psql_cmd: list[str] | tuple[str, ...],
    *,
    env_override: dict[str, str] | None = None,
) -> str | None:
    proc = _psql(
        psql_cmd,
        "SELECT max(version) FROM schema_migrations",
        env_override=env_override,
    )
    if proc.returncode != 0:
        return None
    head = proc.stdout.strip()
    return head or None


def git_commit() -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        input="",
    )
    return proc.stdout.strip() if proc.returncode == 0 and proc.stdout.strip() else "unknown"


def build_manifest(
    *,
    pg_archive_blob: str,
    pg_archive_bytes: int,
    pg_archive_sha256: str,
    table_counts: dict[str, int],
    migration_head: str | None,
    commit: str,
    created_at: str | None = None,
    secrets_key_fingerprint: str = "",
) -> dict[str, Any]:
    ts = created_at or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return {
        "created_at": ts,
        "pg_archive_blob": pg_archive_blob,
        "pg_archive_bytes": pg_archive_bytes,
        "pg_archive_sha256": pg_archive_sha256,
        "cipher": "aes-256-cbc pbkdf2-sha256 iter=200000 + zstd",
        "git_commit": commit,
        "migration_head": migration_head,
        "table_counts": table_counts,
        "secrets_key_fingerprint": secrets_key_fingerprint,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Build + upload daily DB archive manifest")
    p.add_argument("--account", default=os.environ.get("DOKTOK_AZURE_ACCOUNT"))
    p.add_argument("--container", default=os.environ.get("DOKTOK_AZURE_CONTAINER"))
    p.add_argument("--sas-env", default="DOKTOK_AZURE_SAS")
    p.add_argument("--manifest-blob", required=True)
    p.add_argument("--archive-blob", required=True)
    p.add_argument("--psql-cmd-json", required=True)
    p.add_argument("--secrets-key-fingerprint", default="")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--archive-summary-stdin", action="store_true")
    g.add_argument("--archive-summary-json")
    args = p.parse_args(argv)

    sas = os.environ.get(args.sas_env, "")
    if not sas:
        print(f"error: SAS env {args.sas_env} not set", file=sys.stderr)
        return 2

    try:
        raw = sys.stdin.read() if args.archive_summary_stdin else args.archive_summary_json
        summary = json.loads(raw or "{}")
        psql_cmd = json.loads(args.psql_cmd_json)
        if not isinstance(psql_cmd, list) or not all(isinstance(x, str) for x in psql_cmd):
            raise ValueError("--psql-cmd-json must be a JSON array of strings")
        counts = query_table_counts(psql_cmd)
        manifest = build_manifest(
            pg_archive_blob=args.archive_blob,
            pg_archive_bytes=int(summary["bytes"]),
            pg_archive_sha256=str(summary["sha256"]),
            table_counts=counts,
            migration_head=query_migration_head(psql_cmd),
            commit=git_commit(),
            secrets_key_fingerprint=args.secrets_key_fingerprint,
        )
        bio.put_json(
            args.manifest_blob,
            manifest,
            sas,
            account=args.account,
            container=args.container,
        )
        print(json.dumps(manifest))
        return 0
    except Exception as e:
        msg = str(e).replace(sas, "***")
        print(f"error: {type(e).__name__}: {msg}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
