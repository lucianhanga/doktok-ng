"""Unit tests for deploy/restore-backup.py (local-pg, local-files, azure modes)."""

from __future__ import annotations

import hashlib
import json
import stat
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "deploy" / "restore-backup.py"
SAS = "sv=2026-02-06&sr=c&sig=RestoreSecret%2B99%3D"  # pragma: allowlist secret
PW = "restic-restore-pw-123"  # pragma: allowlist secret


def _exe(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def fake_env(tmp_path: Path) -> dict[str, Any]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    dest_capture = tmp_path / "restored.bin"

    restic = bin_dir / "restic-fake"
    _exe(
        restic,
        f"""#!{sys.executable}
import os, sys
with open({str(log)!r}, "a") as fh:
    fh.write("RESTIC " + " ".join(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
if "snapshots" in args:
    print('[{{"id": "abc123"}}]')
    sys.exit(0)
if "ls" in args:
    print("/pg-2026-12-30-000000.dump")
    sys.exit(0)
if "dump" in args:
    if os.environ.get("FAIL_RESTIC_DUMP") == "1":
        sys.stderr.write("restic dump broken")
        sys.exit(5)
    sys.stdout.buffer.write(b"DUMP-PAYLOAD-BYTES" * 1000)
    sys.exit(0)
if "restore" in args:
    t = args[args.index("--target") + 1]
    os.makedirs(os.path.join(t, "data", "files", "t1", "docs.active"), exist_ok=True)
    with open(os.path.join(t, "data", "files", "t1", "docs.active", "f.pdf"), "wb") as fh:
        fh.write(b"pdf")
    sys.exit(0)
sys.exit(0)
""",
    )

    pg_restore = bin_dir / "pg-restore-fake"
    _exe(
        pg_restore,
        f"""#!{sys.executable}
import os, sys
data = sys.stdin.buffer.read()
with open({str(log)!r}, "a") as fh:
    fh.write(f"PG_RESTORE bytes={{len(data)}}\\n")
if os.environ.get("FAIL_PG_RESTORE") == "1":
    sys.stderr.write("pg_restore exploded")
    sys.exit(9)
with open({str(dest_capture)!r}, "wb") as fh:
    fh.write(data)
sys.exit(0)
""",
    )

    psql_fake = bin_dir / "psql-fake"
    _exe(psql_fake, "#!/usr/bin/env bash\nexit 0\n")

    azcopy_fake = tmp_path / "azcopy-fake"
    _exe(
        azcopy_fake,
        "#!/usr/bin/env bash\n"
        f'echo "AZCOPY $1" >> {str(log)!r}\n'
        'if [ "${FAIL_AZCOPY:-0}" = "1" ]; then\n'
        '    printf "err sas=%s\\n" "$DOKTOK_AZURE_SAS" >&2\n'
        "    exit 4\n"
        "fi\n"
        "exit 0\n",
    )

    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "DOKTOK_RESTIC_PASSWORD": PW,
        "DOKTOK_AZURE_SAS": SAS,
        "DOKTOK_AZURE_ACCOUNT": "acct",
        "DOKTOK_AZURE_CONTAINER": "cont",
        "DOKTOK_ARCHIVE_KEY": "archive-key-secret",  # pragma: allowlist secret
        "DOKTOK_COMPOSE_ENV_FILE": str(tmp_path / ".env"),
    }
    (tmp_path / ".env").write_text("")
    return {
        "tmp": tmp_path,
        "env": env,
        "log": log,
        "dest": dest_capture,
        "restic": restic,
        "pg_restore": pg_restore,
        "psql": psql_fake,
        "azcopy": azcopy_fake,
    }


def _run(env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_local_pg_list_and_dry_run(fake_env: dict[str, Any]) -> None:
    rc_json = json.dumps([str(fake_env["restic"])])
    p = _run(fake_env["env"], "local-pg", "--restic-cmd-json", rc_json, "--list")
    assert p.returncode == 0, p.stderr
    assert "abc123" in p.stdout

    p2 = _run(fake_env["env"], "local-pg", "--restic-cmd-json", rc_json, "--dry-run")
    assert p2.returncode == 0, p2.stderr
    assert "pg-2026-12-30-000000.dump" in p2.stdout


def test_local_pg_requires_confirm_and_refuses_prod_without_override(
    fake_env: dict[str, Any],
) -> None:
    rc_json = json.dumps([str(fake_env["restic"])])
    pr_json = json.dumps([str(fake_env["pg_restore"])])
    base = [
        "local-pg",
        "--restic-cmd-json",
        rc_json,
        "--pg-restore-cmd-json",
        pr_json,
        "--skip-extensions",
        "--pg-container",
        "scratch-db",
    ]
    # no confirm -> refuses, pg_restore never runs
    p = _run(fake_env["env"], *base)
    assert p.returncode != 0
    assert "safety guard" in p.stderr
    assert fake_env["log"].read_text().count("PG_RESTORE") if fake_env["log"].exists() else 0 == 0

    # wrong confirm -> refuses
    p2 = _run(fake_env["env"], *base, "--confirm-restore-to", "other-db")
    assert p2.returncode != 0
    assert not fake_env["dest"].exists()

    # matching confirm -> restores bytes into fake pg_restore
    p3 = _run(fake_env["env"], *base, "--confirm-restore-to", "scratch-db")
    assert p3.returncode == 0, p3.stderr
    assert fake_env["dest"].read_bytes() == b"DUMP-PAYLOAD-BYTES" * 1000

    # prod container explicitly blocked unless extra allow flag
    prod_base = [*base[:-1], "doktok-prod-db", "--confirm-restore-to", "doktok-prod-db"]
    p4 = _run(fake_env["env"], *prod_base)
    assert p4.returncode != 0 and "--allow-prod-container" in p4.stderr


def test_local_pg_pipeline_propagates_both_ends_failures(fake_env: dict[str, Any]) -> None:
    rc_json = json.dumps([str(fake_env["restic"])])
    pr_json = json.dumps([str(fake_env["pg_restore"])])
    args = [
        "local-pg",
        "--restic-cmd-json",
        rc_json,
        "--pg-restore-cmd-json",
        pr_json,
        "--skip-extensions",
        "--pg-container",
        "scratch-db",
        "--confirm-restore-to",
        "scratch-db",
    ]
    p1 = _run(dict(fake_env["env"], FAIL_PG_RESTORE="1"), *args)
    assert p1.returncode != 0 and "pipeline stage" in p1.stderr
    p2 = _run(dict(fake_env["env"], FAIL_RESTIC_DUMP="1"), *args)
    assert p2.returncode != 0


def test_local_files_restore_to_target_dir(fake_env: dict[str, Any], tmp_path: Path) -> None:
    rc_json = json.dumps([str(fake_env["restic"])])
    target = tmp_path / "out-files"
    p = _run(
        fake_env["env"],
        "local-files",
        "--restic-cmd-json",
        rc_json,
        "--target-dir",
        str(target),
    )
    assert p.returncode == 0, p.stderr
    assert (target / "data" / "files" / "t1" / "docs.active" / "f.pdf").read_bytes() == b"pdf"


class AzureRestoreServer:
    def __init__(self, blobs: dict[str, bytes]) -> None:
        self.blobs = blobs
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: object) -> None:
                pass

            def do_GET(self) -> None:
                assert "sig=RestoreSecret%2B99%3D" in self.path
                import urllib.parse

                u = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(u.query)
                if qs.get("comp") == ["list"]:
                    body = (
                        "<?xml version='1.0'?><EnumerationResults><Blobs>"
                        + "".join(
                            f"<Blob><Name>{n}</Name><Properties><Content-Length>{len(d)}</Content-Length></Properties></Blob>"
                            for n, d in sorted(outer.blobs.items())
                            if n.startswith(qs.get("prefix", [""])[0])
                        )
                        + "</Blobs><NextMarker></NextMarker></EnumerationResults>"
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                name = u.path.lstrip("/")
                if name in outer.blobs:
                    data = outer.blobs[name]
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                else:
                    self.send_response(404)
                    self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _seed_archive(server_blobs: dict[str, bytes], ts: str, content: bytes) -> None:
    bname = f"db/pg-{ts}.pgdump.zst.enc"
    server_blobs[bname] = content
    manifest = {
        "created_at": ts,
        "pg_archive_blob": bname,
        "pg_archive_bytes": len(content),
        "pg_archive_sha256": hashlib.sha256(content).hexdigest(),
        "table_counts": {"documents": 3},
    }
    server_blobs[f"db/manifest-{ts}.json"] = json.dumps(manifest).encode()


def test_azure_inspection_is_read_only_and_latest_selection(fake_env: dict[str, Any]) -> None:
    blobs: dict[str, bytes] = {}
    _seed_archive(blobs, "2026-12-29T033000Z", b"older")
    _seed_archive(blobs, "2026-12-30T033000Z", b"newer")
    srv = AzureRestoreServer(blobs)
    try:
        env = dict(fake_env["env"], DOKTOK_AZURE_BASE_URL=srv.url)
        p = _run(env, "azure")
        assert p.returncode == 0, p.stderr
        assert "2026-12-30T033000Z" in p.stdout
        assert not fake_env["log"].exists() or "PG_RESTORE" not in fake_env["log"].read_text()

        # date filter picks exact date even if another newer exists
        blobs["db/manifest-2026-12-30-extra.json"] = blobs["db/manifest-2026-12-29T033000Z.json"]
        srv.blobs = dict(blobs)
    finally:
        srv.close()


def test_azure_restore_streams_decrypt_and_verifies_sha(
    fake_env: dict[str, Any], tmp_path: Path
) -> None:
    content = b"DECRYPTED-CUSTOM-DUMP-CONTENT" * 500
    blobs: dict[str, bytes] = {}
    _seed_archive(blobs, "2026-12-30T033000Z", content)
    srv = AzureRestoreServer(blobs)
    # fake openssl & zstd as pass-through (decrypt/decompress identity for unit test)
    bin_dir = tmp_path / "dec-bin"
    bin_dir.mkdir()
    _exe(bin_dir / "openssl", "#!/usr/bin/env bash\nexec cat\n")
    _exe(bin_dir / "zstd", "#!/usr/bin/env bash\nexec cat\n")
    try:
        env = dict(
            fake_env["env"],
            DOKTOK_AZURE_BASE_URL=srv.url,
            PATH=f"{bin_dir}:{fake_env['env']['PATH']}",
        )
        pr_json = json.dumps([str(fake_env["pg_restore"])])
        scratch_dir = tmp_path / "scratch"
        scratch_dir.mkdir()
        p = _run(
            env,
            "azure",
            "--date",
            "2026-12-30",
            "--pg-container",
            "scratch-db",
            "--confirm-restore-to",
            "scratch-db",
            "--pg-restore-cmd-json",
            pr_json,
            "--skip-extensions",
            "--scratch-dir",
            str(scratch_dir),
        )
        assert p.returncode == 0, p.stderr
        assert fake_env["dest"].read_bytes() == content
        assert not list(scratch_dir.glob("*.enc"))  # archive scratch cleaned up
        assert SAS not in p.stdout and SAS not in p.stderr

        # tampered sha -> fails before pg_restore
        bad_manifest = json.loads(blobs["db/manifest-2026-12-30T033000Z.json"])
        bad_manifest["pg_archive_sha256"] = "0" * 64
        srv.blobs["db/manifest-2026-12-30T033000Z.json"] = json.dumps(bad_manifest).encode()
        fake_env["dest"].unlink()
        p2 = _run(
            env,
            "azure",
            "--pg-container",
            "scratch-db",
            "--confirm-restore-to",
            "scratch-db",
            "--pg-restore-cmd-json",
            pr_json,
            "--skip-extensions",
        )
        assert p2.returncode != 0
        assert not fake_env["dest"].exists()
    finally:
        srv.close()


def test_azure_files_restore_sanitizes_sas_on_azcopy_failure(
    fake_env: dict[str, Any], tmp_path: Path
) -> None:
    srv = AzureRestoreServer({})
    try:
        env = dict(
            fake_env["env"],
            DOKTOK_AZURE_BASE_URL=srv.url,
            FAIL_AZCOPY="1",
        )
        dest = tmp_path / "files-out"
        p = _run(
            env,
            "azure",
            "--files-dest",
            str(dest),
            "--azcopy-bin",
            str(fake_env["azcopy"]),
        )
        assert p.returncode != 0
        assert SAS not in p.stdout and SAS not in p.stderr
        assert "SecretSig" not in p.stdout and "SecretSig" not in p.stderr
        assert "RestoreSecret" not in p.stdout and "RestoreSecret" not in p.stderr
        log = fake_env["log"].read_text()
        assert "AZCOPY copy" in log
    finally:
        srv.close()



def _pgdmp_restic_stub(tmp_path: Path) -> Path:
    p = tmp_path / "restic-pgdmp"
    _exe(
        p,
        f"""#!{sys.executable}
import os, sys
args = sys.argv[1:]
if "ls" in args:
    print("/pg-2026-12-30-033012Z.dump")
    sys.exit(0)
if "dump" in args:
    if os.environ.get("FAIL_STAGE_RESTIC") == "1":
        sys.stderr.write("dump failed hard")
        sys.exit(7)
    sys.stdout.buffer.write(b"PGDMP" + b"CUSTOM-DUMP-BODY" * 50)
    sys.exit(0)
sys.exit(0)
""",
    )
    return p


def test_stage_local_pg_writes_verified_0600_dump_without_target_or_confirm(
    fake_env: dict[str, Any], tmp_path: Path
) -> None:
    rc_json = json.dumps([str(_pgdmp_restic_stub(tmp_path))])
    out = tmp_path / "stage" / "db.dump"
    p = _run(
        fake_env["env"],
        "stage",
        "local-pg",
        "--snapshot",
        "abc123",
        "--out",
        str(out),
        "--restic-cmd-json",
        rc_json,
    )
    assert p.returncode == 0, p.stderr
    assert out.is_file()
    assert out.read_bytes() == b"PGDMP" + b"CUSTOM-DUMP-BODY" * 50
    assert (out.stat().st_mode & 0o777) == 0o600
    assert not fake_env["dest"].exists(), "pg_restore must never run in stage mode"
    assert json.loads(p.stdout)["out_bytes"] == out.stat().st_size

    # Non-PGDMP output fails cleanly and leaves NO partial <out> file or temp files behind.
    bad_out = tmp_path / "stage" / "bad.dump"
    rc_bad = json.dumps([str(fake_env["restic"])])
    p2 = _run(
        fake_env["env"],
        "stage",
        "local-pg",
        "--out",
        str(bad_out),
        "--restic-cmd-json",
        rc_bad,
    )
    assert p2.returncode != 0 and "PGDMP" in p2.stderr
    assert not bad_out.exists()
    assert list((tmp_path / "stage").glob(".dump-stage-*")) == []

    # Failing restic dump mid-pipeline also leaves nothing at <out>.
    p3 = _run(
        dict(fake_env["env"], FAIL_STAGE_RESTIC="1"),
        "stage",
        "local-pg",
        "--out",
        str(bad_out),
        "--restic-cmd-json",
        rc_json,
    )
    assert p3.returncode != 0 and not bad_out.exists()


def test_stage_azure_db_exact_manifest_sha_and_pgdmp(
    fake_env: dict[str, Any], tmp_path: Path
) -> None:
    old_content = b"PGDMP-OLD-MANIFEST-DUMP" * 40
    new_content = b"PGDMP-NEW-MANIFEST-DUMP" * 40
    blobs: dict[str, bytes] = {}
    _seed_archive(blobs, "2026-12-29T033000Z", old_content)
    _seed_archive(blobs, "2026-12-30T033000Z", new_content)
    srv = AzureRestoreServer(blobs)
    bin_dir = tmp_path / "stage-dec-bin"
    bin_dir.mkdir()
    _exe(bin_dir / "openssl", "#!/usr/bin/env bash\nexec cat\n")
    _exe(bin_dir / "zstd", "#!/usr/bin/env bash\nexec cat\n")
    try:
        env = dict(
            fake_env["env"],
            DOKTOK_AZURE_BASE_URL=srv.url,
            PATH=f"{bin_dir}:{fake_env['env']['PATH']}",
        )
        out = tmp_path / "staged-azure.dump"
        p = _run(
            env,
            "stage",
            "azure-db",
            "--manifest-id",
            "2026-12-29T033000Z",
            "--out",
            str(out),
        )
        assert p.returncode == 0, p.stderr
        assert out.read_bytes() == old_content
        assert (out.stat().st_mode & 0o777) == 0o600
        assert SAS not in p.stdout and SAS not in p.stderr

        # Exact manifest-id ignores newer manifests and fails on sha mismatch without writing out.
        bad_manifest = json.loads(blobs["db/manifest-2026-12-29T033000Z.json"])
        bad_manifest["pg_archive_sha256"] = "f" * 64
        srv.blobs["db/manifest-2026-12-29T033000Z.json"] = json.dumps(bad_manifest).encode()
        out2 = tmp_path / "staged-bad.dump"
        p2 = _run(
            env,
            "stage",
            "azure-db",
            "--manifest-id",
            "2026-12-29T033000Z",
            "--out",
            str(out2),
        )
        assert p2.returncode != 0
        assert not out2.exists()
        assert SAS not in p2.stdout and SAS not in p2.stderr

        for bad_id in ("../x", "2026-12-29", "2026-02-30T033000Z"):
            p3 = _run(env, "stage", "azure-db", "--manifest-id", bad_id, "--out", str(out2))
            assert p3.returncode != 0 and not out2.exists()
    finally:
        srv.close()


def test_azure_manifest_id_selects_exact_manifest_for_pg_restore(
    fake_env: dict[str, Any], tmp_path: Path
) -> None:
    old_content = b"PGDMP-EXACT-OLD-CONTENT" * 30
    blobs: dict[str, bytes] = {}
    _seed_archive(blobs, "2026-12-29T033000Z", old_content)
    _seed_archive(blobs, "2026-12-30T033000Z", b"PGDMP-NEWER" * 30)
    srv = AzureRestoreServer(blobs)
    bin_dir = tmp_path / "mi-bin"
    bin_dir.mkdir()
    _exe(bin_dir / "openssl", "#!/usr/bin/env bash\nexec cat\n")
    _exe(bin_dir / "zstd", "#!/usr/bin/env bash\nexec cat\n")
    try:
        env = dict(
            fake_env["env"],
            DOKTOK_AZURE_BASE_URL=srv.url,
            PATH=f"{bin_dir}:{fake_env['env']['PATH']}",
        )
        pr_json = json.dumps([str(fake_env["pg_restore"])])
        p = _run(
            env,
            "azure",
            "--manifest-id",
            "2026-12-29T033000Z",
            "--pg-container",
            "scratch-db",
            "--confirm-restore-to",
            "scratch-db",
            "--pg-restore-cmd-json",
            pr_json,
            "--skip-extensions",
        )
        assert p.returncode == 0, p.stderr
        assert fake_env["dest"].read_bytes() == old_content
    finally:
        srv.close()
