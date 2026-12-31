"""Tests for deploy/restore-azure-objects.py (#1375): sample/all restore, pagination, resume,
path-traversal and unsafe destination guards, SAS redaction in error messages."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "deploy" / "restore-azure-objects.py"
SAS = "sv=2026-01-01&sig=fake-sas-secret-1375"  # pragma: allowlist secret


class FakeAzure:
    def __init__(self, blobs: dict[str, bytes]) -> None:
        self.blobs = blobs
        self.blob_gets: list[str] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a: object) -> None:
                pass

            def do_GET(self) -> None:
                u = urlsplit(self.path)
                qs = parse_qs(u.query)
                if qs.get("comp") == ["list"]:
                    marker = qs.get("marker", [""])[0]
                    prefix = qs.get("prefix", [""])[0]
                    names = [n for n in sorted(outer.blobs) if n.startswith(prefix)]
                    # Two pages: first half then second half via NextMarker.
                    mid = (len(names) + 1) // 2
                    if marker == "page2":
                        chunk, nxt = names[mid:], ""
                    else:
                        chunk, nxt = names[:mid], "page2" if mid < len(names) else ""
                    items = "".join(
                        f"<Blob><Name>{n}</Name><Properties><Content-Length>{len(outer.blobs[n])}</Content-Length></Properties></Blob>"
                        for n in chunk
                    )
                    body = (
                        f"<?xml version='1.0'?><EnumerationResults><Blobs>{items}</Blobs>"
                        f"<NextMarker>{nxt}</NextMarker></EnumerationResults>"
                    ).encode()
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                name = u.path.lstrip("/")
                if name.startswith("cont/"):
                    name = name[len("cont/") :]
                if name not in outer.blobs:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = outer.blobs[name]
                outer.blob_gets.append(name)
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/cont"

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, DOKTOK_AZURE_SAS=SAS)
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.fixture
def fake_azure() -> Iterator[FakeAzure]:
    blobs = {
        f"objects/dev/docs.active/doc{i:02d}/original.pdf": (f"pdf-bytes-{i}" * (i + 5)).encode()
        for i in range(10)
    }
    blobs["objects/other/docs.active/x1/original.pdf"] = b"other-tenant-file"
    srv = FakeAzure(blobs)
    try:
        yield srv
    finally:
        srv.close()


def test_sample_downloads_spread_files_and_resume_skips_existing(
    fake_azure: FakeAzure, tmp_path: Path
) -> None:
    dest = tmp_path / "recovered"
    p = _run(["--sample", "4", "--dest", str(dest), "--base-url", fake_azure.url])
    assert p.returncode == 0, p.stderr
    summary = json.loads(p.stdout)
    assert summary["matched_objects"] == 11
    assert summary["downloaded"] == 4 and summary["skipped_existing"] == 0
    assert SAS not in p.stdout and SAS not in p.stderr

    files = list(dest.rglob("original.pdf"))
    assert len(files) == 4
    for f in files:
        assert f.relative_to(dest).parts[0] in ("dev", "other")
        assert stat.S_IMODE(f.stat().st_mode) == 0o600

    gets_before = list(fake_azure.blob_gets)
    p2 = _run(["--sample", "4", "--dest", str(dest), "--base-url", fake_azure.url])
    assert p2.returncode == 0
    summary2 = json.loads(p2.stdout)
    assert summary2["downloaded"] == 0 and summary2["skipped_existing"] == 4
    assert fake_azure.blob_gets == gets_before


def test_all_with_tenant_filter_downloads_only_that_tenant(
    fake_azure: FakeAzure, tmp_path: Path
) -> None:
    dest = tmp_path / "dev-only"
    p = _run(["--all", "--tenant", "dev", "--dest", str(dest), "--base-url", fake_azure.url])
    assert p.returncode == 0, p.stderr
    summary = json.loads(p.stdout)
    assert summary["downloaded"] == 10 and summary["matched_objects"] == 10
    assert (dest / "dev" / "docs.active" / "doc00" / "original.pdf").is_file()
    assert not (dest / "other").exists()


def test_unsafe_dest_and_traversal_refused(tmp_path: Path) -> None:
    assert _run(["--all", "--dest", "/"]).returncode == 2

    srv = FakeAzure({"objects/../escape.pdf": b"evil"})
    try:
        dest = tmp_path / "safe"
        p = _run(["--all", "--dest", str(dest), "--base-url", srv.url])
        assert p.returncode == 1
        assert not (tmp_path / "escape.pdf").exists()
        assert SAS not in p.stderr
    finally:
        srv.close()
