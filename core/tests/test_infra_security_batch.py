"""Infra / backup-DRP / restore security batch (#1132, #1133, #1134, #1140, #1141 item 1).

Every test runs in a tmp_path sandbox with mocked external commands (docker/psql/pg_dump/pg_restore)
or pure Python modules. Nothing touches production containers, real databases, real backups, .env
files or directories outside tmp_path (plus short-lived work files created inside tmp_path).
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from doktok_contracts.schemas import BackupManifest, BackupManifestMember
from doktok_core.backup import export as export_mod
from doktok_core.backup import restore as restore_mod
from doktok_core.backup.pg_client import pg_client_connection
from doktok_core.config import Settings
from doktok_core.ingestion.layout import FilesystemLayout
from doktok_core.tenants.ids import InvalidTenantId, validate_tenant_id
from doktok_core.tenants.provisioning import validate_tenant_id as prov_validate

REPO_ROOT = Path(__file__).resolve().parents[2]
CORE_PY = sys.executable
DSN_PW = "postgresql://doktok:pw-not-real@localhost:5432/doktok"  # pragma: allowlist secret
DSN_PW_LOCAL = "postgresql://doktok:pw-not-real@127.0.0.1:5432/doktok"  # pragma: allowlist secret
_TEST_KEY_ONE = "key-one"  # pragma: allowlist secret
_TEST_KEY_TWO = "key-two"  # pragma: allowlist secret
_REAL_SUBPROCESS_RUN = subprocess.run

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def _run(
    args: list[str],
    *,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    input_bytes: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return _REAL_SUBPROCESS_RUN(
        args,
        cwd=str(cwd or REPO_ROOT),
        env=env,
        input=input_bytes,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def _write_exe(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(0o755)
    return path


def _base_env(tmp_path: Path, fake_bin: Path) -> dict[str, str]:
    env = dict(os.environ)
    for key in list(env):
        if key.startswith(("DOKTOK_", "PG")):
            env.pop(key, None)
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '/usr/bin:/bin')}"
    env["TMPDIR"] = str(tmp_path / "tmp")
    Path(env["TMPDIR"]).mkdir(parents=True, exist_ok=True)
    return env


# ==================================================================================================
# #1132 - recover-stuck-extract.sh + clean-tenant + FilesystemLayout
# ==================================================================================================


def test_recover_stuck_extract_hostile_filenames_no_injection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_bin = tmp_path / "bin"
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    if shutil.which("sha256sum") is None:
        _write_exe(fake_bin / "sha256sum", 'exec shasum -a 256 "$@"\n')

    # Fake docker: worker `sh -s` runs REAL sh in tmp_path; DB psql returns canned JSON rows.
    _write_exe(
        fake_bin / "docker",
        f"""
printf '%s\\n' "$*" >> "{log_dir}/docker.log"
if [ "${{1:-}}" = "exec" ] && [ "${{2:-}}" = "-i" ]; then
    shift 3
    exec "$@"
fi
sql=""
prev=""
for a in "$@"; do
    if [ "$prev" = "-c" ]; then sql="$a"; break; fi
    prev="$a"
done
case "$sql" in
    *json_build_object*) cat "{log_dir}/rows.jsonl" ;;
    UPDATE\\ *) printf '%s\\n' "$sql" >> "{log_dir}/updates.log" ;;
esac
exit 0
""",
    )

    files_root = tmp_path / "files"
    tenant = "dev"
    # Hostile names: quotes, semicolons, command substitution, backticks, pipes (column delimiter).
    f1 = "a'; touch PWNED_SQ; $(touch PWNED_SUB) `touch PWNED_BT`#.pdf"
    f2 = "x|y|z.pdf"
    payload1 = b"surviving bytes one"
    payload2 = b"surviving bytes two"
    dup1 = files_root / tenant / "duplicates" / "job1" / f1
    dup2 = files_root / tenant / "duplicates" / "job2" / f2
    dup1.parent.mkdir(parents=True)
    dup2.parent.mkdir(parents=True)
    dup1.write_bytes(payload1)
    dup2.write_bytes(payload2)
    sha1 = hashlib.sha256(payload1).hexdigest()
    sha2 = hashlib.sha256(payload2).hexdigest()
    staged1 = files_root / tenant / "in.process" / "j1" / "source.pdf"
    staged2 = files_root / tenant / "in.process" / "j2" / "source.pdf"

    rows = [
        {
            "id": "doc111",
            "staged": str(staged1),
            "filename": f1,
            "sha": sha1,
            "status": "failed",
        },
        {
            "id": "doc222",
            "staged": str(staged2),
            "filename": f2,
            "sha": sha2,
            "status": "processing",
        },
    ]
    (log_dir / "rows.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
    )

    env = _base_env(tmp_path, fake_bin)
    env["FAKE_LOG_DIR"] = str(log_dir)
    env["DOKTOK_TENANT"] = tenant
    env["FILES_ROOT_IN_CONTAINER"] = str(files_root)
    script = str(REPO_ROOT / "scripts" / "recover-stuck-extract.sh")

    # Dry-run: read-only probes run via `sh -s` argv (safe), NO copy and NO SQL UPDATE.
    dry = _run(["bash", script], env=env, cwd=tmp_path)
    assert dry.returncode == 0, dry.stderr + dry.stdout
    assert not staged1.exists() and not staged2.exists()
    assert not (log_dir / "updates.log").exists()
    dlog = (log_dir / "docker.log").read_text(encoding="utf-8")
    assert " sh -c " not in dlog and " sh -c" not in dlog.replace("sh -s --", "")

    # Apply: restores exact hostile-named files by sha256 and issues parameterized SQL updates.
    (log_dir / "docker.log").unlink()
    app = _run(["bash", script, "--apply"], env=env, cwd=tmp_path)
    assert app.returncode == 0, app.stderr + app.stdout
    assert staged1.read_bytes() == payload1
    assert staged2.read_bytes() == payload2
    updates = (log_dir / "updates.log").read_text(encoding="utf-8")
    assert ":'tenant'" in updates and ":'doc_id'" in updates
    assert f1 not in updates and "tenant=dev" not in updates
    assert list(tmp_path.glob("PWNED*")) == []
    assert not (tmp_path / "pwned").exists()


@pytest.mark.parametrize("bad_tenant", ["..", ".", "x'; DROP TABLE documents;--"])
def test_recover_stuck_extract_rejects_hostile_tenant(bad_tenant: str, tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    _write_exe(fake_bin / "docker", 'echo CALLED >> "' + str(tmp_path / "called") + '"\nexit 0\n')
    env = _base_env(tmp_path, fake_bin)
    env["DOKTOK_TENANT"] = bad_tenant
    proc = _run(
        ["bash", str(REPO_ROOT / "scripts" / "recover-stuck-extract.sh")], env=env, cwd=tmp_path
    )
    assert proc.returncode != 0
    assert not (tmp_path / "called").exists()


@pytest.mark.parametrize("bad", [".", "..", "a/b", "a b", "*", "x_%", "';id;"])
def test_clean_tenant_shell_rejects_traversal_and_wildcards(bad: str, tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    _write_exe(fake_bin / "uv", 'touch "' + str(tmp_path / "uv-called") + '"\nexit 0\n')
    env = _base_env(tmp_path, fake_bin)
    proc = _run(
        ["bash", str(REPO_ROOT / "scripts" / "clean-tenant.sh"), bad, "-y"], env=env, cwd=tmp_path
    )
    assert proc.returncode != 0
    assert not (tmp_path / "uv-called").exists()


def test_filesystem_layout_and_clean_tenant_defense_in_depth(tmp_path: Path) -> None:
    files_root = tmp_path / "files"
    files_root.mkdir()
    for bad in (".", "..", "a/b", "x y"):
        with pytest.raises((ValueError, InvalidTenantId)):
            FilesystemLayout(files_root, bad)
    assert prov_validate("tenant_a-1") == "tenant_a-1"
    with pytest.raises(InvalidTenantId):
        validate_tenant_id("..")

    # Symlink inside files_root pointing outside root's direct child containment is refused.
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(outside, files_root / "evil")
    with pytest.raises(ValueError):
        FilesystemLayout(files_root, "evil")

    # Sibling tenant directories survive a real layout cleanup flow via mocked DB.
    layout = FilesystemLayout(files_root, "victim")
    layout.ensure()
    (layout.ingest / "doc.txt").write_text("payload", encoding="utf-8")
    other = FilesystemLayout(files_root, "survivor")
    other.ensure()
    (other.ingest / "keep.txt").write_text("keep", encoding="utf-8")

    spec = importlib.util.spec_from_file_location(
        "clean_tenant_under_test", REPO_ROOT / "scripts" / "_clean_tenant.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # Hostile env tenant never connects to DB nor deletes anything.
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setattr(
            mod,
            "get_settings",
            lambda: SimpleNamespace(files_root=str(files_root), database_url="x"),
        )
        monkeypatch.setenv("DOKTOK_CLEAN_TENANT", "..")
        monkeypatch.setattr(
            mod, "Database", lambda *a, **k: (_ for _ in ()).throw(AssertionError("DB opened"))
        )
        assert mod.main() == 2
        assert (outside / "x" if (outside / "x").exists() else outside).exists()

        executed: list[tuple[str, tuple[Any, ...]]] = []

        class FakeCursor:
            def __init__(self, rows: list[Any] | None = None, one: Any = None) -> None:
                self._rows = rows or []
                self._one = one

            def fetchall(self) -> list[Any]:
                return self._rows

            def fetchone(self) -> Any:
                return self._one

        class FakeConn:
            def transaction(self) -> Any:
                return contextlib.nullcontext()

            def execute(self, q: Any, params: Any = ()) -> FakeCursor:
                text = q.as_string(None) if hasattr(q, "as_string") else str(q)
                executed.append((text, tuple(params)))
                if "information_schema.columns" in text:
                    return FakeCursor(
                        rows=[
                            ("public", "documents"),
                            ("public", "document_chunks"),
                            ("public", "users"),
                            ("public", "app_settings"),
                        ]
                    )
                if "pg_constraint" in text:
                    return FakeCursor(rows=[("document_chunks", "documents")])
                if "count(*)" in text:
                    return FakeCursor(one=(1,))
                return FakeCursor()

        fake_conn = FakeConn()

        class FakeDB:
            def connection(self) -> Any:
                return contextlib.nullcontext(fake_conn)

            def close(self) -> None:
                pass

        monkeypatch.setattr(mod, "Database", lambda dsn: FakeDB())
        monkeypatch.setenv("DOKTOK_CLEAN_TENANT", "victim")
        assert mod.main() == 0
    finally:
        monkeypatch.undo()

    # Child table deleted before parent, app_settings has exact prefix (no LIKE), tenant bound.
    deletes = [(sql, p) for sql, p in executed if sql.startswith("DELETE")]
    table_deletes = [(sql, p) for sql, p in deletes if 'FROM "public".' in sql]
    names = [sql.split('"')[3] for sql, _ in table_deletes]
    assert "app_settings" not in names  # filtered via _GLOBAL_ONLY_TABLES
    assert set(names) == {"documents", "document_chunks", "users"}
    assert names.index("document_chunks") < names.index("documents")
    assert all(p == ("victim",) for _, p in table_deletes)
    assert all("LIKE" not in sql for sql, _ in executed)
    prefix_deletes = [(sql, p) for sql, p in deletes if "app_settings" in sql]
    assert prefix_deletes and prefix_deletes[0][1] == (len("tenant:victim:"), "tenant:victim:")
    assert not (layout.ingest / "doc.txt").exists()
    assert layout.ingest.is_dir() and layout.base.parent == files_root
    assert (other.ingest / "keep.txt").read_text(encoding="utf-8") == "keep"


# ==================================================================================================
# #1133 - deploy-to-box tracked files, restore.sh mount/fail-safe, restore-import rehearsal + TOCTOU
# ==================================================================================================


def test_deploy_to_box_print_files_excludes_secrets_and_backups() -> None:
    proc = _run(["bash", str(REPO_ROOT / "deploy" / "deploy-to-box.sh"), "--print-files"])
    assert proc.returncode == 0, proc.stderr
    # -z writes NUL; subprocess text mode keeps NUL in Python str.
    files = [f for f in proc.stdout.split("\x00") if f]
    assert "docker-compose.prod.yml" in files
    assert ".env.production.example" in files
    for f in files:
        name = f.rsplit("/", 1)[-1]
        top = f.split("/")[0]
        assert not top.startswith("backups"), f
        assert top != ".kimi", f
        assert not name.endswith(".log"), f
        assert not (
            name == ".env" or (name.startswith(".env") and not name.endswith(".example"))
        ), f


def test_deploy_to_box_filter_against_hostile_tracked_files(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "deploy").mkdir(parents=True)
    (repo / "backups" / "files").mkdir(parents=True)
    (repo / ".kimi").mkdir()
    shutil.copy(REPO_ROOT / "deploy" / "deploy-to-box.sh", repo / "deploy" / "deploy-to-box.sh")
    shutil.copy(REPO_ROOT / "deploy" / "lib.sh", repo / "deploy" / "lib.sh")
    for rel in (
        ".env",
        ".env.local",
        ".env.production",
        ".env.example",
        "backups/files/config",
        "backups.azure-restore/pg/data",
        ".kimi/config",
        "worker.log",
        "main.py",
    ):
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    assert _run(["git", "init", "-q"], cwd=repo).returncode == 0
    assert _run(["git", "add", "-f", "."], cwd=repo).returncode == 0
    proc = _run(["bash", str(repo / "deploy" / "deploy-to-box.sh"), "--print-files"])
    assert proc.returncode == 0, proc.stderr
    files = {f for f in proc.stdout.split("\x00") if f}
    assert files == {".env.example", "main.py", "deploy/lib.sh", "deploy/deploy-to-box.sh"}


def _make_fake_docker_compose(bin_dir: Path, log_file: Path) -> None:
    _write_exe(
        bin_dir / "docker",
        f"""
printf '%s\\n' "$*" >> "{log_file}"
for a in "$@"; do
    if [ "$a" = "pgbackrest" ] && [ -f "${{FAIL_FLAG:-/nonexistent}}" ]; then
        exit 1
    fi
done
exit 0
""",
    )
    _write_exe(bin_dir / "sleep", "exit 0\n")


def test_restore_sh_compose_target_safety_and_rw_only_restore(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    dlog = tmp_path / "docker.log"
    _make_fake_docker_compose(fake_bin, dlog)
    backups = tmp_path / "backups"
    files_root = tmp_path / "storage" / "files"
    files_root.mkdir(parents=True)
    env = _base_env(tmp_path, fake_bin)
    env.update(
        {
            "DOKTOK_DEPLOY_MODE": "compose",
            "DOKTOK_BACKUP_DIR": str(backups),
            "DOKTOK_FILES_ROOT": str(files_root),
        }
    )
    script = str(REPO_ROOT / "deploy" / "restore.sh")

    # Prefix-sibling like files-restore-test must NEVER be mapped to live /data/files.
    p1 = _run(["bash", script, str(files_root) + "-restore-test"], env=env)
    assert p1.returncode != 0
    assert not dlog.exists()  # rejected before touching docker / sleeping

    p2 = _run(["bash", script, str(files_root) + "*"], env=env)
    assert p2.returncode == 2
    p3 = _run(["bash", script, str(backups / "pg")], env=env)
    assert p3.returncode != 0

    # Live exact restore: fails pgbackrest restore -> trap restarts db, backend, worker, leaves
    # maintenance.flag ON and writes failed restore.json.
    fail_flag = tmp_path / "fail-pg"
    fail_flag.write_text("1", encoding="utf-8")
    env["FAIL_FLAG"] = str(fail_flag)
    failed = _run(["bash", script, str(files_root)], env=env)
    assert failed.returncode != 0
    assert (backups / "status" / "maintenance.flag").is_file()
    rstat = json.loads((backups / "status" / "restore.json").read_text(encoding="utf-8"))
    assert rstat["state"] == "failed"
    dtext = dlog.read_text(encoding="utf-8")
    assert "stop backend" in dtext and "stop worker" in dtext and "stop db" in dtext
    assert "up -d db" in dtext and "up -d backend" in dtext and "up -d worker" in dtext

    # Success mounts /data/files rw only in one-off runner override and clears maintenance.
    fail_flag.unlink()
    env.pop("FAIL_FLAG")
    dlog.unlink()
    ok_run = _run(["bash", script, str(files_root)], env=env)
    assert ok_run.returncode == 0, ok_run.stderr + ok_run.stdout
    assert not (backups / "status" / "maintenance.flag").exists()
    dtext = dlog.read_text(encoding="utf-8")
    assert "doktok-restore-rw." in dtext and "deploy/restore-files.sh /data/files" in dtext
    # Override file cleaned up after run.
    assert list(Path(env["TMPDIR"]).glob("doktok-restore-rw.*")) == []


def test_restore_import_verification_and_atomic_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Minimal sandbox repo holding deploy/ scripts + stub backup.sh.
    repo = tmp_path / "repo"
    deploy_dir = repo / "deploy"
    deploy_dir.mkdir(parents=True)
    for name in ("lib.sh", "restore-import.sh", "pg_restore_sql.py"):
        shutil.copy(REPO_ROOT / "deploy" / name, deploy_dir / name)
    # Script cds to tmp_path/repo; PYTHONPATH appends the worktree paths passed below.
    # our real worktree core/contracts (passed via PYTHONPATH below).

    secret = "manifest-hmac-secret-key-value"  # pragma: allowlist secret
    files_root_src = tmp_path / "src_files"
    (files_root_src / "tenant1").mkdir(parents=True)
    (files_root_src / "tenant1" / "doc.txt").write_text("restored-bytes", encoding="utf-8")
    live_root = tmp_path / "live_files"
    (live_root / "tenant1").mkdir(parents=True)
    (live_root / "tenant1" / "doc.txt").write_text("prior-live-bytes", encoding="utf-8")

    export_dir = tmp_path / "exports"
    monkeypatch.setattr(export_mod.subprocess, "run", _fake_pg_subprocess)
    paths = export_mod.ExportPaths(
        export_dir=export_dir,
        files_root=files_root_src,
        database_url=DSN_PW,  # pragma: allowlist secret
        secrets_key=secret,
        app_version="0.2.0",
        app_schema_version=5,
    )
    info = export_mod.build_export(paths, "exp-test")
    assert info.status == "ready", info.error
    tgz = export_mod.staged_archive_path(export_dir, "exp-test")

    staged_id = "ab" * 16  # 32 lowercase hex chars, computed so no hex-secret literal
    sdir = export_dir / "restores" / staged_id
    extracted = sdir / "extracted"
    restore_mod.safe_extract(tgz, extracted, secrets_key=secret)
    restore_mod._mark_validated(sdir, "tester")  # noqa: SLF001

    fake_bin = tmp_path / "bin"
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    _write_exe(fake_bin / "python", "exit 0\n")  # `python -m doktok_api migrate`
    _write_exe(
        fake_bin / "doktok-worker",
        'printf "%s\\n" "$*" >> "' + str(log_dir / "worker.log") + '"\nexit 0\n',
    )
    _write_exe(
        fake_bin / "systemctl",
        'printf "%s\\n" "$*" >> "' + str(log_dir / "systemctl.log") + '"\nexit 0\n',
    )
    # Fake psql / pg_dump / pg_restore: assert PGPASSWORD is used and password never in argv.
    pw_guard = """
for a in "$@"; do
    case "$a" in *"pw-not-real"*) echo "PASSWORD ON ARGV: $a" >&2; exit 99 ;; esac
done
"""
    _write_exe(
        fake_bin / "psql",
        pw_guard
        + f"""
case " $* " in
    *" -f "*)
        sql="$(cat)"
        case "$sql" in
            *"set_config('search_path', '', false)"*) exit 97 ;;
        esac
        case "$sql" in
            *"set_config('search_path', 'public, pg_catalog', false)"*) ;;
            *) exit 98 ;;
        esac
        count_file="{log_dir}/pg_restore_count"
        n=$(( $(cat "$count_file" 2>/dev/null || echo 0) + 1 ))
        echo "$n" > "$count_file"
        printf "%s\\n" "$sql" > "{log_dir}/pg_restore_stdin_$n.sql"
        if [ "${{FAIL_PG_RESTORE:-0}}" = "1" ] && [ "$n" -eq 1 ]; then
            echo "ERROR: simulated psql apply failure" >&2
            exit 5
        fi
        ;;
esac
exit 0
""",
    )
    _write_exe(
        fake_bin / "pg_dump",
        pw_guard + 'printf "prior-db-custom-dump"\n',
    )
    _write_exe(
        fake_bin / "pg_restore",
        pw_guard
        + """
case " $* " in
    *" -f "*) ;;
    *) exit 96 ;;
esac
cat >/dev/null
printf "SELECT pg_catalog.set_config('search_path', '', false);\\nSELECT 42;\\n"
exit 0
""",
    )

    for bname in ("backup.sh", "backup-local.sh"):
        backup_script = deploy_dir / bname
        backup_script.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        backup_script.chmod(0o755)

    env = _base_env(tmp_path, fake_bin)
    work_base = tmp_path / "work-base"
    work_base.mkdir()
    env.update(
        {
            "PATH": f"{fake_bin}:{os.environ.get('PATH', '')}",
            "PYTHONPATH": f"{REPO_ROOT}/core:{REPO_ROOT}/contracts",
            "DOKTOK_PYTHON": CORE_PY,
            "DOKTOK_BACKUP_DIR": str(tmp_path / "backups"),
            "DOKTOK_BACKUP_EXPORT_DIR": str(export_dir),
            "DOKTOK_FILES_ROOT": str(live_root),
            "DOKTOK_DATABASE_URL": DSN_PW_LOCAL,  # pragma: allowlist secret
            "DOKTOK_RESTORE_WORK_BASE": str(work_base),
            "DOKTOK_RESTORE_LOCK_FILE": str(tmp_path / "restore.lock"),
            "DOKTOK_SECRETS_KEY": secret,
        }
    )

    # 1) Tamper with a staged member AFTER .validated marker -> refused BEFORE backup or pg_restore.
    (extracted / "files" / "tenant1" / "doc.txt").write_text("TAMPERED", encoding="utf-8")
    tampered = _run(["bash", str(deploy_dir / "restore-import.sh"), staged_id], env=env, cwd=repo)
    assert tampered.returncode == 1, tampered.stdout + tampered.stderr
    assert not (log_dir / "pg_restore_count").exists()
    assert (live_root / "tenant1" / "doc.txt").read_text(encoding="utf-8") == "prior-live-bytes"

    # 2) Restore tampered file back to good copy -> happy path succeeds, swaps files, clears maint.
    shutil.copy(files_root_src / "tenant1" / "doc.txt", extracted / "files" / "tenant1" / "doc.txt")
    ok = _run(["bash", str(deploy_dir / "restore-import.sh"), staged_id], env=env, cwd=repo)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert (live_root / "tenant1" / "doc.txt").read_text(encoding="utf-8") == "restored-bytes"
    assert not list(tmp_path.glob("live_files.old.*"))  # .old cleaned after verified success
    assert not (tmp_path / "backups" / "status" / "maintenance.flag").exists()
    assert not sdir.exists()  # consumed staging cleaned on success
    sys_log = (log_dir / "systemctl.log").read_text(encoding="utf-8")
    assert "stop" in sys_log and "start" in sys_log  # timers locked out and restarted

    # 3) Failure rehearsal: rebuild staging, fail the first destructive pg_restore -> DB rollback
    #    runs pg_restore a SECOND time, prior files restored, worker + timers restarted, maint ON.
    extracted.mkdir(parents=True)
    restore_mod.safe_extract(tgz, extracted, secrets_key=secret)
    restore_mod._mark_validated(sdir, "tester")  # noqa: SLF001
    old_dirs = sorted(tmp_path.glob("live_files.old.*"), key=lambda p: p.stat().st_mtime)
    for d in old_dirs:
        shutil.rmtree(d)
    (live_root / "tenant1" / "doc.txt").write_text("prior-live-bytes", encoding="utf-8")
    (log_dir / "pg_restore_count").unlink(missing_ok=True)
    env["FAIL_PG_RESTORE"] = "1"
    (log_dir / "systemctl.log").unlink(missing_ok=True)
    fail = _run(["bash", str(deploy_dir / "restore-import.sh"), staged_id], env=env, cwd=repo)
    assert fail.returncode == 1, fail.stdout + fail.stderr
    assert (log_dir / "pg_restore_count").read_text().strip() == "2"  # import + rollback apply
    assert "public, pg_catalog" in (log_dir / "pg_restore_stdin_2.sql").read_text()
    assert (live_root / "tenant1" / "doc.txt").read_text(encoding="utf-8") == "prior-live-bytes"
    assert (tmp_path / "backups" / "status" / "maintenance.flag").is_file()
    sys_log2 = (log_dir / "systemctl.log").read_text(encoding="utf-8")
    assert "start" in sys_log2  # timers restarted even on failure


def _fake_pg_subprocess(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
    argv = args[0] if args else kwargs.get("args")
    if argv and argv[0] == "pg_dump":
        # password must NOT be in argv (M9); password lives in kwargs["env"]["PGPASSWORD"].
        assert all("pw-not-real" not in str(a) for a in argv)
        Path(argv[argv.index("-f") + 1]).write_bytes(b"fake-custom-pg-dump")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
    if argv and argv[0] == "psql":
        assert all("pw-not-real" not in str(a) for a in argv)
        return subprocess.CompletedProcess(argv, 0, stdout="17.2\n", stderr="")
    return _REAL_SUBPROCESS_RUN(*args, **kwargs)


def test_restore_import_toctou_manifest_swap_refused() -> None:
    """Unit check of verify_staged_for_apply: missing marker, HMAC tamper and cross-key refusal."""
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        ext = root / "extracted"
        (ext / "files").mkdir(parents=True)
        (ext / "db.dump").write_bytes(b"db")
        member = BackupManifestMember(
            name="db.dump", size=2, sha256=hashlib.sha256(b"db").hexdigest()
        )
        m = BackupManifest(
            created_at=datetime.now(UTC),
            app_version="0.2.0",
            pg_version="17.2",
            members=[member],
        )
        m.manifest_hmac = export_mod._manifest_hmac("key-one", [member])
        (ext / "manifest.json").write_text(m.model_dump_json(), encoding="utf-8")
        # Missing .validated marker refused even with intact hashes.
        assert restore_mod.verify_staged_for_apply(root, secrets_key=_TEST_KEY_ONE) != []
        (root / ".validated").write_text(json.dumps({"actor": "a"}), encoding="utf-8")
        assert restore_mod.verify_staged_for_apply(root, secrets_key=_TEST_KEY_ONE) == []
        assert restore_mod.verify_staged_for_apply(root, secrets_key=_TEST_KEY_TWO) != []
        assert (
            restore_mod.verify_staged_for_apply(
                root, secrets_key=_TEST_KEY_TWO, allow_break_glass=True
            )
            == []
        )
        (ext / "db.dump").write_bytes(b"changed")
        assert (
            restore_mod.verify_staged_for_apply(
                root, secrets_key=_TEST_KEY_TWO, allow_break_glass=True
            )
            != []
        )


# ==================================================================================================
# #1134 - Gotenberg pinning, LO link-block options, loopback port, dedicated network
# ==================================================================================================


def test_gotenberg_compose_pinning_network_and_options() -> None:
    import yaml

    prod = yaml.safe_load((REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    dev = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))

    for cfg in (prod, dev):
        g = cfg["services"]["gotenberg"]
        image = g["image"]
        assert "@sha256:" in image
        assert "gotenberg/gotenberg:8." in image
        tag_part = image.split("gotenberg/gotenberg:")[1].split("@")[0]
        parts = tuple(int(x) for x in tag_part.split("."))
        assert parts >= (8, 34, 0) and parts != (8, 38, 1)
        cmd = g["command"]
        assert isinstance(cmd, list) and cmd[0] == "gotenberg"
        assert "--libreoffice-deny-private-ips=true" in cmd
        assert "--libreoffice-deny-public-ips=true" in cmd
        assert "--libreoffice-deny-list=.*" in cmd
        assert "--chromium-disable-routes=true" in cmd

    assert list(prod["services"]["gotenberg"]["networks"]) == ["gotenberg"]
    assert "gotenberg" in prod["services"]["worker"]["networks"]
    assert prod["networks"]["gotenberg"].get("internal") is True
    assert not prod["services"]["gotenberg"].get("ports")  # no host ports in prod

    dev_ports = dev["services"]["gotenberg"]["ports"]
    assert all(str(p).startswith("127.0.0.1:") for p in dev_ports)


def test_gotenberg_normalizer_sends_safe_options(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import doktok_modalities_files.normalize as norm_mod

    captured: dict[str, Any] = {}

    class _Resp:
        content = b"%PDF-fake"

        def raise_for_status(self) -> None:
            return None

    def fake_post(url: str, **kwargs: Any) -> _Resp:
        captured["url"] = url
        captured.update(kwargs)
        return _Resp()

    monkeypatch.setattr(httpx, "post", fake_post)
    doc = tmp_path / "a.docx"
    doc.write_bytes(b"docx-bytes")
    out = norm_mod.GotenbergNormalizer("http://127.0.0.1:3000/").to_pdf(
        str(doc), "application/msword"
    )
    assert out == b"%PDF-fake"
    assert captured["url"] == "http://127.0.0.1:3000/forms/libreoffice/convert"
    assert captured["data"]["exportLinksRelativeFsys"] == "false"
    assert captured["data"]["convertOooTargetToPdfTarget"] == "false"


# ==================================================================================================
# #1140 - backup permissions/timer, WAL vs base masking, HMAC M8, CA fingerprint, nft, M9 argv
# ==================================================================================================


def test_logical_backup_umask_and_password_off_argv(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    record = tmp_path / "pg_dump_call.json"

    # Fake pg_dump via python so we can inspect argv/env JSON cleanly and write -f output.
    py_dump = tmp_path / "fake_dump.py"
    py_dump.write_text(
        "import json, os, sys\n"
        f"data = {{'argv': sys.argv, 'pw': os.environ.get('PGPASSWORD')}}\n"
        f"open({str(record)!r}, 'w').write(json.dumps(data))\n"
        "out = sys.argv[sys.argv.index('-f') + 1]\n"
        "open(out, 'wb').write(b'dump-bytes')\n",
        encoding="utf-8",
    )
    _write_exe(fake_bin / "pg_dump", f'exec "{CORE_PY}" "{py_dump}" "$@"\n')
    env = _base_env(tmp_path, fake_bin)
    backups = tmp_path / "backups"
    env["DOKTOK_BACKUP_DIR"] = str(backups)
    env["DOKTOK_DATABASE_URL"] = (
        "postgresql://doktok:topsecretpw123@localhost:5432/doktok"  # pragma: allowlist secret
    )

    proc = _run(["bash", "-c", "umask 022; exec bash deploy/backup-pg-logical.sh"], env=env)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    dumps = list((backups / "pg" / "logical").glob("doktok-*.dump"))
    assert len(dumps) == 1
    assert (dumps[0].stat().st_mode & 0o777) == 0o600
    assert (dumps[0].parent.stat().st_mode & 0o777) == 0o700
    rec = json.loads(record.read_text(encoding="utf-8"))
    assert "topsecretpw123" not in " ".join(rec["argv"])
    assert rec["pw"] == "topsecretpw123"  # pragma: allowlist secret

    # Logical unit files shipped for manual runs; timer retired inside install-systemd.sh.
    svc = (REPO_ROOT / "deploy" / "systemd" / "doktok-backup-pg-logical.service").read_text()
    assert "UMask=0077" in svc
    assert (REPO_ROOT / "deploy" / "systemd" / "doktok-backup-pg-logical.timer").is_file()
    install_sh = (REPO_ROOT / "deploy" / "install-systemd.sh").read_text()
    assert "doktok-backup-pg-logical.timer" in install_sh
    assert "ensure_status_requests_dir" in install_sh


def test_pg_wal_freshness_does_not_mask_failed_base_backup(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    now = int(__import__("time").time())
    # Fake psql returns fresh WAL archiver row: epoch|lag|failed_count|failed_age.
    _write_exe(fake_bin / "psql", f'echo "{now - 10}|10|0|999999"\n')
    # Fake pgbackrest info returns an OLD base backup (6h ago: stale while WAL is fresh).
    stop_ts = now - 6 * 3600
    info = [
        {
            "name": "doktok",
            "status": {"code": 0, "message": "ok"},
            "backup": [{"timestamp": {"stop": stop_ts}}],
        }
    ]
    info_file = tmp_path / "info.json"
    info_file.write_text(json.dumps(info), encoding="utf-8")
    _write_exe(fake_bin / "pgbackrest", f'cat "{info_file}"\n')

    backups = tmp_path / "backups"
    status = backups / "status"
    status.mkdir(parents=True)
    env = _base_env(tmp_path, fake_bin)
    env["DOKTOK_BACKUP_DIR"] = str(backups)
    env["DOKTOK_DEPLOY_MODE"] = "host"
    env["DOKTOK_DATABASE_URL"] = "postgresql://doktok@localhost:5432/doktok"

    proc = _run(["bash", str(REPO_ROOT / "deploy" / "pg-wal-freshness.sh")], env=env)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    pg = json.loads((status / "pg.json").read_text(encoding="utf-8"))
    assert pg["wal_ok"] is True and pg["wal_lag_s"] == 10  # WAL still fresh
    assert pg["base_backup_ok"] is False  # stale base detected (6h > 3h default)
    assert pg["ok"] is False

    # Even an explicitly recorded base-backup failure newer than last base is not masked.
    _write_exe(fake_bin / "pgbackrest", "exit 1\n")
    failed_at = (
        __import__("datetime")
        .datetime.now(__import__("datetime").UTC)
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    (status / "pg.json").write_text(
        json.dumps(
            {
                "leg": "pg",
                "ok": False,
                "last_run_at": failed_at,
                "base_backup_ok": False,
                "base_backup_at": failed_at,
                "base_backup_error_at": failed_at,
            }
        ),
        encoding="utf-8",
    )
    proc2 = _run(["bash", str(REPO_ROOT / "deploy" / "pg-wal-freshness.sh")], env=env)
    assert proc2.returncode == 0
    pg2 = json.loads((status / "pg.json").read_text(encoding="utf-8"))
    assert pg2["base_backup_ok"] is False and pg2["ok"] is False

    # Local checker also fails (and exits non-zero) despite fresh WAL timestamp in pg.json, even
    # when every OTHER leg is fresh and healthy.
    iso_now = (
        __import__("datetime")
        .datetime.now(__import__("datetime").UTC)
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    )
    for leg in ("files", "offsite", "drill"):
        (status / f"{leg}.json").write_text(
            json.dumps({"leg": leg, "ok": True, "last_run_at": iso_now}), encoding="utf-8"
        )
    pg2["ok"] = True  # prove checker catches base failure even if pg leg overall flag said true
    (status / "pg.json").write_text(json.dumps(pg2), encoding="utf-8")
    chk = _run(["bash", str(REPO_ROOT / "deploy" / "check-backup-freshness.sh")], env=env)
    assert chk.returncode != 0
    assert "base backup" in (chk.stderr + chk.stdout).lower()


def test_manifest_hmac_requires_key_and_pg_client_strips_password() -> None:
    members = [BackupManifestMember(name="db.dump", size=1, sha256="a" * 64)]
    with pytest.raises(ValueError):
        export_mod._manifest_hmac("", members)
    keyed = export_mod._manifest_hmac("key-a", members)
    assert len(keyed) == 64
    assert (
        restore_mod.validate_manifest_integrity(
            BackupManifest(
                created_at=datetime.now(UTC),
                app_version="x",
                pg_version="17",
                members=members,
                manifest_hmac=keyed,
            ),
            "",
        )
        != []
    )

    dsn, env = pg_client_connection("postgresql://doktok:se%40cr3t@db:5432/doktok?sslmode=disable")
    assert "cr3t" not in dsn and "se@" not in dsn
    assert dsn == "postgresql://doktok@db:5432/doktok?sslmode=disable"
    assert env["PGPASSWORD"] == "se@cr3t"  # pragma: allowlist secret


def test_root_ca_fingerprint_emitted_and_nft_forward_rules(tmp_path: Path) -> None:
    cert_dir = tmp_path / "certs"
    proc = _run(
        ["bash", str(REPO_ROOT / "deploy" / "generate-selfsigned-certs.sh"), "--dir", str(cert_dir)]
    )
    assert proc.returncode == 0, proc.stderr + proc.stdout
    fp_file = cert_dir / "rootCA.fingerprint.txt"
    assert fp_file.is_file()
    out = _run(
        [
            "openssl",
            "x509",
            "-in",
            str(cert_dir / "rootCA.crt"),
            "-noout",
            "-fingerprint",
            "-sha256",
        ]
    )
    expected = out.stdout.strip().split("=", 1)[1]
    assert expected in fp_file.read_text(encoding="utf-8")
    assert expected in proc.stdout

    nft = (REPO_ROOT / "deploy" / "firewall-openai-only.example.nft").read_text(encoding="utf-8")
    assert "hook forward" in nft and "DOCKER-USER" in nft
    assert "ip daddr 172.16.0.0/12 accept" not in nft
    assert "ip daddr 192.168.0.0/16 accept" not in nft
    assert (
        "AZURE_BLOB_IPS" in nft
    )  # offsite Azure backups not silently broken by OpenAI-only policy


def test_drp_api_surfaces_base_backup_failure(tmp_path: Path) -> None:
    from doktok_api.main import create_app
    from doktok_contracts.ports import AppSettingsRepository
    from doktok_core.registry import build_registry
    from doktok_core.settings.inmemory import InMemoryAppSettingsRepository
    from fastapi.testclient import TestClient

    repo = InMemoryAppSettingsRepository()
    now = datetime.now(UTC)
    now_s = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    repo.backup_status = {
        "pg": {
            "ok": False,
            "wal_ok": True,
            "last_run_at": now_s,
            "wal_lag_s": 5,
            "detail": "WAL ok, base failed",
            "base_backup_ok": False,
            "base_backup_at": now_s,
        }
    }
    registry = build_registry()
    registry.register(AppSettingsRepository, repo)  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        tenant_tokens={"tok-a": "tenant-a"},
        secrets_key="test-secrets-key-for-drp",  # pragma: allowlist secret
        _env_file=None,  # type: ignore[call-arg]
    )
    client = TestClient(create_app(settings=settings, registry=registry))
    body = client.get("/api/v1/settings/drp", headers={"Authorization": "Bearer tok-a"}).json()
    assert body["status"]["pg"]["state"] == "failed"
    assert body["status"]["pg_base_backup_ok"] is False
    assert body["status"]["pg_base_backup_at"] is not None
    assert body["status"]["wal_lag_seconds"] == 5


# ==================================================================================================
# #1141 item 1 - streaming header checks, free-disk guard, HMAC BEFORE extraction
# ==================================================================================================


def _write_tgz(path: Path, members: list[tuple[str, bytes]]) -> None:
    with tarfile.open(path, mode="w:gz") as tar:
        for name, data in members:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def test_hmc_failure_happens_before_tree_extraction_and_no_getmembers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = BackupManifestMember(
        name="db.dump", size=4, sha256=hashlib.sha256(b"data").hexdigest()
    )
    m = BackupManifest(
        created_at=datetime.now(UTC),
        app_version="0.2.0",
        pg_version="17.2",
        members=[member],
        manifest_hmac="0" * 64,  # forged HMAC
    )
    tgz = tmp_path / "evil.tgz"
    # Put manifest first AND payload after so we prove nothing is extracted before HMAC check.
    _write_tgz(tgz, [("manifest.json", m.model_dump_json().encode()), ("db.dump", b"data")])

    def _forbid_getmembers(self: Any) -> Any:
        raise AssertionError("getmembers() must not be used")

    extracted_calls: list[Any] = []

    def _track_extract(self: Any, member: Any, path: Any = "", **kwargs: Any) -> Any:
        extracted_calls.append(member.name)
        return None

    monkeypatch.setattr(tarfile.TarFile, "getmembers", _forbid_getmembers)
    monkeypatch.setattr(tarfile.TarFile, "extract", _track_extract)
    dest = tmp_path / "out"
    with pytest.raises(restore_mod.UnsafeArchiveError):
        restore_mod.safe_extract(tgz, dest, secrets_key=_TEST_KEY_ONE)
    assert extracted_calls == []  # zero payload files extracted on bad HMAC
    assert list(dest.iterdir()) == []


def test_streaming_entry_limit_and_disk_free_guard_enforced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tgz = tmp_path / "many.tgz"
    _write_tgz(tgz, [(f"f{i}.txt", b"x") for i in range(10)])
    monkeypatch.setattr(restore_mod, "MAX_ENTRIES", 5)
    with pytest.raises(restore_mod.UnsafeArchiveError):
        restore_mod.safe_extract(tgz, tmp_path / "out1")

    # Legit member count, but staging mount reports too little free space.
    good_tgz = tmp_path / "good.tgz"
    _write_tgz(good_tgz, [("files/a.txt", b"x" * 4096)])
    monkeypatch.setattr(restore_mod, "MAX_ENTRIES", 100)

    class FakeUsage:
        free = restore_mod.DISK_FREE_HEADROOM_BYTES - 1

    monkeypatch.setattr(shutil, "disk_usage", lambda p: FakeUsage())
    with pytest.raises(restore_mod.UnsafeArchiveError, match="disk space"):
        restore_mod.safe_extract(good_tgz, tmp_path / "out2")
    assert not list((tmp_path / "out2").iterdir())
