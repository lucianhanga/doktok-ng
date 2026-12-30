"""Tests for validate_recovery_request.py, consume_drill_request.py, recover-point.sh and the
targeted restore-import.sh fixes. All external commands (docker/compose/systemctl/flock/azcopy)
are PATH stubs; Azure blob downloads use an in-process local HTTP server. Nothing touches Docker,
systemd or production from the test host."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
DEPLOY = REPO_ROOT / "deploy"
VALIDATOR = DEPLOY / "validate_recovery_request.py"
DRILL_CONSUMER = DEPLOY / "consume_drill_request.py"
RECOVER = DEPLOY / "recover-point.sh"
IMPORT_SH = DEPLOY / "restore-import.sh"

SAS = "sv=2026-02-06&sr=c&sig=RecoverSecret%2B99%3D"  # pragma: allowlist secret
RESTIC_PW = "restic-pw-recover-test"  # pragma: allowlist secret
ARCHIVE_KEY = "archive-key-recover-test"  # pragma: allowlist secret

TABLES = [
    "documents",
    "tags",
    "document_tags",
    "chat_threads",
    "chat_messages",
    "user_document_favorites",
    "document_activity",
    "users",
]
TS_OLD = "2026-12-29T033000Z"
TS_NEW = "2026-12-30T033000Z"
FS_SNAP_OLD = "b" * 64
FS_SNAP_NEW = "a" * 64


def _exe(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class AzureServer:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.requests: list[str] = []
        self._seed(TS_OLD, b"PGDMP-AZURE-OLD-DUMP-" * 50)
        self._seed(TS_NEW, b"PGDMP-AZURE-NEW-DUMP-" * 50)
        self.blobs["objects/t1/docs.active/d1/original.pdf"] = b"pdf-bytes-one"
        self.blobs["objects/t1/docs.active/d2/original.pdf"] = b"pdf-bytes-two"
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: object) -> None:
                pass

            def do_GET(self) -> None:
                u = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(u.query)
                if qs.get("comp") == ["list"]:
                    pref = qs.get("prefix", [""])[0]
                    items = "".join(
                        (
                            f"<Blob><Name>{n}</Name><Properties>"
                            f"<Content-Length>{len(d)}</Content-Length></Properties></Blob>"
                        )
                        for n, d in sorted(outer.blobs.items())
                        if n.startswith(pref)
                    )
                    body = (
                        f"<?xml version='1.0'?><EnumerationResults><Blobs>{items}</Blobs>"
                        "<NextMarker></NextMarker></EnumerationResults>"
                    ).encode()
                    outer.requests.append(f"LIST:{pref}")
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                name = u.path.lstrip("/")
                # server URL may include container prefix if base_url path differs; match suffix
                if name not in outer.blobs:
                    cand = [k for k in outer.blobs if name.endswith(k)]
                    name = cand[0] if len(cand) == 1 else name
                data = outer.blobs.get(name)
                outer.requests.append(name)
                self.send_response(200 if data is not None else 404)
                self.send_header("Content-Length", str(len(data or b"")))
                self.end_headers()
                self.wfile.write(data or b"")

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/cont"

    def _seed(self, ts: str, content: bytes) -> None:
        bname = f"db/pg-{ts}.pgdump.zst.enc"
        self.blobs[bname] = content
        manifest = {
            "created_at": ts,
            "pg_archive_blob": bname,
            "pg_archive_bytes": len(content),
            "pg_archive_sha256": hashlib.sha256(content).hexdigest(),
            "table_counts": dict.fromkeys(TABLES, 100),
        }
        self.blobs[f"db/manifest-{ts}.json"] = json.dumps(manifest).encode()

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


def _docker_stub_py() -> str:
    return r"""
import json, os, re, shlex, subprocess, sys, urllib.parse

args = sys.argv[1:]
log_path = os.environ["CALLS_LOG"]
tables = ["documents", "tags", "document_tags", "chat_threads", "chat_messages",
          "user_document_favorites", "document_activity", "users"]

def log(msg):
    clean = re.sub(r"sig=[^&\s]+", "sig=<redacted>", msg)
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(clean + "\n")

def restic_after_r(cmd):
    out = []
    i = 0
    while i < len(cmd):
        if cmd[i] == "-r":
            i += 2
            continue
        out.append(cmd[i])
        i += 1
    return out

def handle_restic(cmd, repo_from_r, vols=None):
    repo = repo_from_r
    if cmd and cmd[0] == "restic":
        cmd = cmd[1:]
    rc = restic_after_r(cmd)
    if not rc:
        return 0
    sub = rc[0]
    log(f"RESTIC repo={repo} sub={' '.join(rc)}")
    if sub == "cat":
        return 0
    if sub == "forget":
        return 0
    if sub == "snapshots":
        rest = rc[1:]
        target = None
        k = 0
        while k < len(rest):
            tok = rest[k]
            if tok == "--tag":
                k += 2
                continue
            if not tok.startswith("-"):
                target = tok
                break
            k += 1
        if target is None:
            listing = [
                {"id": "a" * 64, "time": "2026-12-30T04:00:00Z"},
                {"id": "b" * 64, "time": "2026-12-30T03:00:00Z"},
            ]
            sys.stdout.write(json.dumps(listing))
            return 0
        if os.environ.get("FAIL_POINT_LOOKUP") == "1":
            sys.stderr.write("snapshot not found\n")
            return 1
        is_full = len(target) == 64 and re.fullmatch(r"[0-9a-f]+", target)
        sid = target if is_full else target.ljust(64, "0")
        sys.stdout.write(json.dumps([{"id": sid, "time": "2026-12-30T03:30:12Z"}]))
        return 0
    if sub == "ls":
        sys.stdout.write("/pg-2026-12-30-033012Z.dump\n")
        return 0
    if sub == "dump":
        if os.environ.get("FAIL_RESTIC_DUMP") == "1":
            sys.stderr.write("restic dump failed\n")
            return 5
        if os.environ.get("CORRUPT_STAGE_DUMP") == "1":
            sys.stdout.buffer.write(b"THIS-IS-NOT-CUSTOM-PGDUMP" * 50)
        else:
            sys.stdout.buffer.write(b"PGDMP" + b"STAGED-LOCAL-DUMP-" * 64)
        return 0
    if sub == "restore":
        target = rc[rc.index("--target") + 1]
        host_root = ""
        for v in vols or []:
            parts = v.split(":")
            if len(parts) >= 2 and parts[1] == "/restore-stage":
                host_root = parts[0]
        if target.startswith("/restore-stage") and host_root:
            target = host_root + target[len("/restore-stage"):]
        else:
            sys.stderr.write("unmapped restore target in stub: " + target + "\\n")
            return 2
        os.makedirs(os.path.join(target, "data", "files", "t1", "docs.active", "d1"), exist_ok=True)
        base_d = os.path.join(target, "data", "files", "t1", "docs.active", "d1")
        with open(os.path.join(base_d, "original.pdf"), "wb") as fh:
            fh.write(b"restored-local-file-bytes")
        return 0
    if sub == "backup":
        sys.stdin.buffer.read()
        log("SAFETY_BACKUP restic backup args=" + " ".join(rc[:4]))
        if os.environ.get("FAIL_SAFETY_BACKUP") == "1":
            sys.stderr.write("safety backup failed\n")
            return 1
        sys.stdout.write("snapshot deadbeef1234 saved\nprocessed 3 files, 1.000 MiB\n")
        return 0
    return 0

def run_sh_script(script, raw_args, vols):
    if "/var/lib/doktok/exports/restores/" in script and "/data/files" not in script:
        log("EXPORTS_STAGING_CLEAN_SIMULATED")
        return 0
    fake_files = os.environ["FAKE_FILES_VOL"]
    src_map = ""
    for v in vols:
        parts = v.split(":")
        if len(parts) >= 2 and parts[1] == "/restore-src":
            src_map = parts[0]
    mapped_script = script.replace("/data/files", fake_files)
    mapped_script = mapped_script.replace("/restore-src", src_map or "/r")
    if "cp -a" in script and ".old." in script and os.environ.get("FAIL_FILES_SWAP") == "1":
        log("FILES_SWAP_INJECTED_FAILURE")
        return 1
    pos = []
    for a in raw_args:
        pa = a.replace("/data/files", fake_files)
        pos.append(pa.replace("/restore-src", src_map or "/r"))
    proc = subprocess.run(["bash", "-c", mapped_script, "sh", *pos], capture_output=True, text=True)
    first = script.strip().splitlines()[0][:60] if script.strip() else ""
    log(f"HELPER_SH rc={proc.returncode} preview={first}")
    if proc.returncode != 0 and proc.stderr:
        sys.stderr.write(proc.stderr[:200])
    return proc.returncode

def handle_psql(sql):
    if "DROP SCHEMA" in sql:
        log("PSQL SCHEMA_RESET")
        return 0
    if "pg_terminate_backend" in sql:
        log("PSQL TERMINATE_OTHERS")
        return 0
    if "information_schema.tables" in sql:
        sys.stdout.write("\n".join(tables) + "\n")
        return 0
    if "UNION ALL" in sql:
        names = re.findall(r"SELECT '([^']+)'", sql)
        val = 0 if os.environ.get("FAIL_AZURE_COUNTS") == "1" else 100
        sys.stdout.write("".join(f"{n}|{val}\n" for n in names))
        return 0
    if "pg_database_size" in sql:
        sys.stdout.write("33554432\n")
        return 0
    if "count(*) FROM documents" in sql:
        sys.stdout.write(os.environ.get("DOCS_COUNT", "5") + "\n")
        return 0
    return 0

def handle_exec_cmd(cmd, target_label, pg_container):
    if not cmd:
        return 0
    head = cmd[0]
    if head == "pg_isready":
        return 0
    if head == "pg_dump":
        log(f"PG_DUMP target={target_label}")
        sys.stdout.buffer.write(b"PGDMP-ROLLBACK-DUMP-" * 16)
        return 0
    if head == "pg_restore":
        data = sys.stdin.buffer.read()
        if "-f" not in cmd:
            sys.stderr.write("ERROR: pg_restore must run in -f - conversion mode\n")
            return 96
        is_rb = b"PGDMP-ROLLBACK-DUMP-" in data
        kind = "ROLLBACK" if is_rb else "MAIN"
        log(f"PG_CONVERT kind={kind} target={target_label} bytes={len(data)}")
        sys.stdout.buffer.write(
            ("SELECT pg_catalog.set_config('search_path', '', false);\n"
             f"-- fake-restore-kind: {kind}\n"
             "SELECT 1;\n").encode()
        )
        return 0
    if head == "psql":
        if "-f" in cmd:
            sql = sys.stdin.buffer.read()
            if b"search_path', ''" in sql or b"search_path', 'public, pg_catalog'" not in sql:
                sys.stderr.write("ERROR: search_path replacement missing\n")
                return 97
            m = re.search(rb"-- fake-restore-kind: (\w+)", sql)
            kind = m.group(1).decode() if m else "MAIN"
            log(f"PG_RESTORE kind={kind} target={target_label} sql_bytes={len(sql)}")
            with open(log_path + ".pgrestore", "a", encoding="utf-8") as fh:
                fh.write(f"{kind}|{target_label}|{len(sql)}\n")
            if kind == "ROLLBACK" and os.environ.get("FAIL_PG_RESTORE_ROLLBACK") == "1":
                sys.stderr.write("ERROR: rollback psql apply failed\n")
                return 1
            if kind != "ROLLBACK" and os.environ.get("FAIL_PG_RESTORE_MAIN") == "1":
                sys.stderr.write("ERROR: main psql apply failed\n")
                return 1
            return 0
        return handle_psql(cmd[-1])
    if head == "doktok-worker":
        log("WORKER_CMD " + " ".join(cmd))
        return 0
    if head == "python" and "-c" in cmd:
        if os.environ.get("FAIL_HEALTH") == "1":
            return 1
        return 0
    return 0

if args and args[0] == "compose":
    rest = args[1:]
    i = 0
    while i < len(rest):
        if rest[i] in ("-f", "--env-file", "--project-name", "--profile"):
            i += 2
        else:
            break
    sub = rest[i]
    tail = rest[i + 1:]
    if sub == "ps":
        print("fake-cid-backend" if "backend" in tail else "fake-cid-db")
        sys.exit(0)
    if sub == "stop":
        svc = " ".join(t for t in tail if not t.startswith("-"))
        log(f"COMPOSE_STOP {svc}")
        sys.exit(0)
    if sub in ("up", "start"):
        log(f"COMPOSE_{sub.upper()} " + " ".join(t for t in tail if not t.startswith("-")))
        sys.exit(0)
    if sub == "run":
        j = 0
        vols = []
        while j < len(tail):
            t = tail[j]
            if t in ("--rm", "-T", "-i", "--no-deps"):
                j += 1
            elif t in ("-e", "-v", "--volume", "--user", "-w", "--profile"):
                if t in ("-v", "--volume"):
                    vols.append(tail[j + 1])
                j += 2
            else:
                break
        service = tail[j] if j < len(tail) else ""
        cmd = tail[j + 1:] if j < len(tail) else []
        log(f"COMPOSE_RUN service={service} cmd={' '.join(cmd[:4])}")
        if service == "backup-runner" and cmd[:2] == ["bash", "-s"]:
            _script = sys.stdin.read()
            mismatch = 1 if os.environ.get("FAIL_LOCAL_FILES_SAMPLE") == "1" else 0
            sys.stdout.write("LOCAL_SAMPLE_RESULT checked=3 matched=3 "
            f"total_entries=60 mismatch={mismatch}\n")
            sys.exit(0)
        if service == "backup-runner" and cmd[:2] == ["bash", "-c"]:
            sys.stdout.write("/data/files/t1/docs.active\n")
            sys.exit(0)
        if service == "backup-runner" and cmd and cmd[0] == "restic":
            repo = cmd[cmd.index("-r") + 1] if "-r" in cmd else ""
            sys.exit(handle_restic(cmd, repo, vols))
        if service == "backend":
            if cmd and cmd[0] == "python" and "-m" in cmd:
                if "doktok_api" in cmd:
                    log("MIGRATE_RUN")
                    sys.exit(1 if os.environ.get("FAIL_MIGRATE") == "1" else 0)
                log("VERIFY_APPLY_RUN")
                sys.exit(1 if os.environ.get("FAIL_VERIFY_APPLY") == "1" else 0)
            if cmd and cmd[0] in ("sh", "bash") and "-s" in cmd:
                script = sys.stdin.read()
                dd = cmd.index("--") if "--" in cmd else len(cmd) - 1
                raw_args = cmd[dd + 1:] if "--" in cmd else []
                sys.exit(run_sh_script(script, raw_args, vols))
        sys.exit(0)
    if sub == "exec":
        j = 0
        while j < len(tail) and tail[j].startswith("-"):
            j += 1
        svc = tail[j]
        cmd = tail[j + 1:]
        sys.exit(handle_exec_cmd(cmd, f"compose:{svc}", svc))
    log(f"UNHANDLED_COMPOSE sub={sub}")
    sys.exit(0)

if args and args[0] == "inspect":
    joined = " ".join(args)
    if ".Mounts" in joined:
        print(os.environ.get("LIVE_FILES_SRC", ""))
    else:
        print("pgvector/pgvector:pg17")
    sys.exit(0)

if args and args[0] == "run" and "-d" in args:
    if os.environ.get("FAIL_SCRATCH_RUN") == "1":
        sys.exit(1)
    safe_args = [a for a in args if not a.startswith("POSTGRES_PASSWORD=")]
    log("DOCKER_RUN_D " + " ".join(safe_args))
    print("fake-scratch-container-id")
    sys.exit(0)

if args and args[0] == "rm":
    log("DOCKER_RM " + " ".join(args[1:]))
    sys.exit(0)

if args and args[0] == "exec":
    rest = args[1:]
    while rest and rest[0].startswith("-"):
        rest = rest[1:]
    ctr = rest[0]
    cmd = rest[1:]
    sys.exit(handle_exec_cmd(cmd, f"docker:{ctr}", ctr))

log("OTHER_DOCKER " + " ".join(args))
sys.exit(0)
"""


DOCKER_STUB = "#!PYTHON\n" + _docker_stub_py()


@pytest.fixture
def stub_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    status_root = tmp_path / "backups"
    status_dir = status_root / "status"
    req_dir = status_dir / "requests"
    req_dir.mkdir(parents=True)
    work_base = tmp_path / "workbase"
    work_base.mkdir()
    fake_files = tmp_path / "fake_files_volume"
    (fake_files / "t1" / "docs.active" / "live1").mkdir(parents=True)
    (fake_files / "t1" / "docs.active" / "live1" / "original.pdf").write_bytes(b"live-original-pdf")
    calls_log = tmp_path / "calls.log"

    docker_code = DOCKER_STUB.replace("#!PYTHON", f"#!{sys.executable}")
    _exe(bin_dir / "docker", docker_code)
    _exe(
        bin_dir / "systemctl",
        f"""#!{sys.executable}
import os, sys
args = sys.argv[1:]
with open(os.environ["CALLS_LOG"], "a") as fh:
    fh.write("SYSTEMCTL " + " ".join(args) + "\\n")
if args and args[0] == "is-active":
    default_act = "doktok-local-backup.timer,doktok-azure-backup.timer"
    active = os.environ.get("ACTIVE_TIMERS", default_act).split(",")
    ok = args[1] in active
    print("active" if ok else "inactive")
    sys.exit(0 if ok else 3)
sys.exit(0)
""",
    )
    _exe(
        bin_dir / "flock",
        """#!/usr/bin/env bash
printf 'FLOCK %s\\n' "$*" >> "$CALLS_LOG"
last=""
for a in "$@"; do last="$a"; done
if [ "${FAIL_RECOVERY_LOCK:-0}" = "1" ] && [ "$last" = "7" ]; then
    exit 1
fi
exit 0
""",
    )
    _exe(bin_dir / "openssl", "#!/usr/bin/env bash\ncat\n")
    _exe(bin_dir / "zstd", "#!/usr/bin/env bash\ncat\n")

    azcopy = bin_dir / "azcopy"
    _exe(
        azcopy,
        f"""#!{sys.executable}
import os, sys, urllib.parse
from pathlib import Path
with open(os.environ["CALLS_LOG"], "a") as fh:
    fh.write("AZCOPY_CALL " + " ".join(sys.argv[1:3]) + "\\n")
src = sys.argv[2]
dest = Path(sys.argv[3])
u = urllib.parse.urlsplit(src)
parts = u.path.strip("/").split("/")
# <cont>/objects/<tenant>/docs.active
idx = parts.index("objects")
tenant = parts[idx + 1]
out = dest / "docs.active" / "d1"
out.mkdir(parents=True, exist_ok=True)
(out / "original.pdf").write_bytes(b"azure-restored-file-" + tenant.encode())
sys.exit(0)
""",
    )

    env = {
        "PATH": f"{bin_dir}:{os.path.dirname(sys.executable)}:/usr/bin:/bin:/usr/local/bin",
        "HOME": str(tmp_path),
        "TMPDIR": str(work_base),
        "CALLS_LOG": str(calls_log),
        "FAKE_FILES_VOL": str(fake_files),
        "DOKTOK_BACKUP_DIR": str(status_root),
        "DOKTOK_RESTIC_PASSWORD": RESTIC_PW,
        "DOKTOK_AZURE_SAS": SAS,
        "DOKTOK_AZURE_ACCOUNT": "acct",
        "DOKTOK_AZURE_CONTAINER": "cont",
        "DOKTOK_ARCHIVE_KEY": ARCHIVE_KEY,
        "DOKTOK_COMPOSE_ENV_FILE": str(tmp_path / ".env"),
        "DOKTOK_DEPLOY_MODE": "compose",
        "DOKTOK_RESTORE_MANAGE_TIMERS": "1",
        "DOKTOK_RECOVER_HEALTH_SLEEP": "0",
        "DOKTOK_RECOVERY_WORK_BASE": str(work_base),
        "DOKTOK_RECOVERY_LOCK_FILE": str(tmp_path / "recovery.lock"),
        "DOKTOK_BACKUP_LOCK_FILE": str(tmp_path / "backup.lock"),
        "DOKTOK_RESTORE_LOCK_FILE": str(tmp_path / "restore-import.lock"),
        "AZCOPY_BIN": str(azcopy),
    }
    (tmp_path / ".env").write_text("")
    return {
        "tmp": tmp_path,
        "bin": bin_dir,
        "env": env,
        "status_dir": status_dir,
        "req_dir": req_dir,
        "work_base": work_base,
        "fake_files": fake_files,
        "calls_log": calls_log,
    }


def _calls(fx: dict[str, Any]) -> list[str]:
    p = fx["calls_log"]
    return p.read_text(encoding="utf-8").splitlines() if p.exists() else []


def _restore_json(fx: dict[str, Any]) -> dict[str, Any]:
    res: dict[str, Any] = json.loads(
        (fx["status_dir"] / "restore.json").read_text(encoding="utf-8")
    )
    return res


def _history(fx: dict[str, Any]) -> list[dict[str, Any]]:
    p = fx["status_dir"] / "history.jsonl"
    if not p.exists():
        return []
    return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]


def _write_request(fx: dict[str, Any], payload: dict[str, Any]) -> Path:
    req = Path(fx["req_dir"]) / "recovery.request"
    req.write_text(json.dumps(payload), encoding="utf-8")
    return req


def _run_validator(fx: dict[str, Any], req: Path | None = None) -> subprocess.CompletedProcess[str]:
    req = req or (fx["req_dir"] / "recovery.request")
    dest = fx["tmp"] / "doktok-recovery-current.json"
    return subprocess.run(
        [sys.executable, str(VALIDATOR), str(req), str(dest)],
        env=fx["env"],
        capture_output=True,
        text=True,
        timeout=30,
    )


def _valid_point_request(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "request_id": "1" * 32,
        "source": "local",
        "point_id": "c" * 64,
        "scope": "both",
        "confirm": True,
    }
    base.update(overrides)
    return base


def _validated_json(fx: dict[str, Any], **overrides: Any) -> Path:
    req = _write_request(fx, _valid_point_request(**overrides))
    proc = _run_validator(fx, req)
    assert proc.returncode == 0, proc.stderr
    assert not req.exists()
    return Path(fx["tmp"]) / "doktok-recovery-current.json"


def _run_recover(fx: dict[str, Any], validated: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(RECOVER), str(validated)],
        cwd=REPO_ROOT,
        env=fx["env"],
        capture_output=True,
        text=True,
        timeout=120,
    )


# ---------------------------------------------------------------------------
# validate_recovery_request.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "source,point_id,scope",
    [
        ("local", "abcd1234", "database"),
        ("local", "a1b2c3d4e5f60718", "files"),  # pragma: allowlist secret
        ("azure", TS_OLD, "both"),
        ("azure", TS_NEW, "files"),
    ],
)
def test_validate_valid_requests(
    stub_env: dict[str, Any], source: str, point_id: str, scope: str
) -> None:
    fx = stub_env
    req = _write_request(
        fx,
        _valid_point_request(
            source=source,
            point_id=point_id,
            scope=scope,
            preview_token="ab12CD34",
            actor="x" * 200,
            files_snapshot_id="d" * 32,
        ),
    )
    proc = _run_validator(fx, req)
    assert proc.returncode == 0, proc.stderr
    assert not req.exists(), "request file must be consumed on success"
    dest = fx["tmp"] / "doktok-recovery-current.json"
    assert dest.is_file()
    assert (dest.stat().st_mode & 0o777) == 0o600
    data = json.loads(dest.read_text())
    assert data["request_id"] == "1" * 32
    assert data["source"] == source and data["point_id"] == point_id and data["scope"] == scope
    assert data["confirm"] is True
    assert len(data["actor"]) == 120
    assert data["preview_token"] == "ab12CD34"
    assert data["files_snapshot_id"] == "d" * 32
    assert "requested_at" in data and "T" in data["requested_at"]
    assert not (fx["status_dir"] / "restore.json").exists()


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(point_id="../secret"),
        lambda d: d.update(point_id="abcd1234;id"),
        lambda d: d.update(point_id="abcd 1234"),
        lambda d: d.update(point_id="ABCD1234"),
        lambda d: d.update(source="s3"),
        lambda d: d.update(source="local", point_id="2026-12-30T03:30:00Z"),
        lambda d: d.update(source="azure", point_id="2026-13-40T999999Z"),
        lambda d: d.update(source="azure", point_id="2026-12-30"),
        lambda d: d.update(confirm=False),
        lambda d: d.update(confirm=1),
        lambda d: d.update(request_id="short"),
        lambda d: d.update(request_id="A" * 32),
        lambda d: d.update(scope="all"),
        lambda d: d.update(preview_token="zz-not-hex"),
    ],
)
def test_validate_invalid_requests_consume_and_fail(stub_env: dict[str, Any], mutate: Any) -> None:
    fx = stub_env
    payload = _valid_point_request()
    mutate(payload)
    req = _write_request(fx, payload)
    proc = _run_validator(fx, req)
    assert proc.returncode != 0
    assert not req.exists(), "invalid request file must still be unlinked to prevent .path loop"
    assert not (fx["tmp"] / "doktok-recovery-current.json").exists()
    st = _restore_json(fx)
    assert st["state"] == "failed"
    assert st["kind"] == "point"
    assert st["step"] == "precheck"
    assert st["progress"] == 0.0
    assert st["detail"].startswith("Invalid recovery request rejected before any change")
    assert (fx["status_dir"] / "restore.json").stat().st_mode & 0o777 == 0o644
    valid_rid = payload.get("request_id")
    if isinstance(valid_rid, str) and re.fullmatch(r"[0-9a-f]{32}", valid_rid):
        assert st["restore_id"] == valid_rid
    else:
        assert st["restore_id"] == ""


def test_validate_malformed_json_and_unsafe_paths(stub_env: dict[str, Any]) -> None:
    fx = stub_env
    req = fx["req_dir"] / "recovery.request"
    req.write_text("{not-json", encoding="utf-8")
    proc = _run_validator(fx, req)
    assert proc.returncode == 1
    assert not req.exists()

    # Wrong basename/parent must NEVER be unlinked and never write dest.
    other = fx["tmp"] / "other"
    other.mkdir()
    evil = other / "important.file"
    evil.write_text(json.dumps(_valid_point_request()), encoding="utf-8")
    proc2 = _run_validator(fx, evil)
    assert proc2.returncode != 0
    assert evil.exists(), "arbitrary non-request paths must never be deleted"
    assert not (fx["tmp"] / "doktok-recovery-current.json").exists()


# ---------------------------------------------------------------------------
# consume_drill_request.py
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw,expected",
    [
        ({"scope": "local"}, {"scope": "local"}),
        ({"scope": "azure"}, {"scope": "azure"}),
        ({"scope": "evil; rm -rf /"}, {"scope": "all"}),
        ({"scope": "local", "date": "2026-12-29"}, {"scope": "local", "date": "2026-12-29"}),
        ({"scope": "azure", "date": "not-a-date"}, {"scope": "azure"}),
        ({"scope": 123}, {"scope": "all"}),
    ],
)
def test_consume_drill_request(
    stub_env: dict[str, Any], raw: Any, expected: dict[str, str]
) -> None:
    fx = stub_env
    req = fx["req_dir"] / "drill.request"
    req.write_text(json.dumps(raw), encoding="utf-8")
    dest = fx["tmp"] / "drill-current.json"
    p = subprocess.run(
        [sys.executable, str(DRILL_CONSUMER), str(req), str(dest)],
        env=fx["env"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert p.returncode == 0
    assert not req.exists()
    assert json.loads(dest.read_text()) == expected
    assert (dest.stat().st_mode & 0o777) == 0o600


def test_consume_drill_request_tolerates_garbage_and_never_loops(stub_env: dict[str, Any]) -> None:
    fx = stub_env
    req = fx["req_dir"] / "drill.request"
    req.write_text("\x00garbage not json", encoding="utf-8")
    dest = fx["tmp"] / "drill-current.json"
    for _ in range(2):
        p = subprocess.run(
            [sys.executable, str(DRILL_CONSUMER), str(req), str(dest)],
            env=fx["env"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert p.returncode == 0
        assert json.loads(dest.read_text()) == {"scope": "all"}
        if req.exists():
            req.write_text("still bad", encoding="utf-8")
        assert not req.exists()


# ---------------------------------------------------------------------------
# recover-point.sh
# ---------------------------------------------------------------------------


def test_recover_local_happy_path_order_and_steps(stub_env: dict[str, Any]) -> None:
    fx = stub_env
    vpath = _validated_json(fx, scope="both")
    proc = _run_recover(fx, vpath)
    assert proc.returncode == 0, proc.stdout + proc.stderr

    lines = _calls(fx)
    text = "\n".join(lines)
    # Safety backup via backup-local.sh (restic backup) BEFORE maintenance/worker stop & pg_restore.
    safety_idx = next(i for i, ln in enumerate(lines) if "SAFETY_BACKUP restic backup" in ln)
    stop_worker_idx = next(
        i for i, ln in enumerate(lines) if ln.startswith("COMPOSE_STOP") and "worker" in ln
    )
    pg_restore_idx = next(i for i, ln in enumerate(lines) if "PG_RESTORE kind=MAIN" in ln)
    migrate_idx = next(i for i, ln in enumerate(lines) if "MIGRATE_RUN" in ln)
    assert safety_idx < stop_worker_idx < pg_restore_idx < migrate_idx
    assert "backup.sh full" not in text
    assert "pgbackrest" not in text.lower()

    # Picked files snapshot at/before point time (03:00), NOT newer 04:00 snapshot.
    assert FS_SNAP_OLD in text
    restore_lines = [ln for ln in lines if "RESTIC" in ln and " sub=restore " in ln]
    assert restore_lines and FS_SNAP_OLD in restore_lines[0]

    # Files swapped for real in simulated volume and .old cleaned up on verified success.
    staged_file = fx["fake_files"] / "t1" / "docs.active" / "d1" / "original.pdf"
    assert staged_file.read_bytes() == b"restored-local-file-bytes"
    assert (fx["fake_files"] / "t1" / "docs.active" / "live1").exists() is False
    leftovers = [
        p.name
        for p in fx["fake_files"].iterdir()
        if p.name.startswith((".old.", ".new.", ".failed."))
    ]
    assert leftovers == []

    assert not (fx["status_dir"] / "maintenance.flag").exists()
    st = _restore_json(fx)
    assert st["state"] == "done" and st["step"] == "finish"
    assert st["kind"] == "point"
    assert st["progress"] == 1.0
    assert st["restore_id"] == "1" * 32
    assert st["finished_at"].endswith("Z")
    assert [s["key"] for s in st["steps"]] == [
        "snapshot",
        "quiesce",
        "db",
        "files",
        "verify",
        "finish",
    ]
    assert all(s["state"] == "done" for s in st["steps"])
    for s in st["steps"]:
        assert set(s.keys()) == {"key", "label", "state"}

    # Only timers that were active beforehand are restarted.
    starts = [ln.split("start", 1)[1].strip() for ln in lines if ln.startswith("SYSTEMCTL start")]
    assert set(starts) == {"doktok-local-backup.timer", "doktok-azure-backup.timer"}
    assert all("backup-full" not in s and "backup-diff" not in s for s in starts)

    hist = _history(fx)
    assert hist[-1]["leg"] == "restore" and hist[-1]["event"] == "success"
    assert hist[-1]["ok"] is True
    # Scratch WORK_DIR (with db.dump / rollback dump / staged files) removed.
    assert list(fx["work_base"].glob("doktok-recover.*")) == []


def test_recover_local_files_only_scope_does_not_touch_db(stub_env: dict[str, Any]) -> None:
    fx = stub_env
    vpath = _validated_json(fx, scope="files")
    proc = _run_recover(fx, vpath)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    text = "\n".join(_calls(fx))
    assert "PG_RESTORE" not in text
    assert "MIGRATE_RUN" not in text
    st = _restore_json(fx)
    assert st["state"] == "done"
    assert [s["key"] for s in st["steps"]] == ["snapshot", "quiesce", "files", "verify", "finish"]


def test_recover_azure_both_happy_path_exact_manifest_and_sanitization(
    stub_env: dict[str, Any],
) -> None:
    fx = stub_env
    srv = AzureServer()
    try:
        fx["env"]["DOKTOK_AZURE_BASE_URL"] = srv.url
        vpath = _validated_json(fx, source="azure", point_id=TS_OLD, scope="both")
        proc = _run_recover(fx, vpath)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert "db/manifest-" + TS_OLD + ".json" in srv.requests
        # Safety-snapshot index refresh may read newer manifest metadata;
        # recovery restores only the old archive blob.
        assert f"db/pg-{TS_NEW}.pgdump.zst.enc" not in srv.requests
        assert f"db/pg-{TS_OLD}.pgdump.zst.enc" in srv.requests
        # Exact old manifest archive was selected, not newer one.
        st = _restore_json(fx)
        assert st["state"] == "done" and st["kind"] == "point"
        assert "thumbnails regenerate on next reconcile" in st["detail"]
        staged_file = fx["fake_files"] / "t1" / "docs.active" / "d1" / "original.pdf"
        assert staged_file.read_bytes() == b"azure-restored-file-t1"
        leftovers = [p.name for p in fx["fake_files"].iterdir() if p.name.startswith(".old.")]
        assert leftovers == []
        assert not (fx["status_dir"] / "maintenance.flag").exists()
        assert SAS not in proc.stdout and SAS not in proc.stderr
        assert SAS not in json.dumps(st)
        assert SAS not in (fx["status_dir"] / "history.jsonl").read_text()
    finally:
        srv.close()


def test_recover_azure_missing_azcopy_fails_in_precheck(stub_env: dict[str, Any]) -> None:
    fx = stub_env
    srv = AzureServer()
    try:
        fx["env"]["DOKTOK_AZURE_BASE_URL"] = srv.url
        fx["env"]["AZCOPY_BIN"] = str(fx["tmp"] / "no-such-azcopy")
        fx["env"]["PATH"] = f"{fx['bin']}:{os.path.dirname(sys.executable)}:/usr/bin:/bin"
        # remove our azcopy from stub bin so PATH fallback cannot find it
        (fx["bin"] / "azcopy").unlink()
        vpath = _validated_json(fx, source="azure", point_id=TS_NEW, scope="files")
        proc = _run_recover(fx, vpath)
        assert proc.returncode != 0
        st = _restore_json(fx)
        assert st["state"] == "failed" and st["step"] == "precheck"
        text = "\n".join(_calls(fx))
        assert "SAFETY_BACKUP" not in text
        assert "COMPOSE_STOP worker" not in text
        assert not (fx["status_dir"] / "maintenance.flag").exists()
    finally:
        srv.close()


def test_recover_precheck_missing_local_point_aborts_before_safety_and_maintenance(
    stub_env: dict[str, Any],
) -> None:
    fx = stub_env
    vpath = _validated_json(fx, scope="database")
    fx["env"]["FAIL_POINT_LOOKUP"] = "1"
    proc = _run_recover(fx, vpath)
    assert proc.returncode != 0
    st = _restore_json(fx)
    assert st["state"] == "failed" and st["step"] == "precheck"
    text = "\n".join(_calls(fx))
    assert "SAFETY_BACKUP" not in text and "COMPOSE_STOP" not in text
    assert not (fx["status_dir"] / "maintenance.flag").exists()


def test_recover_safety_backup_failure_aborts_before_destruction(stub_env: dict[str, Any]) -> None:
    fx = stub_env
    vpath = _validated_json(fx, scope="both")
    fx["env"]["FAIL_SAFETY_BACKUP"] = "1"
    proc = _run_recover(fx, vpath)
    assert proc.returncode != 0
    st = _restore_json(fx)
    assert st["state"] == "failed" and st["step"] == "snapshot"
    assert "safety snapshot failed" in st["detail"]
    text = "\n".join(_calls(fx))
    assert "PG_RESTORE" not in text and "COMPOSE_STOP" not in text
    assert not (fx["status_dir"] / "maintenance.flag").exists()


def test_recover_corrupt_staged_dump_never_runs_pg_restore_and_cleans_maintenance(
    stub_env: dict[str, Any],
) -> None:
    fx = stub_env
    vpath = _validated_json(fx, scope="database")
    fx["env"]["CORRUPT_STAGE_DUMP"] = "1"
    proc = _run_recover(fx, vpath)
    assert proc.returncode != 0
    text = "\n".join(_calls(fx))
    assert "PG_RESTORE" not in text, "pg_restore must never run on unverified/corrupt staged dump"
    assert not (fx["status_dir"] / "maintenance.flag").exists(), "service restored to clean state"
    st = _restore_json(fx)
    assert st["state"] == "failed"
    assert "no destructive changes applied" in st["detail"]
    # Worker was stopped in quiesce then restarted back up on clean pre-destruction abort.
    assert "COMPOSE_UP worker" in text or "COMPOSE_START worker" in text
    assert list(fx["work_base"].glob("doktok-recover.*")) == []


def test_recover_db_failure_rolls_back_db_and_clears_maintenance(stub_env: dict[str, Any]) -> None:
    fx = stub_env
    vpath = _validated_json(fx, scope="database")
    fx["env"]["FAIL_PG_RESTORE_MAIN"] = "1"
    proc = _run_recover(fx, vpath)
    assert proc.returncode != 0
    pr_lines = [ln for ln in _calls(fx) if "PG_RESTORE kind=" in ln]
    kinds = [ln.split("kind=")[1].split()[0] for ln in pr_lines]
    assert kinds == ["MAIN", "ROLLBACK"]
    assert "PSQL SCHEMA_RESET" in _calls(fx)
    assert not (fx["status_dir"] / "maintenance.flag").exists()
    st = _restore_json(fx)
    assert st["state"] == "failed" and st["step"] == "rollback"
    assert "rolled back to pre-restore state" in st["detail"]
    text = "\n".join(_calls(fx))
    assert "COMPOSE_UP worker" in text or "COMPOSE_START worker" in text
    assert list(fx["work_base"].glob("doktok-recover.*")) == []
    hist = _history(fx)
    assert hist[-1]["event"] == "failure" and hist[-1]["ok"] is False


def test_recover_verify_failure_after_files_swap_rolls_back_both_db_and_files(
    stub_env: dict[str, Any],
) -> None:
    fx = stub_env
    vpath = _validated_json(fx, scope="both")
    fx["env"]["FAIL_HEALTH"] = "1"  # fails after db_touched=1 and files_swapped=1
    proc = _run_recover(fx, vpath)
    assert proc.returncode != 0
    live_pdf = fx["fake_files"] / "t1" / "docs.active" / "live1" / "original.pdf"
    assert live_pdf.read_bytes() == b"live-original-pdf"
    assert not (fx["fake_files"] / "t1" / "docs.active" / "d1" / "original.pdf").exists()
    assert not (fx["status_dir"] / "maintenance.flag").exists()
    st = _restore_json(fx)
    assert st["state"] == "failed" and st["step"] == "rollback"
    assert "rolled back to pre-restore state" in st["detail"]


def test_recover_failed_rollback_leaves_maintenance_on_worker_stopped(
    stub_env: dict[str, Any],
) -> None:
    fx = stub_env
    vpath = _validated_json(fx, scope="database")
    fx["env"]["FAIL_PG_RESTORE_MAIN"] = "1"
    fx["env"]["FAIL_PG_RESTORE_ROLLBACK"] = "1"
    proc = _run_recover(fx, vpath)
    assert proc.returncode != 0
    assert (fx["status_dir"] / "maintenance.flag").exists()
    text = "\n".join(_calls(fx))
    assert "COMPOSE_UP worker" not in text and "COMPOSE_START worker" not in text
    assert not any(ln.startswith("SYSTEMCTL start") for ln in _calls(fx))
    st = _restore_json(fx)
    assert st["state"] == "failed"
    assert "manual intervention required" in st["detail"]
    assert list(fx["work_base"].glob("doktok-recover.*")) == []


def test_recover_recovery_lock_busy_fails_cleanly(stub_env: dict[str, Any]) -> None:
    fx = stub_env
    vpath = _validated_json(fx, scope="database")
    fx["env"]["FAIL_RECOVERY_LOCK"] = "1"
    proc = _run_recover(fx, vpath)
    assert proc.returncode != 0
    st = _restore_json(fx)
    assert st["state"] == "failed"
    text = "\n".join(_calls(fx))
    assert "PG_RESTORE" not in text and "SAFETY_BACKUP" not in text


def test_recover_rejects_tampered_validated_json(stub_env: dict[str, Any]) -> None:
    fx = stub_env
    bad = fx["tmp"] / "bad-validated.json"
    bad.write_text(json.dumps(_valid_point_request(point_id="../escape", confirm=False)))
    proc = _run_recover(fx, bad)
    assert proc.returncode != 0
    assert not (fx["status_dir"] / "maintenance.flag").exists()
    assert not fx["calls_log"].exists()


# ---------------------------------------------------------------------------
# restore-import.sh targeted fixes
# ---------------------------------------------------------------------------


def _run_portable_import(
    fx: dict[str, Any], staged_id: str = "a" * 32, **env_extra: str
) -> subprocess.CompletedProcess[str]:
    staging_base = fx["tmp"] / "staging_host"
    sdir = staging_base / "restores" / staged_id / "extracted"
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "db.dump").write_bytes(b"PGDMP-PORTABLE-STAGED" * 32)
    (staging_base / "restores" / staged_id / ".validated").write_text("ok", encoding="utf-8")
    files_src = sdir / "files"
    (files_src / "t9" / "docs.active" / "d9").mkdir(parents=True, exist_ok=True)
    p_pdf = files_src / "t9" / "docs.active" / "d9" / "original.pdf"
    p_pdf.write_bytes(b"portable-restored-file")

    (fx["req_dir"] / "restore.request").write_text(
        json.dumps({"restore_id": "b" * 32, "staged_id": staged_id}), encoding="utf-8"
    )
    env = dict(
        fx["env"],
        DOKTOK_STAGING_HOST_DIR=str(staging_base),
        TMPDIR=str(fx["work_base"]),
        **env_extra,
    )
    return subprocess.run(
        ["bash", str(IMPORT_SH), staged_id],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_portable_import_uses_backup_local_cleans_old_and_only_restarts_active_timers(
    stub_env: dict[str, Any],
) -> None:
    fx = stub_env
    proc = _run_portable_import(fx)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    text = "\n".join(_calls(fx))
    assert "SAFETY_BACKUP restic backup" in text, "safety snapshot must use backup-local.sh"
    lines = _calls(fx)
    assert any("PG_RESTORE kind=MAIN" in ln for ln in lines)
    assert next(i for i, ln in enumerate(lines) if "SAFETY_BACKUP" in ln) < next(
        i for i, ln in enumerate(lines) if "PG_RESTORE kind=MAIN" in ln
    )
    got_pdf = fx["fake_files"] / "t9" / "docs.active" / "d9" / "original.pdf"
    assert got_pdf.read_bytes() == b"portable-restored-file"
    assert not (fx["fake_files"] / "t1").exists()
    leftovers = [p.name for p in fx["fake_files"].iterdir() if p.name.startswith(".old.")]
    assert leftovers == [], ".old.<tag> must be removed after verified portable restore success"
    assert not (fx["status_dir"] / "maintenance.flag").exists()

    st = _restore_json(fx)
    assert st["state"] == "done" and st["kind"] == "portable" and st["progress"] == 1.0

    starts = [
        ln.split("start", 1)[1].strip() for ln in _calls(fx) if ln.startswith("SYSTEMCTL start")
    ]
    assert set(starts) == {"doktok-local-backup.timer", "doktok-azure-backup.timer"}
    assert list(fx["work_base"].glob("doktok-restore.*")) == []


def test_portable_import_failure_keeps_maintenance_and_old_tree(stub_env: dict[str, Any]) -> None:
    fx = stub_env
    proc = _run_portable_import(fx, DOKTOK_DEPLOY_MODE="compose", FAIL_MIGRATE="1")
    assert proc.returncode != 0
    assert (fx["status_dir"] / "maintenance.flag").exists()
    st = _restore_json(fx)
    assert st["state"] == "failed" and st["kind"] == "portable"
    # Old live tree was not yet swapped (failure happened in DB step before files swap).
    live_pdf = fx["fake_files"] / "t1" / "docs.active" / "live1" / "original.pdf"
    assert live_pdf.read_bytes() == b"live-original-pdf"
