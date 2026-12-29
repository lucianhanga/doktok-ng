"""Per-page PNG render endpoint (/page/{n}/image): works for born-digital PDFs (original.pdf)
as well as OCR searchable PDFs (searchable.pdf), with safe fallbacks (#1294)."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import fitz
import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import DocumentRepository
from doktok_contracts.schemas import Document, DocumentStatus
from doktok_core.config import Settings
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.registry import build_registry
from fastapi.testclient import TestClient
from httpx2 import Response

TOKENS = {"tok-a": "tenant-a", "tok-b": "tenant-b"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _make_pdf(path: Path, pages: int = 2) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page(width=200, height=300)
        page.insert_text((20, 40), f"Page {i + 1} born digital")
    path.write_bytes(doc.tobytes())
    doc.close()


def _client(storage_path: str, metadata: dict[str, Any] | None = None) -> TestClient:
    doc = Document(
        id="d1",
        tenant_id="tenant-a",
        sha256="a" * 64,
        original_filename="0006925.pdf",
        detected_mime="application/pdf",
        status=DocumentStatus.ACTIVE,
        storage_path=storage_path,
        created_at=datetime.now(UTC),
        metadata=metadata if metadata is not None else {"original": "original.pdf"},
    )
    repo = InMemoryDocumentRepository()
    repo.add(doc)
    registry = build_registry()
    registry.register(DocumentRepository, repo)  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=registry))


def _auth() -> dict[str, str]:
    return {"Authorization": "Bearer tok-a"}


def _assert_png(resp: Response, min_w: int = 100) -> None:
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"] == "image/png"
    assert resp.headers["cache-control"] == "private, max-age=300"
    with fitz.open(stream=resp.content, filetype="png") as pix:
        assert pix[0].rect.width >= min_w


def test_born_digital_pdf_uses_system_document_original_pdf(tmp_path: Path) -> None:
    _make_pdf(tmp_path / "original.pdf")
    _make_pdf(tmp_path / "normalized" / "original.pdf")
    client = _client(
        str(tmp_path),
        {"original": "original.pdf", "system_document": "normalized/original.pdf"},
    )
    _assert_png(client.get("/api/v1/documents/d1/page/1/image?dpi=72", headers=_auth()))
    _assert_png(client.get("/api/v1/documents/d1/page/2/image?dpi=72", headers=_auth()))
    assert client.get("/api/v1/documents/d1/page/3/image", headers=_auth()).status_code == 404
    assert client.get("/api/v1/documents/d1/page/0/image", headers=_auth()).status_code == 404


def test_searchable_pdf_still_served(tmp_path: Path) -> None:
    _make_pdf(tmp_path / "normalized" / "searchable.pdf")
    client = _client(
        str(tmp_path),
        {"original": "original.pdf", "system_document": "normalized/searchable.pdf"},
    )
    _assert_png(client.get("/api/v1/documents/d1/page/1/image?dpi=72", headers=_auth()))


def test_missing_system_document_metadata_falls_back_to_searchable_pdf(tmp_path: Path) -> None:
    _make_pdf(tmp_path / "normalized" / "searchable.pdf")
    client = _client(str(tmp_path), {"original": "original.pdf"})
    _assert_png(client.get("/api/v1/documents/d1/page/1/image?dpi=72", headers=_auth()))


def test_missing_normalized_pdf_falls_back_to_original_pdf(tmp_path: Path) -> None:
    _make_pdf(tmp_path / "original.pdf")
    client = _client(
        str(tmp_path),
        {"original": "original.pdf", "system_document": "normalized/original.pdf"},
    )
    _assert_png(client.get("/api/v1/documents/d1/page/1/image?dpi=72", headers=_auth()))


def test_missing_all_pdfs_and_traversal_return_404(tmp_path: Path) -> None:
    outside = tmp_path / "outside.pdf"
    _make_pdf(outside)
    inner = tmp_path / "inner"
    inner.mkdir()
    client = _client(
        str(inner),
        {"original": "original.pdf", "system_document": "../outside.pdf"},
    )
    resp = client.get("/api/v1/documents/d1/page/1/image", headers=_auth())
    assert resp.status_code == 404

    client2 = _client(str(inner), {"original": "original.pdf"})
    assert client2.get("/api/v1/documents/d1/page/1/image", headers=_auth()).status_code == 404


def test_page_image_auth_and_tenant_isolation(tmp_path: Path) -> None:
    _make_pdf(tmp_path / "normalized" / "original.pdf")
    client = _client(
        str(tmp_path),
        {"original": "original.pdf", "system_document": "normalized/original.pdf"},
    )
    assert client.get("/api/v1/documents/d1/page/1/image").status_code == 401
    resp = client.get(
        "/api/v1/documents/d1/page/1/image",
        headers={"Authorization": "Bearer tok-b"},
    )
    assert resp.status_code == 404
