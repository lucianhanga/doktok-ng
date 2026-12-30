#!/usr/bin/env python3
"""Stdlib-only Azure Blob block uploader / reader (container SAS, no Delete permission needed).

Key rules (verified live against storage account doktokng):
- SAS query values are already percent-encoded: append ``sas`` verbatim after our own encoded
  query parameters (NEVER parse + urlencode the SAS again).
- ``comp=block`` needs no x-ms-blob-type header; ``comp=blocklist`` MUST NOT carry x-ms-blob-type
  (Azure 2026-02-06 returns 400 InvalidHeaderValue if it is present).
- Single small blob PUT (put_bytes / put_json) DOES send ``x-ms-blob-type: BlockBlob``.
- Secrets are passed via environment variable names in the CLI (``--sas-env``), never in argv.
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import http.client
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, BinaryIO

DEFAULT_CHUNK_SIZE = 8 * 1024 * 1024
RETRY_HTTP_CODES = {408, 429}


def _resolve_base_url(account: str | None, container: str | None, base_url: str | None) -> str:
    explicit = base_url or os.environ.get("DOKTOK_AZURE_BASE_URL")
    if explicit:
        return explicit.rstrip("/")
    acct = account or os.environ.get("DOKTOK_AZURE_ACCOUNT") or ""
    cont = container or os.environ.get("DOKTOK_AZURE_CONTAINER") or ""
    if not acct or not cont:
        raise ValueError(
            "account and container are required (or set base_url / DOKTOK_AZURE_BASE_URL)"
        )
    return f"https://{acct}.blob.core.windows.net/{cont}"


def _blob_url(base_url: str, blob_name: str, params: list[tuple[str, str]], sas: str) -> str:
    path = f"/{urllib.parse.quote(blob_name.lstrip('/'), safe='/')}" if blob_name else ""
    query = urllib.parse.urlencode(params)
    sas_clean = sas[1:] if sas.startswith("?") else sas
    combined = "&".join(part for part in (query, sas_clean) if part)
    url = f"{base_url}{path}"
    return f"{url}?{combined}" if combined else url


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _safe_error(exc: Exception, url: str, sas: str) -> RuntimeError:
    path = url.split("?", 1)[0]
    msg = str(exc).replace(sas, "***") if sas else str(exc)
    return RuntimeError(f"{type(exc).__name__} on {path}: {msg}")


def _request_bytes(
    method: str,
    url: str,
    sas: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    retries: int = 3,
    backoff_base: float = 1.0,
    timeout: float = 300.0,
) -> bytes:
    hdrs = dict(headers or {})
    if data is not None and "Content-Type" not in hdrs:
        hdrs["Content-Type"] = "application/octet-stream"
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body: bytes = resp.read()
                return body
        except urllib.error.HTTPError as e:
            with contextlib.suppress(OSError):
                e.read()
            code = e.code
            if (code in RETRY_HTTP_CODES or code >= 500) and attempt < retries:
                time.sleep(backoff_base * (2**attempt))
                continue
            raise RuntimeError(f"Azure HTTP {code} on {method} {url.split('?', 1)[0]}") from None
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError) as e:
            if attempt < retries:
                time.sleep(backoff_base * (2**attempt))
                continue
            raise _safe_error(e, url, sas) from None
    raise RuntimeError("unreachable retry loop")


def upload_stream_from_stdin(
    account: str,
    container: str,
    blob_name: str,
    sas: str,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    max_workers: int = 1,
    *,
    base_url: str | None = None,
    stream: BinaryIO | None = None,
    retries: int = 3,
    backoff_base: float = 1.0,
    timeout: float = 300.0,
) -> dict[str, Any]:
    """Stream blocks from stdin (or ``stream``) to Azure Block Blob, committing via BlockList.

    Sequential uploads keep peak memory bounded to one ``chunk_size`` buffer and preserve simple
    block ordering; ``max_workers`` is accepted for API compatibility (values >1 still upload in
    deterministic sequential order unless parallel staging is added).
    """
    del max_workers
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    base = _resolve_base_url(account, container, base_url)
    src = stream if stream is not None else sys.stdin.buffer
    digest = hashlib.sha256()
    total_bytes = 0
    block_ids: list[str] = []
    index = 0
    while True:
        chunk = src.read(chunk_size)
        if not chunk:
            break
        block_id = base64.b64encode(f"blk-{index:010d}".encode("ascii")).decode("ascii")
        index += 1
        url = _blob_url(base, blob_name, [("comp", "block"), ("blockid", block_id)], sas)
        _request_bytes(
            "PUT",
            url,
            sas,
            data=chunk,
            headers={"Content-Type": "application/octet-stream"},
            retries=retries,
            backoff_base=backoff_base,
            timeout=timeout,
        )
        digest.update(chunk)
        total_bytes += len(chunk)
        block_ids.append(block_id)

    root = ET.Element("BlockList")
    for bid in block_ids:
        el = ET.SubElement(root, "Latest")
        el.text = bid
    xml_body = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    list_url = _blob_url(base, blob_name, [("comp", "blocklist")], sas)
    _request_bytes(
        "PUT",
        list_url,
        sas,
        data=xml_body,
        # NO x-ms-blob-type on comp=blocklist (Azure returns 400 InvalidHeaderValue otherwise).
        headers={"Content-Type": "application/xml"},
        retries=retries,
        backoff_base=backoff_base,
        timeout=timeout,
    )
    return {"bytes": total_bytes, "sha256": digest.hexdigest(), "blocks": len(block_ids)}


def put_bytes(
    blob_name: str,
    data: bytes,
    sas: str,
    content_type: str = "application/octet-stream",
    *,
    account: str | None = None,
    container: str | None = None,
    base_url: str | None = None,
    retries: int = 3,
    backoff_base: float = 1.0,
    timeout: float = 120.0,
) -> None:
    base = _resolve_base_url(account, container, base_url)
    url = _blob_url(base, blob_name, [], sas)
    _request_bytes(
        "PUT",
        url,
        sas,
        data=data,
        headers={"Content-Type": content_type, "x-ms-blob-type": "BlockBlob"},
        retries=retries,
        backoff_base=backoff_base,
        timeout=timeout,
    )


def get_bytes(
    blob_name: str,
    sas: str,
    *,
    account: str | None = None,
    container: str | None = None,
    base_url: str | None = None,
    versionid: str | None = None,
    retries: int = 3,
    backoff_base: float = 1.0,
) -> bytes:
    base = _resolve_base_url(account, container, base_url)
    params = [("versionid", versionid)] if versionid else []
    url = _blob_url(base, blob_name, params, sas)
    return _request_bytes("GET", url, sas, retries=retries, backoff_base=backoff_base)


def put_json(
    blob_name: str,
    obj: Any,
    sas: str,
    *,
    account: str | None = None,
    container: str | None = None,
    base_url: str | None = None,
) -> None:
    payload = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    put_bytes(
        blob_name,
        payload,
        sas,
        "application/json",
        account=account,
        container=container,
        base_url=base_url,
    )


def get_json(
    blob_name: str,
    sas: str,
    *,
    account: str | None = None,
    container: str | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    data = json.loads(
        get_bytes(blob_name, sas, account=account, container=container, base_url=base_url)
    )
    if not isinstance(data, dict):
        raise ValueError(f"expected JSON object in {blob_name}")
    return data


def download_stream_to_file(
    blob_name: str,
    sas: str,
    dest_path: str,
    expected_sha256: str | None = None,
    *,
    account: str | None = None,
    container: str | None = None,
    base_url: str | None = None,
    versionid: str | None = None,
    retries: int = 3,
    backoff_base: float = 1.0,
    timeout: float = 600.0,
) -> dict[str, Any]:
    """Stream a blob to ``dest_path`` atomically (temp sibling + os.replace) and verify SHA-256."""
    base = _resolve_base_url(account, container, base_url)
    params = [("versionid", versionid)] if versionid else []
    url = _blob_url(base, blob_name, params, sas)
    dest_dir = os.path.dirname(os.path.abspath(dest_path))
    os.makedirs(dest_dir, exist_ok=True)
    for attempt in range(retries + 1):
        fd, tmp_name = tempfile.mkstemp(dir=dest_dir, prefix=".dl-", suffix=".part")
        try:
            req = urllib.request.Request(url, method="GET")
            digest = hashlib.sha256()
            n = 0
            with os.fdopen(fd, "wb") as out, urllib.request.urlopen(req, timeout=timeout) as resp:
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    digest.update(chunk)
                    n += len(chunk)
            got = digest.hexdigest()
            if expected_sha256 and got.lower() != expected_sha256.lower():
                os.unlink(tmp_name)
                raise ValueError(
                    f"SHA-256 mismatch for {blob_name}: got {got}, expected {expected_sha256}"
                )
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, dest_path)
            return {"bytes": n, "sha256": got}
        except urllib.error.HTTPError as e:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            code = e.code
            if (code in RETRY_HTTP_CODES or code >= 500) and attempt < retries:
                time.sleep(backoff_base * (2**attempt))
                continue
            raise RuntimeError(f"Azure HTTP {code} on GET {url.split('?', 1)[0]}") from None
        except (urllib.error.URLError, TimeoutError, http.client.HTTPException, OSError) as e:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            if attempt < retries:
                time.sleep(backoff_base * (2**attempt))
                continue
            raise _safe_error(e, url, sas) from None
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise
    raise RuntimeError("unreachable retry loop")


def download_version(
    blob_name: str,
    versionid: str,
    sas: str,
    dest_path: str,
    *,
    account: str | None = None,
    container: str | None = None,
    base_url: str | None = None,
) -> dict[str, Any]:
    return download_stream_to_file(
        blob_name,
        sas,
        dest_path,
        account=account,
        container=container,
        base_url=base_url,
        versionid=versionid,
    )


def list_blobs(
    prefix: str,
    sas: str,
    *,
    account: str | None = None,
    container: str | None = None,
    base_url: str | None = None,
    retries: int = 3,
    backoff_base: float = 1.0,
) -> list[dict[str, Any]]:
    base = _resolve_base_url(account, container, base_url)
    results: list[dict[str, Any]] = []
    marker = ""
    seen_markers: set[str] = set()
    while True:
        params = [("restype", "container"), ("comp", "list"), ("prefix", prefix)]
        if marker:
            params.append(("marker", marker))
        url = _blob_url(base, "", params, sas)
        body = _request_bytes("GET", url, sas, retries=retries, backoff_base=backoff_base)
        root = ET.fromstring(body)
        for blob_el in root.iter():
            if _local_name(blob_el.tag) != "Blob":
                continue
            fields: dict[str, str] = {}
            for child in blob_el.iter():
                ln = _local_name(child.tag)
                if ln in ("Name", "Content-Length", "VersionId", "Last-Modified", "Creation-Time"):
                    fields[ln] = child.text or ""
            results.append(
                {
                    "name": fields.get("Name", ""),
                    "size": int(fields.get("Content-Length") or 0),
                    "version_id": fields.get("VersionId", ""),
                    "last_modified": fields.get("Last-Modified", ""),
                    "creation_time": fields.get("Creation-Time", ""),
                }
            )
        next_marker = ""
        for el in root.iter():
            if _local_name(el.tag) == "NextMarker":
                next_marker = (el.text or "").strip()
                break
        if not next_marker or next_marker in seen_markers:
            break
        seen_markers.add(next_marker)
        marker = next_marker
    return results


def _add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--account", default=os.environ.get("DOKTOK_AZURE_ACCOUNT"))
    p.add_argument("--container", default=os.environ.get("DOKTOK_AZURE_CONTAINER"))
    p.add_argument("--sas-env", default="DOKTOK_AZURE_SAS")
    p.add_argument("--base-url", default=None)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Azure Blob helper (stdlib, SAS from env)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_up = sub.add_parser("upload-stream")
    _add_common(p_up)
    p_up.add_argument("--blob", required=True)
    p_up.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE)

    p_pj = sub.add_parser("put-json")
    _add_common(p_pj)
    p_pj.add_argument("--blob", "--key", dest="blob", required=True)
    g = p_pj.add_mutually_exclusive_group(required=True)
    g.add_argument("--stdin", action="store_true")
    g.add_argument("--file")

    p_lm = sub.add_parser("get-latest-manifest")
    _add_common(p_lm)
    p_lm.add_argument("--date", default=None)
    p_lm.add_argument("--prefix", default="db/manifest-")

    p_gj = sub.add_parser("get-json")
    _add_common(p_gj)
    p_gj.add_argument("--blob", required=True)

    p_ls = sub.add_parser("list")
    _add_common(p_ls)
    p_ls.add_argument("--prefix", required=True)

    p_dl = sub.add_parser("download")
    _add_common(p_dl)
    p_dl.add_argument("--blob", required=True)
    p_dl.add_argument("--dest", required=True)
    p_dl.add_argument("--sha256", default=None)
    p_dl.add_argument("--version-id", default=None)

    args = parser.parse_args(argv)
    sas = os.environ.get(args.sas_env, "")
    if not sas:
        print(f"error: SAS env var {args.sas_env} is not set", file=sys.stderr)
        return 2

    try:
        res: Any
        if args.cmd == "upload-stream":
            res = upload_stream_from_stdin(
                args.account or "",
                args.container or "",
                args.blob,
                sas,
                chunk_size=args.chunk_size,
                base_url=args.base_url,
            )
        elif args.cmd == "put-json":
            raw = sys.stdin.buffer.read() if args.stdin else Path(args.file).read_bytes()
            obj = json.loads(raw)
            put_json(
                args.blob,
                obj,
                sas,
                account=args.account,
                container=args.container,
                base_url=args.base_url,
            )
            res = {"ok": True, "blob": args.blob}
        elif args.cmd == "get-latest-manifest":
            blobs = list_blobs(
                args.prefix,
                sas,
                account=args.account,
                container=args.container,
                base_url=args.base_url,
            )
            names = sorted(
                b["name"]
                for b in blobs
                if str(b.get("name", "")).endswith(".json")
                and (not args.date or str(b["name"]).startswith(f"db/manifest-{args.date}"))
            )
            if not names:
                raise ValueError(f"no manifest found under {args.prefix} for date {args.date}")
            res = get_json(
                names[-1],
                sas,
                account=args.account,
                container=args.container,
                base_url=args.base_url,
            )
        elif args.cmd == "get-json":
            res = get_json(
                args.blob,
                sas,
                account=args.account,
                container=args.container,
                base_url=args.base_url,
            )
        elif args.cmd == "list":
            res = list_blobs(
                args.prefix,
                sas,
                account=args.account,
                container=args.container,
                base_url=args.base_url,
            )
        elif args.cmd == "download":
            res = download_stream_to_file(
                args.blob,
                sas,
                args.dest,
                expected_sha256=args.sha256,
                account=args.account,
                container=args.container,
                base_url=args.base_url,
                versionid=args.version_id,
            )
        else:
            raise SystemExit(2)
        print(json.dumps(res))
        return 0
    except Exception as e:
        msg = str(e).replace(sas, "***")
        import re

        msg = re.sub(r"sig=[^&\s]+", "sig=***", msg)
        print(f"error: {type(e).__name__}: {msg}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
