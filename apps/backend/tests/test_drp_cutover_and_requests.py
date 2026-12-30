"""Unit tests for DRP secrets_fp, restore_points_index, request consumers and cutover script.

All external commands (docker, systemctl, curl, openssl, zstd) are mocked/stubbed; tests never run
real backups/restores/cutovers and never touch the network outside 127.0.0.1 test servers.
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
DEPLOY_DIR = REPO_ROOT / "deploy"
CORE_DIR = REPO_ROOT / "core"
if str(DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(DEPLOY_DIR))

SECRETS_FP_SCRIPT = DEPLOY_DIR / "secrets_fp.py"
INDEX_SCRIPT = DEPLOY_DIR / "restore_points_index.py"
CONSUMER_SCRIPT = DEPLOY_DIR / "consume_backup_request.py"
CUTOVER_SCRIPT = DEPLOY_DIR / "cutover-backup-v2.sh"

SECRET_FP_VAL = (
    "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"  # pragma: allowlist secret
)


def _load(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _write_exe(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


@pytest.mark.parametrize(
    "key",
    [
        "",
        "simple-key",
        "x" * 64,
        "schlüssel-🔑-münchen-üñîçødé",
        "with spaces and 'single' \"double\" quotes",
        "k" * 4096,
    ],
)
def test_secrets_key_fingerprint_exactly_matches_core(key: str) -> None:
    from doktok_core.backup.fingerprint import secrets_key_fingerprint as core_fp

    sfp = _load("secrets_fp_mod", SECRETS_FP_SCRIPT)
    got = sfp.secrets_key_fingerprint(key)
    assert got == core_fp(key)
    assert got == ("" if key == "" else got.lower())
    assert len(got) == (0 if key == "" else 64)
    if key:
        assert key not in got


def test_read_secret_key_env_then_dotenv_and_cli_never_leaks(tmp_path: Path) -> None:
    sfp = _load("secrets_fp_mod_env", SECRETS_FP_SCRIPT)
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "# comment line\n"
        "export DOKTOK_SECRETS_KEY = 'quoted-dotenv-key-123'\n"  # pragma: allowlist secret
        'DOUBLE_Q="double-quoted-456"\n'
        "UNQUOTED=plain789 # trailing space preserved inside\n",
        encoding="utf-8",
    )
    env_name = "DOKTOK_SECRETS_KEY"
    old = os.environ.pop(env_name, None)
    try:
        assert sfp.read_secret_key(env_name, dotenv) == "quoted-dotenv-key-123"
        assert sfp.read_secret_key("DOUBLE_Q", dotenv) == "double-quoted-456"
        assert sfp.read_secret_key("MISSING", dotenv) == ""
        assert sfp.read_secret_key("DOUBLE_Q", tmp_path / "missing.env") == ""

        os.environ[env_name] = "from-env-key-999"
        assert sfp.read_secret_key(env_name, dotenv) == "from-env-key-999"

        os.environ.pop(env_name)
        proc_env = dict(os.environ, DOKTOK_DOTENV_FILE=str(dotenv))
        proc = subprocess.run(
            [sys.executable, str(SECRETS_FP_SCRIPT)],
            env=proc_env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0
        from doktok_core.backup.fingerprint import secrets_key_fingerprint as core_fp

        assert proc.stdout.strip() == core_fp("quoted-dotenv-key-123")
        assert "quoted-dotenv-key-123" not in proc.stdout
        assert "quoted-dotenv-key-123" not in proc.stderr
    finally:
        os.environ.pop(env_name, None)
        if old is not None:
            os.environ[env_name] = old


def test_manifest_secrets_key_fingerprint_additive() -> None:
    m = _load("azure_db_manifest_test_mod", DEPLOY_DIR / "azure_db_manifest.py")
    base = m.build_manifest(
        pg_archive_blob="db/pg-x.pgdump.zst.enc",
        pg_archive_bytes=10,
        pg_archive_sha256="a" * 64,
        table_counts={"documents": 1},
        migration_head="0100_x",
        commit="abc1234",
    )
    assert base["secrets_key_fingerprint"] == ""
    with_fp = m.build_manifest(
        pg_archive_blob="db/pg-x.pgdump.zst.enc",
        pg_archive_bytes=10,
        pg_archive_sha256="a" * 64,
        table_counts={},
        migration_head=None,
        commit="abc1234",
        secrets_key_fingerprint=SECRET_FP_VAL,
    )
    assert with_fp["secrets_key_fingerprint"] == SECRET_FP_VAL


def _snap(
    sid_char: str, ts: str, size: int | None = 100, short: str | None = None
) -> dict[str, Any]:
    d: dict[str, Any] = {"id": (sid_char * 40)[:40], "time": ts}
    if short is not None:
        d["short_id"] = short
    if size is not None:
        d["summary"] = {"total_bytes_processed": size}
    return d


def _run_index(
    args: list[str], env_over: dict[str, str] | None = None, base_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = dict(base_env if base_env is not None else os.environ)
    env.pop("DOKTOK_AZURE_SAS", None)
    env["DOKTOK_AZURE_BASE_URL"] = "http://127.0.0.1:1"
    if env_over:
        for k, v in env_over.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    return subprocess.run(
        [sys.executable, str(INDEX_SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_restore_points_local_pairing_meta_sort_cap_and_mode(tmp_path: Path) -> None:
    status_dir = tmp_path / "status"
    status_dir.mkdir()
    (status_dir / "pg.json").write_text(
        json.dumps({"migration_head": "0099_head", "secrets_key_fingerprint": SECRET_FP_VAL}),
        encoding="utf-8",
    )
    # Pairing rule: newest files snapshot with files.time <= pg.time + 300s, else null.
    f_early = _snap("f", "2026-12-30T11:58:00Z", size=5)  # 2 min before pg12 -> <= 12:05 -> match
    f_late = _snap("e", "2026-12-30T12:06:00Z", size=5)  # 6 min after pg12 -> too late for pg12
    pg_a = _snap("a", "2026-12-30T12:00:00Z", size=1234, short="aaaa1111")
    pg_b = _snap("b", "2026-12-30T11:00:00Z", size=None)  # no files <= 11:05 -> null pair

    payload = {"pg": [pg_a, pg_b], "files": [f_late, f_early]}
    src = tmp_path / "local.json"
    src.write_text(json.dumps(payload), encoding="utf-8")
    proc = _run_index(["--status-dir", str(status_dir), "--local-snapshots-json", str(src)])
    assert proc.returncode == 0, proc.stdout + proc.stderr

    out_path = status_dir / "restore-points.json"
    assert stat.S_IMODE(out_path.stat().st_mode) == 0o644
    data = json.loads(out_path.read_text(encoding="utf-8"))
    assert data["updated_at"].endswith("Z")
    assert data["azure"] == [] and data["azure_stale"] is True
    local = data["local"]
    assert [x["id"] for x in local] == [pg_a["id"], pg_b["id"]]
    assert local[0]["short_id"] == "aaaa1111"
    assert local[1]["short_id"] == "b" * 8
    assert local[0]["files_snapshot_id"] == f_early["id"]
    assert local[1]["files_snapshot_id"] is None
    assert local[0]["size_bytes"] == 1234 and local[1]["size_bytes"] is None
    assert local[0]["migration_head"] == "0099_head"
    assert local[0]["secrets_key_fingerprint"] == SECRET_FP_VAL

    # Cap 60, newest first.
    many_pg = [
        dict(
            _snap(f"{i:x}", f"2026-12-30T10:{i // 60:02d}:{i % 60:02d}Z"),
            id=f"{i:040x}",
        )
        for i in range(1, 66)
    ]
    src.write_text(json.dumps({"pg": many_pg, "files": []}), encoding="utf-8")
    proc2 = _run_index(["--status-dir", str(status_dir), "--local-snapshots-json", str(src)])
    assert proc2.returncode == 0
    data2 = json.loads(out_path.read_text(encoding="utf-8"))
    assert len(data2["local"]) == 60
    assert data2["local"][0]["id"] == f"{65:040x}" and data2["local"][-1]["id"] == f"{6:040x}"


def test_restore_points_restic_cmd_json_override(tmp_path: Path) -> None:
    fake = tmp_path / "fake_restic.py"
    _write_exe(
        fake,
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "tag = sys.argv[sys.argv.index('--tag') + 1]\n"
        f"if tag == 'pg-dump': print(json.dumps([{_snap('c', '2026-12-30T09:00:00Z', 777)!r}]))\n"
        f"else: print(json.dumps([{_snap('d', '2026-12-30T09:01:00Z', 55)!r}]))\n",
    )
    status_dir = tmp_path / "st"
    cmd_json = json.dumps([sys.executable, str(fake)])
    proc = _run_index(["--status-dir", str(status_dir), "--restic-cmd-json", cmd_json])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    data = json.loads((status_dir / "restore-points.json").read_text())
    assert len(data["local"]) == 1
    assert data["local"][0]["size_bytes"] == 777
    assert data["local"][0]["files_snapshot_id"] == "d" * 40


class ManifestAzureSink:
    def __init__(self, manifests: dict[str, dict[str, Any]]) -> None:
        self.manifests = dict(manifests)

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: object) -> None:
                pass

            def do_GET(self) -> None:
                u = urlsplit(self.path)
                qs = parse_qs(u.query)
                if qs.get("restype") == ["container"]:
                    blobs = "".join(
                        f"<Blob><Name>{name}</Name><Content-Length>100</Content-Length></Blob>"
                        for name in sorted(outer.manifests)
                    )
                    body = (
                        '<?xml version="1.0" encoding="utf-8"?>'
                        f"<EnumerationResults><Blobs>{blobs}</Blobs></EnumerationResults>"
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                name = u.path.lstrip("/")
                if name in outer.manifests:
                    body = json.dumps(outer.manifests[name]).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

        outer = self
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def test_restore_points_azure_listing_and_stale_fallback(tmp_path: Path) -> None:
    ts1, ts2, ts3 = "2026-12-28T030000Z", "2026-12-29T030000Z", "2026-12-30T030000Z"
    manifests = {}
    for ts in (ts1, ts2, ts3):
        manifests[f"db/manifest-{ts}.json"] = {
            "created_at": f"{ts[:10]}T03:00:00Z",
            "pg_archive_blob": f"db/pg-{ts}.pgdump.zst.enc",
            "pg_archive_bytes": 4096,
            "pg_archive_sha256": "ab" * 32,
            "migration_head": "0090_mh",
            "secrets_key_fingerprint": SECRET_FP_VAL,
            "table_counts": {"documents": 12},
        }
    sink = ManifestAzureSink(manifests)
    try:
        status_dir = tmp_path / "status"
        local_file = tmp_path / "pg.json"
        local_file.write_text(json.dumps([_snap("1", "2026-12-30T04:00:00Z")]), encoding="utf-8")
        env_over = {
            "DOKTOK_AZURE_SAS": "sv=2026-02-06&sr=c&sig=dummy",
            "DOKTOK_AZURE_BASE_URL": sink.base_url,
        }
        proc = _run_index(
            ["--status-dir", str(status_dir), "--local-snapshots-json", str(local_file)],
            env_over=env_over,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        data = json.loads((status_dir / "restore-points.json").read_text())
        assert data["azure"] and "azure_stale" not in data
        assert [a["id"] for a in data["azure"]] == [ts3, ts2, ts1]
        a0 = data["azure"][0]
        assert a0["manifest_blob"] == f"db/manifest-{ts3}.json"
        assert a0["archive_blob"] == f"db/pg-{ts3}.pgdump.zst.enc"
        assert a0["archive_bytes"] == 4096 and a0["archive_sha256"] == "ab" * 32
        assert a0["migration_head"] == "0090_mh" and a0["secrets_key_fingerprint"] == SECRET_FP_VAL
        assert data["local"][0]["id"] == "1" * 40

        # Azure unreachable now: keep previous azure list with azure_stale=True, refresh local.
        local_file2 = tmp_path / "pg2.json"
        local_file2.write_text(json.dumps([_snap("2", "2026-12-30T05:00:00Z")]), encoding="utf-8")
        proc2 = _run_index(
            ["--status-dir", str(status_dir), "--local-snapshots-json", str(local_file2)],
            env_over={"DOKTOK_AZURE_SAS": "sv=1&sig=x"},
        )
        assert proc2.returncode == 0
        data2 = json.loads((status_dir / "restore-points.json").read_text())
        assert data2["azure_stale"] is True and data2["azure"] == data["azure"]
        assert data2["local"][0]["id"] == "2" * 40
    finally:
        sink.close()


def test_restore_points_strict_and_request_file_unlink_safety(tmp_path: Path) -> None:
    status_dir = tmp_path / "status"
    fail_restic = tmp_path / "fail_restic.sh"
    _write_exe(fail_restic, "#!/usr/bin/env bash\nexit 7\n")
    strict_args = [
        "--status-dir",
        str(status_dir),
        "--strict",
        "--restic-cmd-json",
        json.dumps(["bash", str(fail_restic)]),
    ]
    assert _run_index(strict_args).returncode != 0
    assert _run_index(strict_args[0:2] + strict_args[3:]).returncode == 0

    # Valid request file is unlinked BEFORE refresh runs.
    req_dir = status_dir / "requests"
    req_dir.mkdir(parents=True, exist_ok=True)
    req = req_dir / "refresh-points.request"
    req.write_text("{}", encoding="utf-8")
    check_script = tmp_path / "check_unlinked.sh"
    _write_exe(
        check_script,
        f"#!/usr/bin/env bash\nif [ -e '{req}' ]; then echo STILL_THERE; else echo []; fi\n",
    )
    # `STILL_THERE` is invalid JSON (local fails) if not unlinked first; `[]` means unlinked first.
    proc = _run_index(
        [
            "--status-dir",
            str(status_dir),
            "--request-file",
            str(req),
            "--restic-cmd-json",
            json.dumps(["bash", str(check_script)]),
        ]
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not req.exists()
    data = json.loads((status_dir / "restore-points.json").read_text())
    assert data["local"] == []

    # Unsafe paths must be rejected WITHOUT deleting anything.
    victim_dir = tmp_path / "etc"
    victim_dir.mkdir()
    victim = victim_dir / "passwd"
    victim.write_text("KEEP ME", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    trav_target = tmp_path / "requests" / "refresh-points.request"
    trav_target.parent.mkdir(exist_ok=True)
    trav_target.write_text("KEEP", encoding="utf-8")
    traversal = str(tmp_path / "sub" / ".." / "requests" / "refresh-points.request")

    for bad in (
        "/etc/passwd",
        str(victim),
        str(victim_dir / ".." / "etc" / "passwd"),
        traversal,
        str(tmp_path / "other" / "refresh-points.request"),
    ):
        bad_req = req_dir / "refresh-points.request"
        bad_req.write_text("{}", encoding="utf-8")
        p = _run_index(["--status-dir", str(status_dir), "--request-file", bad])
        assert p.returncode != 0, bad
        assert bad_req.exists(), f"request file deleted for unsafe arg {bad}"
    assert victim.read_text(encoding="utf-8") == "KEEP ME"
    assert trav_target.read_text(encoding="utf-8") == "KEEP"
    assert Path("/etc/passwd").exists()


@pytest.fixture
def consumer_sandbox(tmp_path: Path) -> dict[str, Any]:
    deploy_copy = tmp_path / "deploy"
    deploy_copy.mkdir()
    script = deploy_copy / "consume_backup_request.py"
    shutil.copy2(CONSUMER_SCRIPT, script)
    log = tmp_path / "calls.log"
    for name in ("backup-local.sh", "azure-daily-backup.sh"):
        label = "local" if "local" in name else "azure"
        _write_exe(
            deploy_copy / name,
            "#!/usr/bin/env bash\n"
            f'printf "{label}\\n" >> "$CALLS_LOG"\n'
            'if [ -e "$REQ_FILE" ]; then printf "STILL_PRESENT\\n" >> "$CALLS_LOG"; exit 99; fi\n'
            'exit "${FAKE_SCRIPT_RC:-0}"\n',
        )
    return {"script": script, "log": log, "dir": deploy_copy}


@pytest.mark.parametrize("body", ["{not-json", "[1,2]", '{"leg":"all"}', '{"leg":"rm -rf"}', "{}"])
def test_consume_backup_request_invalid_deleted_never_runs(
    consumer_sandbox: dict[str, Any], body: str
) -> None:
    req = consumer_sandbox["dir"] / "status" / "requests" / "backup.request"
    req.parent.mkdir(parents=True)
    req.write_text(body, encoding="utf-8")
    env = dict(os.environ, CALLS_LOG=str(consumer_sandbox["log"]), REQ_FILE=str(req))
    proc = subprocess.run(
        [sys.executable, str(consumer_sandbox["script"]), str(req)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert not req.exists()
    assert not consumer_sandbox["log"].exists()


@pytest.mark.parametrize("leg,expected", [("local", "local"), ("azure", "azure")])
def test_consume_backup_request_valid_unlinks_before_running_and_propagates_rc(
    consumer_sandbox: dict[str, Any], leg: str, expected: str
) -> None:
    req = consumer_sandbox["dir"] / "status" / "requests" / "backup.request"
    req.parent.mkdir(parents=True)
    req.write_text(
        json.dumps(
            {
                "leg": leg,
                "request_id": "a" * 32,
                "requested_at": "2026-12-30T10:00:00Z",
                "actor": "admin",
            }
        ),
        encoding="utf-8",
    )
    env = dict(
        os.environ,
        CALLS_LOG=str(consumer_sandbox["log"]),
        REQ_FILE=str(req),
        FAKE_SCRIPT_RC="7",
    )
    proc = subprocess.run(
        [sys.executable, str(consumer_sandbox["script"]), str(req)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 7
    assert not req.exists()
    assert consumer_sandbox["log"].read_text(encoding="utf-8").strip() == expected


# --------------------------- cutover-backup-v2.sh ---------------------------

CUT_RESTIC_SECRET = "cut-restic-pw-SuperSecret-777"  # pragma: allowlist secret
CUT_SAS_SECRET = "sv=2026-02-06&sr=c&sig=CutSasSecret%2B999"  # pragma: allowlist secret
CUT_SECRETS_KEY = "cut-doktok-secrets-key-SuperSecret-888"  # pragma: allowlist secret


@pytest.fixture
def cut_sandbox(tmp_path: Path) -> dict[str, Any]:
    bin_dir = tmp_path / "stubs"
    bin_dir.mkdir()
    log = tmp_path / "cutover.log"

    _write_exe(
        bin_dir / "systemctl",
        f'#!/usr/bin/env bash\nprintf "SYSTEMCTL %s\\n" "$*" >> "{log}"\nexit 0\n',
    )
    _write_exe(
        bin_dir / "docker",
        f"""#!{sys.executable}
import os, sys
with open({str(log)!r}, "a") as fh:
    fh.write("DOCKER " + " ".join(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
if "cat" in args and "config" in args:
    print("RESTIC_CONFIG_OK")
elif "snapshots" in args:
    print("[]")
elif "show archive_mode" in " ".join(args):
    print("off" if os.environ.get("FAKE_ARCHIVE_MODE_ON") != "1" else "on")
else:
    print("ok")
sys.exit(0)
""",
    )
    _write_exe(
        bin_dir / "openssl",
        "#!/usr/bin/env bash\n"
        'if [ "${1:-}" = "version" ]; then echo "OpenSSL 3.0.13 30 Jan 2024"; exit 0; fi\n'
        "exec cat\n",
    )
    _write_exe(bin_dir / "zstd", "#!/usr/bin/env bash\nexec cat\n")
    _write_exe(bin_dir / "flock", "#!/usr/bin/env bash\nexit 0\n")

    # Fake official AzCopy tarball (never downloaded over network: curl stub copies local tarball).
    tar_path = tmp_path / "fake-azcopy.tar.gz"
    bin_bytes = b"#!/usr/bin/env bash\necho 'azcopy version 10.34.4'\nexit 0\n"
    with tarfile.open(tar_path, "w:gz") as tf:
        info = tarfile.TarInfo("azcopy_linux_amd64_10.34.4/azcopy")
        info.size = len(bin_bytes)
        info.mode = 0o755
        tf.addfile(info, io.BytesIO(bin_bytes))
    _write_exe(
        bin_dir / "curl",
        f"""#!{sys.executable}
import os, shutil, sys
with open({str(log)!r}, "a") as fh:
    fh.write("CURL " + " ".join(sys.argv[1:]) + "\\n")
if os.environ.get("FAIL_CURL") == "1":
    sys.exit(22)
args = sys.argv[1:]
dest = args[args.index("-o") + 1]
shutil.copyfile(os.environ["FAKE_AZCOPY_TARBALL"], dest)
sys.exit(0)
""",
    )

    backup_root = tmp_path / "backups"
    (backup_root / "pg-restic").mkdir(parents=True)
    (backup_root / "pg-restic" / "config").write_text("restic-config-bytes", encoding="utf-8")
    (backup_root / "pg" / "base").mkdir(parents=True)
    (backup_root / "pg" / "base" / "PG_VERSION").write_text("16", encoding="utf-8")
    status_dir = backup_root / "status"
    status_dir.mkdir()
    (status_dir / "restore-points.json").write_text(
        json.dumps(
            {
                "updated_at": "2026-12-29T03:00:00Z",
                "local": [],
                "azure": [
                    {
                        "id": "2026-12-29T030000Z",
                        "manifest_blob": "db/manifest-2026-12-29T030000Z.json",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    dotenv = tmp_path / ".env"
    dotenv.write_text(
        f"DOKTOK_RESTIC_PASSWORD={CUT_RESTIC_SECRET}\n"
        f"DOKTOK_AZURE_SAS={CUT_SAS_SECRET}\n"
        f"DOKTOK_SECRETS_KEY={CUT_SECRETS_KEY}\n"
        f"DOKTOK_BACKUP_DIR={backup_root}\n",
        encoding="utf-8",
    )
    backup_env = tmp_path / "backup.env"
    backup_env_initial = f"DOKTOK_BACKUP_DIR={backup_root}\nCUSTOM_KEEP_LINE=keepme123\n"
    backup_env.write_text(backup_env_initial, encoding="utf-8")
    backup_env.chmod(0o600)

    compose_file = tmp_path / "docker-compose.prod.yml"
    compose_file.write_text("services:\n  db:\n    image: postgres:16\n", encoding="utf-8")
    unit_dir = tmp_path / "units"
    az_tmp_root = tmp_path / "az-tmp"
    az_tmp_root.mkdir()

    step_scripts: dict[str, Path] = {}
    for key, label in (
        ("BACKUP_LOCAL_SCRIPT", "step-local"),
        ("AZURE_DAILY_SCRIPT", "step-azure"),
        ("VERIFY_RESTORE_SCRIPT", "step-verify"),
    ):
        p = tmp_path / f"{label}.sh"
        _write_exe(
            p,
            "#!/usr/bin/env bash\n"
            f'printf "STEP {label} %s\\n" "$*" >> "{log}"\n'
            f'if [ "${{FAIL_STEP:-}}" = "{label}" ]; then exit 5; fi\n'
            "exit 0\n",
        )
        step_scripts[key] = p

    env = {
        "PATH": f"{bin_dir}:{Path(sys.executable).parent}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "TMPDIR": str(az_tmp_root),
        "BACKUP_ENV_FILE": str(backup_env),
        "DOKTOK_BACKUP_ENV_FILE": str(backup_env),
        "ENV_FILE": str(dotenv),
        "DOKTOK_DOTENV_FILE": str(dotenv),
        "DOKTOK_COMPOSE_FILES": str(compose_file),
        "DOKTOK_COMPOSE_ENV_FILE": str(dotenv),
        "AZCOPY_BIN": str(tmp_path / "azbin" / "azcopy"),
        "AZCOPY_URL": "https://aka.ms/downloadazcopy-v10-linux",
        "FAKE_AZCOPY_TARBALL": str(tar_path),
        "FAKE_ARCHIVE_MODE_ON": "0",
        "SYSTEMD_UNIT_DIR": str(unit_dir),
        "DOKTOK_AZURE_BASE_URL": "http://127.0.0.1:1",
        "CUTOVER_LOG": str(log),
        **{k: str(p) for k, p in step_scripts.items()},
    }
    return {
        "tmp": tmp_path,
        "env": env,
        "log": log,
        "backup_env": backup_env,
        "backup_env_initial": backup_env_initial,
        "backup_root": backup_root,
        "unit_dir": unit_dir,
        "az_tmp_root": az_tmp_root,
        "bin_dir": bin_dir,
    }


def _run_cutover(
    sb: dict[str, Any], args: list[str], extra_env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    env = dict(sb["env"])
    if extra_env:
        for k, v in extra_env.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
    return subprocess.run(
        ["bash", str(CUTOVER_SCRIPT), *args],
        env=env,
        cwd=sb["tmp"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def test_cutover_check_dry_run_json_and_zero_side_effects(cut_sandbox: dict[str, Any]) -> None:
    proc = _run_cutover(cut_sandbox, ["--check"])
    assert proc.returncode == 0, proc.stdout + proc.stderr
    report = json.loads(proc.stdout)
    assert report["mode"] == "check" and report["dry_run"] is True
    assert report["preflight"]["ok"] is True
    assert len(report["preflight"]["checks"]) >= 10
    assert len(report["planned_actions"]) >= 5
    for secret in (CUT_RESTIC_SECRET, CUT_SAS_SECRET, CUT_SECRETS_KEY):
        assert secret not in proc.stdout and secret not in proc.stderr
    assert (
        cut_sandbox["backup_env"].read_text(encoding="utf-8") == cut_sandbox["backup_env_initial"]
    )
    assert not Path(cut_sandbox["env"]["AZCOPY_BIN"]).exists()
    assert not cut_sandbox["log"].exists()


def test_cutover_prune_alone_refused(cut_sandbox: dict[str, Any]) -> None:
    proc = _run_cutover(cut_sandbox, ["--prune-legacy"])
    assert proc.returncode != 0
    assert "CONFIRM_PRUNE_LEGACY=pg" in (proc.stdout + proc.stderr)
    assert (cut_sandbox["backup_root"] / "pg").is_dir()
    assert not cut_sandbox["log"].exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="tests non-root guard")
def test_cutover_apply_requires_root_without_override(cut_sandbox: dict[str, Any]) -> None:
    proc = _run_cutover(cut_sandbox, ["--apply"])
    assert proc.returncode != 0
    assert "root" in (proc.stdout + proc.stderr)
    assert (
        cut_sandbox["backup_env"].read_text(encoding="utf-8") == cut_sandbox["backup_env_initial"]
    )


def test_cutover_apply_idempotent_key_wal_and_backup_order(cut_sandbox: dict[str, Any]) -> None:
    proc = _run_cutover(cut_sandbox, ["--apply", "--allow-non-root"])
    assert proc.returncode == 0, proc.stdout + proc.stderr

    save_lines = [
        ln
        for ln in proc.stdout.splitlines()
        if ln.startswith("SAVE THIS OFFLINE (DOKTOK_ARCHIVE_KEY): ")
    ]
    assert len(save_lines) == 1
    gen_key = save_lines[0].split(": ", 1)[1].strip()
    assert len(gen_key) >= 40

    be_text = cut_sandbox["backup_env"].read_text(encoding="utf-8")
    assert f"DOKTOK_ARCHIVE_KEY={gen_key}" in be_text
    assert "CUSTOM_KEEP_LINE=keepme123" in be_text
    assert f"DOKTOK_RESTIC_PASSWORD={CUT_RESTIC_SECRET}" in be_text
    assert f"DOKTOK_AZURE_SAS={CUT_SAS_SECRET}" in be_text
    assert stat.S_IMODE(cut_sandbox["backup_env"].stat().st_mode) == 0o600

    assert CUT_RESTIC_SECRET not in proc.stdout and CUT_SAS_SECRET not in proc.stdout
    assert gen_key not in (cut_sandbox["log"].read_text() if cut_sandbox["log"].exists() else "")

    azcopy = Path(cut_sandbox["env"]["AZCOPY_BIN"])
    assert azcopy.is_file() and os.access(azcopy, os.X_OK)

    p_path = cut_sandbox["unit_dir"] / "doktok-backup-ondemand.path"
    assert p_path.is_file()
    bd = cut_sandbox["backup_root"]
    assert f"PathExists={bd}/status/requests/backup.request" in p_path.read_text()

    log = cut_sandbox["log"].read_text()
    assert "disable --now" in log and "doktok-azure-sync.timer" in log
    assert "ALTER SYSTEM SET archive_mode = 'off';" in log
    assert "up -d --no-deps db" in log
    dot_after = Path(cut_sandbox["env"]["DOKTOK_DOTENV_FILE"]).read_text()
    assert "DOKTOK_PG_ARCHIVE_MODE=off" in dot_after
    i_local = log.index("STEP step-local")
    i_azure = log.index("STEP step-azure")
    i_verify = log.index("STEP step-verify --sample-hashes 20")
    assert i_local < i_azure < i_verify
    assert list(cut_sandbox["az_tmp_root"].glob("doktok-azcopy.*")) == []

    # Second --apply is idempotent: no key regeneration/print, no azcopy re-download.
    log_before_curl = log.count("CURL ")
    proc2 = _run_cutover(cut_sandbox, ["--apply", "--allow-non-root"])
    assert proc2.returncode == 0, proc2.stdout + proc2.stderr
    assert "SAVE THIS OFFLINE" not in proc2.stdout
    assert f"DOKTOK_ARCHIVE_KEY={gen_key}" in cut_sandbox["backup_env"].read_text()
    assert cut_sandbox["log"].read_text().count("CURL ") == log_before_curl

    # --keep-pgbackrest-wal skips archive_mode change.
    cut_sandbox["log"].write_text("", encoding="utf-8")
    proc3 = _run_cutover(cut_sandbox, ["--apply", "--allow-non-root", "--keep-pgbackrest-wal"])
    assert proc3.returncode == 0, proc3.stdout + proc3.stderr
    log3 = cut_sandbox["log"].read_text()
    assert "archive_mode = 'off'" not in log3
    assert "--keep-pgbackrest-wal" in proc3.stdout


def test_cutover_apply_stops_on_failed_backup_without_pruning(cut_sandbox: dict[str, Any]) -> None:
    proc = _run_cutover(
        cut_sandbox,
        ["--apply", "--allow-non-root", "--prune-legacy"],
        extra_env={"FAIL_STEP": "step-local", "CONFIRM_PRUNE_LEGACY": "pg"},
    )
    assert proc.returncode != 0
    log = cut_sandbox["log"].read_text()
    assert "STEP step-local" in log
    assert "STEP step-azure" not in log and "STEP step-verify" not in log
    assert (cut_sandbox["backup_root"] / "pg").is_dir()


def test_cutover_prune_legacy_confirmation_and_safe_deletion(cut_sandbox: dict[str, Any]) -> None:
    # Unconfirmed --verify-now --prune-legacy runs verify pipeline then refuses to delete.
    p1 = _run_cutover(cut_sandbox, ["--verify-now", "--prune-legacy", "--allow-non-root"])
    assert p1.returncode == 4, p1.stdout + p1.stderr
    assert "CONFIRM_PRUNE_LEGACY=pg" in (p1.stdout + p1.stderr)
    assert (cut_sandbox["backup_root"] / "pg").is_dir()
    log1 = cut_sandbox["log"].read_text()
    assert "STEP step-local" in log1 and "STEP step-verify" in log1

    # Confirmed run deletes ONLY <BACKUP_DIR>/pg after verification, leaving pg-restic intact.
    p2 = _run_cutover(
        cut_sandbox,
        ["--verify-now", "--prune-legacy", "--allow-non-root"],
        extra_env={"CONFIRM_PRUNE_LEGACY": "pg"},
    )
    assert p2.returncode == 0, p2.stdout + p2.stderr
    pg_kept = cut_sandbox["backup_root"] / "pg"
    assert pg_kept.is_dir() and list(pg_kept.iterdir()) == []
    assert (cut_sandbox["backup_root"] / "pg-restic" / "config").is_file()
    assert "doktok-pg-wal-freshness.timer" in cut_sandbox["log"].read_text()


def test_secrets_fp_cli_with_custom_env_name_never_prints_secret(tmp_path: Path) -> None:
    secret_val = "super-private-token-value-42"  # pragma: allowlist secret
    proc = subprocess.run(
        [
            sys.executable,
            str(SECRETS_FP_SCRIPT),
            "--name",
            "MY_OTHER_SECRET",
            "--dotenv",
            "/nonexistent",
        ],
        env=dict(os.environ, MY_OTHER_SECRET=secret_val, DOKTOK_DOTENV_FILE="/nonexistent"),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert len(proc.stdout.strip()) == 64
    assert secret_val not in proc.stdout and secret_val not in proc.stderr


def test_cutover_aborts_when_archive_mode_still_on(cut_sandbox: dict[str, Any]) -> None:
    proc = _run_cutover(
        cut_sandbox,
        ["--apply", "--allow-non-root"],
        extra_env={"FAKE_ARCHIVE_MODE_ON": "1"},
    )
    assert proc.returncode != 0
    assert "STEP step-local" not in cut_sandbox["log"].read_text()
    # compose yaml parameterization test
    compose_text = (Path(__file__).resolve().parents[3] / "docker-compose.prod.yml").read_text()
    assert "archive_mode=${DOKTOK_PG_ARCHIVE_MODE:-on}" in compose_text


def test_cutover_verify_now_exports_backup_env_before_pipeline(
    cut_sandbox: dict[str, Any],
) -> None:
    first = _run_cutover(cut_sandbox, ["--apply", "--allow-non-root"])
    assert first.returncode == 0, first.stdout + first.stderr

    # Operator later runs the standalone prune/verify mode (fresh process env without secrets).
    tmp = Path(cut_sandbox["tmp"])
    seen_log = tmp / "env_seen.log"
    for label, extra in (
        ("step-local", "${DOKTOK_RESTIC_PASSWORD:-}"),
        ("step-azure", "${DOKTOK_ARCHIVE_KEY:-}|${DOKTOK_AZURE_SAS:-}"),
    ):
        _write_exe(
            tmp / f"{label}.sh",
            "#!/usr/bin/env bash\n"
            f'printf "ENV {label} val=%s\n" "{extra}" >> "{seen_log}"\n'
            "exit 0\n",
        )
    cut_sandbox["log"].write_text("", encoding="utf-8")
    proc = _run_cutover(
        cut_sandbox,
        ["--verify-now", "--prune-legacy", "--allow-non-root"],
        extra_env={"CONFIRM_PRUNE_LEGACY": "pg"},
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    text = seen_log.read_text(encoding="utf-8")
    # Both secret values came from backup.env into the child scripts' environment.
    assert f"ENV step-local val={CUT_RESTIC_SECRET}" in text
    az_line = next(ln for ln in text.splitlines() if ln.startswith("ENV step-azure "))
    val = az_line.split("val=", 1)[1]
    parts = val.split("|")
    assert len(parts) == 2 and parts[0] and parts[1]  # archive key and SAS both non-empty
    log = cut_sandbox["log"].read_text()
    assert "STEP step-verify" in log


def _env_upsert_python_src() -> str:
    text = CUTOVER_SCRIPT.read_text(encoding="utf-8")
    start = text.index("_env_upsert_json() {")
    body_start = text.index("<<'EOF'\n", start) + len("<<'EOF'\n")
    body_end = text.index("\nEOF\n", body_start) + 1
    return text[body_start:body_end]


def test_env_upsert_preserves_existing_owner_and_mode_and_new_file(
    tmp_path: Path,
) -> None:
    target = tmp_path / ".env"
    target.write_text("KEEP=yes\nCHANGE=old\n", encoding="utf-8")
    target.chmod(0o640)
    before = target.stat()

    updates = json.dumps({"CHANGE": "new", "ADDED": "1"})
    env = dict(os.environ, SUDO_UID="424242", SUDO_GID="424242")
    proc = subprocess.run(
        ["python3", "-c", _env_upsert_python_src(), str(target)],
        env=dict(env, CUTOVER_UPDATES_JSON=updates),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    st = target.stat()
    assert st.st_uid == before.st_uid == os.geteuid()
    assert st.st_gid == before.st_gid
    assert stat.S_IMODE(st.st_mode) == 0o640
    assert "CHANGE=new" in target.read_text() and "KEEP=yes" in target.read_text()

    new_target = tmp_path / "new-backup.env"
    proc2 = subprocess.run(
        ["python3", "-c", _env_upsert_python_src(), str(new_target)],
        env=dict(env, CUTOVER_UPDATES_JSON=json.dumps({"A": "b"})),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc2.returncode == 0, proc2.stderr
    assert stat.S_IMODE(new_target.stat().st_mode) == 0o600
    assert new_target.stat().st_uid == os.geteuid()
    assert new_target.read_text(encoding="utf-8") == "A=b\n"
    assert list(tmp_path.glob(".backup-env.*.tmp")) == []


def test_env_upsert_simulated_root_chowns_existing_and_sudo_new(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / ".env"
    target.write_text("A=1\n", encoding="utf-8")
    target.chmod(0o600)
    chown_calls: list[tuple[str, int, int]] = []

    def fake_chown(path: str | os.PathLike[str], uid: int, gid: int) -> None:
        chown_calls.append((str(path), uid, gid))

    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "chown", fake_chown)
    monkeypatch.setenv("SUDO_UID", "12345")
    monkeypatch.setenv("SUDO_GID", "12346")
    monkeypatch.setenv("CUTOVER_UPDATES_JSON", json.dumps({"A": "2"}))
    monkeypatch.setattr(sys, "argv", ["env_upsert", str(target)])

    namespace: dict[str, Any] = {"__name__": "env_upsert_test"}
    exec(compile(_env_upsert_python_src(), "env_upsert", "exec"), namespace)
    assert chown_calls and chown_calls[-1][1:] == (target.stat().st_uid, target.stat().st_gid)

    chown_calls.clear()
    new_target = tmp_path / "brand-new.env"
    monkeypatch.setattr(sys, "argv", ["env_upsert", str(new_target)])
    exec(compile(_env_upsert_python_src(), "env_upsert", "exec"), namespace)
    assert chown_calls and chown_calls[-1][1:] == (12345, 12346)
    assert stat.S_IMODE(new_target.stat().st_mode) == 0o600
    assert list(tmp_path.glob(".backup-env.*.tmp")) == []
