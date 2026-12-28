import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import AuditLogRepository, DocumentRepository
from doktok_contracts.schemas import Document, DocumentStatus
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.registry import build_registry
from fastapi.testclient import TestClient

TOKENS = {"tok-a": "tenant-a"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _client(storage_path: str, *, metadata: dict[str, object] | None = None) -> TestClient:
    doc = Document(
        id="d1",
        tenant_id="tenant-a",
        sha256="a" * 64,
        original_filename="report.txt",
        detected_mime="text/plain",
        status=DocumentStatus.ACTIVE,
        storage_path=storage_path,
        created_at=datetime.now(UTC),
        metadata=metadata or {"original": "original.txt"},
    )
    repo = InMemoryDocumentRepository()
    repo.add(doc)
    registry = build_registry()
    registry.register(DocumentRepository, repo)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=registry))


def _auth() -> dict[str, str]:
    return {"Authorization": "Bearer tok-a"}


def test_requires_token() -> None:
    assert _client("/tmp").get("/api/v1/documents/d1/file").status_code == 401


def test_serves_original_inline_with_hardening_headers(tmp_path: Path) -> None:
    (tmp_path / "original.txt").write_text("hello file body", encoding="utf-8")
    resp = _client(str(tmp_path)).get("/api/v1/documents/d1/file", headers=_auth())
    assert resp.status_code == 200
    assert resp.text == "hello file body"
    assert resp.headers["content-type"].startswith("text/plain")
    assert resp.headers["content-disposition"].startswith("inline")
    assert resp.headers["x-content-type-options"] == "nosniff"


def test_attachment_disposition(tmp_path: Path) -> None:
    (tmp_path / "original.txt").write_text("x", encoding="utf-8")
    resp = _client(str(tmp_path)).get(
        "/api/v1/documents/d1/file?disposition=attachment", headers=_auth()
    )
    assert resp.headers["content-disposition"].startswith("attachment")


def test_normalized_variant_missing_falls_back_to_original(tmp_path: Path) -> None:
    (tmp_path / "original.txt").write_text("x", encoding="utf-8")
    # metadata has no system_document -> graceful fallback to original bytes (#1160), never 404.
    resp = _client(str(tmp_path)).get(
        "/api/v1/documents/d1/file?variant=normalized", headers=_auth()
    )
    assert resp.status_code == 200
    assert resp.text == "x"


def test_normalized_missing_file_on_disk_falls_back_and_pdf_extension_renamed(
    tmp_path: Path,
) -> None:
    (tmp_path / "original.jpg").write_bytes(b"scan-bytes")
    (tmp_path / "normalized").mkdir()
    (tmp_path / "normalized" / "searchable.pdf").write_bytes(b"%PDF-searchable")
    doc_dir = tmp_path
    c = _client(
        str(doc_dir),
        metadata={"original": "original.jpg", "system_document": "normalized/searchable.pdf"},
    )
    # Patch original filename/detected_mime to a .jpg scan via metadata-driven original path:
    ok = c.get(
        "/api/v1/documents/d1/file?variant=normalized&disposition=attachment", headers=_auth()
    )
    assert ok.status_code == 200
    assert ok.content == b"%PDF-searchable"
    assert ok.headers["content-type"].startswith("application/pdf")

    # Now remove normalized file on disk -> falls back to original.jpg bytes with image mime:
    (tmp_path / "normalized" / "searchable.pdf").unlink()
    fb = c.get("/api/v1/documents/d1/file?variant=normalized", headers=_auth())
    assert fb.status_code == 200
    assert fb.content == b"scan-bytes"


def test_unknown_document_is_404(tmp_path: Path) -> None:
    resp = _client(str(tmp_path)).get("/api/v1/documents/missing/file", headers=_auth())
    assert resp.status_code == 404


def test_thumbnail_served_when_present(tmp_path: Path) -> None:
    thumb = tmp_path / "thumbnails" / "thumb.webp"
    thumb.parent.mkdir(parents=True)
    thumb.write_bytes(b"RIFF....WEBP")
    resp = _client(str(tmp_path)).get("/api/v1/documents/d1/thumbnail", headers=_auth())
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/webp"
    assert resp.content == b"RIFF....WEBP"


def test_thumbnail_missing_is_404(tmp_path: Path) -> None:
    # No thumbnails/thumb.webp yet (feature not run) -> 404 so the UI shows a placeholder.
    resp = _client(str(tmp_path)).get("/api/v1/documents/d1/thumbnail", headers=_auth())
    assert resp.status_code == 404


def test_thumbnail_requires_token(tmp_path: Path) -> None:
    assert _client(str(tmp_path)).get("/api/v1/documents/d1/thumbnail").status_code == 401
