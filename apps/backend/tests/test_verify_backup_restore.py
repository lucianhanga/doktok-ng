"""Isolated tests for verify-backup-restore.sh (mock docker/azcopy + mock Azure HTTP)."""

from __future__ import annotations

import hashlib
import json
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
SCRIPT = REPO_ROOT / "deploy" / "verify-backup-restore.sh"
SAS = "sv=2026-02-06&sr=c&sig=VerifySig%2B123%3D"  # pragma: allowlist secret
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


def _exe(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class Server:
    def __init__(self, archive: bytes) -> None:
        self.blobs = {
            "db/pg-2026-12-30T033000Z.pgdump.zst.enc": archive,
            "objects/t1/docs.active/d1/original.pdf": b"pdf-bytes-for-verify",
        }
        manifest = {
            "pg_archive_blob": "db/pg-2026-12-30T033000Z.pgdump.zst.enc",
            "pg_archive_bytes": len(archive),
            "pg_archive_sha256": hashlib.sha256(archive).hexdigest(),
            "table_counts": dict.fromkeys(TABLES, 100),
        }
        self.blobs["db/manifest-2026-12-30T033000Z.json"] = json.dumps(manifest).encode()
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
                        f"<Blob><Name>{n}</Name><Properties><Content-Length>{len(d)}</Content-Length></Properties></Blob>"
                        for n, d in sorted(outer.blobs.items())
                        if n.startswith(pref)
                    )
                    body = (
                        f"<?xml version='1.0'?><EnumerationResults><Blobs>{items}</Blobs>"
                        "<NextMarker></NextMarker></EnumerationResults>"
                    ).encode()
                else:
                    name = u.path.lstrip("/")
                    body = outer.blobs.get(name, b"")
                self.send_response(200 if body or qs.get("comp") == ["list"] else 404)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def verify_env(tmp_path: Path) -> dict[str, Any]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tmp_dir = tmp_path / "tmpdir"
    tmp_dir.mkdir()
    log = tmp_path / "docker.log"
    live_files = tmp_path / "live-files"
    pdf_rel = "t1/docs.active/d1/original.pdf"
    (live_files / pdf_rel).parent.mkdir(parents=True)
    (live_files / pdf_rel).write_bytes(b"pdf-bytes-for-verify")

    # openssl & zstd passthrough for DB pipeline
    _exe(bin_dir / "openssl", "#!/usr/bin/env bash\ncat\n")
    _exe(bin_dir / "zstd", "#!/usr/bin/env bash\ncat\n")

    docker_py = f"""#!{sys.executable}
import os, re, sys

args = sys.argv[1:]
log = {str(log)!r}
with open(log, "a") as fh:
    fh.write("DOCKER " + " ".join(a if "sig=" not in a else "<URL>" for a in args) + "\\n")

if args and args[0] == "inspect":
    joined = " ".join(args)
    if ".Config.Image" in joined:
        print("pgvector/pgvector:pg17")
    else:
        print({str(live_files)!r})
    sys.exit(0)

if args and args[0] == "run" and "-d" in args:
    print("fake-scratch-container-id")
    sys.exit(0)
if args and args[0] == "rm":
    sys.exit(0)
if args and args[0] == "exec":
    rest = args[1:]
    while rest and rest[0].startswith("-"):
        rest = rest[1:]
    ctr = rest[0]
    cmd = rest[1:]
    assert ctr != "doktok-prod-db" or cmd[0] != "pg_restore", "no pg_restore into prod"
    if cmd and cmd[0] == "pg_isready":
        sys.exit(0)
    if cmd and cmd[0] == "pg_restore":
        sys.stdin.buffer.read()
        assert "-f" in cmd, cmd
        sys.stdout.buffer.write(b"SELECT pg_catalog.set_config('search_path', '', false);\\n")
        sys.stdout.buffer.write(b"SELECT 1;\\n")
        sys.exit(0)
    if cmd and cmd[0] == "psql":
        if "-f" in cmd:
            applied = sys.stdin.buffer.read()
            assert b"search_path', 'public, pg_catalog'" in applied
            assert b"search_path', ''" not in applied
            if os.environ.get("FAIL_PG_RESTORE") == "1":
                sys.stderr.write("ERROR: boom psql apply")
                sys.exit(1)
            sys.exit(0)
        sql = cmd[-1]
        if "pg_extension" in sql:
            print("vector\\npg_trgm\\nunaccent")
            sys.exit(0)
        if "information_schema.tables" in sql:
            print("\\n".join({TABLES!r}))
            sys.exit(0)
        if "UNION ALL" in sql or "count(*)" in sql:
            names = re.findall(r"SELECT '([^']+)'", sql)
            print("\\n".join(f"{{n}}|100" for n in names))
            sys.exit(0)
        sys.exit(0)
    sys.exit(0)

if args and args[0] == "compose":
    rest = args[1:]
    i = 0
    while i < len(rest):
        if rest[i] in ("-f", "--env-file"):
            i += 2
        else:
            break
    sub = rest[i]
    tail = rest[i + 1:]
    if sub == "ps":
        print("backend-cid")
        sys.exit(0)
    if sub == "exec":
        # exec -T db psql ...
        j = 0
        while j < len(tail) and tail[j].startswith("-"):
            j += 1
        svc = tail[j]
        cmd = tail[j + 1:]
        if cmd and cmd[0] == "pg_dump":
            sys.stdout.buffer.write(b"LIVE-PG-DUMP-BYTES")
            sys.exit(0)
        if cmd and cmd[0] == "psql":
            sql = cmd[-1]
            if "information_schema.tables" in sql:
                print("\\n".join({TABLES!r}))
            elif "UNION ALL" in sql or "count(*)" in sql:
                names = re.findall(r"SELECT '([^']+)'", sql)
                print("\\n".join(f"{{n}}|100" for n in names))
            sys.exit(0)
    if sub == "run":
        j = 0
        while j < len(tail):
            if tail[j] in ("--rm", "-T", "-i"):
                j += 1
            elif tail[j] == "-e":
                j += 2
            else:
                break
        # service then restic ...
        cmd = tail[j + 1:]
        if cmd and cmd[0] == "restic":
            if "ls" in cmd:
                print("/pg-2026-12-30-001000.dump")
                sys.exit(0)
            if "dump" in cmd:
                sys.stdout.buffer.write(b"LOCAL-DUMP-BYTES")
                sys.exit(0)
        sys.exit(0)
sys.exit(1)
"""
    _exe(bin_dir / "docker", docker_py)

    azcopy = tmp_path / "azcopy"
    _exe(
        azcopy,
        "#!/usr/bin/env bash\n"
        "# last two args before flags: src dest\n"
        'src="$2"; dest="$3"\n'
        'mkdir -p "$dest/t1/docs.active/d1"\n'
        'printf "pdf-bytes-for-verify" > "$dest/t1/docs.active/d1/original.pdf"\n'
        "exit 0\n",
    )

    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_dir),
        "DOKTOK_RESTIC_PASSWORD": "verify-restic-pw",  # pragma: allowlist secret
        "DOKTOK_AZURE_SAS": SAS,
        "DOKTOK_AZURE_ACCOUNT": "acct",
        "DOKTOK_AZURE_CONTAINER": "cont",
        "DOKTOK_ARCHIVE_KEY": "verify-archive-key",  # pragma: allowlist secret
        "DOKTOK_COMPOSE_ENV_FILE": str(tmp_path / ".env"),
        "AZCOPY_BIN": str(azcopy),
    }
    (tmp_path / ".env").write_text("")
    return {"env": env, "log": log, "tmp_dir": tmp_dir}


def test_verify_backup_restore_success_cleans_up_everything(verify_env: dict[str, Any]) -> None:
    # Archive payload arbitrary here because fake openssl/zstd are byte pass-throughs.
    srv = Server(b"AZURE-ENCRYPTED-BYTES")
    try:
        env = dict(verify_env["env"], DOKTOK_AZURE_BASE_URL=srv.url)
        p = subprocess.run(
            ["bash", str(SCRIPT), "--with-files", "--strict-counts"],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert p.returncode == 0, p.stdout + p.stderr
        assert "ISOLATED BACKUP VERIFICATION PASSED" in p.stdout
        assert SAS not in p.stdout and SAS not in p.stderr
        log = verify_env["log"].read_text()
        # scratch container created and forcibly removed by trap
        assert "run -d --name doktok-verify-pg-" in log
        rm_lines = [ln for ln in log.splitlines() if "DOCKER rm -f" in ln]
        assert len(rm_lines) == 1 and "doktok-verify-pg-" in rm_lines[0]
        assert "doktok-prod-db" not in rm_lines[0]
        # both target DBs restored inside scratch container only
        pg_restore_lines = [
            ln for ln in log.splitlines() if "pg_restore" in ln and "DOCKER exec" in ln
        ]
        assert pg_restore_lines and all("doktok-verify-pg-" in ln for ln in pg_restore_lines)
        # no leftover scratch work dirs
        assert list(verify_env["tmp_dir"].glob("doktok-verify.*")) == []
    finally:
        srv.close()


def test_verify_backup_restore_cleans_up_on_failure(verify_env: dict[str, Any]) -> None:
    srv = Server(b"AZURE-ENCRYPTED-BYTES")
    try:
        env = dict(
            verify_env["env"],
            DOKTOK_AZURE_BASE_URL=srv.url,
            FAIL_PG_RESTORE="1",
        )
        p = subprocess.run(
            ["bash", str(SCRIPT)],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert p.returncode != 0
        log = verify_env["log"].read_text()
        rm_lines = [ln for ln in log.splitlines() if "DOCKER rm -f" in ln]
        assert len(rm_lines) == 1 and "doktok-verify-pg-" in rm_lines[0]
        assert list(verify_env["tmp_dir"].glob("doktok-verify.*")) == []
    finally:
        srv.close()
