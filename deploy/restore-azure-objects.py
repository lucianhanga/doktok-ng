#!/usr/bin/env python3
"""Restore Azure offsite files (objects/) on any machine (Linux or macOS) without AzCopy or systemd.

Uses Python stdlib + sibling azure_blob_io.py and a read+list SAS from an env var (never argv).
Requires an explicit mode (--all or --sample N). Re-running is safe: files whose size already
matches the blob listing are skipped. Refuses path traversal and unsafe destinations.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path, PurePosixPath
from typing import Any

_SPEC = importlib.util.spec_from_file_location(
    "azure_blob_io", Path(__file__).resolve().with_name("azure_blob_io.py")
)
if _SPEC is None or _SPEC.loader is None:
    raise RuntimeError("cannot load azure_blob_io.py")
bio: Any = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(bio)


class ObjectsRestoreError(Exception):
    pass


def _safe_rel(blob_name: str, prefix: str) -> PurePosixPath:
    name = blob_name[len(prefix) :] if blob_name.startswith(prefix) else blob_name
    name = name.lstrip("/")
    rel = PurePosixPath(name)
    if not name or rel.is_absolute() or ".." in rel.parts:
        raise ObjectsRestoreError(f"unsafe blob path under prefix {prefix!r}: {blob_name!r}")
    return rel


def _pick_sample(items: list[Any], n: int) -> list[Any]:
    if n <= 0 or n >= len(items):
        return items
    return [items[i * len(items) // n] for i in range(n)]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--all", action="store_true", help="Download every object under prefix (resumable)."
    )
    mode.add_argument(
        "--sample",
        type=int,
        default=None,
        metavar="N",
        help="Download N spread-out sample objects.",
    )
    p.add_argument(
        "--dest", required=True, help="Local directory (acts as the restored files root)."
    )
    p.add_argument("--prefix", default="objects/", help="Azure blob prefix (default: objects/).")
    p.add_argument("--tenant", default=None, help="Only restore one top-level folder (e.g. dev).")
    p.add_argument("--account", default=os.environ.get("DOKTOK_AZURE_ACCOUNT"))
    p.add_argument(
        "--container", default=os.environ.get("DOKTOK_AZURE_CONTAINER") or "doktok-backups"
    )
    p.add_argument("--sas-env", default="DOKTOK_AZURE_SAS")
    p.add_argument("--base-url", default=None)
    args = p.parse_args(argv)

    if args.sample is not None and args.sample <= 0:
        print("error: --sample must be >= 1", file=sys.stderr)
        return 2
    sas = os.environ.get(args.sas_env, "")
    if not sas:
        print(f"error: SAS env var {args.sas_env} is not set", file=sys.stderr)
        return 2

    dest = Path(args.dest).expanduser().resolve()
    if str(dest) in ("/", "/data/files") or dest == Path.home().resolve():
        print(f"error: unsafe --dest {dest}", file=sys.stderr)
        return 2

    eff_prefix = args.prefix if args.prefix.endswith("/") else args.prefix + "/"
    list_prefix = f"{eff_prefix}{args.tenant}/" if args.tenant else eff_prefix
    try:
        blobs = bio.list_blobs(
            list_prefix,
            sas,
            account=args.account,
            container=args.container,
            base_url=args.base_url,
        )
        files = [
            (b, _safe_rel(str(b["name"]), eff_prefix))
            for b in blobs
            if not str(b["name"]).endswith("/")
        ]
        selected = _pick_sample(files, args.sample) if args.sample is not None else files
        downloaded = skipped = written_bytes = 0
        for b, rel in selected:
            target = (dest / Path(*rel.parts)).resolve()
            if target != dest and dest not in target.parents:
                raise ObjectsRestoreError(f"path escapes destination: {b['name']!r}")
            expected = int(b.get("size") or 0)
            if target.is_file() and target.stat().st_size == expected:
                skipped += 1
                continue
            bio.download_stream_to_file(
                str(b["name"]),
                sas,
                str(target),
                account=args.account,
                container=args.container,
                base_url=args.base_url,
            )
            if target.stat().st_size != expected:
                raise ObjectsRestoreError(f"size mismatch after download: {b['name']}")
            downloaded += 1
            written_bytes += expected
    except Exception as exc:  # noqa: BLE001
        msg = str(exc).replace(sas, "<redacted>")
        print(f"error: {msg}", file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "dest": str(dest),
                "prefix": eff_prefix,
                "matched_objects": len(files),
                "selected": len(selected),
                "downloaded": downloaded,
                "skipped_existing": skipped,
                "downloaded_bytes": written_bytes,
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
