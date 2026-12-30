#!/usr/bin/env python3
"""Write <STATUS_DIR>/restore-points.json (local restic pg-dump + Azure daily manifests).

Stdlib-only plus deploy/azure_blob_io.py. Atomic 0644 write so the backend container can read.
Non-fatal (exit 0) by default so backup scripts never fail on an index refresh hiccup; --strict
returns non-zero on total failure (neither local nor Azure refreshed).
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt_mod
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "azure_blob_io", Path(__file__).resolve().with_name("azure_blob_io.py")
)
assert _spec is not None and _spec.loader is not None
bio: Any = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("azure_blob_io", bio)
_spec.loader.exec_module(bio)

_UTC = dt_mod.timezone.utc  # noqa: UP017 - datetime.UTC is absent on macOS host python3 (3.9)
MANIFEST_RE = re.compile(r"^db/manifest-([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{6}Z)\.json$")
PAIR_WINDOW = dt_mod.timedelta(seconds=300)
MAX_ITEMS = 60


def _utc_now_z() -> str:
    return dt_mod.datetime.now(_UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_dt(value: object) -> dt_mod.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    s = value.strip()
    try:
        parsed = dt_mod.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_UTC)
    return parsed.astimezone(_UTC)


def _iso_z(value: object) -> str:
    parsed = _parse_dt(value)
    return parsed.strftime("%Y-%m-%dT%H:%M:%SZ") if parsed is not None else ""


def _ts_to_iso(ts: str) -> str:
    try:
        parsed = dt_mod.datetime.strptime(ts, "%Y-%m-%dT%H%M%SZ").replace(tzinfo=_UTC)
        return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return ts


def _read_json_obj(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".restore-points.", suffix=".tmp")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


def _load_json_arg(raw: str) -> Any:
    stripped = raw.lstrip()
    if stripped.startswith("[") or stripped.startswith("{"):
        return json.loads(raw)
    return json.loads(Path(raw).read_text(encoding="utf-8"))


def _run_restic_json(cmd: list[str], env: dict[str, str]) -> list[dict[str, Any]]:
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
        env=env,
        cwd=str(REPO_ROOT),
        input="",
    )
    if proc.returncode != 0:
        raise RuntimeError(f"restic snapshots failed (rc={proc.returncode})")
    data = json.loads(proc.stdout.strip() or "[]")
    if not isinstance(data, list):
        raise ValueError("restic snapshots JSON is not a list")
    return [x for x in data if isinstance(x, dict)]


def _compose_restic_cmd(repo: str, tag: str) -> list[str]:
    compose_files = os.environ.get("DOKTOK_COMPOSE_FILES", "docker-compose.prod.yml")
    cmd = ["docker", "compose"]
    for f in compose_files.split(","):
        if f.strip():
            cmd += ["-f", f.strip()]
    env_file = os.environ.get("DOKTOK_COMPOSE_ENV_FILE") or (
        ".env" if (REPO_ROOT / ".env").is_file() else ".env.production"
    )
    cmd += [
        "--env-file",
        env_file,
        "run",
        "--rm",
        "-T",
        "-e",
        "RESTIC_PASSWORD",
        "backup-runner",
        "restic",
    ]
    cmd += ["-r", repo, "snapshots", "--json", "--tag", tag]
    return cmd


def _default_local_snapshots(pg_repo: str, files_repo: str) -> tuple[list[Any], list[Any]]:
    env = dict(os.environ)
    if env.get("DOKTOK_RESTIC_PASSWORD") and not env.get("RESTIC_PASSWORD"):
        env["RESTIC_PASSWORD"] = env["DOKTOK_RESTIC_PASSWORD"]
    pg = _run_restic_json(_compose_restic_cmd(pg_repo, "pg-dump"), env)
    try:
        files = _run_restic_json(_compose_restic_cmd(files_repo, "files_root"), env)
    except Exception:
        files = []
    return pg, files


def build_local_entries(
    pg_snaps: list[dict[str, Any]],
    files_snaps: list[dict[str, Any]],
    *,
    default_migration_head: str = "",
    default_secrets_fp: str = "",
    meta_by_id: dict[str, dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    file_pairs: list[tuple[dt_mod.datetime, str]] = []
    for fs in files_snaps:
        fdt = _parse_dt(fs.get("time"))
        fid = fs.get("id")
        if fdt is not None and isinstance(fid, str) and fid:
            file_pairs.append((fdt, fid))
    file_pairs.sort(key=lambda x: x[0], reverse=True)

    entries: list[tuple[dt_mod.datetime, dict[str, Any]]] = []
    for snap in pg_snaps:
        sid = snap.get("id")
        if not isinstance(sid, str) or not sid:
            continue
        sdt = _parse_dt(snap.get("time"))
        created = _iso_z(snap.get("time"))
        summary = snap.get("summary")
        size_bytes: int | None = None
        if isinstance(summary, dict):
            raw_size = summary.get("total_bytes_processed")
            if isinstance(raw_size, int) and not isinstance(raw_size, bool):
                size_bytes = raw_size
        files_snapshot_id: str | None = None
        if sdt is not None:
            for fdt, fid in file_pairs:
                if fdt <= sdt + PAIR_WINDOW:
                    files_snapshot_id = fid
                    break
        meta = (meta_by_id or {}).get(sid, {})
        migration_head = meta.get(
            "migration_head", str(snap.get("migration_head") or default_migration_head or "")
        )
        secrets_fp = meta.get(
            "secrets_key_fingerprint",
            str(snap.get("secrets_key_fingerprint") or default_secrets_fp or ""),
        )
        entry = {
            "id": sid,
            "short_id": str(snap.get("short_id") or sid[:8])[:8],
            "files_snapshot_id": files_snapshot_id,
            "created_at": created,
            "size_bytes": size_bytes,
            "migration_head": migration_head,
            "secrets_key_fingerprint": secrets_fp,
        }
        entries.append((sdt or dt_mod.datetime.min.replace(tzinfo=_UTC), entry))
    entries.sort(key=lambda x: x[0], reverse=True)
    return [e for _, e in entries[:MAX_ITEMS]]


def _build_local(args: argparse.Namespace, status_dir: Path) -> list[dict[str, Any]]:
    pg_json_path = status_dir / "pg.json"
    pg_meta = _read_json_obj(pg_json_path)
    raw_mh = pg_meta.get("migration_head")
    default_mh = raw_mh if isinstance(raw_mh, str) else ""
    default_fp = (
        pg_meta.get("secrets_key_fingerprint")
        if isinstance(pg_meta.get("secrets_key_fingerprint"), str)
        else ""
    )

    meta_by_id: dict[str, dict[str, str]] | None = None
    if args.pg_meta_json:
        raw_meta = _load_json_arg(args.pg_meta_json)
        if isinstance(raw_meta, dict):
            meta_by_id = {str(k): v for k, v in raw_meta.items() if isinstance(v, dict)}

    if args.local_snapshots_json:
        raw = _load_json_arg(args.local_snapshots_json)
        if isinstance(raw, dict):
            pg_snaps = [x for x in raw.get("pg", []) if isinstance(x, dict)]
            files_snaps = [x for x in raw.get("files", []) if isinstance(x, dict)]
            if not files_snaps and args.files_snapshots_json:
                files_raw = _load_json_arg(args.files_snapshots_json)
                files_snaps = [x for x in files_raw if isinstance(x, dict)]
        elif isinstance(raw, list):
            pg_snaps = [x for x in raw if isinstance(x, dict)]
            files_snaps = []
            if args.files_snapshots_json:
                files_raw = _load_json_arg(args.files_snapshots_json)
                if isinstance(files_raw, list):
                    files_snaps = [x for x in files_raw if isinstance(x, dict)]
        else:
            raise ValueError("--local-snapshots-json must be a list or {pg, files} object")
        return build_local_entries(
            pg_snaps,
            files_snaps,
            default_migration_head=default_mh,
            default_secrets_fp=default_fp,
            meta_by_id=meta_by_id,
        )

    if args.restic_cmd_json:
        prefix = json.loads(args.restic_cmd_json)
        if not isinstance(prefix, list) or not all(isinstance(x, str) for x in prefix):
            raise ValueError("--restic-cmd-json must be a JSON array of strings")
        env = dict(os.environ)
        if env.get("DOKTOK_RESTIC_PASSWORD") and not env.get("RESTIC_PASSWORD"):
            env["RESTIC_PASSWORD"] = env["DOKTOK_RESTIC_PASSWORD"]
        pg_snaps = _run_restic_json(
            [*prefix, "-r", args.pg_repo, "snapshots", "--json", "--tag", "pg-dump"], env
        )
        try:
            files_snaps = _run_restic_json(
                [*prefix, "-r", args.files_repo, "snapshots", "--json", "--tag", "files_root"], env
            )
        except Exception:
            files_snaps = []
        return build_local_entries(
            pg_snaps,
            files_snaps,
            default_migration_head=default_mh,
            default_secrets_fp=default_fp,
            meta_by_id=meta_by_id,
        )

    pg_snaps_raw, files_snaps_raw = _default_local_snapshots(args.pg_repo, args.files_repo)
    return build_local_entries(
        [x for x in pg_snaps_raw if isinstance(x, dict)],
        [x for x in files_snaps_raw if isinstance(x, dict)],
        default_migration_head=default_mh,
        default_secrets_fp=default_fp,
        meta_by_id=meta_by_id,
    )


def _fetch_azure(args: argparse.Namespace, sas: str) -> list[dict[str, Any]]:
    account = args.account or os.environ.get("DOKTOK_AZURE_ACCOUNT")
    container = args.container or os.environ.get("DOKTOK_AZURE_CONTAINER") or "doktok-backups"
    base_url = args.base_url or os.environ.get("DOKTOK_AZURE_BASE_URL") or None
    blobs = bio.list_blobs(
        "db/manifest-",
        sas,
        account=account,
        container=container,
        base_url=base_url,
        retries=1,
        backoff_base=0.1,
    )
    names: list[tuple[str, str]] = []
    for b in blobs:
        name = str(b.get("name", "")) if isinstance(b, dict) else ""
        m = MANIFEST_RE.match(name)
        if m:
            names.append((m.group(1), name))
    names.sort(key=lambda x: x[0], reverse=True)
    newest = names[:MAX_ITEMS]

    out: list[dict[str, Any]] = []
    failures = 0
    for ts, name in newest:
        try:
            m = bio.get_json(
                name,
                sas,
                account=account,
                container=container,
                base_url=base_url,
            )
        except Exception:
            failures += 1
            continue
        raw_bytes = m.get("pg_archive_bytes", 0)
        try:
            archive_bytes = int(raw_bytes or 0)
        except (TypeError, ValueError):
            archive_bytes = 0
        created = m.get("created_at")
        out.append(
            {
                "id": ts,
                "created_at": created if isinstance(created, str) and created else _ts_to_iso(ts),
                "manifest_blob": name,
                "archive_blob": str(m.get("pg_archive_blob") or f"db/pg-{ts}.pgdump.zst.enc"),
                "archive_bytes": archive_bytes,
                "archive_sha256": str(m.get("pg_archive_sha256") or ""),
                "migration_head": str(m.get("migration_head") or ""),
                "secrets_key_fingerprint": str(m.get("secrets_key_fingerprint") or ""),
            }
        )
    if newest and failures == len(newest):
        raise RuntimeError("all manifest downloads failed")
    return out


def _unlink_request_safe(request_file: str) -> bool:
    p = Path(request_file)
    parts = p.parts
    valid = (
        len(parts) >= 2
        and parts[-2] == "requests"
        and parts[-1] == "refresh-points.request"
        and ".." not in parts
    )
    if not valid:
        print(
            "error: --request-file must be a clean path ending in requests/refresh-points.request",
            file=sys.stderr,
        )
        return False
    return True


def _refresh(args: argparse.Namespace) -> tuple[int, bool]:
    status_dir = Path(args.status_dir)
    target = status_dir / "restore-points.json"
    prev = _read_json_obj(target)

    try:
        local_list = _build_local(args, status_dir)
        local_ok = True
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        print(f"warn: local restore-points refresh failed: {msg}", file=sys.stderr)
        prev_local = prev.get("local")
        local_list = prev_local if isinstance(prev_local, list) else []
        local_ok = False

    sas = os.environ.get(args.sas_env, "")
    azure_stale = False
    if not sas:
        azure_list = prev.get("azure") if isinstance(prev.get("azure"), list) else []
        azure_ok = False
        azure_stale = True
    else:
        try:
            azure_list = _fetch_azure(args, sas)
            azure_ok = True
        except Exception as e:
            print(f"warn: azure restore-points refresh failed: {e}", file=sys.stderr)
            azure_list = prev.get("azure") if isinstance(prev.get("azure"), list) else []
            azure_ok = False
            azure_stale = True

    payload: dict[str, Any] = {
        "updated_at": _utc_now_z(),
        "local": local_list,
        "azure": azure_list,
    }
    if azure_stale:
        payload["azure_stale"] = True
    _atomic_write_json(target, payload)

    total_failure = not (local_ok or azure_ok)
    return (1 if (args.strict and total_failure) else 0), local_ok or azure_ok


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Build restore-points.json index (local + Azure)")
    p.add_argument(
        "--status-dir",
        default=os.environ.get("DOKTOK_STATUS_DIR")
        or str(Path(os.environ.get("DOKTOK_BACKUP_DIR", "./backups")) / "status"),
    )
    p.add_argument("--strict", action="store_true")
    p.add_argument("--request-file", default=None)
    p.add_argument("--restic-cmd-json", default=None)
    p.add_argument("--local-snapshots-json", default=None)
    p.add_argument("--files-snapshots-json", default=None)
    p.add_argument("--pg-meta-json", default=None)
    p.add_argument("--pg-repo", default="/backups/pg-restic")
    p.add_argument("--files-repo", default="/backups/files")
    p.add_argument("--account", default=None)
    p.add_argument("--container", default=None)
    p.add_argument("--base-url", default=None)
    p.add_argument("--sas-env", default="DOKTOK_AZURE_SAS")
    args = p.parse_args(argv)

    if args.request_file is not None:
        if not _unlink_request_safe(args.request_file):
            return 2
        req = Path(args.request_file)
        try:
            req.unlink(missing_ok=True)
        except OSError as e:
            print(f"error: could not unlink request file: {type(e).__name__}", file=sys.stderr)
            return 1
        try:
            rc, _ = _refresh(args)
            return rc
        finally:
            with contextlib.suppress(OSError):
                req.unlink(missing_ok=True)

    try:
        rc, _ = _refresh(args)
        return rc
    except Exception as e:
        print(f"warn: restore-points index write failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1 if args.strict else 0


if __name__ == "__main__":
    raise SystemExit(main())
