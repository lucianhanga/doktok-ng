"""Security regressions (#1135 rotate OOM, upload leftovers, safe headers; #1141 cursor tag 500)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import os
import struct
import threading
import time
import zlib
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import fitz
import pytest
from doktok_api.main import create_app
from doktok_api.ratelimit import RateLimiter
from doktok_api.routers import documents as documents_router
from doktok_api.routers.documents import _decode_cursor, _encode_cursor
from doktok_api.routers.ingestion import upload_documents
from doktok_contracts.ports import (
    AuditLogRepository,
    CategoryRepository,
    ChunkRepository,
    DocumentRepository,
    EntityRepository,
    FeatureRepository,
    IngestionJobRepository,
    TagRepository,
)
from doktok_contracts.schemas import (
    Document,
    DocumentSort,
    DocumentStatus,
    ListAnchor,
    SortDir,
    TenantContext,
)
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.categories import InMemoryCategoryRepository
from doktok_core.config import Settings
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.entities.inmemory import InMemoryEntityRepository
from doktok_core.features.inmemory import InMemoryFeatureRepository
from doktok_core.indexing.inmemory import InMemoryChunkRepository
from doktok_core.ingestion.inmemory import InMemoryIngestionJobRepository
from doktok_core.ingestion.pipeline import reap_stale_upload_parts
from doktok_core.registry import Registry, build_registry
from doktok_core.tags.inmemory import InMemoryTagRepository
from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient
from starlette.requests import ClientDisconnect, Request

TOKENS = {"tok-a": "tenant-a"}
TENANT = "tenant-a"
AUTH = {"Authorization": "Bearer tok-a"}

# Captured at import time, before the autouse env-isolation fixture strips DOKTOK_* variables.
_PG_DSN = os.environ.get("DOKTOK_TEST_DATABASE_URL") or os.environ.get("DOKTOK_DATABASE_URL")


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_"):
            monkeypatch.delenv(key, raising=False)


def _registry(*, docs: InMemoryDocumentRepository | None = None) -> Registry:
    registry = build_registry()
    registry.register(DocumentRepository, docs or InMemoryDocumentRepository())  # type: ignore[type-abstract]
    registry.register(IngestionJobRepository, InMemoryIngestionJobRepository())  # type: ignore[type-abstract]
    registry.register(FeatureRepository, InMemoryFeatureRepository())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    registry.register(CategoryRepository, InMemoryCategoryRepository())  # type: ignore[type-abstract]
    registry.register(EntityRepository, InMemoryEntityRepository())  # type: ignore[type-abstract]
    registry.register(ChunkRepository, InMemoryChunkRepository())  # type: ignore[type-abstract]
    registry.register(TagRepository, InMemoryTagRepository())  # type: ignore[type-abstract]
    return registry


def _client(tmp_path: Path, registry: Registry | None = None) -> tuple[TestClient, FastAPI]:
    settings = Settings(  # type: ignore[call-arg]
        env="test",
        tenant_tokens=TOKENS,
        files_root=str(tmp_path),
        staged_ingestion=True,
        _env_file=None,
    )
    app = create_app(settings=settings, registry=registry or _registry())
    return TestClient(app), app


def _active_doc(
    tmp_path: Path,
    *,
    mime: str = "application/pdf",
    name: str = "report.pdf",
    data: bytes | None = None,
    status: DocumentStatus = DocumentStatus.ACTIVE,
) -> InMemoryDocumentRepository:
    active_dir = tmp_path / TENANT / "docs.active" / "d1"
    active_dir.mkdir(parents=True, exist_ok=True)
    if data is None:
        pdf = fitz.open()
        pdf.new_page(width=200, height=100)
        data = pdf.tobytes()
        pdf.close()
    (active_dir / name).write_bytes(data)
    doc = Document(
        id="d1",
        tenant_id=TENANT,
        sha256="a" * 64,
        original_filename=name,
        detected_mime=mime,
        status=status,
        storage_path=str(active_dir),
        metadata={"original": name},
        created_at=datetime.now(UTC),
    )
    docs = InMemoryDocumentRepository()
    docs.add(doc)
    return docs


def test_reingest_streams_source_without_full_read_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = b"x" * (3 * 1024 * 1024 + 123)
    docs = _active_doc(tmp_path, name="original.bin", data=payload)
    client, _ = _client(tmp_path, _registry(docs=docs))
    src = tmp_path / TENANT / "docs.active" / "d1" / "original.bin"

    real_read_bytes = Path.read_bytes

    def guarded_read_bytes(self: Path) -> bytes:
        if self == src.resolve() or self == src:
            raise AssertionError("reingest must stream the source file, never read_bytes() it")
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", guarded_read_bytes)
    resp = client.post("/api/v1/documents/d1/reingest", headers=AUTH)
    assert resp.status_code == 200, resp.text
    assert resp.json()["document_id"] == "d1"  # in-place same document.id preserved

    updated = docs.get(TENANT, "d1")
    assert updated is not None and updated.id == "d1"
    assert updated.status is DocumentStatus.PROCESSING
    assert updated.metadata.get("inplace_reextract") is True
    assert updated.metadata.get("size_bytes") == len(payload)
    staged = Path(str(updated.metadata["staged_source"]))
    assert staged.stat().st_size == len(payload)
    with staged.open("rb") as f:
        assert hashlib.sha256(f.read()).hexdigest() == updated.sha256


def test_rotate_rejects_oversized_source_before_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    docs = _active_doc(tmp_path)
    client, _ = _client(tmp_path, _registry(docs=docs))

    monkeypatch.setattr(documents_router, "_ROTATE_MAX_SOURCE_BYTES", 64)

    def forbidden_read(self: Path) -> bytes:
        raise AssertionError("oversized source must not be read into memory")

    monkeypatch.setattr(Path, "read_bytes", forbidden_read)
    resp = client.post("/api/v1/documents/d1/rotate?degrees=90", headers=AUTH)
    assert resp.status_code == 413
    updated = docs.get(TENANT, "d1")
    assert updated is not None and updated.status is DocumentStatus.ACTIVE


def test_rotate_normal_pdf_keeps_inplace_id(tmp_path: Path) -> None:
    docs = _active_doc(tmp_path)
    client, _ = _client(tmp_path, _registry(docs=docs))
    resp = client.post("/api/v1/documents/d1/rotate?degrees=270", headers=AUTH)
    assert resp.status_code == 200 and resp.json()["document_id"] == "d1"
    updated = docs.get(TENANT, "d1")
    assert updated is not None and updated.status is DocumentStatus.PROCESSING
    staged = Path(str(updated.metadata["staged_source"]))
    with fitz.open(stream=staged.read_bytes(), filetype="pdf") as rotated:
        assert rotated[0].rotation == 270


def _png_ihdr(width: int, height: int) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body))
            + kind
            + body
            + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IEND", b"")
    )


def test_rotate_rejects_image_pixel_bomb_before_rotate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 50 MP image: below PIL's hard bomb error (~178 MP) but above our rotate pixel cap (16 MP).
    docs = _active_doc(tmp_path, mime="image/png", name="bomb.png", data=_png_ihdr(50_000, 1_000))
    client, _ = _client(tmp_path, _registry(docs=docs))

    import doktok_modalities_files

    called = False

    def spy_rotate(*args: object, **kwargs: object) -> bytes:
        nonlocal called
        called = True
        return b""

    monkeypatch.setattr(doktok_modalities_files, "rotate_source", spy_rotate)
    resp = client.post("/api/v1/documents/d1/rotate?degrees=90", headers=AUTH)
    assert resp.status_code == 422
    assert called is False  # rejected on header dimensions BEFORE pixel decode/rotate


def test_rotate_rejects_pil_decompression_bomb_before_rotate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Huge declared IHDR dims trip PIL's own DecompressionBombError at header open -> 422, not 500.
    docs = _active_doc(
        tmp_path, mime="image/png", name="huge.png", data=_png_ihdr(100_000, 100_000)
    )
    client, _ = _client(tmp_path, _registry(docs=docs))
    import doktok_modalities_files

    monkeypatch.setattr(
        doktok_modalities_files,
        "rotate_source",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not rotate bomb")),
    )
    resp = client.post("/api/v1/documents/d1/rotate?degrees=90", headers=AUTH)
    assert resp.status_code == 422


def test_rotate_caps_return_429_under_saturation(tmp_path: Path) -> None:
    docs = _active_doc(tmp_path)
    client, app = _client(tmp_path, _registry(docs=docs))

    sem = threading.BoundedSemaphore(1)
    assert sem.acquire(blocking=False)
    app.state.rotate_semaphore = sem
    resp = client.post("/api/v1/documents/d1/rotate?degrees=90", headers=AUTH)
    assert resp.status_code == 429
    assert resp.headers.get("retry-after") is not None
    sem.release()

    limiter = RateLimiter(1)
    app.state.heavy_action_limiter = limiter
    assert client.post("/api/v1/documents/d1/rotate?degrees=90", headers=AUTH).status_code == 200
    assert client.post("/api/v1/documents/d1/rotate?degrees=90", headers=AUTH).status_code == 429

    app.state.heavy_action_limiter = RateLimiter(1)
    assert client.post("/api/v1/documents/d1/reingest", headers=AUTH).status_code == 200
    assert client.post("/api/v1/documents/d1/reingest", headers=AUTH).status_code == 429


def test_bulk_reprocess_is_rate_limited(tmp_path: Path) -> None:
    docs = _active_doc(tmp_path)
    client, app = _client(tmp_path, _registry(docs=docs))
    app.state.heavy_action_limiter = RateLimiter(1)
    first = client.post("/api/v1/documents/features/chunk_embed/reprocess-all", headers=AUTH)
    second = client.post("/api/v1/documents/features/chunk_embed/reprocess-all", headers=AUTH)
    assert first.status_code == 200
    assert second.status_code == 429


def _fake_request(app: FastAPI) -> Request:
    return Request({"type": "http", "app": app, "method": "POST", "headers": []})


@pytest.mark.parametrize(
    "exc_factory",
    [
        pytest.param(lambda: ClientDisconnect(), id="client-disconnect"),
        pytest.param(lambda: asyncio.CancelledError(), id="cancelled-error"),
    ],
)
def test_upload_abort_cleans_part_and_closes_upload(
    tmp_path: Path, exc_factory: Callable[[], BaseException]
) -> None:
    _, app = _client(tmp_path)

    async def scenario() -> tuple[bool, list[str]]:
        upload = UploadFile(file=io.BytesIO(b"hello partial body"), filename="aborted.txt")
        real_read = upload.read
        real_close = upload.close
        calls = 0
        closed = False

        async def flaky_read(size: int = -1) -> bytes:
            nonlocal calls
            calls += 1
            if calls == 1:
                return await real_read(4)  # partial bytes written into .upload-*.part
            raise exc_factory()

        async def tracking_close() -> None:
            nonlocal closed
            closed = True
            await real_close()

        upload.read = flaky_read  # type: ignore[method-assign]
        upload.close = tracking_close  # type: ignore[method-assign]
        with pytest.raises((ClientDisconnect, asyncio.CancelledError)):
            await upload_documents(
                tenant=TenantContext(tenant_id=TENANT),
                request=_fake_request(app),
                files=[upload],
            )
        ingest = tmp_path / TENANT / "ingest"
        names = [p.name for p in ingest.iterdir()] if ingest.exists() else []
        return closed, names

    closed, names = asyncio.run(scenario())
    assert closed is True
    assert names == []  # no .upload-*.part and no published partial target


def test_upload_invalid_filename_closes_spooled_upload_and_part_reaper(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    ingest = tmp_path / TENANT / "ingest"
    ingest.mkdir(parents=True)
    old_part = ingest / f".upload-{'1' * 32}.part"
    fresh_part = ingest / f".upload-{'2' * 32}.part"
    unrelated = ingest / "keep.pdf"
    for p in (old_part, fresh_part, unrelated):
        p.write_bytes(b"data")
    ts = time.time() - 7200
    os.utime(old_part, (ts, ts))
    os.utime(unrelated, (ts, ts))  # non-.part files are never touched by the .part reaper

    resp = client.post(
        "/api/v1/ingestion/upload",
        files=[("files", ("ok.txt", b"hello", "text/plain"))],
        headers=AUTH,
    )
    assert resp.status_code == 200
    assert not old_part.exists()  # stale .part reaped on startup/periodic upload sweep
    assert fresh_part.is_file()  # fresh in-flight .part left alone
    assert unrelated.is_file()
    assert (ingest / "ok.txt").is_file()

    bad = client.post(
        "/api/v1/ingestion/upload",
        files=[("files", ("..", b"x", "text/plain"))],
        headers=AUTH,
    )
    assert bad.status_code == 200 and bad.json()["accepted"] == []
    assert list(ingest.glob(".upload-*")) == [fresh_part]


def test_upload_reaper_unit_and_concurrent_cap(tmp_path: Path) -> None:
    assert reap_stale_upload_parts(tmp_path / "missing") == 0

    d = tmp_path / "ingest"
    d.mkdir()
    old = d / ".upload-deadbeef.part"
    old.write_bytes(b"x")
    old_ts = 10_000.0 - 3601
    os.utime(old, (old_ts, old_ts))
    assert reap_stale_upload_parts(d, older_than_seconds=3600, now=10_000.0) == 1
    assert not old.exists()

    client, app = _client(tmp_path / "cap")
    sem = threading.BoundedSemaphore(1)
    sem.acquire()
    app.state.upload_semaphore = sem
    resp = client.post(
        "/api/v1/ingestion/upload",
        files=[("files", ("a.txt", b"a", "text/plain"))],
        headers=AUTH,
    )
    assert resp.status_code == 429 and resp.headers.get("retry-after")


@pytest.mark.parametrize(
    ("mime", "name", "status", "expect_inline"),
    [
        ("text/html", "evil.html", DocumentStatus.ACTIVE, False),
        ("image/svg+xml", "evil.svg", DocumentStatus.ACTIVE, False),
        ("text/javascript", "evil.js", DocumentStatus.ACTIVE, False),
        ("text/plain", "mislabeled.html", DocumentStatus.ACTIVE, False),  # suffix mismatch
        ("application/pdf", "quarantined.pdf", DocumentStatus.QUARANTINED, False),
        ("application/pdf", "safe.pdf", DocumentStatus.ACTIVE, True),
        ("text/plain", "safe.txt", DocumentStatus.ACTIVE, True),
    ],
)
def test_file_safe_inline_and_quarantined_headers(
    tmp_path: Path,
    mime: str,
    name: str,
    status: DocumentStatus,
    expect_inline: bool,
) -> None:
    body = b"<script>alert(1)</script>" if not expect_inline else b"%PDF-1.4"
    docs = _active_doc(tmp_path, mime=mime, name=name, data=body, status=status)
    client, _ = _client(tmp_path, _registry(docs=docs))

    resp = client.get("/api/v1/documents/d1/file?disposition=inline", headers=AUTH)
    assert resp.status_code == 200
    assert resp.headers["x-content-type-options"] == "nosniff"
    disposition = resp.headers["content-disposition"]
    ctype = resp.headers["content-type"]
    if expect_inline:
        assert disposition.startswith("inline")
    else:
        assert disposition.startswith("attachment")
        assert ctype.startswith("application/octet-stream")
        assert not ctype.startswith(("text/html", "image/svg+xml", "text/javascript"))
        assert resp.headers.get("content-security-policy") == "sandbox"


def _cursor_raw(
    csort: str, tag: str, body: str, doc_id: str = "d1", direction: str = "desc"
) -> str:
    raw = f"v2|{csort}|{direction}|{tag}:{body}|{doc_id}".encode()
    return base64.urlsafe_b64encode(raw).decode()


@pytest.mark.parametrize(
    ("sort", "tag", "body"),
    [
        ("acquired", "s", "not-a-date"),  # exact #1141 repro: 'not-a-date'::timestamptz 500
        ("acquired", "n", ""),  # NULL cursor on non-null sort
        ("acquired", "i", "42"),
        ("acquired", "d", "2024-01-01"),
        ("created", "t", "2024-01-01T00:00:00+00:00"),
        ("status", "n", ""),
        ("status", "i", "3"),
        ("title", "i", "1"),
        ("title", "t", "2024-01-01T00:00:00"),
        ("category", "t", "2024-01-01T00:00:00"),
        ("chunks", "s", "five"),
        ("entities", "t", "2024-01-01T00:00:00"),
        ("acquired", "t", "not-an-iso-date"),
    ],
)
def test_cursor_tag_mismatch_returns_400(tmp_path: Path, sort: str, tag: str, body: str) -> None:
    token = _cursor_raw(sort, tag, body)
    client, _ = _client(tmp_path / f"{sort}-{tag}")
    resp = client.get(f"/api/v1/documents?sort={sort}&dir=desc&cursor={token}", headers=AUTH)
    assert resp.status_code == 400, resp.text


def test_cursor_extra_segment_empty_doc_id_and_max_length(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    extra = base64.urlsafe_b64encode(
        b"v2|acquired|desc|t:2024-01-01T00:00:00+00:00|d1|extra"
    ).decode()
    assert client.get(f"/api/v1/documents?cursor={extra}", headers=AUTH).status_code == 400
    bad_id = _cursor_raw("acquired", "t", "2024-01-01T00:00:00+00:00", doc_id="")
    assert client.get(f"/api/v1/documents?cursor={bad_id}", headers=AUTH).status_code == 400
    too_long = "A" * 513
    assert client.get(f"/api/v1/documents?cursor={too_long}", headers=AUTH).status_code == 422


@pytest.mark.parametrize(
    ("sort", "value"),
    [
        (DocumentSort.ACQUIRED, datetime.now(UTC)),
        (DocumentSort.CREATED, date(2024, 5, 1)),
        (DocumentSort.CREATED, None),
        (DocumentSort.TITLE, "a|b percent % title"),
        (DocumentSort.CATEGORY, None),
        (DocumentSort.STATUS, "active"),
        (DocumentSort.ENTITIES, 12),
        (DocumentSort.CHUNKS, None),
    ],
)
def test_valid_cursors_roundtrip_for_all_sorts(
    sort: DocumentSort, value: datetime | date | int | str | None
) -> None:
    anchor = ListAnchor(sort=sort, direction=SortDir.DESC, value=value, doc_id="doc-1")
    token = _encode_cursor(anchor)
    assert token is not None and len(token) <= 512
    decoded = _decode_cursor(token, sort, SortDir.DESC)
    assert decoded is not None and decoded.value == value and decoded.doc_id == "doc-1"


def _postgres_dsn_or_skip() -> str:
    if not _PG_DSN:
        pytest.skip("DOKTOK_TEST_DATABASE_URL not set")
    import psycopg

    try:
        with psycopg.connect(_PG_DSN, connect_timeout=2):
            pass
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"test Postgres not reachable: {exc}")
    return _PG_DSN


def test_postgres_cursor_tag_mismatch_is_400_not_500(tmp_path: Path) -> None:
    """Against real Postgres: malformed tag cursors return 400 (never ::timestamptz cast 500),
    and legitimate cursor pagination across sorts keeps working."""
    dsn = _postgres_dsn_or_skip()
    from doktok_storage_postgres import Database, PostgresDocumentRepository, migrate

    db = Database(dsn)
    migrate(db)
    pg_repo = PostgresDocumentRepository(db)
    tenant = f"test-p5-cursor-{os.urandom(4).hex()}"
    try:
        for i in range(4):
            pg_repo.add(
                Document(
                    id=f"{tenant}-doc-{i}",
                    tenant_id=tenant,
                    sha256=f"{i}" * 64,
                    original_filename=f"file-{i}.pdf",
                    title=f"title-{i}",
                    detected_mime="application/pdf",
                    status=DocumentStatus.ACTIVE,
                    storage_path=str(tmp_path / f"{i}"),
                    document_date=date(2024, 1, i + 1),
                    created_at=datetime.now(UTC),
                )
            )

        registry = _registry()
        registry.register(DocumentRepository, pg_repo)  # type: ignore[type-abstract]
        settings = Settings(
            env="test",
            tenant_tokens={"tok-pg": tenant},
            files_root=str(tmp_path),
            _env_file=None,
        )  # type: ignore[call-arg]
        # raise_server_exceptions=False ensures we assert on the real HTTP status code (500 vs 400).
        client = TestClient(
            create_app(settings=settings, registry=registry), raise_server_exceptions=False
        )
        headers = {"Authorization": "Bearer tok-pg"}

        bad_cursors = [
            f"/api/v1/documents?sort=acquired&cursor={_cursor_raw('acquired', 's', 'not-a-date')}",
            f"/api/v1/documents?sort=acquired&cursor={_cursor_raw('acquired', 'n', '')}",
            f"/api/v1/documents?sort=chunks&cursor={_cursor_raw('chunks', 's', 'abc')}",
            (
                "/api/v1/documents?sort=entities&cursor="
                f"{_cursor_raw('entities', 't', '2024-01-01T00:00:00')}"
            ),
            f"/api/v1/documents?sort=created&cursor={_cursor_raw('created', 's', 'not-a-date')}",
            f"/api/v1/documents?sort=status&cursor={_cursor_raw('status', 'n', '')}",
        ]
        for url in bad_cursors:
            resp = client.get(url, headers=headers)
            assert resp.status_code == 400, (url, resp.text[:300])

        # Legit pagination roundtrip on Postgres for non-null and nullable sorts.
        cases = [
            ("sort=acquired&dir=asc", ["0", "1"], ["2", "3"]),
            ("sort=title&dir=desc", ["3", "2"], ["1", "0"]),
            ("sort=created&dir=desc", ["3", "2"], ["1", "0"]),
            ("sort=chunks&dir=asc", ["0", "1"], ["2", "3"]),
        ]
        for sort_qs, first_ids, second_ids in cases:
            p1 = client.get(f"/api/v1/documents?{sort_qs}&limit=2", headers=headers)
            assert p1.status_code == 200, p1.text
            body = p1.json()
            assert [d["id"].rsplit("-", 1)[1] for d in body["items"]] == first_ids
            assert body["next_cursor"]
            p2 = client.get(
                f"/api/v1/documents?{sort_qs}&limit=2&cursor={body['next_cursor']}",
                headers=headers,
            )
            assert p2.status_code == 200, p2.text
            assert [d["id"].rsplit("-", 1)[1] for d in p2.json()["items"]] == second_ids
    finally:
        with db.connection() as conn:
            conn.execute("DELETE FROM documents WHERE tenant_id=%s", (tenant,))
        db.close()
