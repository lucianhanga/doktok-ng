"""Unit tests for deploy/azure_blob_io.py against a local mock Azure Blob HTTP server."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
MODULE_PATH = REPO_ROOT / "deploy" / "azure_blob_io.py"

# SAS sig with characters that break if re-encoded (%2B, %2F, %3D).
RAW_SIG = "AbC%2B123%2Fxyz%3D%3D"
SAS = f"sv=2026-02-06&sr=c&sig={RAW_SIG}"


class MockAzure:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.staged: dict[tuple[str, str], bytes] = {}
        self.versions: dict[str, list[tuple[str, bytes]]] = {}
        self.puts: list[dict[str, Any]] = []
        self.raw_queries: list[str] = []
        self.fail_block_times = 0
        self.block_attempts = 0
        self.marker_calls = 0
        self.version_counter = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                pass

            def _ok(self, code: int, body: bytes = b"", ctype: str = "application/xml") -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def _sas_ok(self) -> bool:
                raw = self.path.split("?", 1)[1] if "?" in self.path else ""
                outer.raw_queries.append(raw)
                return f"sig={RAW_SIG}" in raw

            def do_PUT(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                parsed = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if not self._sas_ok():
                    self._ok(403, b"bad sig")
                    return
                if qs.get("comp") == ["block"]:
                    outer.block_attempts += 1
                    if outer.fail_block_times > 0:
                        outer.fail_block_times -= 1
                        self._ok(503, b"<Error><Code>ServerBusy</Code></Error>")
                        return
                    block_id = qs["blockid"][0]
                    name = parsed.path.lstrip("/").removeprefix("container/")
                    outer.staged[(name, block_id)] = body
                    self._ok(201)
                    return
                if qs.get("comp") == ["blocklist"]:
                    assert "x-ms-blob-type" not in {k.lower() for k in self.headers}, dict(
                        self.headers
                    )
                    outer.puts.append(
                        {
                            "kind": "blocklist",
                            "headers": dict(self.headers),
                            "body": body,
                            "path": parsed.path,
                        }
                    )
                    import xml.etree.ElementTree as ET

                    root = ET.fromstring(body)
                    content = bytearray()
                    for el in root.iter():
                        if el.tag.endswith("Latest") and el.text:
                            name0 = parsed.path.lstrip("/").removeprefix("container/")
                            key = (name0, el.text)
                            assert key in outer.staged, f"missing staged block {el.text}"
                            content.extend(outer.staged[key])
                    name = parsed.path.lstrip("/").removeprefix("container/")
                    outer.version_counter += 1
                    vid = f"v{outer.version_counter:04d}"
                    outer.blobs[name] = bytes(content)
                    outer.versions.setdefault(name, []).append((vid, bytes(content)))
                    self.send_response(201)
                    self.send_header("x-ms-version-id", vid)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                # Single Put Blob
                assert self.headers.get("x-ms-blob-type") == "BlockBlob"
                name = parsed.path.lstrip("/").removeprefix("container/")
                outer.blobs[name] = body
                outer.version_counter += 1
                vid = f"v{outer.version_counter:04d}"
                outer.versions.setdefault(name, []).append((vid, body))
                outer.puts.append(
                    {"kind": "blob", "path": parsed.path, "headers": dict(self.headers)}
                )
                self.send_response(201)
                self.send_header("x-ms-version-id", vid)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                qs = urllib.parse.parse_qs(parsed.query)
                if not self._sas_ok():
                    self._ok(403, b"bad sig")
                    return
                if qs.get("comp") == ["list"]:
                    outer.marker_calls += 1
                    marker = qs.get("marker", [""])[0]
                    names = sorted(n for n in outer.blobs if not n.startswith("__"))
                    prefix = qs.get("prefix", [""])[0]
                    names = [n for n in names if n.startswith(prefix)]
                    if outer.marker_calls == 1 and len(names) > 1 and not marker:
                        first = names[:1]
                        items = "".join(
                            f"<Blob><Name>{n}</Name><Properties><Content-Length>"
                            f"{len(outer.blobs[n])}</Content-Length></Properties></Blob>"
                            for n in first
                        )
                        body = (
                            "<?xml version='1.0'?><EnumerationResults>"
                            f"<Blobs>{items}</Blobs><NextMarker>page2</NextMarker>"
                            "</EnumerationResults>"
                        ).encode()
                    else:
                        use = [n for n in names if n > marker] if marker == "page2" else names
                        if marker == "page2" and len(names) > 1:
                            # return all after first sorted name
                            use = names[1:]
                        items = "".join(
                            f"<Blob><Name>{n}</Name><Properties><Content-Length>"
                            f"{len(outer.blobs[n])}</Content-Length></Properties></Blob>"
                            for n in use
                        )
                        body = (
                            "<?xml version='1.0'?><EnumerationResults>"
                            f"<Blobs>{items}</Blobs><NextMarker></NextMarker>"
                            "</EnumerationResults>"
                        ).encode()
                    self._ok(200, body)
                    return
                name = parsed.path.lstrip("/").removeprefix("container/")
                vid = qs.get("versionid", [None])[0]
                if vid:
                    for v_id, data in outer.versions.get(name, []):
                        if v_id == vid:
                            self._ok(200, data, "application/octet-stream")
                            return
                    self._ok(404)
                    return
                if name not in outer.blobs:
                    self._ok(404)
                    return
                self._ok(200, outer.blobs[name], "application/octet-stream")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}/container"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def azure() -> Any:
    m = MockAzure()
    try:
        yield m
    finally:
        m.close()


def _load_bio() -> Any:
    spec = importlib.util.spec_from_file_location("azure_blob_io", MODULE_PATH)
    assert spec is not None and spec.loader is not None
    m = importlib.util.module_from_spec(spec)
    sys.modules["azure_blob_io"] = m
    spec.loader.exec_module(m)
    return m


bio: Any = _load_bio()


def test_upload_stream_multiblock_sas_verbatim_and_no_blob_type_on_blocklist(azure: Any) -> None:
    payload = b"abcdefghij" * 17  # 170 bytes -> 3 blocks of 64
    result = bio.upload_stream_from_stdin(
        "acct",
        "cont",
        "db/test.bin",
        SAS,
        chunk_size=64,
        base_url=azure.base_url,
        stream=io.BytesIO(payload),
        backoff_base=0.001,
    )
    assert result == {
        "bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "blocks": 3,
    }
    assert azure.blobs["db/test.bin"] == payload
    assert all(f"sig={RAW_SIG}" in q for q in azure.raw_queries)
    assert all("%252B" not in q and "%253D" not in q for q in azure.raw_queries)
    block_puts = [p for p in azure.puts if p["kind"] == "blocklist"]
    assert len(block_puts) == 1
    assert block_puts[0]["headers"].get("Content-Type") == "application/xml"
    assert b"<Latest>" in block_puts[0]["body"]
    # Put Block requests must NOT require x-ms-blob-type and blockids must be equal length base64
    raw_block_qs = [q for q in azure.raw_queries if "comp=block&" in q]
    assert len(raw_block_qs) == 3
    bids = [urllib.parse.parse_qs(q)["blockid"][0] for q in raw_block_qs]
    assert len({len(b) for b in bids}) == 1
    assert bids == sorted(bids)


def test_upload_stream_retries_503_then_succeeds(azure: Any) -> None:
    azure.fail_block_times = 2
    res = bio.upload_stream_from_stdin(
        "a",
        "c",
        "db/retry.bin",
        SAS,
        chunk_size=16,
        base_url=azure.base_url,
        stream=io.BytesIO(b"z" * 20),
        backoff_base=0.001,
    )
    assert res["bytes"] == 20
    assert azure.block_attempts == 4  # 2 failed + 2 succeeded for 2 blocks


def test_upload_stream_fails_after_retries(azure: Any) -> None:
    azure.fail_block_times = 10
    with pytest.raises(RuntimeError):
        bio.upload_stream_from_stdin(
            "a",
            "c",
            "db/fail.bin",
            SAS,
            chunk_size=16,
            base_url=azure.base_url,
            stream=io.BytesIO(b"z" * 20),
            backoff_base=0.001,
        )
    assert "db/fail.bin" not in azure.blobs


def test_put_json_get_json_download_and_sha_mismatch(azure: Any, tmp_path: Path) -> None:
    obj = {"created_at": "2026-12-30T03:30:00Z", "n": 3}
    bio.put_json("db/manifest-x.json", obj, SAS, base_url=azure.base_url)
    assert bio.get_json("db/manifest-x.json", SAS, base_url=azure.base_url) == obj

    data = b"hello encrypted world" * 100
    bio.put_bytes("db/blob.bin", data, SAS, base_url=azure.base_url)
    dest = tmp_path / "dl.bin"
    digest = hashlib.sha256(data).hexdigest()
    res = bio.download_stream_to_file(
        "db/blob.bin", SAS, str(dest), expected_sha256=digest, base_url=azure.base_url
    )
    assert res["bytes"] == len(data) and dest.read_bytes() == data

    bad_dest = tmp_path / "bad.bin"
    with pytest.raises(ValueError):
        bio.download_stream_to_file(
            "db/blob.bin", SAS, str(bad_dest), expected_sha256="0" * 64, base_url=azure.base_url
        )
    assert not bad_dest.exists()


def test_download_version_and_list_pagination(azure: Any, tmp_path: Path) -> None:
    bio.put_bytes("objects/t/a.pdf", b"v1", SAS, base_url=azure.base_url)
    bio.put_bytes("objects/t/a.pdf", b"v2", SAS, base_url=azure.base_url)
    bio.put_bytes("objects/t/b.pdf", b"b", SAS, base_url=azure.base_url)
    dest = tmp_path / "old.pdf"
    bio.download_version(
        "objects/t/a.pdf", "v0001", SAS, dest_path=str(dest), base_url=azure.base_url
    )
    assert dest.read_bytes() == b"v1"

    blobs = bio.list_blobs("objects/", SAS, base_url=azure.base_url)
    names = {b["name"] for b in blobs}
    assert {"objects/t/a.pdf", "objects/t/b.pdf"} <= names
    assert azure.marker_calls >= 2


def test_cli_upload_and_put_json_read_sas_from_env_not_argv(azure: Any) -> None:
    env = {"PATH": "/usr/bin:/bin", "DOKTOK_AZURE_SAS": SAS}
    p = subprocess.run(
        [
            sys.executable,
            str(MODULE_PATH),
            "upload-stream",
            "--account",
            "a",
            "--container",
            "c",
            "--blob",
            "db/cli.bin",
            "--sas-env",
            "DOKTOK_AZURE_SAS",
            "--chunk-size",
            "32",
            "--base-url",
            azure.base_url,
        ],
        input=b"q" * 100,
        capture_output=True,
        env=env,
    )
    assert p.returncode == 0, p.stderr
    summary = json.loads(p.stdout)
    assert summary["bytes"] == 100 and summary["blocks"] == 4
    assert b"AbC%2B" not in p.stderr and RAW_SIG.encode() not in p.stdout

    p2 = subprocess.run(
        [
            sys.executable,
            str(MODULE_PATH),
            "put-json",
            "--account",
            "a",
            "--container",
            "c",
            "--blob",
            "db/m.json",
            "--sas-env",
            "DOKTOK_AZURE_SAS",
            "--stdin",
            "--base-url",
            azure.base_url,
        ],
        input=b'{"hello":"world"}',
        capture_output=True,
        env=env,
    )
    assert p2.returncode == 0, p2.stderr
    assert azure.blobs["db/m.json"] == b'{"hello":"world"}'


def test_cli_put_json_key_alias_and_get_latest_manifest(azure: Any) -> None:
    env = {"PATH": "/usr/bin:/bin", "DOKTOK_AZURE_SAS": SAS}
    common = [
        "--account",
        "a",
        "--container",
        "c",
        "--sas-env",
        "DOKTOK_AZURE_SAS",
        "--base-url",
        azure.base_url,
    ]
    for name, payload in (
        ("db/manifest-2026-12-29T030000Z.json", b'{"day":29}'),
        ("db/manifest-2026-12-30T030000Z.json", b'{"day":30}'),
    ):
        r = subprocess.run(
            [sys.executable, str(MODULE_PATH), "put-json", *common, "--key", name, "--stdin"],
            input=payload,
            capture_output=True,
            env=env,
        )
        assert r.returncode == 0, r.stderr
    p = subprocess.run(
        [sys.executable, str(MODULE_PATH), "get-latest-manifest", *common],
        capture_output=True,
        env=env,
    )
    assert p.returncode == 0, p.stderr
    assert json.loads(p.stdout) == {"day": 30}
    p2 = subprocess.run(
        [sys.executable, str(MODULE_PATH), "get-latest-manifest", *common, "--date", "2026-12-29"],
        capture_output=True,
        env=env,
    )
    assert p2.returncode == 0, p2.stderr
    assert json.loads(p2.stdout) == {"day": 29}
