#!/usr/bin/env python3
"""Stdlib-only helpers for recover-point.sh (and drill helpers): snapshot resolution, layout
normalization, Azure manifest/object checks. Never logs SAS URLs, keys or passphrases."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.util
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("azure_blob_io", _HERE / "azure_blob_io.py")
assert _spec is not None and _spec.loader is not None
bio: Any = importlib.util.module_from_spec(_spec)
sys.modules["azure_blob_io"] = bio
_spec.loader.exec_module(bio)

HEX_ID_RE = re.compile(r"^[0-9a-f]{8,64}$")
MANIFEST_TS_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{6}Z$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
TENANT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


class HelperError(RuntimeError):
    pass


def _azure_sas() -> str:
    sas = os.environ.get("DOKTOK_AZURE_SAS", "")
    if not sas:
        raise HelperError("DOKTOK_AZURE_SAS is not set")
    return sas


def _azure_base_url() -> str:
    explicit = os.environ.get("DOKTOK_AZURE_BASE_URL")
    if explicit:
        return explicit.rstrip("/")
    account = os.environ.get("DOKTOK_AZURE_ACCOUNT") or ""
    container = os.environ.get("DOKTOK_AZURE_CONTAINER") or "doktok-backups"
    if not account:
        raise HelperError("DOKTOK_AZURE_ACCOUNT or DOKTOK_AZURE_BASE_URL is required")
    return f"https://{account}.blob.core.windows.net/{container}"


def _sanitize(text: str, secrets: list[str]) -> str:
    for s in secrets:
        if s and len(s) >= 3:
            text = text.replace(s, "***")
            if s.startswith("?"):
                text = text.replace(s[1:], "***")
    return re.sub(r"sig=[^&\s]+", "sig=***", text)


def _write_private_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".rh-", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=True)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def _parse_iso(ts: str) -> float | None:
    if not isinstance(ts, str) or not ts.strip():
        return None
    try:
        return datetime.fromisoformat(ts.strip().replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _ids_match(recorded: str, wanted: str) -> bool:
    if not recorded or not wanted:
        return False
    if recorded == wanted:
        return True
    short, long = (recorded, wanted) if len(recorded) < len(wanted) else (wanted, recorded)
    return len(short) == 8 and long.startswith(short)


def _point_entry_from_restore_points(path: Path, point_id: str) -> dict[str, Any] | None:
    if not path or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entries: list[Any] = []
    if isinstance(data, list):
        entries = data
    elif isinstance(data, dict):
        for key in ("points", "items", "restore_points"):
            if isinstance(data.get(key), list):
                entries = data[key]
                break
        else:
            entries = [dict(v, point_id=k) if isinstance(v, dict) else {} for k, v in data.items()]
    for item in entries:
        if not isinstance(item, dict):
            continue
        cand = str(item.get("point_id") or item.get("id") or item.get("pg_snapshot_id") or "")
        if _ids_match(cand, point_id):
            return item
    return None


def resolve_files_snapshot_id(
    *,
    snapshots: list[dict[str, Any]],
    point_time: str,
    restore_points_path: Path | None,
    point_id: str,
    explicit: str = "",
) -> str:
    if explicit:
        if not HEX_ID_RE.fullmatch(explicit):
            raise HelperError("explicit files_snapshot_id has invalid format")
        return explicit

    if restore_points_path is not None:
        entry = _point_entry_from_restore_points(restore_points_path, point_id)
        if entry:
            for key in ("files_snapshot_id", "files_snapshot", "files_id"):
                val = entry.get(key)
                if isinstance(val, str) and HEX_ID_RE.fullmatch(val):
                    return val

    valid_snaps = [s for s in snapshots if isinstance(s, dict) and isinstance(s.get("id"), str)]
    if not valid_snaps:
        raise HelperError("files restic repo returned no snapshots to select from")

    pt_ts = _parse_iso(point_time) if point_time else None
    if pt_ts is not None:
        candidates: list[tuple[float, str]] = []
        for s in valid_snaps:
            sid = str(s["id"])
            if not HEX_ID_RE.fullmatch(sid):
                continue
            st = _parse_iso(str(s.get("time") or ""))
            if st is not None and st <= pt_ts + 5.0:
                candidates.append((st, sid))
        if not candidates:
            raise HelperError("no local files snapshot at or before the recovery point time")
        return max(candidates)[1]

    latest = sorted(
        (s for s in valid_snaps if HEX_ID_RE.fullmatch(str(s["id"]))),
        key=lambda s: str(s.get("time") or ""),
    )
    if not latest:
        raise HelperError("no local files snapshot with a valid hex id")
    return str(latest[-1]["id"])


def _count_files(root: Path) -> int:
    count = 0
    for _dir, _dirs, files in os.walk(root):
        for name in files:
            if name != ".DS_Store":
                count += 1
    return count


def locate_files_tree(unpack_root: Path) -> tuple[Path, int]:
    """Find the directory whose <tenant>/docs.active children hold the restored tree.

    restic recreates original absolute paths under --target (backup-local.sh backs up
    /data/files/<tenant>/docs.active, so unpack_root/data/files is the usual match). Deriving
    <tenant> parents from discovered docs.active directories handles path shape variations.
    """
    root = unpack_root.resolve()
    if not root.is_dir():
        raise HelperError(f"restored files root does not exist: {root.name}")

    groups: dict[Path, set[Path]] = {}
    base_depth = len(root.parts)
    for dirpath, dirnames, _files in os.walk(root):
        dp = Path(dirpath)
        depth = len(dp.parts) - base_depth
        dirnames[:] = [
            d for d in dirnames if not (dp / d).is_symlink() and d not in (".git", "node_modules")
        ]
        if depth > 8:
            dirnames[:] = []
            continue
        if dp.name == "docs.active" and dp.parent != root:
            groups.setdefault(dp.parent.parent, set()).add(dp)

    candidates: list[tuple[int, Path]] = []
    preferred = (root / "data" / "files").resolve()
    for grand, docs_dirs in groups.items():
        files_n = sum(_count_files(d) for d in docs_dirs)
        if files_n <= 0:
            continue
        bonus = 1_000_000 if grand == preferred else 0
        score = bonus + len(docs_dirs) * 1000 + min(files_n, 999)
        candidates.append((score, grand))
    if not candidates:
        raise HelperError("restored local files tree has no non-empty <tenant>/docs.active content")
    candidates.sort(key=lambda t: (-t[0], str(t[1])))
    chosen = candidates[0][1]
    return chosen, _count_files(chosen)


def resolve_azcopy_binary(explicit: str = "") -> str:
    candidates = [
        explicit,
        os.environ.get("AZCOPY_BIN", ""),
        "/opt/doktok/bin/azcopy",
    ]
    for cand in candidates:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    for cand in candidates:
        if cand:
            found = shutil.which(cand)
            if found:
                return found
    found = shutil.which("azcopy")
    if found:
        return found
    raise HelperError("azcopy binary not found/executable (checked AZCOPY_BIN and PATH)")


def azure_precheck_manifest(manifest_id: str, out_json: Path) -> None:
    if not MANIFEST_TS_RE.fullmatch(manifest_id):
        raise HelperError("azure manifest id must be YYYY-MM-DDTHHMMSSZ")
    sas = _azure_sas()
    base_url = _azure_base_url()
    try:
        manifest = bio.get_json(f"db/manifest-{manifest_id}.json", sas, base_url=base_url)
    except Exception as e:  # noqa: BLE001
        raise HelperError(
            _sanitize(f"manifest download failed: {type(e).__name__}", [sas])
        ) from None
    pg_blob = manifest.get("pg_archive_blob")
    sha = manifest.get("pg_archive_sha256")
    if not isinstance(pg_blob, str) or not pg_blob.startswith("db/") or ".." in pg_blob:
        raise HelperError("manifest missing safe db/ pg_archive_blob")
    if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
        raise HelperError("manifest missing valid pg_archive_sha256")
    _write_private_json(out_json, manifest)


def _azcopy_download_tenant(
    azcopy: str, base_url: str, sas: str, tenant: str, dest_root: Path
) -> int:
    raw_dir = dest_root.parent / ".azcopy-raw" / tenant
    raw_dir.mkdir(parents=True, exist_ok=True)
    sas_clean = sas[1:] if sas.startswith("?") else sas
    src_url = f"{base_url.rstrip('/')}/objects/{tenant}/docs.active?{sas_clean}"
    proc = subprocess.run(
        [azcopy, "copy", src_url, str(raw_dir), "--recursive=true", "--overwrite=true"],
        capture_output=True,
        text=True,
        check=False,
        env=dict(os.environ, SAS=sas),
        timeout=3600,
    )
    if proc.returncode != 0:
        msg = _sanitize(proc.stderr.strip() or proc.stdout.strip(), [sas, sas_clean])
        raise HelperError(f"azcopy failed for tenant {tenant} (rc={proc.returncode}): {msg[:120]}")

    final_docs = dest_root / tenant / "docs.active"
    final_docs.mkdir(parents=True, exist_ok=True)
    docs_dirs = [dp for dp in raw_dir.rglob("docs.active") if dp.is_dir()]
    src_dir = max(docs_dirs, key=lambda d: _count_files(d)) if docs_dirs else raw_dir
    for child in sorted(src_dir.iterdir()):
        target = final_docs / child.name
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()
        if target.exists():
            target.unlink()
        shutil.move(str(child), str(target))
    shutil.rmtree(raw_dir, ignore_errors=True)
    n = _count_files(final_docs)
    if n <= 0:
        raise HelperError(f"staged Azure files for tenant {tenant} are empty after download")
    return n


def azure_files_stage(dest_root: Path, azcopy_arg: str = "") -> dict[str, Any]:
    dest_root.mkdir(parents=True, exist_ok=True)
    local_src = os.environ.get("DOKTOK_FILES_SOURCE", "")
    tenants: list[str] = []
    if local_src:
        src_root = Path(local_src)
        if not src_root.is_dir():
            raise HelperError("DOKTOK_FILES_SOURCE directory does not exist")
        for child in sorted(src_root.iterdir()):
            if (
                child.is_dir()
                and TENANT_RE.fullmatch(child.name)
                and (child / "docs.active").is_dir()
            ):
                tenants.append(child.name)
        if not tenants:
            raise HelperError("DOKTOK_FILES_SOURCE contains no <tenant>/docs.active directories")
    else:
        sas = _azure_sas()
        base_url = _azure_base_url()
        try:
            blobs = bio.list_blobs("objects/", sas, base_url=base_url)
        except Exception as e:  # noqa: BLE001
            raise HelperError(
                _sanitize(f"listing Azure objects/ failed: {type(e).__name__}", [sas])
            ) from None
        found: set[str] = set()
        for b in blobs:
            name = str(b.get("name") or "")
            m = re.match(r"^objects/([^/]+)/docs\.active(?:/|$)", name)
            if m and TENANT_RE.fullmatch(m.group(1)) and not name.endswith("/"):
                found.add(m.group(1))
        tenants = sorted(found)
        if not tenants:
            raise HelperError("no objects/<tenant>/docs.active blobs found in Azure container")

    per_tenant: dict[str, int] = {}
    if local_src:
        src_root = Path(local_src)
        for tenant in tenants:
            final_docs = dest_root / tenant / "docs.active"
            final_docs.mkdir(parents=True, exist_ok=True)
            for item in (src_root / tenant / "docs.active").iterdir():
                dst = final_docs / item.name
                if item.is_dir():
                    shutil.copytree(item, dst, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, dst)
            n = _count_files(final_docs)
            if n <= 0:
                raise HelperError(f"tenant {tenant} docs.active source is empty")
            per_tenant[tenant] = n
    else:
        sas = _azure_sas()
        azcopy = resolve_azcopy_binary(azcopy_arg)
        base_url = _azure_base_url()
        for tenant in tenants:
            per_tenant[tenant] = _azcopy_download_tenant(azcopy, base_url, sas, tenant, dest_root)
        with contextlib.suppress(OSError):
            (dest_root.parent / ".azcopy-raw").rmdir()

    total = sum(per_tenant.values())
    if total <= 0:
        raise HelperError("staged files tree is empty - refusing to swap /data/files")
    return {"tenants": tenants, "files_staged": total, "per_tenant": per_tenant}


def azure_objects_sample(
    sample: int, report_json: Path, live_files_dir: str = ""
) -> dict[str, Any]:
    sas = _azure_sas()
    base_url = _azure_base_url()
    try:
        blobs = [
            b
            for b in bio.list_blobs("objects/", sas, base_url=base_url)
            if not str(b.get("name", "")).endswith("/")
        ]
    except Exception as e:  # noqa: BLE001
        raise HelperError(
            _sanitize(f"listing Azure objects/ failed: {type(e).__name__}", [sas])
        ) from None

    total_bytes = sum(int(b.get("size") or 0) for b in blobs)
    ordered = sorted(blobs, key=lambda b: str(b["name"]))
    if sample <= 0:
        chosen: list[dict[str, Any]] = []
    elif sample >= len(ordered):
        chosen = ordered
    else:
        chosen = sorted(random.Random(42).sample(ordered, sample), key=lambda b: str(b["name"]))

    checked = 0
    sha_compared = 0
    mismatches = 0
    live_root = Path(live_files_dir) if live_files_dir else None
    for b in chosen:
        name = str(b["name"])
        try:
            data = bio.get_bytes(name, sas, base_url=base_url)
        except Exception as e:  # noqa: BLE001
            raise HelperError(
                _sanitize(f"sample blob download failed: {type(e).__name__}", [sas])
            ) from None
        expected_size = b.get("size")
        if expected_size is not None and len(data) != int(expected_size):
            mismatches += 1
            continue
        checked += 1
        if live_root is not None:
            rel = name[len("objects/") :] if name.startswith("objects/") else name
            lp = live_root / rel
            if lp.is_file():
                if hashlib.sha256(data).hexdigest() != _sha256_file(lp):
                    mismatches += 1
                sha_compared += 1

    report = {
        "total_blobs": len(blobs),
        "total_bytes": total_bytes,
        "checked": checked,
        "sha_compared": sha_compared,
        "mismatches": mismatches,
    }
    _write_private_json(report_json, report)
    if mismatches:
        raise HelperError(f"{mismatches} sampled Azure object(s) failed size/SHA-256 check")
    return report


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_restored_files(
    dest_root: Path, sample: int, live_files_dir: str = ""
) -> dict[str, int]:
    tree_root, total_files = locate_files_tree(dest_root)
    if total_files <= 0:
        raise HelperError("restored files tree contains no files")
    all_files = sorted(
        p
        for p in tree_root.rglob("*")
        if p.is_file() and not p.is_symlink() and p.name != ".DS_Store"
    )
    total_bytes = sum(p.stat().st_size for p in all_files)
    if sample <= 0:
        chosen: list[Path] = []
    elif sample >= len(all_files):
        chosen = all_files
    else:
        chosen = sorted(random.Random(42).sample(all_files, sample))

    hashes_checked = 0
    mismatches = 0
    live_root = Path(live_files_dir) if live_files_dir else None
    for p in chosen:
        with open(p, "rb") as fh:
            if len(fh.read(1)) == 0 and p.stat().st_size > 0:
                mismatches += 1
                continue
        if live_root is not None and live_root.is_dir():
            rel = p.relative_to(tree_root)
            lp = live_root / rel
            if lp.is_file():
                hashes_checked += 1
                if _sha256_file(p) != _sha256_file(lp):
                    mismatches += 1
    result = {
        "restored_files": total_files,
        "restored_bytes": total_bytes,
        "hashes_checked": hashes_checked,
        "mismatches": mismatches,
    }
    if mismatches:
        raise HelperError(f"{mismatches} restored file hash/read check(s) failed")
    return result


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("select-files-snapshot")
    sp.add_argument("--snapshots-json", default="")
    sp.add_argument("--point-time", default="")
    sp.add_argument("--restore-points", default="")
    sp.add_argument("--point-id", required=True)
    sp.add_argument("--explicit", default="")

    sp = sub.add_parser("locate-files-tree")
    sp.add_argument("--root", required=True)

    sp = sub.add_parser("azure-check-manifest")
    sp.add_argument("--manifest-id", required=True)
    sp.add_argument("--out", required=True)

    sp = sub.add_parser("azure-files-stage")
    sp.add_argument("--dest-root", required=True)
    sp.add_argument("--azcopy-bin", default="")

    sp = sub.add_parser("azure-objects-sample")
    sp.add_argument("--sample", type=int, default=50)
    sp.add_argument("--report-json", required=True)
    sp.add_argument("--live-files-dir", default="")

    sp = sub.add_parser("verify-restored-files")
    sp.add_argument("--dest-root", required=True)
    sp.add_argument("--sample", type=int, default=50)
    sp.add_argument("--live-files-dir", default="")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "select-files-snapshot":
            snaps: list[dict[str, Any]] = []
            if args.snapshots_json:
                loaded = json.loads(Path(args.snapshots_json).read_text(encoding="utf-8"))
                if not isinstance(loaded, list):
                    raise HelperError("restic snapshots --json did not return a list")
                snaps = loaded
            sid = resolve_files_snapshot_id(
                snapshots=snaps,
                point_time=args.point_time,
                restore_points_path=Path(args.restore_points) if args.restore_points else None,
                point_id=args.point_id,
                explicit=args.explicit,
            )
            print(sid)
            return 0
        if args.cmd == "locate-files-tree":
            root, n = locate_files_tree(Path(args.root))
            print(json.dumps({"root": str(root), "files_count": n}))
            return 0
        if args.cmd == "azure-check-manifest":
            azure_precheck_manifest(args.manifest_id, Path(args.out))
            print("ok")
            return 0
        if args.cmd == "azure-files-stage":
            summary = azure_files_stage(Path(args.dest_root), args.azcopy_bin)
            print(json.dumps(summary))
            return 0
        if args.cmd == "azure-objects-sample":
            rep = azure_objects_sample(args.sample, Path(args.report_json), args.live_files_dir)
            print(json.dumps(rep))
            return 0
        if args.cmd == "verify-restored-files":
            rep = verify_restored_files(
                Path(args.dest_root), args.sample, args.live_files_dir
            )
            print(json.dumps(rep))
            return 0
    except (HelperError, OSError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
