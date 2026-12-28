"""Sandbox + scratch-Postgres regression tests for restore/backup review tickets (#1228, #1229).

Every destructive script runs ONLY against tmp_path directories with mocked restic/psql/pg_dump/
pg_restore/systemctl/worker commands. The single real-database test targets ONLY the dedicated
scratch container `pg-rv-ops` published on 127.0.0.1:5503 (skips when that container is absent).
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY = REPO_ROOT / "deploy"


def _write_exe(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
    path.chmod(0o755)


def _install_flock_shim(fake_bin: Path) -> None:
    """Python fcntl.flock-backed `flock` shim so lock tests run identically on macOS and Linux."""
    fake_bin.mkdir(parents=True, exist_ok=True)
    shim = fake_bin / "flock"
    shim.write_text(
        f"#!{sys.executable}\n"
        "import fcntl, os, sys, time\n"
        "args = sys.argv[1:]\n"
        "nb = False\n"
        "wait = None\n"
        "i = 0\n"
        "while i < len(args) and args[i].startswith('-'):\n"
        "    a = args[i]\n"
        "    if a == '-n':\n"
        "        nb = True; i += 1\n"
        "    elif a in ('-w', '--wait', '-T'):\n"
        "        wait = float(args[i + 1]); i += 2\n"
        "    elif a.startswith('-w'):\n"
        "        wait = float(a[2:]); i += 1\n"
        "    else:\n"
        "        i += 1\n"
        "target = args[i]\n"
        "cmd = args[i + 1:]\n"
        "mode = fcntl.LOCK_EX | (fcntl.LOCK_NB if nb else 0)\n"
        "def try_lock(fd):\n"
        "    if nb or wait is None:\n"
        "        try:\n"
        "            fcntl.flock(fd, mode); return True\n"
        "        except BlockingIOError:\n"
        "            return False\n"
        "    end = time.time() + wait\n"
        "    while True:\n"
        "        try:\n"
        "            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB); return True\n"
        "        except BlockingIOError:\n"
        "            if time.time() >= end:\n"
        "                return False\n"
        "            time.sleep(0.05)\n"
        "if target.isdigit():\n"
        "    ok = try_lock(int(target))\n"
        "    if not ok:\n"
        "        sys.exit(1)\n"
        "    if cmd:\n"
        "        sys.exit(os.execvp(cmd[0], cmd))\n"
        "    sys.exit(0)\n"
        "fd = os.open(target, os.O_CREAT | os.O_RDWR, 0o666)\n"
        "if not try_lock(fd):\n"
        "    sys.exit(1)\n"
        "if cmd:\n"
        "    rc = os.spawnvp(os.P_WAIT, cmd[0], cmd)\n"
        "    sys.exit(os.waitstatus_to_exitcode(rc))\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    shim.chmod(0o755)


def _run(
    argv: list[str], env: dict[str, str], cwd: Path | None = None, input_bytes: bytes | None = None
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        argv,
        env=env,
        cwd=str(cwd or REPO_ROOT),
        input=input_bytes,
        capture_output=True,
        check=False,
    )


def _clean_env(tmp_path: Path, fake_bin: Path) -> dict[str, str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("DOKTOK_", "PG", "RESTIC_", "AZURE_"))
    }
    tmpdir = tmp_path / "tmp"
    tmpdir.mkdir(parents=True, exist_ok=True)
    env.update(
        PATH=f"{fake_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        TMPDIR=str(tmpdir),
        DOKTOK_BACKUP_DIR=str(tmp_path / "backups"),
        DOKTOK_FILES_ROOT=str(tmp_path / "files"),
    )
    return env


# ==================================================================================================
# #1228 - single flock owner, terminal failed status, rollback safety, restore-files safe swap
# ==================================================================================================


def test_ondemand_service_has_single_flock_owner_in_script() -> None:
    unit = (DEPLOY / "systemd" / "doktok-restore-import-ondemand.service").read_text(
        encoding="utf-8"
    )
    exec_lines = [ln for ln in unit.splitlines() if ln.startswith("ExecStart=")]
    assert len(exec_lines) == 1
    assert "/opt/doktok/deploy/restore-import.sh" in exec_lines[0]
    assert "flock" not in exec_lines[0]
    pre_lines = [ln for ln in unit.splitlines() if ln.startswith("ExecStartPre=")]
    assert len(pre_lines) == 2
    script = (DEPLOY / "restore-import.sh").read_text(encoding="utf-8")
    assert "flock -n 9" in script
    # Rollback dump carries --clean --if-exists in both compose and host branches.
    dump_lines = [ln for ln in script.splitlines() if "pg_dump" in ln and "--format=custom" in ln]
    assert len(dump_lines) == 2 and all("--clean --if-exists" in ln for ln in dump_lines)


def test_restore_files_script_never_pre_wipes_target_and_cleans_scratch_on_exit() -> None:
    text = (DEPLOY / "restore-files.sh").read_text(encoding="utf-8")
    assert 'find "$target" -mindepth 1 -delete' not in text
    assert "trap cleanup EXIT" in text and "rsync -a --delete" in text
    restore_sh = (DEPLOY / "restore.sh").read_text(encoding="utf-8")
    host_block = restore_sh[restore_sh.rindex('warn "this restores Postgres') :]
    assert "maintenance.flag" in host_block
    assert host_block.index("maintenance.flag") < host_block.index("./deploy/restore-files.sh")


def _lock_test_env(tmp_path: Path) -> tuple[dict[str, str], Path]:
    fake_bin = tmp_path / "bin"
    _install_flock_shim(fake_bin)
    env = _clean_env(tmp_path, fake_bin)
    staged_id = "ab" * 16
    staging = tmp_path / "exports" / "restores" / staged_id
    (staging / "extracted").mkdir(parents=True)
    (staging / "extracted" / "db.dump").write_bytes(b"dump")
    (staging / ".validated").write_text("ok", encoding="utf-8")
    lock_file = tmp_path / "restore.lock"
    env.update(
        DOKTOK_BACKUP_EXPORT_DIR=str(tmp_path / "exports"),
        DOKTOK_RESTORE_LOCK_FILE=str(lock_file),
        DOKTOK_RESTORE_WORK_BASE=str(tmp_path / "work"),
        DOKTOK_DEPLOY_MODE="host",
    )
    (tmp_path / "work").mkdir(parents=True)
    return env, lock_file


def test_restore_lock_busy_writes_failed_status_and_respects_request_id_guard(
    tmp_path: Path,
) -> None:
    env, lock_file = _lock_test_env(tmp_path)
    status_dir = Path(env["DOKTOK_BACKUP_DIR"]) / "status"
    status_dir.mkdir(parents=True)
    staged_id = "ab" * 16
    sdir = tmp_path / "exports" / "restores" / staged_id

    (status_dir / "requests").mkdir(parents=True)
    (status_dir / "requests" / "restore.request").write_text(
        json.dumps({"staged_id": staged_id, "restore_id": "req-A"}), encoding="utf-8"
    )
    (status_dir / "restore.json").write_text(
        json.dumps({"state": "applying", "step": "queued", "restore_id": "req-A"}), encoding="utf-8"
    )

    fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Another live process holds the lock -> script fails fast and marks OUR request failed.
        proc = _run(["bash", str(DEPLOY / "restore-import.sh"), staged_id], env)
        assert proc.returncode != 0
        st = json.loads((status_dir / "restore.json").read_text())
        assert st["state"] == "failed" and st["step"] == "lock"

        # A newer request now owns restore.json -> an older failing script must NOT clobber it.
        (status_dir / "requests" / "restore.request").write_text(
            json.dumps({"staged_id": staged_id, "restore_id": "req-OLD"}), encoding="utf-8"
        )
        (status_dir / "restore.json").write_text(
            json.dumps({"state": "applying", "step": "queued", "restore_id": "req-NEWER"}),
            encoding="utf-8",
        )
        proc2 = _run(["bash", str(DEPLOY / "restore-import.sh"), staged_id], env)
        assert proc2.returncode != 0
        st2 = json.loads((status_dir / "restore.json").read_text())
        assert st2["state"] == "applying" and st2["restore_id"] == "req-NEWER"
        assert sdir.exists()  # never touched staging
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_restore_exit_trap_converts_unexpected_nonzero_exit_to_failed(tmp_path: Path) -> None:
    # Sandbox copy with ERR trap disabled proves the EXIT trap alone catches unexpected `exit 7`.
    repo = tmp_path / "repo"
    (repo / "deploy").mkdir(parents=True)
    shutil.copy(DEPLOY / "lib.sh", repo / "deploy" / "lib.sh")
    script_text = (DEPLOY / "restore-import.sh").read_text(encoding="utf-8")
    script_text = script_text.replace("trap 'fail_restore \"unexpected error\"' ERR", "trap - ERR")
    marker = 'echo "=== restore 2/5: quiesce ==="'
    script_text = script_text.replace(marker, f"{marker}\nexit 7\n", 1)
    (repo / "deploy" / "restore-import.sh").write_text(script_text, encoding="utf-8")

    fake_bin = tmp_path / "bin"
    _install_flock_shim(fake_bin)
    _write_exe(fake_bin / "psql", "exit 0\n")
    _write_exe(fake_bin / "pg_dump", "echo fake-dump\n")
    _write_exe(fake_bin / "systemctl", "exit 0\n")
    _write_exe(fake_bin / "doktok-worker", "exit 0\n")
    (repo / "deploy" / "backup.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (repo / "deploy" / "backup.sh").chmod(0o755)

    env, _ = _lock_test_env(tmp_path)
    env["PATH"] = f"{fake_bin}:{env['PATH']}"
    staged_id = "ab" * 16
    status_dir = Path(env["DOKTOK_BACKUP_DIR"]) / "status"
    status_dir.mkdir(parents=True)
    (status_dir / "restore.json").write_text(
        json.dumps({"state": "applying", "step": "snapshot", "restore_id": "rid-x"}),
        encoding="utf-8",
    )
    proc = _run(["bash", str(repo / "deploy" / "restore-import.sh"), staged_id], env, cwd=repo)
    assert proc.returncode == 7
    st = json.loads((status_dir / "restore.json").read_text())
    assert st["state"] == "failed"
    assert not list(Path(env["DOKTOK_RESTORE_WORK_BASE"]).glob("doktok-restore.*"))


def _make_import_sandbox(
    tmp_path: Path,
) -> tuple[Path, Path, dict[str, str], Path, Path]:
    """Build sandbox repo + fake tools. Returns (repo, fake_bin, env, worker_log, systemctl_log)."""
    repo = tmp_path / "repo"
    deploy_dir = repo / "deploy"
    deploy_dir.mkdir(parents=True)
    for name in ("lib.sh", "restore-import.sh"):
        shutil.copy(DEPLOY / name, deploy_dir / name)
    backup_script = deploy_dir / "backup.sh"
    backup_script.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    backup_script.chmod(0o755)

    fake_bin = tmp_path / "bin"
    logs = tmp_path / "logs"
    logs.mkdir()
    _install_flock_shim(fake_bin)
    worker_log = logs / "worker.log"
    systemctl_log = logs / "systemctl.log"
    _write_exe(fake_bin / "doktok-worker", f'printf "%s\\n" "$*" >> "{worker_log}"\nexit 0\n')
    _write_exe(fake_bin / "systemctl", f'printf "%s\\n" "$*" >> "{systemctl_log}"\nexit 0\n')
    _write_exe(fake_bin / "python", "exit 0\n")
    _write_exe(fake_bin / "psql", "cat >/dev/null 2>&1 || true\nexit 0\n")
    _write_exe(
        fake_bin / "pg_dump",
        f'printf "%s\\n" "$@" >> "{logs}/pg_dump_args.log"\nprintf "prior-db-dump"\nexit 0\n',
    )
    _write_exe(
        fake_bin / "pg_restore",
        f"""
cat >/dev/null
count_file="{logs}/pg_restore_count"
n=$(( $(cat "$count_file" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$count_file"
mode="${{PG_RESTORE_FAIL_MODE:-never}}"
if [ "$mode" = "all" ] || {{ [ "$mode" = "first" ] && [ "$n" -eq 1 ]; }}; then
    exit 5
fi
exit 0
""",
    )
    # mv wrapper: fails rollback of the saved `.old.` root when FAIL_FILES_ROLLBACK=1.
    real_mv = shutil.which("mv") or "/bin/mv"
    _write_exe(
        fake_bin / "mv",
        f"""
if [ "${{FAIL_FILES_ROLLBACK:-0}}" = "1" ]; then
    case " $* " in
        *".old."*"{tmp_path}/live_files"*)
            last="${{@: -1}}"
            if [ "$last" = "{tmp_path}/live_files" ]; then exit 9; fi ;;
    esac
fi
exec "{real_mv}" "$@"
""",
    )

    live_root = tmp_path / "live_files"
    live_root.mkdir()
    (live_root / "keep.txt").write_text("prior-live", encoding="utf-8")
    env = _clean_env(tmp_path, fake_bin)
    env["PATH"] = f"{fake_bin}:{env['PATH']}"
    env.update(
        DOKTOK_BACKUP_EXPORT_DIR=str(tmp_path / "exports"),
        DOKTOK_FILES_ROOT=str(live_root),
        DOKTOK_PYTHON=str(fake_bin / "python"),
        DOKTOK_DATABASE_URL="postgresql://doktok@127.0.0.1:5503/doktok",  # pragma: allowlist secret
        DOKTOK_RESTORE_WORK_BASE=str(tmp_path / "work"),
        DOKTOK_RESTORE_LOCK_FILE=str(tmp_path / "restore.lock"),
        PG_RESTORE_FAIL_MODE="never",
    )
    (tmp_path / "work").mkdir(parents=True)
    return repo, fake_bin, env, worker_log, systemctl_log


def _stage_dummy_archive(env: dict[str, str], tmp_path: Path, staged_id: str) -> None:
    sdir = tmp_path / "exports" / "restores" / staged_id
    (sdir / "extracted" / "files").mkdir(parents=True, exist_ok=True)
    (sdir / "extracted" / "db.dump").write_bytes(b"PGDMP")
    (sdir / "extracted" / "files" / "keep.txt").write_text("restored-new", encoding="utf-8")
    (sdir / ".validated").write_text("validated", encoding="utf-8")


def test_import_pg_dump_clean_flags_and_rollback_success_restarts_worker(
    tmp_path: Path,
) -> None:
    repo, _, env, worker_log, systemctl_log = _make_import_sandbox(tmp_path)
    staged_id = "cd" * 16
    _stage_dummy_archive(env, tmp_path, staged_id)
    status = Path(env["DOKTOK_BACKUP_DIR"]) / "status"

    # 1) Happy path: rollback dump created with --clean --if-exists; restore succeeds.
    ok = _run(["bash", str(repo / "deploy" / "restore-import.sh"), staged_id], env, cwd=repo)
    assert ok.returncode == 0, ok.stderr.decode() + ok.stdout.decode()
    dump_args = (tmp_path / "logs" / "pg_dump_args.log").read_text()
    assert "--format=custom" in dump_args and "--clean" in dump_args and "--if-exists" in dump_args
    assert not (status / "maintenance.flag").exists()
    assert json.loads((status / "restore.json").read_text())["state"] == "done"

    # 2) Import pg_restore fails ONCE, DB rollback pg_restore succeeds -> worker + timers restarted.
    _stage_dummy_archive(env, tmp_path, staged_id)
    (tmp_path / "live_files" / "keep.txt").write_text("prior-live", encoding="utf-8")
    env["PG_RESTORE_FAIL_MODE"] = "first"
    (tmp_path / "logs" / "pg_restore_count").unlink(missing_ok=True)
    worker_log.write_text("")
    systemctl_log.write_text("")
    fail = _run(["bash", str(repo / "deploy" / "restore-import.sh"), staged_id], env, cwd=repo)
    assert fail.returncode == 1, fail.stderr.decode()
    assert (tmp_path / "live_files" / "keep.txt").read_text(encoding="utf-8") == "prior-live"
    assert (status / "maintenance.flag").is_file()
    assert "quiesce --off" in worker_log.read_text(encoding="utf-8")
    sys_log = systemctl_log.read_text(encoding="utf-8")
    assert "start doktok-backup-diff.timer" in sys_log
    st = json.loads((status / "restore.json").read_text())
    assert st["state"] == "failed"


def test_fail_restore_db_rollback_failure_keeps_worker_timers_stopped(tmp_path: Path) -> None:
    repo, _, env, worker_log, systemctl_log = _make_import_sandbox(tmp_path)
    staged_id = "ef" * 16
    _stage_dummy_archive(env, tmp_path, staged_id)
    env["PG_RESTORE_FAIL_MODE"] = "all"  # both destructive import AND rollback pg_restore fail
    worker_log.write_text("")
    systemctl_log.write_text("")

    proc = _run(["bash", str(repo / "deploy" / "restore-import.sh"), staged_id], env, cwd=repo)
    assert proc.returncode == 1
    # Worker was quiesced/stopped, never unquiesced or restarted via script success path.
    wlog = worker_log.read_text(encoding="utf-8")
    assert "quiesce\n" in wlog or "quiesce\r" in wlog or "quiesce" in wlog
    assert "quiesce --off" not in wlog
    sys_log = systemctl_log.read_text(encoding="utf-8")
    assert "start doktok-backup-diff.timer" not in sys_log
    assert "start doktok-worker.service" not in sys_log
    status = Path(env["DOKTOK_BACKUP_DIR"]) / "status"
    assert (status / "maintenance.flag").is_file()
    st = json.loads((status / "restore.json").read_text())
    assert st["state"] == "failed"
    assert "manual recovery required" in st["detail"]
    assert "manual intervention required" in st["detail"]


def test_fail_restore_files_rollback_failure_keeps_worker_timers_stopped(tmp_path: Path) -> None:
    repo, _, env, worker_log, systemctl_log = _make_import_sandbox(tmp_path)
    # Inject a failure immediately after the files swap so rollback runs with files_swapped=1.
    script_path = repo / "deploy" / "restore-import.sh"
    text = script_path.read_text(encoding="utf-8")
    text = text.replace("    files_swapped=1\n", "    files_swapped=1\n    false\n", 1)
    script_path.write_text(text, encoding="utf-8")

    staged_id = "12" * 16
    _stage_dummy_archive(env, tmp_path, staged_id)
    env["FAIL_FILES_ROLLBACK"] = "1"
    env["PG_RESTORE_FAIL_MODE"] = "never"  # DB rollback itself succeeds; files rollback fails
    worker_log.write_text("")
    systemctl_log.write_text("")

    proc = _run(["bash", str(repo / "deploy" / "restore-import.sh"), staged_id], env, cwd=repo)
    assert proc.returncode == 1, proc.stdout.decode() + proc.stderr.decode()
    wlog = worker_log.read_text(encoding="utf-8")
    assert "quiesce --off" not in wlog
    sys_log = systemctl_log.read_text(encoding="utf-8")
    assert "start doktok-backup-diff.timer" not in sys_log
    status = Path(env["DOKTOK_BACKUP_DIR"]) / "status"
    assert (status / "maintenance.flag").is_file()
    st = json.loads((status / "restore.json").read_text())
    assert st["state"] == "failed" and "manual recovery required" in st["detail"]


def _make_files_restore_env(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    fake_bin = tmp_path / "bin"
    fixture = tmp_path / "snapshot_src"
    fixture.mkdir()
    (fixture / "sub").mkdir()
    (fixture / "sub" / "new.txt").write_text("new-content", encoding="utf-8")
    (fixture / "root.txt").write_text("root-new", encoding="utf-8")
    restic_log = tmp_path / "restic.log"
    _write_exe(
        fake_bin / "restic",
        f"""
printf '%s\\n' "$*" >> "{restic_log}"
if [ "$1" = "snapshots" ]; then
    printf '%s\\n' '[{{"paths":["/snapdata/files"]}}]'
    exit 0
fi
if [ "$1" = "restore" ]; then
    dst=""
    prev=""
    for a in "$@"; do
        [ "$prev" = "--target" ] && dst="$a"
        prev="$a"
    done
    mkdir -p "$dst/snapdata/files"
    cp -a "{fixture}/." "$dst/snapdata/files/"
    exit 0
fi
exit 0
""",
    )
    target = tmp_path / "live"
    target.mkdir()
    (target / "old.txt").write_text("old-precious", encoding="utf-8")
    env = _clean_env(tmp_path, fake_bin)
    env["PATH"] = f"{fake_bin}:{env['PATH']}"
    env["DOKTOK_RESTIC_PASSWORD"] = "restic-sandbox-pw"  # pragma: allowlist secret
    return env, target, restic_log


def test_restore_files_non_mountpoint_swaps_atomically_and_cleans_scratch(tmp_path: Path) -> None:
    env, target, _ = _make_files_restore_env(tmp_path)
    proc = _run(["bash", str(DEPLOY / "restore-files.sh"), str(target)], env, cwd=REPO_ROOT)
    assert proc.returncode == 0, proc.stderr.decode()
    assert (target / "root.txt").read_text(encoding="utf-8") == "root-new"
    assert (target / "sub" / "new.txt").is_file()
    assert not (target / "old.txt").exists()  # swapped, not merged
    assert not list(tmp_path.glob("live.scratch.*"))
    assert not list(tmp_path.glob("live.old.*"))


def test_restore_files_enospc_precheck_leaves_target_intact_and_cleans_scratch(
    tmp_path: Path,
) -> None:
    env, target, _ = _make_files_restore_env(tmp_path)
    _write_exe(
        Path(env["PATH"].split(":")[0]) / "df",
        'printf "Filesystem 1024-blocks Used Available Capacity Mounted\\n"\n'
        'printf "fakefs 100 99 1 99%% /\\n"\n',
    )
    proc = _run(["bash", str(DEPLOY / "restore-files.sh"), str(target)], env, cwd=REPO_ROOT)
    assert proc.returncode != 0
    assert "insufficient disk space" in (proc.stdout + proc.stderr).decode()
    assert (target / "old.txt").read_text(encoding="utf-8") == "old-precious"
    assert not (target / "root.txt").exists()
    assert not list(tmp_path.glob("live.scratch.*"))


def test_restore_files_mountpoint_rsync_failure_is_non_destructive_and_cleans_scratch(
    tmp_path: Path,
) -> None:
    env, target, _ = _make_files_restore_env(tmp_path)
    fake_bin = Path(env["PATH"].split(":")[0])
    _write_exe(
        fake_bin / "mountpoint",
        'if [ "$2" = "'
        + str(target)
        + '" ] || [ "$1" = "'
        + str(target)
        + '" ]; then exit 0; fi\nexit 1\n',
    )
    _write_exe(fake_bin / "rsync", 'echo "rsync simulated failure" >&2\nexit 23\n')
    proc = _run(["bash", str(DEPLOY / "restore-files.sh"), str(target)], env, cwd=REPO_ROOT)
    assert proc.returncode != 0
    assert (target / "old.txt").read_text(encoding="utf-8") == "old-precious"
    assert not (target / "root.txt").exists()
    assert not list(tmp_path.glob("live.scratch.*"))


def test_restore_files_failed_second_rename_rolls_back_old_target(tmp_path: Path) -> None:
    env, target, _ = _make_files_restore_env(tmp_path)
    fake_bin = Path(env["PATH"].split(":")[0])
    real_mv = shutil.which("mv") or "/bin/mv"
    _write_exe(
        fake_bin / "mv",
        f"""
case "$*" in
    *.scratch.*"{target}"*) exit 42 ;;
esac
exec "{real_mv}" "$@"
""",
    )
    proc = _run(["bash", str(DEPLOY / "restore-files.sh"), str(target)], env, cwd=REPO_ROOT)
    assert proc.returncode != 0
    assert (target / "old.txt").read_text(encoding="utf-8") == "old-precious"
    assert not (target / "root.txt").exists()
    assert not list(tmp_path.glob("live.scratch.*"))
    assert not list(tmp_path.glob("live.old.*"))


# --- Real PostgreSQL 17 rollback artifact proof against scratch container on port 5503 ----------


def _pg_rv_ops_available() -> bool:
    try:
        proc = subprocess.run(
            ["docker", "exec", "pg-rv-ops", "pg_isready", "-U", "doktok"],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


@pytest.mark.skipif(
    not _pg_rv_ops_available(), reason="scratch container pg-rv-ops on 5503 not running"
)
def test_real_pg_dump_clean_if_exists_removes_post_dump_objects_on_rollback(tmp_path: Path) -> None:
    """Proves rollback into a reset public schema from a --clean --if-exists dump drops tables
    added after the dump (e.g. by `migrate` during a failed import) and restores prior rows."""
    db = f"rbtest_{uuid.uuid4().hex[:12]}"

    def pg_exec(sql: str, database: str | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "docker",
                "exec",
                "pg-rv-ops",
                "psql",
                "-U",
                "doktok",
                "-d",
                database or db,
                "-v",
                "ON_ERROR_STOP=1",
                "-tAc",
                sql,
            ],
            capture_output=True,
            text=True,
            check=True,
        )

    pg_exec(f'CREATE DATABASE "{db}"', database="postgres")
    try:
        pg_exec("CREATE TABLE tbl_a(id int primary key, val text)")
        pg_exec("INSERT INTO tbl_a VALUES (1, 'orig')")
        # Same flags as deploy/restore-import.sh rollback dump:
        dump_proc = subprocess.run(
            [
                "docker",
                "exec",
                "pg-rv-ops",
                "pg_dump",
                "-U",
                "doktok",
                "-d",
                db,
                "--format=custom",
                "--clean",
                "--if-exists",
            ],
            capture_output=True,
            check=True,
        )
        dump_bytes = dump_proc.stdout
        assert dump_bytes[:5] == b"PGDMP"

        # Simulate post-restore migrate adding table B and altering data in A.
        pg_exec(
            "DROP TABLE tbl_a; CREATE TABLE tbl_b_new(id int); INSERT INTO tbl_b_new VALUES (99);"
        )
        assert pg_exec("SELECT count(*) FROM tbl_b_new;").stdout.strip() == "1"

        # Reset schema before rollback replay: `pg_restore --clean` alone only drops objects
        # present in the dump and would leave tbl_b_new behind.
        pg_exec(
            "DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public; "
            "GRANT ALL ON SCHEMA public TO PUBLIC; CREATE EXTENSION IF NOT EXISTS vector;"
        )
        rb = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                "pg-rv-ops",
                "pg_restore",
                "-U",
                "doktok",
                "-d",
                db,
                "--clean",
                "--if-exists",
                "--no-owner",
                "--no-privileges",
            ],
            input=dump_bytes,
            capture_output=True,
            check=False,
        )
        assert rb.returncode == 0, rb.stderr.decode()
        assert pg_exec("SELECT to_regclass('public.tbl_b_new') IS NULL;").stdout.strip() == "t"
        assert pg_exec("SELECT val FROM tbl_a WHERE id=1;").stdout.strip() == "orig"
    finally:
        subprocess.run(
            [
                "docker",
                "exec",
                "pg-rv-ops",
                "psql",
                "-U",
                "doktok",
                "-d",
                "postgres",
                "-c",
                f'DROP DATABASE IF EXISTS "{db}" WITH (FORCE)',
            ],
            capture_output=True,
            check=True,
        )
