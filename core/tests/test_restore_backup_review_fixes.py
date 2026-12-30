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
    for bname in ("backup.sh", "backup-local.sh"):
        (repo / "deploy" / bname).write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        (repo / "deploy" / bname).chmod(0o755)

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
    for name in ("lib.sh", "restore-import.sh", "pg_restore_sql.py"):
        shutil.copy(DEPLOY / name, deploy_dir / name)
    for bname in ("backup.sh", "backup-local.sh"):
        backup_script = deploy_dir / bname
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
    _write_exe(
        fake_bin / "psql",
        f"""
case " $* " in
    *" -f "*)
        sql="$(cat)"
        case "$sql" in
            *"set_config('search_path', '', false)"*)
                echo "ERROR: unreplaced empty search_path reached psql" >&2
                exit 97
                ;;
        esac
        case "$sql" in
            *"set_config('search_path', 'public, pg_catalog', false)"*) ;;
            *)
                echo "ERROR: missing public search_path in applied SQL" >&2
                exit 98
                ;;
        esac
        count_file="{logs}/pg_restore_count"
        n=$(( $(cat "$count_file" 2>/dev/null || echo 0) + 1 ))
        echo "$n" > "$count_file"
        printf "%s\\n" "$sql" > "{logs}/applied_sql_$n.sql"
        mode="${{PG_RESTORE_FAIL_MODE:-never}}"
        if [ "$mode" = "all" ] || {{ [ "$mode" = "first" ] && [ "$n" -eq 1 ]; }}; then
            echo "ERROR: simulated psql apply failure $n" >&2
            exit 5
        fi
        exit 0
        ;;
esac
exit 0
""",
    )
    _write_exe(
        fake_bin / "pg_dump",
        f'printf "%s\\n" "$@" >> "{logs}/pg_dump_args.log"\nprintf "prior-db-dump"\nexit 0\n',
    )
    _write_exe(
        fake_bin / "pg_restore",
        """
case " $* " in
    *" -f "*) ;;
    *) echo "expected -f - conversion mode, got $*" >&2; exit 96 ;;
esac
cat >/dev/null
if [ "${PG_RESTORE_FAIL_STAGE1:-0}" = "1" ]; then
    echo "FATAL: simulated pg_restore conversion failure" >&2
    exit 9
fi
cat <<'SQL'
SELECT pg_catalog.set_config('search_path', '', false);
CREATE TABLE fake_restored_table(id integer);
SQL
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
    assert (tmp_path / "logs" / "pg_restore_count").read_text().strip() == "2"
    for apply_sql in ("applied_sql_1.sql", "applied_sql_2.sql"):
        text_sql = (tmp_path / "logs" / apply_sql).read_text()
        assert "set_config('search_path', 'public, pg_catalog', false)" in text_sql
        assert "set_config('search_path', '', false)" not in text_sql


def test_import_stage1_pg_restore_failure_rolls_back(tmp_path: Path) -> None:
    repo, _, env, worker_log, _ = _make_import_sandbox(tmp_path)
    staged_id = "ab" * 16
    _stage_dummy_archive(env, tmp_path, staged_id)
    env["PG_RESTORE_FAIL_STAGE1"] = "1"
    # Stage-1 failure affects rollback conversion too; disable after first conversion via counter.
    pg_restore_bin = Path(env["PATH"].split(":")[0]) / "pg_restore"
    text = pg_restore_bin.read_text(encoding="utf-8")
    text = text.replace(
        'if [ "${PG_RESTORE_FAIL_STAGE1:-0}" = "1" ]; then',
        f'cfile="{tmp_path}/logs/stage1_calls"\n'
        'cn=$(( $(cat "$cfile" 2>/dev/null || echo 0) + 1 ))\n'
        'echo "$cn" > "$cfile"\n'
        'if [ "${PG_RESTORE_FAIL_STAGE1:-0}" = "1" ] && [ "$cn" -eq 1 ]; then',
    )
    pg_restore_bin.write_text(text, encoding="utf-8")
    worker_log.write_text("")
    proc = _run(["bash", str(repo / "deploy" / "restore-import.sh"), staged_id], env, cwd=repo)
    assert proc.returncode == 1, proc.stderr.decode()
    assert "pipeline stage 1" in proc.stderr.decode()
    # Rollback psql apply (apply #1, since main conversion emitted nothing? main failed before SQL)
    # succeeded and DB rollback path ran (maintenance still left ON for human per #1228).
    status = Path(env["DOKTOK_BACKUP_DIR"]) / "status"
    assert (status / "maintenance.flag").is_file()
    assert "quiesce --off" in worker_log.read_text(encoding="utf-8")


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


# ==================================================================================================
# #1229 - backup-wide lock, timer stagger, pg.json atomic serialization, honest offsite status
# ==================================================================================================


def test_backup_diff_timer_staggered_off_exact_hour() -> None:
    timer = (DEPLOY / "systemd" / "doktok-backup-diff.timer").read_text(encoding="utf-8")
    assert "OnCalendar=*-*-* *:17:00" in timer
    assert "OnCalendar=hourly" not in timer
    assert "Persistent=true" in timer


def test_backup_scripts_skip_cleanly_on_shared_lock_busy_and_reentrant_guard(
    tmp_path: Path,
) -> None:
    fake_bin = tmp_path / "bin"
    _install_flock_shim(fake_bin)
    restic_log = tmp_path / "restic.log"
    _write_exe(fake_bin / "restic", f'printf "%s\\n" "$*" >> "{restic_log}"\nexit 0\n')
    lock_file = tmp_path / "backup.lock"
    env = _clean_env(tmp_path, fake_bin)
    env["PATH"] = f"{fake_bin}:{env['PATH']}"
    env["DOKTOK_BACKUP_LOCK_FILE"] = str(lock_file)
    env["DOKTOK_RESTIC_PASSWORD"] = "restic-sandbox-pw"  # pragma: allowlist secret

    fd = os.open(lock_file, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Timer/manual backup entrypoints skip with exit 0 and never call `restic backup`.
        for script in ("backup.sh", "backup-files.sh", "backup-pg.sh"):
            e = dict(
                env,
                DOKTOK_PGDATA=str(tmp_path / "pgdata"),
                DOKTOK_PGBACKREST_CIPHER_PASS="pg-cipher-sandbox-pw",
            )  # pragma: allowlist secret
            proc = _run(["bash", str(DEPLOY / script)], e, cwd=REPO_ROOT)
            assert proc.returncode == 0, f"{script}: {proc.stderr.decode()}"
            assert "skipping this cycle" in (proc.stdout + proc.stderr).decode()
        restic_calls = restic_log.read_text() if restic_log.exists() else ""
        assert "backup" not in restic_calls and "pgbackrest" not in restic_calls
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    # Re-entrant guard: two sequential acquire calls in one process never self-deadlock.
    nested = _run(
        [
            "bash",
            "-c",
            "source deploy/lib.sh && acquire_backup_lock && acquire_backup_lock "
            '&& printf "held=%s" "$DOKTOK_BACKUP_LOCK_HELD"',
        ],
        env,
        cwd=REPO_ROOT,
    )
    assert nested.returncode == 0, nested.stderr.decode()
    assert nested.stdout.decode().endswith("held=1")

    # And acquire_backup_lock genuinely locks the shared file (fd 8) until process exit.
    holder = subprocess.Popen(
        [
            "bash",
            "-c",
            "source deploy/lib.sh && acquire_backup_lock || exit 1 && echo READY && sleep 1.2",
        ],
        cwd=str(REPO_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "READY"
        fd2 = os.open(lock_file, os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd2, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd2)
    finally:
        holder.wait(timeout=10)


def test_restore_acquires_shared_backup_lock_and_stops_backup_service_units(tmp_path: Path) -> None:
    repo, fake_bin, env, _, systemctl_log = _make_import_sandbox(tmp_path)
    # Use real sandbox lib.sh copy so `acquire_backup_lock` comes from updated lib.sh.
    shutil.copy(DEPLOY / "lib.sh", repo / "deploy" / "lib.sh")
    backup_lock = tmp_path / "shared-backup.lock"
    env["DOKTOK_BACKUP_LOCK_FILE"] = str(backup_lock)
    env["DOKTOK_BACKUP_LOCK_WAIT"] = "1"
    staged_id = "34" * 16
    _stage_dummy_archive(env, tmp_path, staged_id)

    # Stub safety backup checks it inherits DOKTOK_BACKUP_LOCK_HELD=1 (no self-conflict).
    for bname in ("backup.sh", "backup-local.sh"):
        backup_sh = repo / "deploy" / bname
        backup_sh.write_text(
            '#!/usr/bin/env bash\nprintf "%s\\n" "${DOKTOK_BACKUP_LOCK_HELD:-unset}" >> "'
            + str(tmp_path / "safety_env.log")
            + '"\nexit 0\n',
            encoding="utf-8",
        )
        backup_sh.chmod(0o755)

    # 1) Another process holds the shared backup lock and survives systemctl stop -> restore must
    #    abort cleanly via fail_restore before any destructive pg_restore.
    holder_code = (
        "import fcntl, os, sys, time\n"
        "fd = os.open(sys.argv[1], os.O_CREAT | os.O_RDWR, 0o666)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX)\n"
        "print('LOCKED', flush=True)\n"
        "time.sleep(30)\n"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", holder_code, str(backup_lock)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None and holder.stdout.readline().strip() == "LOCKED"
        systemctl_log.write_text("")
        proc = _run(["bash", str(repo / "deploy" / "restore-import.sh"), staged_id], env, cwd=repo)
        assert proc.returncode == 1, proc.stdout.decode() + proc.stderr.decode()
        sys_log = systemctl_log.read_text(encoding="utf-8")
        assert (
            "doktok-backup-diff.service" in sys_log
        )  # active oneshot services stopped, not just timers
        assert "doktok-backup-diff.timer" in sys_log
        assert not (
            tmp_path / "logs" / "pg_restore_count"
        ).exists()  # never reached destructive import
        assert (tmp_path / "live_files" / "keep.txt").read_text(encoding="utf-8") == "prior-live"
        st = json.loads((Path(env["DOKTOK_BACKUP_DIR"]) / "status" / "restore.json").read_text())
        assert st["state"] == "failed" and "backup lock" in st["detail"]
    finally:
        holder.kill()
        holder.wait(timeout=5)

    # 2) Lock free now -> restore succeeds and nested safety-snapshot backup inherited lock marker.
    ok = _run(["bash", str(repo / "deploy" / "restore-import.sh"), staged_id], env, cwd=repo)
    assert ok.returncode == 0, ok.stdout.decode() + ok.stderr.decode()
    assert (tmp_path / "safety_env.log").read_text().split()[-1] == "1"


def test_pg_json_concurrent_patch_writers_preserve_all_disjoint_keys(tmp_path: Path) -> None:
    status_dir = tmp_path / "status"
    status_dir.mkdir()
    pg_json = status_dir / "pg.json"
    helper = DEPLOY / "update_pg_status.py"

    def worker(idx: int) -> subprocess.CompletedProcess[bytes]:
        code = (
            "import json, os, subprocess, sys\n"
            "helper, path, wid = sys.argv[1], sys.argv[2], int(sys.argv[3])\n"
            "for k in range(30):\n"
            "    patch = {f'w{wid}_k{k}': wid, f'w{wid}_last': k}\n"
            "    env = dict(os.environ, PG_UPDATE_MODE='patch', "
            "PG_STATUS_PATCH=json.dumps(patch))\n"
            "    subprocess.run([sys.executable, helper, path], env=env, check=True,\n"
            "                   stdin=subprocess.DEVNULL, capture_output=True)\n"
        )
        return subprocess.run(
            [sys.executable, "-c", code, str(helper), str(pg_json), str(idx)],
            capture_output=True,
            check=False,
        )

    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(worker, range(4)))
    for r in results:
        assert r.returncode == 0, r.stderr.decode()

    data = json.loads(pg_json.read_text(encoding="utf-8"))
    for wid in range(4):
        assert data[f"w{wid}_last"] == 29
        for k in range(30):
            assert data[f"w{wid}_k{k}"] == wid
    # Only `.pg.lock` (and pg.json) may remain: no fixed or mkstemp `.tmp` leftovers.
    leftovers = [p.name for p in status_dir.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_pg_base_status_and_wal_writers_merge_under_lock_without_lost_fields(
    tmp_path: Path,
) -> None:
    fake_bin = tmp_path / "bin"
    status_dir = tmp_path / "status"
    status_dir.mkdir()
    env = _clean_env(tmp_path, fake_bin)
    env["DOKTOK_BACKUP_DIR"] = str(tmp_path)
    env["DOKTOK_FILES_ROOT"] = str(tmp_path / "files")

    import concurrent.futures

    def run_base(i: int) -> subprocess.CompletedProcess[bytes]:
        extra = f'"base_tag_{i}":"t{i}"'
        return subprocess.run(
            [
                "bash",
                "-c",
                'source deploy/lib.sh && update_pg_base_status true "pgbackrest diff" "$1"',
                "_",
                extra,
            ],
            env=env,
            cwd=str(REPO_ROOT),
            capture_output=True,
            check=False,
        )

    def run_wal(_: int) -> subprocess.CompletedProcess[bytes]:
        helper = DEPLOY / "update_pg_status.py"
        e = dict(
            env,
            PG_UPDATE_MODE="wal",
            PG_TS="2026-12-28T12:00:00Z",
            PG_LAG="5",
            PG_FAILED_COUNT="0",
            PG_FAILED_AGE="999999",
            PG_BASE_MAX_AGE="10800",
            PG_INFO_JSON="[]",
        )
        return subprocess.run(
            [sys.executable, str(helper), str(status_dir / "pg.json")],
            env=e,
            capture_output=True,
            check=False,
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        futs = [
            pool.submit(run_base, i) if i % 2 == 0 else pool.submit(run_wal, i) for i in range(20)
        ]
        for f in futs:
            p = f.result()
            assert p.returncode == 0, p.stderr.decode()

    pg = json.loads((status_dir / "pg.json").read_text())
    for i in range(0, 20, 2):
        assert pg[f"base_tag_{i}"] == f"t{i}"
    assert "wal_ok" in pg and "base_backup_ok" in pg
    assert not list(status_dir.glob("*.tmp")) and not list(status_dir.glob(".pg.*.tmp"))


def _make_azure_env(tmp_path: Path, snap_mode: str) -> tuple[dict[str, str], Path]:
    fake_bin = tmp_path / "bin"
    _install_flock_shim(fake_bin)
    calls_log = tmp_path / "restic_calls.log"
    # Fake restic simulates backup/unlock/forget/snapshots; behavior driven by env switches.
    _write_exe(
        fake_bin / "restic",
        f"""
printf '%s\\n' "$*" >> "{calls_log}"
case "$1" in
    backup) exit 0 ;;
    unlock) exit 0 ;;
    forget)
        [ "${{FAIL_PRUNE:-0}}" = "1" ] && exit 1
        exit 0 ;;
    snapshots)
        case "${{SNAP_MODE:-ok}}" in
            fail) echo "network timeout" >&2; exit 1 ;;
            empty) printf '[]\\n'; exit 0 ;;
            few) printf '[{{"id":"1"}}]\\n'; exit 0 ;;
            ok) printf '[{{"id":"1"}},{{"id":"2"}},{{"id":"3"}},{{"id":"4"}}]\\n'; exit 0 ;;
        esac ;;
esac
exit 0
""",
    )
    backups = tmp_path / "backups"
    (backups / "files").mkdir(parents=True)
    (backups / "pg").mkdir(parents=True)
    env = _clean_env(tmp_path, fake_bin)
    env["PATH"] = f"{fake_bin}:{env['PATH']}"
    env.update(
        DOKTOK_AZURE_CONTAINER="testcont",
        DOKTOK_AZURE_ACCOUNT="testacct",
        DOKTOK_AZURE_SAS="sync-sas-token-placeholder",  # pragma: allowlist secret
        DOKTOK_AZURE_SAS_PRUNE="prune-sas-token-placeholder",  # pragma: allowlist secret
        DOKTOK_RESTIC_PASSWORD="restic-offsite-pw",  # pragma: allowlist secret
        DOKTOK_DEPLOY_MODE="host",
        DOKTOK_OFFSITE_LOCK_FILE=str(tmp_path / "offsite.lock"),
        SNAP_MODE=snap_mode,
    )
    return env, calls_log


@pytest.mark.parametrize(
    "snap_mode,fail_prune,expect_rc,expect_ok,expect_fragment",
    [
        ("fail", False, 1, False, "audit failed"),
        ("empty", False, 1, False, "fewer than"),
        ("few", False, 1, False, "fewer than"),
        ("ok", True, 1, False, "prune failed"),
        ("ok", False, 0, True, "offsite snapshots"),
    ],
)
def test_azure_sync_offsite_status_is_honest(
    tmp_path: Path,
    snap_mode: str,
    fail_prune: bool,
    expect_rc: int,
    expect_ok: bool,
    expect_fragment: str,
) -> None:
    env, calls_log = _make_azure_env(tmp_path, snap_mode)
    env["FAIL_PRUNE"] = "1" if fail_prune else "0"
    proc = _run(["bash", str(DEPLOY / "azure-sync.sh")], env, cwd=REPO_ROOT)
    out = (proc.stdout + proc.stderr).decode()
    assert proc.returncode == expect_rc, out
    status_dir = Path(env["DOKTOK_BACKUP_DIR"]) / "status"
    offsite = json.loads((status_dir / "offsite.json").read_text(encoding="utf-8"))
    assert offsite["ok"] is expect_ok, offsite
    assert expect_fragment in offsite["detail"]

    calls = calls_log.read_text(encoding="utf-8")
    assert "--remove-all" not in calls
    script_text = (DEPLOY / "azure-sync.sh").read_text(encoding="utf-8")
    assert "--remove-all" not in script_text

    history_lines = [
        json.loads(line)
        for line in (status_dir / "history.jsonl").read_text().splitlines()
        if '"leg":"offsite"' in line
    ]
    if expect_ok:
        assert "unlock" in calls  # plain stale-lock unlock ran
        assert any(row.get("ok") is True and row.get("event") == "success" for row in history_lines)
    else:
        assert all(row.get("ok") is not True for row in history_lines)
        assert any(row.get("ok") is False for row in history_lines)


def test_azure_sync_offsite_flock_skips_overlapping_run(tmp_path: Path) -> None:
    env, calls_log = _make_azure_env(tmp_path, "ok")
    status_dir = Path(env["DOKTOK_BACKUP_DIR"]) / "status"
    status_dir.mkdir(parents=True)
    (status_dir / "offsite.json").write_text(
        '{"leg":"offsite","ok":true,"detail":"prior ok"}', encoding="utf-8"
    )

    fd = os.open(env["DOKTOK_OFFSITE_LOCK_FILE"], os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        proc = _run(["bash", str(DEPLOY / "azure-sync.sh")], env, cwd=REPO_ROOT)
        assert proc.returncode == 0
        assert "skipping this cycle" in (proc.stdout + proc.stderr).decode()
        calls_text = calls_log.read_text(encoding="utf-8") if calls_log.exists() else ""
        assert calls_text == ""
        assert json.loads((status_dir / "offsite.json").read_text())["detail"] == "prior ok"
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_offsite_snapshot_count_returns_nonzero_on_query_failure(tmp_path: Path) -> None:
    fake_bin = tmp_path / "bin"
    _write_exe(fake_bin / "restic", 'echo "SAS auth failed" >&2\nexit 7\n')
    env = _clean_env(tmp_path, fake_bin)
    env["PATH"] = f"{fake_bin}:{env['PATH']}"
    env["DOKTOK_RESTIC_PASSWORD"] = "restic-pw"  # pragma: allowlist secret
    proc = _run(
        [
            "bash",
            "-c",
            "source deploy/lib.sh && out=$(offsite_snapshot_count) && printf 'count=%s' \"$out\"",
        ],
        env,
        cwd=REPO_ROOT,
    )
    assert proc.returncode != 0
    assert "count=" not in proc.stdout.decode()  # never prints a fake 0 on error
