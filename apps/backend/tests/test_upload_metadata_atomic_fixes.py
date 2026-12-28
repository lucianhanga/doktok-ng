"""Regressions for #1222 (upload + metadata atomicity, non-DB half): concurrent same-name upload
publish never overwrites, dotfile/.part/~$ names are rejected into ``rejected`` and never published,
NFC normalization precedes collision handling, and the InMemory metadata override mirror applies
partial/reset flags atomically."""

from __future__ import annotations

import asyncio
import io
import os
import unicodedata
from collections.abc import Callable
from datetime import UTC, date, datetime
from fnmatch import fnmatch
from pathlib import Path

import pytest
from doktok_api.main import create_app
from doktok_api.routers import ingestion as ingestion_router
from doktok_api.routers.documents import MetadataUpdate, update_document_metadata
from doktok_api.routers.ingestion import _safe_filename, upload_documents
from doktok_contracts.ports import (
    AppSettingsRepository,
    AuditLogRepository,
    DocumentRepository,
)
from doktok_contracts.schemas import (
    AuditEventType,
    Document,
    DocumentStatus,
    IngestUploadResult,
    TenantContext,
)
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.registry import Registry, build_registry
from doktok_core.settings.inmemory import InMemoryAppSettingsRepository
from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.testclient import TestClient
from starlette.requests import Request

TOKENS = {"tok-a": "tenant-a"}
TENANT = "tenant-a"
AUTH = {"Authorization": "Bearer tok-a"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_"):
            monkeypatch.delenv(key, raising=False)


def _registry(
    docs: InMemoryDocumentRepository | None = None,
    audit: InMemoryAuditLogRepository | None = None,
) -> Registry:
    registry: Registry = build_registry()
    registry.register(AppSettingsRepository, InMemoryAppSettingsRepository())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, audit or InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    if docs is not None:
        registry.register(DocumentRepository, docs)  # type: ignore[type-abstract]
    return registry


def _client(tmp_path: Path) -> tuple[TestClient, FastAPI]:
    settings = Settings(  # type: ignore[call-arg]
        env="test", tenant_tokens=TOKENS, files_root=str(tmp_path), _env_file=None
    )
    app = create_app(settings=settings, registry=_registry())
    return TestClient(app), app


def _doc(doc_id: str, tenant: str = TENANT) -> Document:
    return Document(
        id=doc_id,
        tenant_id=tenant,
        sha256=(doc_id + "a" * 64)[:64],
        original_filename=f"{doc_id}.txt",
        detected_mime="text/plain",
        title=f"auto-{doc_id}",
        status=DocumentStatus.ACTIVE,
        storage_path=f"/docs.active/{doc_id}",
        created_at=datetime.now(UTC),
        activated_at=datetime.now(UTC),
        document_date=date(2024, 1, 10),
        location="Berlin",
        auto_document_date=date(2024, 1, 10),
        auto_location="Berlin",
    )


def _fake_request(app: FastAPI) -> Request:
    return Request({"type": "http", "app": app, "method": "POST", "headers": []})


def _upload_with_barrier(
    payload: bytes,
    filename: str,
    barrier: asyncio.Barrier | None = None,
    yield_every_read: bool = False,
) -> tuple[UploadFile, Callable[[], bool]]:
    upload = UploadFile(file=io.BytesIO(payload), filename=filename)
    real_read = upload.read
    real_close = upload.close
    closed = False
    calls = 0

    async def _read(size: int = -1) -> bytes:
        nonlocal calls
        calls += 1
        if yield_every_read:
            await asyncio.sleep(0)
        if barrier is not None and calls == 1:
            await asyncio.wait_for(barrier.wait(), timeout=5)
        return await real_read(size)

    async def _close() -> None:
        nonlocal closed
        closed = True
        await real_close()

    upload.read = _read  # type: ignore[method-assign]
    upload.close = _close  # type: ignore[method-assign]
    return upload, lambda: closed


def test_safe_filename_rejects_dotfiles_parts_lockfiles_and_normalizes_nfc() -> None:
    assert _safe_filename(".hidden-notes.txt") is None
    assert _safe_filename(".upload-report.part") is None
    assert _safe_filename(".upload-abc.PART") is None
    assert _safe_filename("report.PART") is None
    assert _safe_filename("report.part") is None
    assert _safe_filename("~$report.docx") is None
    assert _safe_filename(".") is None and _safe_filename("..") is None
    assert _safe_filename("") is None and _safe_filename(None) is None
    assert _safe_filename("../../etc/passwd") == "passwd"
    decomposed = unicodedata.normalize("NFD", "café.pdf")
    assert _safe_filename(decomposed) == "café.pdf"
    assert unicodedata.is_normalized("NFC", _safe_filename(decomposed) or "")


def test_upload_endpoint_rejects_dotfiles_parts_and_lockfiles(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    resp = client.post(
        "/api/v1/ingestion/upload",
        files=[
            ("files", (".hidden-notes.txt", b"hidden", "text/plain")),
            ("files", (".upload-report.part", b"part", "application/octet-stream")),
            ("files", ("~$report.docx", b"lock", "application/vnd.openxmlformats")),
            ("files", ("notes.txt", b"plain notes", "text/plain")),
            ("files", ("report.pdf", b"%PDF-1.4 ok", "application/pdf")),
        ],
        headers=AUTH,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["accepted"] == ["notes.txt", "report.pdf"]
    assert len(body["rejected"]) == 3
    for name in (".hidden-notes.txt", ".upload-report.part", "~$report.docx"):
        assert any(name in r for r in body["rejected"]), body["rejected"]

    ingest = tmp_path / TENANT / "ingest"
    on_disk = sorted(p.name for p in ingest.iterdir())
    assert on_disk == ["notes.txt", "report.pdf"]
    assert (ingest / "notes.txt").read_bytes() == b"plain notes"
    for accepted in body["accepted"]:
        # Worker scan filter and reaper glob must both claim this file, never ignore/delete it.
        assert not accepted.startswith(".")
        assert not fnmatch(accepted, ".upload-*.part")


def test_upload_normalizes_nfc_before_collision_handling(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    resp = client.post(
        "/api/v1/ingestion/upload",
        files=[
            ("files", ("cafe\u0301.pdf", b"first-bytes", "application/pdf")),
            ("files", ("café.pdf", b"second-bytes", "application/pdf")),
        ],
        headers=AUTH,
    )
    assert resp.status_code == 200
    accepted = resp.json()["accepted"]
    assert resp.json()["rejected"] == []
    assert len(accepted) == 2 and len(set(accepted)) == 2
    assert all(
        name.startswith("café") and unicodedata.is_normalized("NFC", name) for name in accepted
    )
    ingest = tmp_path / TENANT / "ingest"
    assert sorted((ingest / name).read_bytes() for name in accepted) == [
        b"first-bytes",
        b"second-bytes",
    ]


def test_concurrent_same_name_uploads_publish_distinct_files_with_both_payloads(
    tmp_path: Path,
) -> None:
    _, app = _client(tmp_path)
    payload_a = b"A" * (1024 * 1024 + 321)  # spans multiple 1 MiB read chunks
    payload_b = b"B" * (1024 * 1024 + 777)
    barrier = asyncio.Barrier(2)

    upload_a, closed_a = _upload_with_barrier(payload_a, "report.pdf", barrier, True)
    upload_b, closed_b = _upload_with_barrier(payload_b, "report.pdf", barrier, True)

    async def _one(upload: UploadFile) -> IngestUploadResult:
        return await upload_documents(
            tenant=TenantContext(tenant_id=TENANT),
            request=_fake_request(app),
            files=[upload],
        )

    async def _run() -> tuple[list[str], list[str], list[str], list[str]]:
        res_a, res_b = await asyncio.gather(_one(upload_a), _one(upload_b))
        return res_a.accepted, res_a.rejected, res_b.accepted, res_b.rejected

    acc_a, rej_a, acc_b, rej_b = asyncio.run(_run())
    assert rej_a == [] and rej_b == []
    assert closed_a() and closed_b()
    assert len(acc_a) == 1 and len(acc_b) == 1
    assert acc_a[0] != acc_b[0]

    ingest = tmp_path / TENANT / "ingest"
    files = {p.name: p.read_bytes() for p in ingest.iterdir()}
    assert set(files) == set(acc_a) | set(acc_b)
    assert {files[acc_a[0]], files[acc_b[0]]} == {payload_a, payload_b}
    assert list(ingest.glob(".upload-*")) == []


def test_publish_collision_retry_is_bounded_and_cleans_part(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, app = _client(tmp_path)
    calls = 0

    def _always_exists(src: object, dst: object, **kwargs: object) -> None:
        nonlocal calls
        calls += 1
        raise FileExistsError("collision")

    monkeypatch.setattr(os, "link", _always_exists)
    upload, closed = _upload_with_barrier(b"payload", "report.pdf")

    async def _run() -> None:
        await upload_documents(
            tenant=TenantContext(tenant_id=TENANT),
            request=_fake_request(app),
            files=[upload],
        )

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(_run())
    assert exc_info.value.status_code == 500
    assert calls == 10
    assert closed()
    ingest = tmp_path / TENANT / "ingest"
    assert list(ingest.iterdir()) == []


def test_inmemory_set_metadata_overrides_partial_and_reset_semantics() -> None:
    repo = InMemoryDocumentRepository()
    repo.add(_doc("d1"))

    repo.set_metadata_overrides(
        TENANT,
        "d1",
        document_date=date(2020, 1, 2),
        location="IGNORED",
        document_date_source="manual",
        location_source="manual",
        update_date=True,
        update_location=False,
    )
    mid = repo.get(TENANT, "d1")
    assert mid is not None
    assert mid.document_date == date(2020, 1, 2) and mid.document_date_source == "manual"
    assert mid.location == "Berlin" and mid.location_source == "auto"

    repo.set_metadata(
        TENANT,
        "d1",
        title=None,
        document_date=date(2026, 3, 4),
        location="AutoCity",
        summary="s",
    )
    returned = repo.set_metadata_overrides(
        TENANT,
        "d1",
        document_date=None,
        location=None,
        document_date_source="manual",
        location_source="manual",
        update_date=False,
        update_location=False,
        reset_date=True,
        reset_location=True,
    )
    assert returned is not None
    assert returned.document_date == date(2026, 3, 4) and returned.document_date_source == "auto"
    assert returned.location == "AutoCity" and returned.location_source == "auto"

    null_returned = repo.set_metadata_overrides(
        TENANT,
        "d1",
        document_date=None,
        location=None,
        document_date_source="manual",
        location_source="manual",
        update_date=False,
        update_location=True,
    )
    assert null_returned is not None
    assert null_returned.location is None and null_returned.location_source == "manual"
    assert (
        repo.set_metadata_overrides(
            TENANT,
            "missing",
            document_date=None,
            location=None,
            document_date_source="manual",
            location_source="manual",
        )
        is None
    )
    assert (
        repo.set_metadata_overrides(
            "other-tenant",
            "d1",
            document_date=None,
            location="cross",
            document_date_source="manual",
            location_source="manual",
            update_date=False,
            update_location=True,
        )
        is None
    )
    other = repo.get(TENANT, "d1")
    assert other is not None and other.location is None


def test_router_inmemory_update_uses_fresh_auto_on_reset_and_does_not_revert_date() -> None:
    docs = InMemoryDocumentRepository()
    docs.add(_doc("d1"))
    audit = InMemoryAuditLogRepository()
    real_get = docs.get

    def _get_then_external_update(tenant_id: str, document_id: str) -> Document | None:
        snap = real_get(tenant_id, document_id)
        docs.set_metadata(
            tenant_id,
            document_id,
            title=None,
            document_date=date(2026, 8, 9),
            location="FreshAuto",
            summary="s",
        )
        return snap

    docs.get = _get_then_external_update  # type: ignore[method-assign]
    tenant = TenantContext(tenant_id=TENANT)
    reset = update_document_metadata(
        "d1",
        MetadataUpdate(reset_location=True),
        tenant,
        docs,
        audit,
    )
    assert reset.location == "FreshAuto" and reset.location_source == "auto"
    # Date was not part of the PATCH; even the external auto update is not clobbered by snapshot.
    assert reset.document_date == date(2026, 8, 9)
    events = [
        e
        for e in audit.list_events(TENANT, limit=10)
        if e.event_type == AuditEventType.DOCUMENT_METADATA_UPDATED.value
    ]
    assert len(events) == 1
    assert events[0].metadata["fields"] == ["location"]
    assert set(events[0].metadata["changes"]) == {"location"}


def test_uploading_same_name_twice_keeps_first_file_intact(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    r1 = client.post(
        "/api/v1/ingestion/upload",
        files=[("files", ("dup.txt", b"version-one", "text/plain"))],
        headers=AUTH,
    )
    r2 = client.post(
        "/api/v1/ingestion/upload",
        files=[("files", ("dup.txt", b"version-two", "text/plain"))],
        headers=AUTH,
    )
    assert r1.status_code == r2.status_code == 200
    n1 = r1.json()["accepted"][0]
    n2 = r2.json()["accepted"][0]
    assert n1 == "dup.txt" and n2 != n1
    ingest = tmp_path / TENANT / "ingest"
    assert (ingest / n1).read_bytes() == b"version-one"
    assert (ingest / n2).read_bytes() == b"version-two"
    assert ingestion_router._safe_filename("dup.txt") == "dup.txt"
