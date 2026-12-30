"""Unit tests for deploy/pg_restore_sql.py streaming SQL restore helper (stdlib stubs only)."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path

HELPER = Path(__file__).resolve().parents[3] / "deploy" / "pg_restore_sql.py"


def _exe(path: Path, body: str) -> Path:
    path.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _run_cli(
    args: list[str], env: dict[str, str] | None = None, timeout: float = 30
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(HELPER), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=timeout,
        check=False,
    )


def test_dump_file_conversion_replaces_search_path_and_passes_flags(tmp_path: Path) -> None:
    rec = tmp_path / "record.json"
    pg_restore = _exe(
        tmp_path / "pg_restore_stub",
        f"""
import json, sys
data = sys.stdin.buffer.read()
open({str(rec)!r}, "w").write(json.dumps({{"args": sys.argv[1:], "in_len": len(data)}}))
sys.stdout.write("SELECT pg_catalog.set_config('search_path', '', false);\\r\\n")
sys.stdout.write("CREATE TABLE t(a int);\\n")
""",
    )
    psql = _exe(
        tmp_path / "psql_stub",
        f"""
import sys
assert sys.argv[1:] == ["-v", "ON_ERROR_STOP=1", "-q", "-f", "-"], sys.argv
sql = sys.stdin.buffer.read()
open({str(rec)!r} + ".sql", "wb").write(sql)
""",
    )
    dump = tmp_path / "db.dump"
    dump.write_bytes(b"PGDMP-fake-bytes" * 100)
    p = _run_cli(
        [
            "--dump-file",
            str(dump),
            "--clean",
            "--pg-restore-cmd-json",
            json.dumps([str(pg_restore)]),
            "--psql-cmd-json",
            json.dumps([str(psql)]),
        ]
    )
    assert p.returncode == 0, p.stderr
    rec_data = json.loads(rec.read_text())
    assert rec_data["in_len"] == dump.stat().st_size
    assert rec_data["args"] == [
        "-f",
        "-",
        "--no-owner",
        "--no-privileges",
        "--clean",
        "--if-exists",
    ]
    applied = Path(str(rec) + ".sql").read_bytes()
    assert b"set_config('search_path', '', false)" not in applied
    assert (
        b"SELECT pg_catalog.set_config('search_path', 'public, pg_catalog', false);\r\n" in applied
    )


def test_default_container_mode_uses_docker_exec_for_both_stages(tmp_path: Path) -> None:
    log = tmp_path / "docker.log"
    _exe(
        tmp_path / "docker",
        f"""
import sys
args = sys.argv[1:]
open({str(log)!r}, "a").write("DOCKER " + " ".join(args) + "\\n")
assert args[:3] == ["exec", "-i", "my-scratch-db"], args
assert args[3] in ("pg_restore", "psql"), args
if "pg_restore" in args:
    data = sys.stdin.buffer.read()
    head = "SELECT pg_catalog.set_config('search_path', '', false);"
    sys.stdout.write(head + "\\n-- in=" + str(len(data)) + "\\n")
else:
    sql = sys.stdin.read()
    assert "public, pg_catalog" in sql and "-- in=7" in sql, sql
    open({str(log)!r} + ".ok", "w").write("applied")
""",
    )
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ.get('PATH', '')}")
    p = subprocess.run(
        [
            sys.executable,
            str(HELPER),
            "--pg-container",
            "my-scratch-db",
            "--pg-user",
            "postgres",
            "--pg-db",
            "scratch1",
        ],
        input="1234567",
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert p.returncode == 0, p.stderr
    lines = log.read_text().splitlines()
    assert any("pg_restore -f - --no-owner --no-privileges" in ln for ln in lines)
    psql_lines = [ln for ln in lines if " psql " in ln]
    assert psql_lines and "-U postgres -d scratch1 -v ON_ERROR_STOP=1 -q -f -" in psql_lines[0]
    assert Path(str(log) + ".ok").is_file()


def test_large_30mb_stream_with_slow_psql_and_large_stderr_no_deadlock(tmp_path: Path) -> None:
    total_path = tmp_path / "received.txt"
    _exe(
        tmp_path / "pg_restore",
        """
import sys
line = ("x" * 200 + " set_config('search_path', '', false);").encode()
for i in range(150000):
    sys.stdout.buffer.write(line + str(i).encode() + b"\\n")
    if i % 500 == 0:
        sys.stderr.buffer.write(b"notice-" * 4096)
        sys.stderr.buffer.flush()
sys.stdout.buffer.flush()
""",
    )
    _exe(
        tmp_path / "psql",
        f"""
import sys, time
total = 0
bad = 0
while True:
    chunk = sys.stdin.buffer.readline()
    if not chunk:
        break
    total += len(chunk)
    if b"search_path', '', false" in chunk or b"public, pg_catalog" not in chunk:
        bad += 1
time.sleep(0.05)
open({str(total_path)!r}, "w").write(f"{{total}} {{bad}}")
""",
    )
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ.get('PATH', '')}")
    p = _run_cli(["--local", "--pg-dsn", "postgresql://u@127.0.0.1/db"], env=env, timeout=45)
    assert p.returncode == 0, p.stderr
    total_s, bad_s = total_path.read_text().split()
    assert int(total_s) > 30_000_000
    assert bad_s == "0"


def test_psql_early_exit_on_error_stops_pipeline_and_sanitizes_secrets(tmp_path: Path) -> None:
    secret = "ResticPwSuperSecretValue987"  # pragma: allowlist secret
    _exe(
        tmp_path / "pg_restore",
        """
import sys
chunk = b"INSERT INTO t VALUES ('" + b"a" * 4096 + b"');\\n"
try:
    for _ in range(20000):
        sys.stdout.buffer.write(chunk)
    sys.stdout.buffer.flush()
except BrokenPipeError:
    sys.exit(0)
""",
    )
    _exe(
        tmp_path / "psql",
        f"""
import sys
sys.stdin.buffer.read(2048)
sys.stderr.write("ERROR: function doktok_fold(text) does not exist pw={secret} sig=SasSecret123\\n")
sys.stderr.flush()
sys.exit(3)
""",
    )
    env = dict(
        os.environ,
        PATH=f"{tmp_path}:{os.environ.get('PATH', '')}",
        RESTIC_PASSWORD=secret,
        DOKTOK_AZURE_SAS="sv=x&sig=SasSecret123",
    )
    p = _run_cli(["--local"], env=env, timeout=20)
    assert p.returncode != 0
    assert "doktok_fold(text) does not exist" in p.stderr
    assert secret not in p.stderr and "SasSecret123" not in p.stderr
    assert "***" in p.stderr and "sig=***" in p.stderr


def test_stage1_pg_restore_failure_propagates_when_psql_exits_zero(tmp_path: Path) -> None:
    _exe(
        tmp_path / "pg_restore",
        """
import sys
sys.stdout.write("SELECT pg_catalog.set_config('search_path', '', false);\\n")
sys.stdout.flush()
sys.stderr.write("pg_restore: error: could not read custom dump\\n")
sys.exit(9)
""",
    )
    _exe(tmp_path / "psql", "import sys\nsys.stdin.buffer.read()\nsys.exit(0)\n")
    env = dict(os.environ, PATH=f"{tmp_path}:{os.environ.get('PATH', '')}")
    p = _run_cli(["--local"], env=env, timeout=15)
    assert p.returncode != 0
    assert "pipeline stage 1" in p.stderr
    assert "could not read custom dump" in p.stderr
