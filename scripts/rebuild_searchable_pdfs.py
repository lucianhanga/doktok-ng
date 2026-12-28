#!/usr/bin/env python3
"""CLI to rebuild/recompress existing normalized/searchable.pdf files.

Defaults to DRY-RUN. Pass ``--apply`` to atomically replace files.
Typical production run (inside a throwaway container with doktok-files mounted at /data/files and
this repo mounted read-only at /src):

    PYTHONPATH=/src/modalities/files:/src/contracts python /src/scripts/rebuild_searchable_pdfs.py \
        --root /data/files --tenant dev --doc-ids-file /tmp/active_ids.txt --apply
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from doktok_modalities_files.searchable_rebuild import DocRebuildResult, rebuild_document


def _run_one(task: tuple[str, bool, float, float, bool, bool]) -> DocRebuildResult:
    doc_path, apply, ratio, skip_recent, repair_text, force = task
    try:
        return rebuild_document(
            Path(doc_path),
            apply=apply,
            min_savings_ratio=ratio,
            skip_recent_seconds=skip_recent,
            repair_text=repair_text,
            force=force,
        )
    except Exception as exc:
        return DocRebuildResult(Path(doc_path).name, "error_exception", detail=str(exc))


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".state-", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default="/data/files", help="Files storage root")
    parser.add_argument("--tenant", default="dev", help="Tenant directory name under root")
    parser.add_argument("--doc-ids-file", help="Optional file with document IDs (one per line)")
    parser.add_argument("--state-file", help="Path to resumable state JSON")
    parser.add_argument("--apply", action="store_true", help="Replace files (default is dry-run)")
    parser.add_argument(
        "--limit", type=int, default=0, help="Max candidate docs to process (0 = all)"
    )
    parser.add_argument("--min-savings-ratio", type=float, default=0.95)
    parser.add_argument("--skip-recent-seconds", type=float, default=900.0)
    parser.add_argument("--progress-every", type=int, default=25)
    parser.add_argument("--workers", type=int, default=1, help="Parallel worker processes")
    parser.add_argument(
        "--repair-text",
        action="store_true",
        help="Rebuild overlays whose text mismatches content.json even if size stays same",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Rebuild all candidate PDFs regardless of size savings or recent mtime",
    )
    args = parser.parse_args(argv)

    active_root = Path(args.root) / args.tenant / "docs.active"
    if not active_root.is_dir():
        print(f"ERROR: {active_root} is not a directory", flush=True)
        return 2

    state_path = Path(
        args.state_file or Path(args.root) / args.tenant / ".searchable_rebuild_state.json"
    )
    state: dict[str, dict[str, Any]] = {}
    if args.apply and state_path.is_file():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            state = {}

    if args.doc_ids_file:
        ids = [
            line.strip()
            for line in Path(args.doc_ids_file).read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        dirs = [active_root / doc_id for doc_id in ids if (active_root / doc_id).is_dir()]
    else:
        dirs = sorted(p for p in active_root.iterdir() if p.is_dir())

    print(
        f"mode={'APPLY' if args.apply else 'DRY-RUN'} dirs={len(dirs)} root={active_root}",
        flush=True,
    )

    todo: list[Path] = []
    for doc_dir in dirs:
        doc_id = doc_dir.name
        if (
            args.apply
            and not (args.repair_text or args.force)
            and state.get(doc_id, {}).get("status") == "rebuilt"
        ):
            target = doc_dir / "normalized" / "searchable.pdf"
            if target.is_file() and target.stat().st_size == state[doc_id].get("new_bytes"):
                continue
        todo.append(doc_dir)
    if args.limit:
        todo = todo[: args.limit]

    def results_iter() -> Iterator[DocRebuildResult]:
        if args.workers <= 1:
            for doc_dir in todo:
                yield _run_one(
                    (
                        str(doc_dir),
                        args.apply,
                        args.min_savings_ratio,
                        args.skip_recent_seconds,
                        args.repair_text,
                        args.force,
                    )
                )
            return
        tasks = [
            (
                str(doc_dir),
                args.apply,
                args.min_savings_ratio,
                args.skip_recent_seconds,
                args.repair_text,
                args.force,
            )
            for doc_dir in todo
        ]
        # Note: do NOT use max_tasks_per_child here — CPython's pool deadlock on worker
        # retirement can wedge all workers after workers*max_tasks tasks. Resumable state
        # lets operators recycle the container instead if ever needed.
        with ProcessPoolExecutor(max_workers=args.workers) as pool:
            futures = [pool.submit(_run_one, t) for t in tasks]
            for fut in as_completed(futures):
                try:
                    yield fut.result()
                except Exception as exc:
                    yield DocRebuildResult("unknown", "error_future", detail=str(exc))

    counts: Counter[str] = Counter()
    old_total = 0
    new_total = 0
    max_mad = 0.0
    pending_state_writes = 0
    started = time.monotonic()
    total_count = len(todo)

    for processed, result in enumerate(results_iter(), start=1):
        counts[result.status] += 1

        if result.status in ("rebuilt", "dry_run_ok"):
            old_total += result.old_bytes
            new_total += result.new_bytes
            max_mad = max(max_mad, result.visual_mad)
            if args.apply:
                state[result.document_id] = {
                    "status": "rebuilt",
                    "old_bytes": result.old_bytes,
                    "new_bytes": result.new_bytes,
                    "method": result.method,
                    "visual_mad": round(result.visual_mad, 3),
                }
                pending_state_writes += 1

        if result.status.startswith("skipped_verification_failed") or result.status.startswith(
            "error"
        ):
            print(
                f"[warn] {result.document_id}: {result.status} method={result.method} "
                f"old={result.old_bytes} new={result.new_bytes} detail={result.detail}",
                flush=True,
            )

        if pending_state_writes >= 10:
            _write_json_atomic(state_path, state)
            pending_state_writes = 0

        if processed % args.progress_every == 0:
            gb_saved = (old_total - new_total) / (1024**3)
            elapsed = time.monotonic() - started
            print(
                f"progress processed={processed}/{total_count} elapsed={elapsed:.0f}s "
                f"eligible={counts['rebuilt'] + counts['dry_run_ok']} "
                f"old_gb={old_total / (1024**3):.2f} new_gb={new_total / (1024**3):.2f} "
                f"saved_gb={gb_saved:.2f} max_mad={max_mad:.2f}",
                flush=True,
            )

    if pending_state_writes and args.apply:
        _write_json_atomic(state_path, state)

    elapsed = time.monotonic() - started
    print("=== SUMMARY ===", flush=True)
    print(f"mode: {'APPLY' if args.apply else 'DRY-RUN'}  elapsed_s: {elapsed:.1f}", flush=True)
    for status, count in sorted(counts.items()):
        print(f"  {status}: {count}", flush=True)
    print(
        f"eligible_docs: {counts['rebuilt'] + counts['dry_run_ok']}  "
        f"old_gb: {old_total / (1024**3):.2f}  new_gb: {new_total / (1024**3):.2f}  "
        f"saved_gb: {(old_total - new_total) / (1024**3):.2f}  max_visual_mad: {max_mad:.2f}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
