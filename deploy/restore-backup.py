#!/usr/bin/env python3
"""Safe, isolated restore entry point for local restic and Azure daily backups (stdlib only).

Modes:
  local-pg     Restore a pg-dump snapshot from local restic pg-restic into a target Postgres
               container. Requires --pg-container AND matching --confirm-restore-to.
  local-files  Restore a files snapshot from local restic /backups/files to --target-dir.
  azure        Download + verify SHA-256 + decrypt zstd/AES-256-CBC DB archive into a target
               Postgres container (--pg-container + --confirm-restore-to), and/or restore
               objects/ via azcopy copy into --files-dest. With neither flag it only lists/
               shows the matching manifest (read-only inspection).

Secrets: RESTIC_PASSWORD from DOKTOK_RESTIC_PASSWORD, SAS via --sas-env env var (never argv),
archive passphrase via ARCHIVE_PASS env (never argv). Never prints SAS URLs or keys.
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import re
import shutil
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
sys.modules["azure_blob_io"] = bio
_spec.loader.exec_module(bio)


class RestoreError(RuntimeError):
    pass


def _sanitize(text: str, secrets: list[str]) -> str:
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return re.sub(r"sig=[^&\s]+", "sig=***", text)


def _compose_base() -> list[str]:
    files = os.environ.get("DOKTOK_COMPOSE_FILES", "docker-compose.prod.yml")
    env_file = os.environ.get("DOKTOK_COMPOSE_ENV_FILE") or (
        ".env" if (REPO_ROOT / ".env").exists() else ".env.production"
    )
    cmd = ["docker", "compose"]
    for f in files.split(","):
        if f.strip():
            cmd.extend(["-f", f.strip()])
    cmd.extend(["--env-file", env_file])
    return cmd


def _restic_base(args: argparse.Namespace, repo: str) -> tuple[list[str], dict[str, str]]:
    env = dict(os.environ)
    pw = os.environ.get("DOKTOK_RESTIC_PASSWORD", "")
    if pw:
        env["RESTIC_PASSWORD"] = pw
    if args.restic_cmd_json:
        cmd = json.loads(args.restic_cmd_json)
        if not isinstance(cmd, list) or not all(isinstance(x, str) for x in cmd):
            raise RestoreError("--restic-cmd-json must be a JSON array of strings")
        return [*cmd, "-r", repo], env
    cmd = [
        *_compose_base(),
        "run",
        "--rm",
        "-T",
        "-e",
        "RESTIC_PASSWORD",
        "backup-runner",
        "restic",
        "-r",
        repo,
    ]
    return cmd, env


def _run_capture(cmd: list[str], env: dict[str, str], secrets: list[str]) -> str:
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False, input="")
    if proc.returncode != 0:
        err = _sanitize(proc.stderr.strip(), secrets)
        raise RestoreError(f"{Path(cmd[0]).name} failed (rc={proc.returncode}): {err[:300]}")
    return proc.stdout


def _pipeline(
    cmds: list[list[str]],
    env: dict[str, str],
    secrets: list[str],
    stdin_file: Path | None = None,
) -> None:
    """Run a multi-stage pipeline checking EVERY stage's exit status (no pipefail blind spots)."""
    procs: list[subprocess.Popen[bytes]] = []
    with contextlib.ExitStack() as stack:
        err_files = [stack.enter_context(tempfile.TemporaryFile()) for _ in cmds]
        opened = stack.enter_context(open(stdin_file, "rb")) if stdin_file is not None else None
        prev_out = None
        try:
            for idx, cmd in enumerate(cmds):
                src = prev_out if prev_out is not None else opened
                is_last = idx == len(cmds) - 1
                p = subprocess.Popen(
                    cmd,
                    stdin=src,
                    stdout=subprocess.DEVNULL if is_last else subprocess.PIPE,
                    stderr=err_files[idx],
                    env=env,
                )
                if prev_out is not None:
                    prev_out.close()
                prev_out = p.stdout
                procs.append(p)
            for p in procs:
                p.wait()
            for idx, p in enumerate(procs):
                if p.returncode != 0:
                    err_files[idx].seek(0)
                    raw = err_files[idx].read().decode("utf-8", errors="replace").strip()
                    msg = _sanitize(raw, secrets)
                    raise RestoreError(
                        f"pipeline stage {idx} failed (rc={p.returncode}): {msg[:300]}"
                    )
        finally:
            for p in procs:
                if p.poll() is None:
                    p.kill()
                    p.wait()


def _pg_restore_cmd(args: argparse.Namespace) -> list[str]:
    flags = ["--no-owner", "--no-privileges"] + (["--clean", "--if-exists"] if args.clean else [])
    if args.pg_restore_cmd_json:
        base = json.loads(args.pg_restore_cmd_json)
        return [*base, *flags]
    return [
        "docker",
        "exec",
        "-i",
        args.pg_container,
        "pg_restore",
        "-U",
        args.pg_user,
        "-d",
        args.pg_db,
        *flags,
    ]


def _check_pg_target_guard(args: argparse.Namespace) -> None:
    if not args.pg_container:
        raise RestoreError("--pg-container is required (never defaults to the live database)")
    if args.pg_container in ("doktok-prod-db",) and not args.allow_prod_container:
        raise RestoreError(
            f"refusing target container {args.pg_container!r} without --allow-prod-container"
        )
    if not args.confirm_restore_to or args.confirm_restore_to != args.pg_container:
        raise RestoreError(
            "safety guard: pass --confirm-restore-to "
            f"{args.pg_container} (exact target container) to apply"
        )


def _ensure_extensions(args: argparse.Namespace, secrets: list[str]) -> None:
    cmd = [
        "docker",
        "exec",
        "-i",
        args.pg_container,
        "psql",
        "-U",
        args.pg_user,
        "-d",
        args.pg_db,
        "-v",
        "ON_ERROR_STOP=1",
        "-c",
        "CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_trgm; "
        "CREATE EXTENSION IF NOT EXISTS unaccent;",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, input="")
    if proc.returncode != 0:
        raise RestoreError(
            "failed to create required extensions in target DB: "
            + _sanitize(proc.stderr.strip(), secrets)[:200]
        )


def mode_local_pg(args: argparse.Namespace) -> int:
    secrets = [os.environ.get("DOKTOK_RESTIC_PASSWORD", "")]
    repo = args.pg_repo
    cmd, env = _restic_base(args, repo)
    if args.list or args.dry_run:
        out = _run_capture([*cmd, "snapshots", args.snapshot, "--json"], env, secrets)
        print(out)
        if args.list:
            return 0
    if not args.list and not args.dry_run:
        _check_pg_target_guard(args)

    ls_out = _run_capture([*cmd, "ls", args.snapshot], env, secrets)
    dumps = [ln.strip() for ln in ls_out.splitlines() if ln.strip().endswith(".dump")]
    if not dumps and not args.stdin_filename:
        raise RestoreError(f"no .dump stdin file found in snapshot {args.snapshot}")
    dump_name = args.stdin_filename or dumps[0]
    dump_arg = dump_name
    if args.dry_run:
        print(
            json.dumps(
                {
                    "snapshot": args.snapshot,
                    "dump_path": dump_arg,
                    "would_restore_to": args.pg_container,
                }
            )
        )
        return 0

    if not args.skip_extensions:
        _ensure_extensions(args, secrets)
    secrets.append(os.environ.get("DOKTOK_RESTIC_PASSWORD", ""))
    _pipeline([[*cmd, "dump", args.snapshot, dump_arg], _pg_restore_cmd(args)], env, secrets)
    print(
        json.dumps(
            {"ok": True, "mode": "local-pg", "snapshot": args.snapshot, "target": args.pg_container}
        )
    )
    return 0


def mode_local_files(args: argparse.Namespace) -> int:
    secrets = [os.environ.get("DOKTOK_RESTIC_PASSWORD", "")]
    cmd, env = _restic_base(args, args.files_repo)
    target = Path(args.target_dir).resolve()
    if str(target) in ("/", ".") or target == Path.cwd():
        raise RestoreError(f"unsafe target directory: {target}")
    if args.dry_run:
        out = _run_capture([*cmd, "snapshots", args.snapshot, "--json"], env, secrets)
        print(json.dumps({"target_dir": str(target), "snapshots": json.loads(out or "[]")}))
        return 0
    target.mkdir(parents=True, exist_ok=True)
    _run_capture([*cmd, "restore", args.snapshot, "--target", str(target)], env, secrets)
    print(json.dumps({"ok": True, "mode": "local-files", "target_dir": str(target)}))
    return 0


def _pick_manifest(blobs: list[dict[str, Any]], date: str | None) -> str:
    names = [str(b["name"]) for b in blobs if str(b.get("name", "")).endswith(".json")]
    if date:
        prefix = f"db/manifest-{date}"
        names = [n for n in names if n.startswith(prefix)]
    if not names:
        raise RestoreError(f"no matching db/manifest-*.json found (date={date or 'latest'})")
    return sorted(names)[-1]


def _azure_base_url(args: argparse.Namespace) -> str:
    if args.base_url:
        return str(args.base_url).rstrip("/")
    env_base = os.environ.get("DOKTOK_AZURE_BASE_URL")
    if env_base:
        return str(env_base).rstrip("/")
    account = args.account or os.environ.get("DOKTOK_AZURE_ACCOUNT") or ""
    cont = args.container or os.environ.get("DOKTOK_AZURE_CONTAINER") or "doktok-backups"
    return f"https://{account}.blob.core.windows.net/{cont}"


def mode_azure(args: argparse.Namespace) -> int:
    sas = os.environ.get(args.sas_env, "")
    if not sas:
        raise RestoreError(f"SAS env var {args.sas_env} is not set")
    secrets = [sas, sas[1:] if sas.startswith("?") else ""]
    base_url = _azure_base_url(args)
    summary: dict[str, Any] = {}
    if args.pg_container or not args.files_dest:
        blobs = bio.list_blobs("db/manifest-", sas, base_url=base_url)
        manifest_name = _pick_manifest(blobs, args.date)
        manifest = bio.get_json(manifest_name, sas, base_url=base_url)
        summary["manifest"] = manifest_name
        summary["manifest_data"] = manifest

    if not args.pg_container and not args.files_dest:
        summary["note"] = "inspection only; pass --pg-container or --files-dest to restore"
        print(json.dumps(summary))
        return 0

    if args.pg_container:
        _check_pg_target_guard(args)
        passphrase = os.environ.get("DOKTOK_ARCHIVE_KEY") or os.environ.get("ARCHIVE_PASS") or ""
        if not passphrase:
            raise RestoreError(
                "DOKTOK_ARCHIVE_KEY (or ARCHIVE_PASS) is required to decrypt DB archive"
            )
        secrets.append(passphrase)
        scratch = (
            Path(args.scratch_dir).resolve()
            if args.scratch_dir
            else Path(tempfile.mkdtemp(prefix="doktok-restore-"))
        )
        created_scratch = args.scratch_dir is None
        scratch.mkdir(parents=True, exist_ok=True)
        archive_path = scratch / "archive.pgdump.zst.enc"
        try:
            pg_blob = manifest["pg_archive_blob"]
            bio.download_stream_to_file(
                pg_blob,
                sas,
                str(archive_path),
                expected_sha256=manifest.get("pg_archive_sha256"),
                base_url=base_url,
            )
            if manifest.get("pg_archive_bytes") is not None and archive_path.stat().st_size != int(
                manifest["pg_archive_bytes"]
            ):
                raise RestoreError("downloaded archive byte size does not match manifest")
            if not args.skip_extensions:
                _ensure_extensions(args, secrets)
            env = dict(os.environ, ARCHIVE_PASS=passphrase)
            decrypt_cmd = [
                "openssl",
                "enc",
                "-d",
                "-aes-256-cbc",
                "-pbkdf2",
                "-iter",
                "200000",
                "-pass",
                "env:ARCHIVE_PASS",
            ]
            _pipeline(
                [decrypt_cmd, ["zstd", "-dc"], _pg_restore_cmd(args)],
                env,
                secrets,
                stdin_file=archive_path,
            )
            summary["db_restored_to"] = f"{args.pg_container}/{args.pg_db}"
        finally:
            if archive_path.exists():
                archive_path.unlink()
            if created_scratch and scratch.exists():
                with contextlib.suppress(OSError):
                    scratch.rmdir()

    if args.files_dest:
        dest = Path(args.files_dest).resolve()
        if str(dest) in ("/", ".") or str(dest) == "/data/files":
            raise RestoreError(f"unsafe files destination: {dest}")
        dest.mkdir(parents=True, exist_ok=True)
        azcopy = args.azcopy_bin or os.environ.get("AZCOPY_BIN") or "/opt/doktok/bin/azcopy"
        if not (os.path.isfile(azcopy) and os.access(azcopy, os.X_OK)):
            found = shutil.which(azcopy)
            if not found:
                raise RestoreError(f"azcopy binary not found/executable: {azcopy}")
            azcopy = found
        sas_clean = sas[1:] if sas.startswith("?") else sas
        sub_prefix = f"{args.tenant}/docs.active" if args.tenant else ""
        src_base = f"{base_url.rstrip('/')}/objects"
        src = f"{src_base}/{sub_prefix}/?{sas_clean}" if sub_prefix else f"{src_base}/?{sas_clean}"
        cmd = [azcopy, "copy", src, str(dest), "--recursive=true", "--overwrite=true"]
        proc = subprocess.run(
            cmd, capture_output=True, text=True, check=False, env=dict(os.environ, SAS=sas)
        )
        if proc.returncode != 0:
            msg = _sanitize(proc.stderr.strip() or proc.stdout.strip(), secrets)
            raise RestoreError(f"azcopy copy failed (rc={proc.returncode}): {msg[:300]}")
        summary["files_restored_to"] = str(dest)

    print(json.dumps(summary))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="mode", required=True)

    def pg_common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--pg-container", default=None)
        sp.add_argument("--pg-db", default="doktok")
        sp.add_argument("--pg-user", default="doktok")
        sp.add_argument("--confirm-restore-to", default=None)
        sp.add_argument("--allow-prod-container", action="store_true")
        sp.add_argument("--clean", action="store_true")
        sp.add_argument("--skip-extensions", action="store_true")
        sp.add_argument("--pg-restore-cmd-json", default=None)

    lp = sub.add_parser("local-pg", help="Restore from local restic pg-restic (in backup-runner)")
    lp.add_argument("--snapshot", default="latest")
    lp.add_argument("--pg-repo", default="/backups/pg-restic")
    lp.add_argument("--stdin-filename", default=None)
    lp.add_argument("--restic-cmd-json", default=None)
    lp.add_argument("--list", action="store_true")
    lp.add_argument("--dry-run", action="store_true")
    pg_common(lp)

    lf = sub.add_parser("local-files", help="Restore from local files restic repo")
    lf.add_argument("--snapshot", default="latest")
    lf.add_argument("--files-repo", default="/backups/files")
    lf.add_argument("--target-dir", required=True)
    lf.add_argument("--restic-cmd-json", default=None)
    lf.add_argument("--dry-run", action="store_true")

    az = sub.add_parser("azure", help="Restore from Azure db/ archive and/or objects/ files")
    az.add_argument("--date", default=None, help="YYYY-MM-DD (default: latest manifest)")
    az.add_argument("--account", default=None)
    az.add_argument("--container", default=None)
    az.add_argument("--sas-env", default="DOKTOK_AZURE_SAS")
    az.add_argument("--base-url", default=None)
    az.add_argument("--scratch-dir", default=None)
    az.add_argument("--files-dest", default=None)
    az.add_argument("--tenant", default=None)
    az.add_argument("--azcopy-bin", default=None)
    pg_common(az)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.mode == "local-pg":
            return mode_local_pg(args)
        if args.mode == "local-files":
            return mode_local_files(args)
        return mode_azure(args)
    except (RestoreError, KeyError, ValueError, OSError) as e:
        print(f"restore error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
