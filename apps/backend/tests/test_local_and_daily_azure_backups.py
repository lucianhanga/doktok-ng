"""Orchestration tests for backup-local.sh, azure-daily-backup.sh, and azure_db_manifest.py."""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import sys
import threading
import urllib.parse
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
LOCAL_SCRIPT = REPO_ROOT / "deploy" / "backup-local.sh"
DAILY_SCRIPT = REPO_ROOT / "deploy" / "azure-daily-backup.sh"

SAS = "sv=2026-02-06&sr=c&sig=SecretSig%2BValue%3D"  # pragma: allowlist secret
RESTIC_PW = "restic-test-password-987"  # pragma: allowlist secret
ARCHIVE_KEY = "archive-secret-key-xyz"  # pragma: allowlist secret

ALL_TABLES = [
    "documents",
    "tags",
    "document_tags",
    "chat_threads",
    "chat_messages",
    "user_document_favorites",
    "document_activity",
    "users",
]


def _write_exe(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def sandbox(tmp_path: Path) -> dict[str, Any]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log_file = tmp_path / "calls.log"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "DOKTOK_BACKUP_DIR": str(tmp_path / "backups"),
        "DOKTOK_BACKUP_LOCK_FILE": str(tmp_path / "backup.lock"),
        "DOKTOK_RESTIC_PASSWORD": RESTIC_PW,
        "DOKTOK_ARCHIVE_KEY": ARCHIVE_KEY,
        "DOKTOK_AZURE_ACCOUNT": "doktokng",
        "DOKTOK_AZURE_CONTAINER": "doktok-backups",
        "DOKTOK_AZURE_SAS": SAS,
        "DOKTOK_COMPOSE_ENV_FILE": str(tmp_path / ".env"),
        "CALLS_LOG": str(log_file),
        "MOCK_DOCKER_FILES_SOURCE": str(tmp_path / "files"),
        "MOCK_DOCS_ACTIVE_DIRS": "/data/files/t1/docs.active\n/data/files/t2/docs.active",
    }
    (tmp_path / ".env").write_text("", encoding="utf-8")
    kit_env = tmp_path / "kit-dotenv.env"
    kit_env.write_text(
        "DOKTOK_SECRETS_KEY='kit-secret-key-ABC123'\nAPP_PORT=8000\n",  # pragma: allowlist secret
        encoding="utf-8",
    )
    kit_backup_env = tmp_path / "kit-backup.env"
    kit_pw_line = "DOKTOK_RESTIC_PASSWORD=kit-backup-pw-xyz\n"  # pragma: allowlist secret
    kit_backup_env.write_text(kit_pw_line + "DOKTOK_AZURE_ACCOUNT=doktokng\n", encoding="utf-8")
    env["DOKTOK_KIT_ENV_FILE"] = str(kit_env)
    env["DOKTOK_KIT_BACKUP_ENV_FILE"] = str(kit_backup_env)
    env["DOKTOK_DOTENV_FILE"] = str(kit_env)
    # Point default index Azure queries at a closed local port so unit tests never hit real Azure;
    # daily Azure tests override DOKTOK_AZURE_BASE_URL with their local BlobSink base_url.
    env["DOKTOK_AZURE_BASE_URL"] = "http://127.0.0.1:1"
    files_src = Path(env["MOCK_DOCKER_FILES_SOURCE"])
    for tenant in ("t1", "t2"):
        docs = files_src / tenant / "docs.active" / "doc1"
        docs.mkdir(parents=True)
        (docs / "original.pdf").write_bytes(b"%PDF-" + tenant.encode())
        thumb = docs / "thumbnails"
        thumb.mkdir()
        (thumb / "t.jpg").write_bytes(b"thumb")

    docker_py = f"""#!{sys.executable}
import os, re, sys

args = sys.argv[1:]
log_path = os.environ["CALLS_LOG"]
with open(log_path, "a", encoding="utf-8") as fh:
    fh.write("DOCKER " + " ".join(a if "sig=" not in a else "<URL-WITH-SAS>" for a in args) + "\\n")

if args and args[0] == "inspect":
    print(os.environ["MOCK_DOCKER_FILES_SOURCE"])
    sys.exit(0)

# compose: strip -f / --env-file pairs
rest = args[1:] if args and args[0] == "compose" else args
i = 0
while i < len(rest):
    if rest[i] in ("-f", "--env-file"):
        i += 2
        continue
    i += 1
    break
else:
    sys.exit(1)
# recompute properly
i = 0
while i < len(rest):
    if rest[i] in ("-f", "--env-file"):
        i += 2
    else:
        break
sub = rest[i:]
rest = rest[i + 1:]
if sub and sub[0] == "ps":
    print("fake-backend-cid")
    sys.exit(0)
if sub and sub[0] == "exec":
    j = 0
    while j < len(rest) and rest[j].startswith("-"):
        if rest[j] == "-u":
            j += 2
        else:
            j += 1
    service = rest[j]
    cmd = rest[j + 1:]
    assert service == "db", service
    if cmd and cmd[0] == "pg_dump":
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write("PG_DUMP " + " ".join(cmd) + "\\n")
        active_p = os.path.join(os.environ["DOKTOK_BACKUP_DIR"], "status", "active-backup.json")
        if os.path.exists(active_p):
            import json as _json
            leg = _json.loads(open(active_p).read()).get("leg", "?")
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write("ACTIVE_BACKUP_SEEN " + str(leg) + "\\n")
        if os.environ.get("FAIL_PG_DUMP") == "1":
            sys.stdout.buffer.write(b"partial-dump")
            sys.exit(1)
        sys.stdout.buffer.write(b"PGDUMP-CUSTOM-CONTENT" * int(os.environ.get("DUMP_KB", "64")))
        sys.exit(0)
    if cmd and cmd[0] == "psql":
        sql = cmd[-1]
        if "information_schema.tables" in sql:
            tables = os.environ.get("MOCK_TABLES", ",".join({ALL_TABLES!r})).split(",")
            print("\\n".join(t for t in tables if t))
            sys.exit(0)
        if "max(version)" in sql:
            print("0077_user_document_favorites")
            sys.exit(0)
        if "UNION ALL" in sql or "count(*)" in sql:
            names = re.findall(r"SELECT '([^']+)'", sql)
            print("\\n".join(f"{{n}}|{{len(n)}}" for n in names))
            sys.exit(0)
        sys.exit(0)
    sys.exit(1)

if sub and sub[0] == "run":
    j = 0
    while j < len(rest):
        a = rest[j]
        if a in ("--rm", "-T", "-i"):
            j += 1
        elif a == "-e":
            j += 2
        else:
            break
    service = rest[j]
    cmd = rest[j + 1:]
    assert service == "backup-runner", service
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write("RUN " + " ".join(cmd) + " pw_env=" + str("RESTIC_PASSWORD" in os.environ) + "\\n")
    if cmd and cmd[0] == "bash":
        print(os.environ.get("MOCK_DOCS_ACTIVE_DIRS", "/data/files/t1/docs.active"))
        sys.exit(0)
    if cmd and "restic" in cmd:
        ridx = cmd.index("restic")
        rargs = cmd[ridx + 1:]
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write("RESTIC " + " ".join(rargs) + "\\n")
        if "cat" in rargs:
            sys.exit(1 if os.environ.get("FAIL_CAT_CONFIG") == "1" else 0)
        if "init" in rargs:
            print("repository initialized")
            sys.exit(0)
        if "backup" in rargs:
            if "--stdin" in rargs:
                data = sys.stdin.buffer.read()
                with open(log_path, "a", encoding="utf-8") as fh:
                    fh.write(f"RESTIC_STDIN_BYTES {{len(data)}}\\n")
            if os.environ.get("FAIL_RESTIC") == "1":
                print("restic exploded", file=sys.stderr)
                sys.exit(2)
            print("processed 10 files, 12.5 MiB in 0s")
            print("snapshot cafebabe123456 saved")
            sys.exit(0)
        if "forget" in rargs:
            if os.environ.get("FAIL_FORGET") == "1":
                sys.exit(1)
            sys.exit(0)
        if "snapshots" in rargs:
            import json as _json
            print(_json.dumps([{{
                "id": "cafebabe1234567890abcdef1234567890abcd",  # pragma: allowlist secret
                "short_id": "cafebabe",
                "time": "2026-12-30T12:00:00Z",
                "summary": {{"total_bytes_processed": 2048}},
            }}]))
            sys.exit(0)
        sys.exit(0)
    sys.exit(0)
sys.exit(1)
"""
    _write_exe(bin_dir / "docker", docker_py)

    # flock shim so macOS exercises real lock behavior when a lock holder exists
    _write_exe(
        bin_dir / "flock",
        f"#!{sys.executable}\n"
        "import fcntl, sys\n"
        "args = sys.argv[1:]\n"
        "fd = int(args[-1])\n"
        "fcntl.flock(fd, fcntl.LOCK_EX | (fcntl.LOCK_NB if '-n' in args else 0))\n",
    )

    # zstd passthrough fake (still pipes bytes); records argv
    _write_exe(
        bin_dir / "zstd",
        '#!/usr/bin/env bash\nprintf "ZSTD %s\\n" "$*" >> "$CALLS_LOG"\nexec cat\n',
    )
    # openssl fake verifies env: pass syntax and never sees key in argv; streams data
    _write_exe(
        bin_dir / "openssl",
        "#!/usr/bin/env bash\n"
        'printf "OPENSSL %s env_key=%s\\n" "$*" "${ARCHIVE_PASS:+set}" >> "$CALLS_LOG"\n'
        'if [ "${FAIL_OPENSSL:-0}" = "1" ]; then exit 3; fi\n'
        "exec cat\n",
    )

    # AzCopy fake: can fail and deliberately echo SAS in its error output (must be sanitized)
    azcopy_bin = tmp_path / "azcopy-fake"
    _write_exe(
        azcopy_bin,
        "#!/usr/bin/env bash\n"
        'safe_args=""\n'
        'for a in "$@"; do case "$a" in *\\?*) a="${a%%\\?*}" ;; esac\n'
        '    safe_args="$safe_args $a"\n'
        "done\n"
        'printf "AZCOPY %s\\n" "$safe_args" >> "$CALLS_LOG"\n'
        'if [ "${FAIL_AZCOPY:-0}" = "1" ]; then\n'
        '    printf "upload failed for url https://x/y?%s\\n" "$DOKTOK_AZURE_SAS" >&2\n'
        "    exit 4\n"
        "fi\n"
        'printf "Job done: Number of File Transfers Completed: 3\\n"\n'
        "exit 0\n",
    )
    env["AZCOPY_BIN"] = str(azcopy_bin)
    return {"tmp": tmp_path, "env": env, "bin": bin_dir, "log": log_file, "azcopy": azcopy_bin}


def _run_script(
    script: Path, env: dict[str, str], timeout: int = 60
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(script)],
        cwd=REPO_ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def _status(env: dict[str, str], name: str) -> dict[str, Any]:
    p = Path(env["DOKTOK_BACKUP_DIR"]) / "status" / f"{name}.json"
    return dict(json.loads(p.read_text(encoding="utf-8")))


def test_backup_local_success_writes_compatible_sentinels_and_retention(
    sandbox: dict[str, Any],
) -> None:
    proc = _run_script(LOCAL_SCRIPT, sandbox["env"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    log = sandbox["log"].read_text()
    assert "--format=custom" in log and "--compress=0" in log
    assert "pg-restic" in log
    assert "--stdin" in log and "--stdin-filename pg-" in log and "--tag pg-dump" in log
    # Thumbnails are INCLUDED in the local restic snapshot (only excluded from Azure sync).
    assert "--exclude=thumbnails" not in log and "--exclude thumbnails" not in log
    assert "--exclude=.DS_Store" in log
    assert "--keep-last 12" in log and "--keep-daily 7" in log and "--keep-weekly 4" in log
    assert "RESTIC_STDIN_BYTES" in log
    # password travels via env only, never in restic argv
    assert RESTIC_PW not in log

    pg = _status(sandbox["env"], "pg")
    files = _status(sandbox["env"], "files")
    pg_base = _status(sandbox["env"], "pg_base")
    assert pg["ok"] is True and pg["base_backup_ok"] is True and pg["base_backup_at"]
    assert pg["backup_id"] == "cafebabe123456"
    assert pg["source"] == "local-restic"
    assert isinstance(pg["duration_ms"], int) and pg["duration_ms"] >= 0
    assert pg["migration_head"] == "0077_user_document_favorites"
    assert isinstance(pg["secrets_key_fingerprint"], str)
    assert len(pg["secrets_key_fingerprint"]) == 64
    assert "kit-secret-key-ABC123" not in sandbox["log"].read_text()

    assert files["ok"] is True and files["backup_id"] == "cafebabe123456"
    assert isinstance(files["duration_ms"], int) and files["duration_ms"] >= 0
    assert "thumbnails included" in files["detail"]
    assert pg_base["ok"] is True
    # active-backup.json existed while the backup held the lock and was removed on exit.
    assert "ACTIVE_BACKUP_SEEN local" in log
    active_p = Path(sandbox["env"]["DOKTOK_BACKUP_DIR"]) / "status" / "active-backup.json"
    assert not active_p.exists()
    hist = (Path(sandbox["env"]["DOKTOK_BACKUP_DIR"]) / "status" / "history.jsonl").read_text()
    assert '"leg":"pg"' in hist and '"leg":"files"' in hist
    idx_path = Path(sandbox["env"]["DOKTOK_BACKUP_DIR"]) / "status" / "restore-points.json"
    assert idx_path.exists()
    assert stat.S_IMODE(idx_path.stat().st_mode) == 0o644
    idx = json.loads(idx_path.read_text())
    expected_id = "cafebabe1234567890abcdef1234567890abcd"  # pragma: allowlist secret
    assert idx["local"][0]["id"] == expected_id


def test_backup_local_pg_dump_failure_marks_pg_failed_even_if_restic_exits_0(
    sandbox: dict[str, Any],
) -> None:
    env = dict(sandbox["env"], FAIL_PG_DUMP="1")
    proc = _run_script(LOCAL_SCRIPT, env)
    assert proc.returncode != 0
    assert RESTIC_PW not in proc.stdout and RESTIC_PW not in proc.stderr
    pg = _status(env, "pg")
    assert pg["ok"] is False and pg["base_backup_ok"] is False
    assert _status(env, "pg_base")["ok"] is False
    log = sandbox["log"].read_text()
    # forget for pg-restic must NOT run after failed dump (files forget is ok if files leg ran)
    assert "pg-restic" in log
    pg_forget_lines = [ln for ln in log.splitlines() if "forget" in ln and "pg-restic" in ln]
    assert pg_forget_lines == []


def test_backup_local_restic_failure_marks_both_failed_and_no_forget(
    sandbox: dict[str, Any],
) -> None:
    env = dict(sandbox["env"], FAIL_RESTIC="1")
    proc = _run_script(LOCAL_SCRIPT, env)
    assert proc.returncode != 0
    assert _status(env, "pg")["ok"] is False
    assert _status(env, "files")["ok"] is False
    assert _status(env, "pg_base")["ok"] is False
    assert not [ln for ln in sandbox["log"].read_text().splitlines() if "RESTIC forget" in ln]


class BlobSink:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.staged: dict[tuple[str, str], bytes] = {}
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: object) -> None:
                pass

            def _send(self, code: int, body: bytes = b"") -> None:
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def do_PUT(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                u = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(u.query)
                assert (
                    f"sig={urllib.parse.quote('SecretSig+Value=', safe='')}" in u.query
                    or "sig=SecretSig%2BValue%3D" in u.query
                )
                name = u.path.lstrip("/")
                if qs.get("comp") == ["block"]:
                    outer.staged[(name, qs["blockid"][0])] = body
                    self._send(201)
                    return
                if qs.get("comp") == ["blocklist"]:
                    root = ET.fromstring(body)
                    data = bytearray()
                    for el in root.iter():
                        if el.tag.endswith("Latest") and el.text:
                            data.extend(outer.staged[(name, el.text)])
                    outer.blobs[name] = bytes(data)
                    self._send(201)
                    return
                outer.blobs[name] = body
                self._send(201)

            def do_GET(self) -> None:
                u = urllib.parse.urlsplit(u := self.path)
                name = urllib.parse.urlsplit(u.path).path.lstrip("/")
                if name in outer.blobs:
                    self._send(200, outer.blobs[name])
                else:
                    self._send(404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def test_azure_daily_success_streams_encrypted_archive_and_syncs_objects(
    sandbox: dict[str, Any],
) -> None:
    sink = BlobSink()
    try:
        env = dict(
            sandbox["env"],
            DOKTOK_AZURE_BASE_URL=sink.base_url,
            DOKTOK_FILES_SOURCE=str(Path(sandbox["env"]["MOCK_DOCKER_FILES_SOURCE"])),
        )
        proc = _run_script(DAILY_SCRIPT, env)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        assert SAS not in proc.stdout and SAS not in proc.stderr
        assert ARCHIVE_KEY not in proc.stdout and ARCHIVE_KEY not in proc.stderr
        assert ARCHIVE_KEY not in sandbox["log"].read_text()

        off = _status(env, "offsite")
        assert (
            off["ok"] is True
            and off.get("files_sync_ok") is True
            and off.get("db_archive_ok") is True
        )
        assert "kit ok" in off["detail"]
        assert off["files_sync_at"] and off["db_archive_at"]
        assert off["files_synced_bytes"] > 0
        assert off["archive_key_configured"] is True and off["restic_key_configured"] is True
        assert off["versioning_enabled"] is True
        assert off["archive_blob"] and off["manifest_blob"]
        assert off["db_archive_bytes"] > 0
        assert len(off["secrets_key_fingerprint"]) == 64
        assert not (Path(env["DOKTOK_BACKUP_DIR"]) / "status" / "active-backup.json").exists()
        assert "ACTIVE_BACKUP_SEEN azure" in sandbox["log"].read_text()

        manifests = [n for n in sink.blobs if n.startswith("db/manifest-")]
        assert len(manifests) == 1
        manifest = json.loads(sink.blobs[manifests[0]])
        assert manifest["secrets_key_fingerprint"] == off["secrets_key_fingerprint"]
        assert off["archive_blob"] == manifest["pg_archive_blob"]
        assert off["manifest_blob"] == manifests[0]
        assert off["db_archive_bytes"] == manifest["pg_archive_bytes"]

        # Recovery Kit was uploaded encrypted and never staged unencrypted on disk.
        kit_blob = off["recovery_kit_blob"]
        assert off["recovery_kit_ok"] is True
        assert kit_blob.startswith("kit/kit-") and kit_blob.endswith(".tar.gz.enc")
        assert kit_blob in sink.blobs
        import io
        import tarfile

        # openssl/zstd fakes are passthrough cat in the sandbox -> kit bytes are the raw tar stream.
        with tarfile.open(fileobj=io.BytesIO(sink.blobs[kit_blob]), mode="r:") as tf:
            members: dict[str, bytes] = {}
            for m in tf.getmembers():
                if m.isfile():
                    ef = tf.extractfile(m)
                    assert ef is not None
                    members[m.name] = ef.read()
        assert set(members) == {"env/doktok.env", "env/backup.env"}
        assert members["env/doktok.env"] == Path(env["DOKTOK_KIT_ENV_FILE"]).read_bytes()
        assert members["env/backup.env"] == Path(env["DOKTOK_KIT_BACKUP_ENV_FILE"]).read_bytes()
        for p in Path(env["DOKTOK_BACKUP_DIR"]).rglob("*"):
            if p.is_file():
                assert b"kit-backup-pw-xyz" not in p.read_bytes()
                assert b"kit-secret-key-ABC123" not in p.read_bytes()
        assert manifest["pg_archive_blob"].endswith(".pgdump.zst.enc")
        archive = sink.blobs[manifest["pg_archive_blob"]]
        assert manifest["pg_archive_bytes"] == len(archive) and len(archive) > 0
        import hashlib

        assert manifest["pg_archive_sha256"] == hashlib.sha256(archive).hexdigest()
        assert "zstd" in manifest["cipher"] and "aes-256-cbc" in manifest["cipher"]
        assert manifest["table_counts"]["documents"] == len("documents")
        assert "user_document_favorites" in manifest["table_counts"]
        assert "git_commit" in manifest

        log = sandbox["log"].read_text()
        assert "AZCOPY" in log and "sync" in log
        assert "--delete-destination=false" in log
        assert "thumbnails" in log  # exclude rule mentions thumbnails
        assert "objects/" in log and "/tmp/pg-repo" not in log
        # openssl called with env:ARCHIVE_PASS and no password on argv
        openssl_lines = [ln for ln in log.splitlines() if ln.startswith("OPENSSL")]
        assert (
            openssl_lines
            and "env:ARCHIVE_PASS" in openssl_lines[0]
            and "env_key=set" in openssl_lines[0]
        )
    finally:
        sink.close()


def test_azure_daily_partial_failure_is_honest_and_sas_never_logged(
    sandbox: dict[str, Any],
) -> None:
    sink = BlobSink()
    try:
        env = dict(
            sandbox["env"],
            DOKTOK_AZURE_BASE_URL=sink.base_url,
            DOKTOK_FILES_SOURCE=str(Path(sandbox["env"]["MOCK_DOCKER_FILES_SOURCE"])),
            FAIL_AZCOPY="1",
        )
        proc = _run_script(DAILY_SCRIPT, env)
        assert proc.returncode != 0
        assert SAS not in proc.stdout and SAS not in proc.stderr
        assert "SecretSig" not in proc.stdout and "SecretSig" not in proc.stderr
        off = _status(env, "offsite")
        assert off["ok"] is False and off["files_sync_ok"] is False
        # DB leg still ran and succeeded independently
        assert off.get("db_archive_ok") is True
    finally:
        sink.close()


def test_azure_daily_pg_dump_failure_fails_pipeline_no_manifest(sandbox: dict[str, Any]) -> None:
    sink = BlobSink()
    try:
        env = dict(
            sandbox["env"],
            DOKTOK_AZURE_BASE_URL=sink.base_url,
            DOKTOK_FILES_SOURCE=str(Path(sandbox["env"]["MOCK_DOCKER_FILES_SOURCE"])),
            FAIL_PG_DUMP="1",
        )
        proc = _run_script(DAILY_SCRIPT, env)
        assert proc.returncode != 0
        off = _status(env, "offsite")
        assert off["ok"] is False and off.get("db_archive_ok") is False
        assert not [n for n in sink.blobs if n.startswith("db/manifest-")]
    finally:
        sink.close()


def test_azure_daily_missing_env_file_skips_kit_without_failing_offsite(
    sandbox: dict[str, Any],
) -> None:
    sink = BlobSink()
    try:
        env = dict(
            sandbox["env"],
            DOKTOK_AZURE_BASE_URL=sink.base_url,
            DOKTOK_FILES_SOURCE=str(Path(sandbox["env"]["MOCK_DOCKER_FILES_SOURCE"])),
            DOKTOK_KIT_BACKUP_ENV_FILE=str(Path(sandbox["tmp"]) / "nonexistent-backup.env"),
        )
        proc = _run_script(DAILY_SCRIPT, env)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        off = _status(env, "offsite")
        assert off["ok"] is True and off["files_sync_ok"] is True and off["db_archive_ok"] is True
        assert off["recovery_kit_ok"] is False and off["recovery_kit_blob"] == ""
        assert not [n for n in sink.blobs if n.startswith("kit/")]
    finally:
        sink.close()


def test_azure_daily_missing_azcopy_binary_fails_cleanly(sandbox: dict[str, Any]) -> None:
    sink = BlobSink()
    try:
        env = dict(
            sandbox["env"],
            DOKTOK_AZURE_BASE_URL=sink.base_url,
            DOKTOK_FILES_SOURCE=str(Path(sandbox["env"]["MOCK_DOCKER_FILES_SOURCE"])),
            AZCOPY_BIN=str(Path(sandbox["tmp"]) / "does-not-exist-azcopy"),
        )
        proc = _run_script(DAILY_SCRIPT, env)
        assert proc.returncode != 0
        off = _status(env, "offsite")
        assert off["ok"] is False and off.get("files_sync_ok") is False
        assert "azcopy" in off["detail"].lower()
    finally:
        sink.close()


def test_manifest_builder_handles_missing_tables(sandbox: dict[str, Any]) -> None:
    spec = importlib.util.spec_from_file_location(
        "azure_db_manifest", REPO_ROOT / "deploy" / "azure_db_manifest.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["azure_db_manifest"] = mod
    spec.loader.exec_module(mod)

    tables = [t for t in ALL_TABLES if t != "user_document_favorites"]
    env = dict(sandbox["env"], MOCK_TABLES=",".join(tables))
    counts = mod.query_table_counts(["docker", "exec", "db", "psql"], env_override=env)
    assert "user_document_favorites" not in counts
    assert counts["documents"] == len("documents")


def test_backup_local_fresh_repo_init_and_lock_skip(sandbox: dict[str, Any]) -> None:
    import fcntl

    env = dict(sandbox["env"], FAIL_CAT_CONFIG="1")
    proc = _run_script(LOCAL_SCRIPT, env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "init" in sandbox["log"].read_text()

    # A lock-skipped run must NEVER touch the lock holder's active-backup.json.
    active_p = Path(env["DOKTOK_BACKUP_DIR"]) / "status" / "active-backup.json"
    active_p.parent.mkdir(parents=True, exist_ok=True)
    active_p.write_text('{"leg":"azure","started_at":"2026-12-30T00:00:00Z"}\n')

    fd = os.open(env["DOKTOK_BACKUP_LOCK_FILE"], os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        sandbox["log"].write_text("")
        p2 = _run_script(LOCAL_SCRIPT, dict(sandbox["env"], DOKTOK_BACKUP_LOCK_HELD="0"))
        assert p2.returncode == 0
        assert "skipping" in (p2.stdout + p2.stderr)
        assert "pg_dump" not in sandbox["log"].read_text()
        assert json.loads(active_p.read_text())["leg"] == "azure"
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_backup_local_failure_removes_active_backup_and_never_sets_ok(
    sandbox: dict[str, Any],
) -> None:
    proc = _run_script(LOCAL_SCRIPT, dict(sandbox["env"], FAIL_PG_DUMP="1", FAIL_RESTIC="1"))
    assert proc.returncode != 0
    active_p = Path(sandbox["env"]["DOKTOK_BACKUP_DIR"]) / "status" / "active-backup.json"
    assert not active_p.exists()
    pg = _status(sandbox["env"], "pg")
    assert pg["ok"] is False and pg["base_backup_ok"] is False
    assert pg["source"] == "local-restic" and isinstance(pg["duration_ms"], int)
    assert _status(sandbox["env"], "files")["ok"] is False


def test_compare_table_counts_strict_and_tolerant() -> None:
    spec = importlib.util.spec_from_file_location(
        "azure_db_manifest_cmp", REPO_ROOT / "deploy" / "azure_db_manifest.py"
    )
    assert spec is not None and spec.loader is not None
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert m.compare_table_counts({"a": 10}, {"a": 10}, strict=True) == []
    assert m.compare_table_counts({"a": 9}, {"a": 10}, strict=True) != []
    assert m.compare_table_counts({"a": 100}, {"a": 100}, strict=False) == []
    assert m.compare_table_counts({"a": 10}, {"a": 100}, strict=False) != []
    assert m.compare_table_counts({"a": 0}, {"a": 0}, strict=False) == []


@pytest.mark.parametrize("missing_var", ["DOKTOK_ARCHIVE_KEY", "DOKTOK_AZURE_SAS"])
def test_azure_daily_missing_secret_writes_honest_offsite_json(
    sandbox: dict[str, Any], missing_var: str
) -> None:
    env = dict(sandbox["env"])
    env.pop(missing_var)
    proc = _run_script(DAILY_SCRIPT, env)
    assert proc.returncode != 0
    assert "unbound variable" not in proc.stderr
    off = _status(env, "offsite")
    assert off["ok"] is False and missing_var in off["detail"]
    assert off["archive_key_configured"] is (missing_var != "DOKTOK_ARCHIVE_KEY")
    assert off["versioning_enabled"] is True
    assert off["restic_key_configured"] is True
    assert not sandbox["log"].exists() or "pg_dump" not in sandbox["log"].read_text()


def test_azcopy_sync_uses_only_real_sync_flags_no_overwrite_flag() -> None:
    # Verified against real AzCopy 10.34.4 `azcopy sync --help` and real `azcopy sync --dry-run`:
    # `sync` has NO `--overwrite` flag (that flag exists only on `azcopy copy`).
    script = (Path(__file__).resolve().parents[3] / "deploy" / "azure-daily-backup.sh").read_text()
    start = script.index('az_out="$("$az_bin" sync ')
    end = script.index("2>&1)", start)
    cmd_block = script[start:end]
    assert not any("--overwrite" in tok for tok in cmd_block.split())
    import re

    allowed_flags = {"--recursive", "--delete-destination", "--exclude-regex", "--exclude-pattern"}
    flags = set(re.findall(r"--[a-z-]+", cmd_block))
    assert flags == allowed_flags, flags
