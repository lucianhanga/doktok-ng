#!/usr/bin/env python3
"""Stream a custom-format pg_dump into psql with a safe search_path (stdlib only).

Pipeline: `pg_restore -f - --no-owner --no-privileges [--clean --if-exists]` -> line-by-line
`set_config('search_path', '', false)` replacement -> `psql -v ON_ERROR_STOP=1 -q -f -`.
SQL is never written to disk and never buffered in full in memory.
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import json
import os
import re
import subprocess
import sys
import threading
from collections.abc import Mapping
from typing import BinaryIO

OLD_SEARCH_PATH = b"set_config('search_path', '', false)"
NEW_SEARCH_PATH = b"set_config('search_path', 'public, pg_catalog', false)"
STDERR_LIMIT = 16 * 1024
SECRET_ENV_NAMES = ("RESTIC_PASSWORD", "DOKTOK_ARCHIVE_KEY", "ARCHIVE_PASS", "PGPASSWORD")


def _parse_cmd_json(raw: str | None, flag: str) -> list[str] | None:
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"{flag} must be valid JSON: {e}") from e
    if not isinstance(value, list) or not value or not all(isinstance(x, str) for x in value):
        raise ValueError(f"{flag} must be a non-empty JSON array of strings")
    return list(value)


def _tool_tail(base: list[str], tool_name: str) -> list[str]:
    if tool_name in base:
        return base[base.index(tool_name) + 1 :]
    return base[1:]


def _build_pg_restore_cmd(
    *,
    clean: bool,
    local: bool,
    pg_container: str | None,
    pg_restore_cmd_json: str | None,
) -> list[str]:
    clean_flags = ["--clean", "--if-exists"] if clean else []
    base = _parse_cmd_json(pg_restore_cmd_json, "--pg-restore-cmd-json")
    if base is not None:
        tool_args = _tool_tail(base, "pg_restore")
        if "-f" in tool_args:
            tail = [] if not clean or "--clean" in tool_args else clean_flags
            return [*base, *tail]
        return [*base, "-f", "-", "--no-owner", "--no-privileges", *clean_flags]
    if local:
        return ["pg_restore", "-f", "-", "--no-owner", "--no-privileges", *clean_flags]
    if not pg_container:
        raise ValueError("--pg-container is required unless --local or override commands are set")
    return [
        "docker",
        "exec",
        "-i",
        pg_container,
        "pg_restore",
        "-f",
        "-",
        "--no-owner",
        "--no-privileges",
        *clean_flags,
    ]


def _build_psql_cmd(
    *,
    local: bool,
    pg_container: str | None,
    pg_user: str,
    pg_db: str,
    pg_dsn: str | None,
    psql_cmd_json: str | None,
) -> list[str]:
    flags = ["-v", "ON_ERROR_STOP=1", "-q", "-f", "-"]
    base = _parse_cmd_json(psql_cmd_json, "--psql-cmd-json")
    if base is not None:
        return list(base) if "-f" in _tool_tail(base, "psql") else [*base, *flags]
    if local:
        if pg_dsn:
            conn = ["-w", "-d", pg_dsn]
        else:
            conn = [*((["-U", pg_user]) if pg_user else []), "-d", pg_db]
        return ["psql", *conn, *flags]
    if not pg_container:
        raise ValueError("--pg-container is required unless --local or override commands are set")
    user_args = ["-U", pg_user] if pg_user else []
    return [
        "docker",
        "exec",
        "-i",
        pg_container,
        "psql",
        *user_args,
        "-d",
        pg_db,
        *flags,
    ]


def _sanitize(text: str, secrets: list[str]) -> str:
    out = text
    for secret in sorted({s for s in secrets if s}, key=len, reverse=True):
        out = out.replace(secret, "***")
    return re.sub(r"sig=[^&\s]+", "sig=***", out)


def _error_summary(raw: bytes, secrets: list[str]) -> str:
    text = _sanitize(raw.decode("utf-8", errors="replace"), secrets)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    error_lines = [ln for ln in lines if "ERROR:" in ln or "FATAL:" in ln]
    chosen = (error_lines or lines)[:3]
    return " | ".join(chosen)[:300]


def _drain_stderr(stream: BinaryIO, buf: bytearray) -> None:
    try:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            remaining = STDERR_LIMIT - len(buf)
            if remaining > 0:
                buf.extend(chunk[:remaining])
    except OSError:
        pass
    finally:
        with contextlib.suppress(OSError):
            stream.close()


def _pump_sql(src: BinaryIO, dst: BinaryIO, pump_errors: list[BaseException]) -> None:
    try:
        while True:
            line = src.readline()
            if not line:
                break
            if OLD_SEARCH_PATH in line:
                line = line.replace(OLD_SEARCH_PATH, NEW_SEARCH_PATH)
            try:
                dst.write(line)
            except BrokenPipeError:
                break
            except OSError as e:
                if e.errno == errno.EPIPE:
                    break
                pump_errors.append(e)
                break
        try:
            dst.flush()
        except BrokenPipeError:
            pass
        except OSError as e:
            if e.errno != errno.EPIPE:
                pump_errors.append(e)
    except BaseException as e:
        pump_errors.append(e)
    finally:
        with contextlib.suppress(OSError):
            dst.close()
        with contextlib.suppress(OSError):
            src.close()


def restore_stream(
    *,
    dump_file: str | os.PathLike[str] | None = None,
    input_stream: BinaryIO | None = None,
    clean: bool = False,
    pg_container: str | None = None,
    pg_user: str = "doktok",
    pg_db: str = "doktok",
    local: bool = False,
    pg_dsn: str | None = None,
    pg_restore_cmd_json: str | None = None,
    psql_cmd_json: str | None = None,
    env: Mapping[str, str] | None = None,
    secrets: list[str] | None = None,
) -> int:
    """Stream pg_restore conversion through search_path filter into psql; return exit code."""
    if dump_file is not None and input_stream is not None:
        raise ValueError("pass either dump_file or input_stream, not both")
    restore_cmd = _build_pg_restore_cmd(
        clean=clean,
        local=local,
        pg_container=pg_container,
        pg_restore_cmd_json=pg_restore_cmd_json,
    )
    psql_cmd = _build_psql_cmd(
        local=local,
        pg_container=pg_container,
        pg_user=pg_user,
        pg_db=pg_db,
        pg_dsn=pg_dsn,
        psql_cmd_json=psql_cmd_json,
    )
    run_env = dict(os.environ if env is None else env)
    all_secrets = list(secrets or []) + [run_env.get(k, "") for k in SECRET_ENV_NAMES]

    p1: subprocess.Popen[bytes] | None = None
    p3: subprocess.Popen[bytes] | None = None
    pump_errors: list[BaseException] = []
    err1 = bytearray()
    err3 = bytearray()
    try:
        with contextlib.ExitStack() as stack:
            if dump_file is not None:
                source: BinaryIO = stack.enter_context(open(dump_file, "rb"))
            elif input_stream is not None:
                source = input_stream
            else:
                source = sys.stdin.buffer
            p1 = subprocess.Popen(
                restore_cmd,
                stdin=source,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=run_env,
            )
            try:
                p3 = subprocess.Popen(
                    psql_cmd,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    env=run_env,
                )
            except BaseException:
                p1.kill()
                p1.wait()
                if p1.stdout is not None:
                    p1.stdout.close()
                if p1.stderr is not None:
                    p1.stderr.close()
                raise

            assert p1.stdout is not None and p1.stderr is not None
            assert p3.stdin is not None and p3.stderr is not None
            threads = [
                threading.Thread(target=_drain_stderr, args=(p1.stderr, err1), daemon=True),
                threading.Thread(target=_drain_stderr, args=(p3.stderr, err3), daemon=True),
                threading.Thread(
                    target=_pump_sql,
                    args=(p1.stdout, p3.stdin, pump_errors),
                    daemon=True,
                ),
            ]
            for t in threads[:2]:
                t.start()
            threads[2].start()
            threads[2].join()
            rc1 = p1.wait()
            rc3 = p3.wait()
            threads[0].join()
            threads[1].join()
    except OSError as e:
        for p in (p1, p3):
            if p is not None and p.poll() is None:
                p.kill()
                p.wait()
        msg = _sanitize(str(e), all_secrets)[:300]
        print(f"pg_restore_sql: failed to start pipeline process: {msg}", file=sys.stderr)
        return 1

    if rc1 == 0 and rc3 == 0 and not pump_errors:
        return 0

    stages: list[str] = []
    if rc1 != 0:
        stages.append(f"pipeline stage 1 (pg_restore SQL conversion) rc={rc1}")
    if rc3 != 0:
        stages.append(f"pipeline stage 3 (psql apply) rc={rc3}")
    if pump_errors:
        stages.append(f"stream pump error ({type(pump_errors[0]).__name__})")
    summaries = [
        s
        for s in (
            _error_summary(bytes(err1), all_secrets),
            _error_summary(bytes(err3), all_secrets),
        )
        if s
    ]
    detail = " | ".join(dict.fromkeys(summaries))[:300] or "non-zero pipeline stage exit"
    print(f"pg_restore_sql: restore failed ({'; '.join(stages)}): {detail}", file=sys.stderr)
    return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--dump-file", default=None, help="custom-format dump path (default: stdin)")
    p.add_argument("--clean", action="store_true", help="pass --clean --if-exists to pg_restore")
    p.add_argument("--pg-container", default=None, help="target Postgres container name")
    p.add_argument("--pg-user", default="doktok", help="psql user (default: doktok)")
    p.add_argument("--pg-db", default="doktok", help="psql database (default: doktok)")
    p.add_argument("--local", action="store_true", help="run pg_restore and psql directly on PATH")
    p.add_argument(
        "--pg-dsn",
        default=None,
        help="passwordless DSN for --local mode (password via PGPASSWORD env, never argv)",
    )
    p.add_argument(
        "--pg-restore-cmd-json",
        default=None,
        help="JSON base argv replacing docker exec pg_restore (receives -f - flags unless -f set)",
    )
    p.add_argument(
        "--psql-cmd-json",
        default=None,
        help="JSON base argv replacing docker exec psql (adds ON_ERROR_STOP/-f unless -f set)",
    )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return restore_stream(
            dump_file=args.dump_file,
            clean=args.clean,
            pg_container=args.pg_container,
            pg_user=args.pg_user,
            pg_db=args.pg_db,
            local=args.local,
            pg_dsn=args.pg_dsn,
            pg_restore_cmd_json=args.pg_restore_cmd_json,
            psql_cmd_json=args.psql_cmd_json,
        )
    except ValueError as e:
        print(f"pg_restore_sql: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
