"""Tests for the #1347 active-backup restore drill (restore-drill.sh, units, request consumer).

All docker/azcopy/openssl/zstd calls are PATH stubs; Azure blobs are served by an in-process
localhost HTTP server. No real container, systemd unit or backup is ever touched."""

from __future__ import annotations

import hashlib
import json
import os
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
DRILL = REPO_ROOT / "deploy" / "restore-drill.sh"
SYSTEMD = REPO_ROOT / "deploy" / "systemd"

SAS = "sv=2026-02-06&sr=c&sig=DrillSecret%2B77%3D"  # pragma: allowlist secret
RESTIC_PW = "drill-restic-pw-test"  # pragma: allowlist secret
ARCHIVE_KEY = "drill-archive-key-test"  # pragma: allowlist secret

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


def _exe(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class DrillAzureServer:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.requests: list[str] = []
        for ts, tag in ((TS_OLD, b"PGDMP-AZURE-DRILL-OLD-"), (TS_NEW, b"PGDMP-AZURE-DRILL-NEW-")):
            content = tag * 64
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
        for i in range(5):
            self.blobs[f"objects/t1/docs.active/d{i}/original.pdf"] = f"object-pdf-{i}".encode()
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

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


DOCKER_DRILL_STUB = r"""
import json, os, re, sys

args = sys.argv[1:]
log_file = os.environ["DOCKER_LOG"]

def log(msg):
    clean = re.sub(r"sig=[^&\s]+", "sig=<redacted>", msg)
    with open(log_file, "a", encoding="utf-8") as fh:
        fh.write(clean + "\n")

def handle_psql(sql):
    if "information_schema.tables" in sql:
        sys.stdout.write("\n".join(TABLES_LIST) + "\n")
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
        sys.stdout.write("5\n")
        return 0
    return 0

TABLES_LIST = ["documents", "tags", "document_tags", "chat_threads", "chat_messages",
               "user_document_favorites", "document_activity", "users"]

def handle_exec_cmd(cmd, label, ctr):
    if not cmd:
        return 0
    head = cmd[0]
    if head == "pg_isready":
        if os.environ.get("SIMULATE_DEAD_SCRATCH") == "1":
            sys.stderr.write("Error response from daemon: container is not running\n")
            return 1
        pfile = log_file + ".pgpass"
        pw = open(pfile, encoding="utf-8").read() if os.path.exists(pfile) else ""
        if not pw:
            sys.stderr.write("container exited during postgres init\n")
            return 1
        return 0
    if head == "psql":
        if "-f" in cmd:
            sql = sys.stdin.buffer.read()
            if b"search_path', ''" in sql or b"search_path', 'public, pg_catalog'" not in sql:
                sys.stderr.write("ERROR: search_path replacement missing\n")
                return 97
            pg_db = cmd[cmd.index("-d") + 1] if "-d" in cmd else ""
            log(f"PG_RESTORE_SCRATCH ctr={ctr} db={pg_db} sql_bytes={len(sql)}")
            with open(log_file + ".restores", "a", encoding="utf-8") as fh:
                fh.write(f"{ctr}|{pg_db}|{len(sql)}\n")
            if pg_db == "drill_local" and os.environ.get("FAIL_DRILL_LOCAL_PG") == "1":
                sys.stderr.write("ERROR: drill local psql apply failed\n")
                return 1
            if pg_db == "drill_azure" and os.environ.get("FAIL_DRILL_AZURE_PG") == "1":
                sys.stderr.write("ERROR: drill azure psql apply failed\n")
                return 1
            return 0
        log(f"PSQL_CTR {ctr} {cmd[-1][:40]}")
        return handle_psql(cmd[-1])
    if head == "pg_restore":
        data = sys.stdin.buffer.read()
        if "-f" not in cmd:
            sys.stderr.write("ERROR: expected -f - conversion\n")
            return 96
        log(f"PG_CONVERT ctr={ctr} bytes={len(data)}")
        sys.stdout.buffer.write(
            b"SELECT pg_catalog.set_config('search_path', '', false);\nSELECT 1;\n"
        )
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
        print("fake-backend-cid" if "backend" in tail else "fake-db-cid")
        sys.exit(0)
    if sub == "run":
        j = 0
        vols = []
        while j < len(tail):
            t = tail[j]
            if t in ("--rm", "-T", "-i", "--no-deps"):
                j += 1
            elif t in ("-e", "-v", "--volume"):
                if t in ("-v", "--volume"):
                    vols.append(tail[j + 1])
                j += 2
            else:
                break
        service = tail[j]
        cmd = tail[j + 1:]
        log(f"COMPOSE_RUN service={service} cmd0={cmd[0] if cmd else ''}")
        if service == "backup-runner" and cmd[:2] == ["bash", "-s"]:
            _s = sys.stdin.read()
            mism = 1 if os.environ.get("FAIL_LOCAL_FILES_SAMPLE") == "1" else 0
            sys.stdout.write("LOCAL_SAMPLE_RESULT checked=3 matched=3 "
            f"total_entries=60 mismatch={mism}\n")
            sys.exit(0)
        if service == "backup-runner" and cmd and cmd[0] == "restic":
            repo = cmd[cmd.index("-r") + 1] if "-r" in cmd else ""
            rc = []
            k = 1
            while k < len(cmd):
                if cmd[k] == "-r":
                    k += 2
                    continue
                rc.append(cmd[k])
                k += 1
            log(f"RESTIC repo={repo} sub={' '.join(rc[:2])}")
            if not rc:
                sys.exit(0)
            sub2 = rc[0]
            if sub2 == "snapshots":
                if os.environ.get("FAIL_FILES_LOOKUP") == "1" and "files" in repo:
                    sys.exit(1)
                sys.stdout.write('[{"id": "' + "e" * 64 + '", "time": "2026-12-30T00:00:00Z"}]')
                sys.exit(0)
            if sub2 == "ls":
                sys.stdout.write("/pg-snap.dump\n")
                sys.exit(0)
            if sub2 == "dump":
                sys.stdout.buffer.write(b"PGDMP" + b"LOCAL-RESTIC-DRILL-DUMP-" * 64)
                sys.exit(0)
            if sub2 == "restore":
                target = rc[rc.index("--target") + 1]
                host_root = ""
                for v in vols:
                    parts = v.split(":")
                    if len(parts) >= 2 and parts[1] in ("/restore-target", "/restore-stage"):
                        host_root = parts[0]
                        target = parts[0] + target[len(parts[1]):]
                        break
                if not host_root:
                    sys.stderr.write("unmapped restore target\n")
                    sys.exit(2)
                out = os.path.join(target, "data", "files", "t1", "docs.active", "d0")
                os.makedirs(out, exist_ok=True)
                with open(os.path.join(out, "original.pdf"), "wb") as fh:
                    fh.write(b"object-pdf-0")
                sys.exit(0)
            sys.exit(0)
        sys.exit(0)
    sys.exit(0)

if args and args[0] == "inspect":
    joined = " ".join(args)
    if ".State.Running" in joined:
        print("false" if os.environ.get("SIMULATE_DEAD_SCRATCH") == "1" else "true")
    elif ".Mounts" in joined:
        print(os.environ.get("LIVE_FILES_SRC", ""))
    else:
        print("pgvector/pgvector:pg17")
    sys.exit(0)

if args and args[0] == "logs":
    sys.stderr.write("Error: Database is uninitialized and superuser password is not specified.\n")
    sys.exit(0)

if args and args[0] == "run" and "-d" in args:
    log("DOCKER_RUN_D " + " ".join(args))
    cpass = ""
    for idx, tok in enumerate(args):
        if tok == "-e" and idx + 1 < len(args):
            spec = args[idx + 1]
            if spec == "POSTGRES_PASSWORD":
                cpass = os.environ.get("POSTGRES_PASSWORD", "")
            elif spec.startswith("POSTGRES_PASSWORD="):
                cpass = spec.split("=", 1)[1]
    with open(log_file + ".pgpass", "w", encoding="utf-8") as fh:
        fh.write(cpass)
    print("fake-scratch-cid")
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
    log(f"DOCKER_EXEC ctr={ctr} cmd0={cmd[0] if cmd else ''}")
    sys.exit(handle_exec_cmd(cmd, f"docker:{ctr}", ctr))

log("OTHER_DOCKER " + " ".join(args))
sys.exit(0)
"""


@pytest.fixture
def drill_env(tmp_path: Path) -> dict[str, Any]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tmp_dir = tmp_path / "tmpdir"
    tmp_dir.mkdir()
    backup_root = tmp_path / "backups"
    status_dir = backup_root / "status"
    status_dir.mkdir(parents=True)
    docker_log = tmp_path / "docker.log"

    _exe(bin_dir / "docker", f"#!{sys.executable}\n" + DOCKER_DRILL_STUB)
    _exe(bin_dir / "openssl", "#!/usr/bin/env bash\ncat\n")
    _exe(bin_dir / "zstd", "#!/usr/bin/env bash\ncat\n")

    azcopy = tmp_path / "azcopy"
    _exe(
        azcopy,
        "#!/usr/bin/env bash\n"
        'dest="$3"\n'
        'mkdir -p "$dest/t1/docs.active/d0"\n'
        'printf "object-pdf-0" > "$dest/t1/docs.active/d0/original.pdf"\n'
        "exit 0\n",
    )

    env = {
        "PATH": f"{bin_dir}:{os.path.dirname(sys.executable)}:/usr/bin:/bin:/usr/local/bin",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_dir),
        "DOCKER_LOG": str(docker_log),
        "DOKTOK_BACKUP_DIR": str(backup_root),
        "DOKTOK_RESTIC_PASSWORD": RESTIC_PW,
        "DOKTOK_AZURE_SAS": SAS,
        "DOKTOK_AZURE_ACCOUNT": "acct",
        "DOKTOK_AZURE_CONTAINER": "cont",
        "DOKTOK_ARCHIVE_KEY": ARCHIVE_KEY,
        "DOKTOK_COMPOSE_ENV_FILE": str(tmp_path / ".env"),
        "DOKTOK_DEPLOY_MODE": "compose",
        "AZCOPY_BIN": str(azcopy),
    }
    (tmp_path / ".env").write_text("")
    return {
        "env": env,
        "tmp_dir": tmp_dir,
        "status_dir": status_dir,
        "docker_log": docker_log,
        "bin": bin_dir,
    }


def _run_drill(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(DRILL), *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _drill_json(fx: dict[str, Any]) -> dict[str, Any]:
    res: dict[str, Any] = json.loads((fx["status_dir"] / "drill.json").read_text(encoding="utf-8"))
    return res


def _hist(fx: dict[str, Any]) -> list[dict[str, Any]]:
    p = fx["status_dir"] / "history.jsonl"
    return [json.loads(ln) for ln in p.read_text().splitlines() if ln.strip()] if p.exists() else []


def test_systemd_drill_units_memory_and_request_consumer_contract() -> None:
    svc = (SYSTEMD / "doktok-restore-drill.service").read_text(encoding="utf-8")
    ond = (SYSTEMD / "doktok-restore-drill-ondemand.service").read_text(encoding="utf-8")
    assert "MemoryMax=2G" in svc and "Nice=15" in svc and "IOSchedulingClass=idle" in svc
    assert "ExecStart=/opt/doktok/deploy/restore-drill.sh\n" in svc

    assert "MemoryMax=2G" in ond
    assert "StartLimitIntervalSec=600" in ond and "StartLimitBurst=2" in ond
    assert (
        "ExecStartPre=/usr/bin/python3 /opt/doktok/deploy/consume_drill_request.py "
        "${DOKTOK_BACKUP_DIR}/status/requests/drill.request /run/doktok-drill-current.json"
    ) in ond
    assert (
        "ExecStart=/usr/bin/flock -n /run/doktok-restore-drill.lock "
        "/opt/doktok/deploy/restore-drill.sh --request-json /run/doktok-drill-current.json"
    ) in ond
    assert "/bin/rm -f" not in ond


def test_drill_script_never_mentions_retired_engine() -> None:
    text = DRILL.read_text(encoding="utf-8")
    assert "pgbackrest" not in text.lower()
    assert "--stanza" not in text


def test_drill_all_scope_passes_and_cleans_up(drill_env: dict[str, Any], tmp_path: Path) -> None:
    srv = DrillAzureServer()
    try:
        env = dict(drill_env["env"], DOKTOK_AZURE_BASE_URL=srv.url)
        p = _run_drill(env, "--scope", "all")
        assert p.returncode == 0, p.stdout + p.stderr
        st = _drill_json(drill_env)
        assert st["leg"] == "drill" and st["ok"] is True
        assert st["scope"] == "all"
        assert st["drill_local_ok"] is True and st["drill_azure_ok"] is True
        assert st["checked_tables"] == len(TABLES)
        assert st["files_checked"] > 0
        assert isinstance(st["duration_ms"], int) and st["duration_ms"] >= 0
        assert isinstance(st["size"], str) and st["size"]
        assert SAS not in p.stdout and SAS not in p.stderr and SAS not in st["detail"]
        assert SAS not in drill_env["docker_log"].read_text()

        hist = _hist(drill_env)
        assert hist[-1]["leg"] == "drill" and hist[-1]["event"] == "drill_pass"
        assert hist[-1]["ok"] is True

        log = drill_env["docker_log"].read_text()
        assert "pgbackrest" not in log.lower()
        rm_lines = [ln for ln in log.splitlines() if ln.startswith("DOCKER_RM")]
        assert len(rm_lines) == 1 and "doktok-drill-pg-" in rm_lines[0]
        # Never touch live DB with pg_restore or pg_dump: only scratch ctrs got pg_restore.
        rp = drill_env["docker_log"].with_name("docker.log.restores")
        restores = rp.read_text().splitlines()
        assert len(restores) == 2
        assert all(r.startswith("doktok-drill-pg-") for r in restores)
        # Password passed via env name only (never -e POSTGRES_PASSWORD=... in argv), no host port.
        run_line = next(ln for ln in log.splitlines() if ln.startswith("DOCKER_RUN_D"))
        assert "-e POSTGRES_PASSWORD " in run_line and "POSTGRES_PASSWORD=" not in run_line
        assert " -p " not in run_line and "--publish" not in run_line
        # Scratch work dirs removed.
        assert list(drill_env["tmp_dir"].glob("doktok-drill.*")) == []
    finally:
        srv.close()


def test_drill_local_scope_only_skips_azure(drill_env: dict[str, Any]) -> None:
    srv = DrillAzureServer()
    try:
        env = dict(drill_env["env"], DOKTOK_AZURE_BASE_URL=srv.url)
        p = _run_drill(env, "--scope", "local")
        assert p.returncode == 0, p.stdout + p.stderr
        st = _drill_json(drill_env)
        assert st["ok"] is True and st["scope"] == "local"
        assert st["drill_local_ok"] is True and st["drill_azure_ok"] is None
        assert not srv.requests, "local-only drill must not download Azure manifests/blobs"
        rp = drill_env["docker_log"].with_name("docker.log.restores")
        restores = rp.read_text().splitlines()
        assert len(restores) == 1 and "|drill_local|" in restores[0]
    finally:
        srv.close()


def test_drill_azure_exact_ts_selection_and_local_skipped(drill_env: dict[str, Any]) -> None:
    srv = DrillAzureServer()
    try:
        env = dict(drill_env["env"], DOKTOK_AZURE_BASE_URL=srv.url)
        p = _run_drill(env, "--scope", "azure", "--date", TS_OLD)
        assert p.returncode == 0, p.stdout + p.stderr
        assert f"db/manifest-{TS_OLD}.json" in srv.requests
        assert f"db/manifest-{TS_NEW}.json" not in srv.requests
        st = _drill_json(drill_env)
        assert st["ok"] is True and st["scope"] == "azure"
        assert st["drill_azure_ok"] is True and st["drill_local_ok"] is None
        rp = drill_env["docker_log"].with_name("docker.log.restores")
        restores = rp.read_text().splitlines()
        assert len(restores) == 1 and "|drill_azure|" in restores[0]
    finally:
        srv.close()


@pytest.mark.parametrize(
    "fail_var,leg_failed",
    [
        ("FAIL_DRILL_LOCAL_PG", "local"),
        ("FAIL_DRILL_AZURE_PG", "azure"),
    ],
)
def test_drill_failed_leg_never_sets_overall_ok_true_and_other_leg_still_runs(
    drill_env: dict[str, Any], fail_var: str, leg_failed: str
) -> None:
    srv = DrillAzureServer()
    try:
        env = dict(drill_env["env"], DOKTOK_AZURE_BASE_URL=srv.url)
        env[fail_var] = "1"
        p = _run_drill(env, "--scope", "all")
        assert p.returncode != 0
        st = _drill_json(drill_env)
        assert st["ok"] is False
        if leg_failed == "local":
            assert st["drill_local_ok"] is False and st["drill_azure_ok"] is True
            assert f"db/pg-{TS_NEW}.pgdump.zst.enc" in srv.requests
        else:
            assert st["drill_local_ok"] is True and st["drill_azure_ok"] is False
        hist = _hist(drill_env)
        assert hist[-1]["event"] == "drill_fail" and hist[-1]["ok"] is False
        assert not any(h.get("event") == "drill_pass" for h in hist[-2:])
        log = drill_env["docker_log"].read_text()
        rm_lines = [ln for ln in log.splitlines() if ln.startswith("DOCKER_RM")]
        assert len(rm_lines) == 1 and "doktok-drill-pg-" in rm_lines[0]
        assert list(drill_env["tmp_dir"].glob("doktok-drill.*")) == []
    finally:
        srv.close()


def test_drill_azure_table_count_mismatch_fails_azure_leg(drill_env: dict[str, Any]) -> None:
    srv = DrillAzureServer()
    try:
        env = dict(drill_env["env"], DOKTOK_AZURE_BASE_URL=srv.url, FAIL_AZURE_COUNTS="1")
        p = _run_drill(env, "--scope", "azure")
        assert p.returncode != 0
        st = _drill_json(drill_env)
        assert st["ok"] is False and st["drill_azure_ok"] is False
        assert "table_counts" in st["detail"]
    finally:
        srv.close()


def test_drill_local_files_sample_mismatch_fails_local_leg(drill_env: dict[str, Any]) -> None:
    env = dict(drill_env["env"], FAIL_LOCAL_FILES_SAMPLE="1")
    p = _run_drill(env, "--scope", "local")
    assert p.returncode != 0
    st = _drill_json(drill_env)
    assert st["ok"] is False and st["drill_local_ok"] is False


def test_drill_with_files_full_scratch_restore(drill_env: dict[str, Any]) -> None:
    env = dict(drill_env["env"])
    # Only test --with-files with azure too using server; keep to azure --with-files here.
    srv = DrillAzureServer()
    try:
        env["DOKTOK_AZURE_BASE_URL"] = srv.url
        p = _run_drill(env, "--scope", "all", "--with-files")
        assert p.returncode == 0, p.stdout + p.stderr
        st = _drill_json(drill_env)
        assert st["ok"] is True and st["files_checked"] > 0
        assert list(drill_env["tmp_dir"].glob("doktok-drill.*")) == []
    finally:
        srv.close()


def test_drill_request_json_scope_and_injection_safety(
    drill_env: dict[str, Any], tmp_path: Path
) -> None:
    srv = DrillAzureServer()
    try:
        env = dict(drill_env["env"], DOKTOK_AZURE_BASE_URL=srv.url)
        req_json = tmp_path / "drill-current.json"
        req_json.write_text(json.dumps({"scope": "azure"}), encoding="utf-8")
        p = _run_drill(env, "--request-json", str(req_json))
        assert p.returncode == 0, p.stdout + p.stderr
        st = _drill_json(drill_env)
        assert st["scope"] == "azure" and st["drill_azure_ok"] is True
        assert st["drill_local_ok"] is None

        req_json.write_text(json.dumps({"scope": "evil; touch /tmp/pwned"}), encoding="utf-8")
        p2 = _run_drill(env, "--request-json", str(req_json))
        assert p2.returncode == 0, p2.stdout + p2.stderr
        assert _drill_json(drill_env)["scope"] == "all"
        assert not Path("/tmp/pwned").exists()
    finally:
        srv.close()


def test_drill_maintenance_flag_skips_without_touching_scratch_or_docker(
    drill_env: dict[str, Any],
) -> None:
    (drill_env["status_dir"] / "maintenance.flag").write_text("2026-12-30T00:00:00Z\n")
    p = _run_drill(drill_env["env"])
    assert p.returncode != 0
    st = _drill_json(drill_env)
    assert st["ok"] is False and "maintenance active" in st["detail"]
    dlog = drill_env["docker_log"]
    assert not dlog.exists() or dlog.read_text() == ""
    assert list(drill_env["tmp_dir"].glob("doktok-drill.*")) == []


def test_drill_consumer_to_script_end_to_end(drill_env: dict[str, Any]) -> None:
    consumer = REPO_ROOT / "deploy" / "consume_drill_request.py"
    req_dir = drill_env["status_dir"] / "requests"
    req_dir.mkdir(parents=True)
    req_file = req_dir / "drill.request"
    req_file.write_text(json.dumps({"scope": "local", "actor": "tenant-a"}), encoding="utf-8")
    dest = drill_env["tmp_dir"].parent / "drill-current.json"
    c = subprocess.run(
        [sys.executable, str(consumer), str(req_file), str(dest)],
        env=drill_env["env"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert c.returncode == 0 and not req_file.exists()
    p = _run_drill(drill_env["env"], "--request-json", str(dest))
    assert p.returncode == 0, p.stdout + p.stderr
    assert _drill_json(drill_env)["scope"] == "local"


def test_drill_scratch_postgres_receives_password_and_starts(drill_env: dict[str, Any]) -> None:
    """Regression (#1373): name-only -e POSTGRES_PASSWORD must forward DRILL_PG_PASS via exported
    POSTGRES_PASSWORD env, never blank. Stub models real Postgres entrypoint (blank password exits
    container so pg_isready fails)."""
    env = dict(drill_env["env"], DOKTOK_DRILL_PG_WAIT_SLEEP="0.05")
    p = _run_drill(env, "--scope", "local")
    assert p.returncode == 0, p.stderr[-1500:] + "\n" + _drill_json(drill_env)["detail"]
    assert _drill_json(drill_env)["ok"] is True
    log = drill_env["docker_log"].read_text(encoding="utf-8")
    run_line = next(ln for ln in log.splitlines() if ln.startswith("DOCKER_RUN_D"))
    assert "-e POSTGRES_PASSWORD " in run_line and "POSTGRES_PASSWORD=" not in run_line
    assert Path(str(drill_env["docker_log"]) + ".pgpass").read_text(encoding="utf-8") != ""


def test_drill_scratch_exited_container_fails_fast_with_specific_reason(
    drill_env: dict[str, Any],
) -> None:
    """Regression (#1373): dead scratch container must not spin pg_isready for all 60 attempts,
    and drill.json detail must carry the specific reason."""
    env = dict(
        drill_env["env"],
        SIMULATE_DEAD_SCRATCH="1",
        DOKTOK_DRILL_PG_WAIT_SLEEP="0.05",
    )
    p = _run_drill(env, "--scope", "local")
    assert p.returncode != 0
    st = _drill_json(drill_env)
    assert st["ok"] is False
    assert "exited before ready" in st["detail"], st["detail"]
    log = drill_env["docker_log"].read_text(encoding="utf-8")
    ready_attempts = sum(1 for ln in log.splitlines() if "cmd0=pg_isready" in ln)
    assert ready_attempts < 10, f"pg_isready attempted {ready_attempts} times on a dead container"
