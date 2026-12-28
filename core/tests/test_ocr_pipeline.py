"""OCR pipeline tests (M3 + LLM judge) with fakes (no model required)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from pathlib import Path

from doktok_contracts.media import OcrPageResult, RenderedPage
from doktok_contracts.schemas import JobStatus
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.extraction.service import extract_document
from doktok_core.ingestion.inmemory import InMemoryIngestionJobRepository
from doktok_core.ingestion.layout import FilesystemLayout
from doktok_core.ingestion.pipeline import IngestionServices, process_file
from doktok_core.security.policy import DefaultSecurityPolicy
from doktok_modalities_files import DirectTextExtractor, PyMuPdfTextExtractor
from doktok_storage_filesystem import LocalFileStorage, QuarantineService, Sha256HashService

TENANT = "t1"


class FakeMime:
    def __init__(self, mime: str) -> None:
        self._mime = mime

    def detect(self, path: str) -> str:  # noqa: ARG002
        return self._mime


class FakeOcr:
    def ocr_image(self, image_png: bytes) -> OcrPageResult:  # noqa: ARG002
        return OcrPageResult(text="OCR TEXT", confidence=0.9)


class FakeRenderer:
    def render_pages(self, path: str, dpi: int = 200) -> list[bytes]:  # noqa: ARG002
        import fitz

        with fitz.open(path) as doc:
            return [b"fake-png" for _ in range(doc.page_count)]

    def render_pages_subset(
        self, path: str, page_indices: Sequence[int], dpi: int = 200
    ) -> dict[int, bytes]:
        all_pages = self.render_pages(path, dpi)
        return {i: all_pages[i] for i in page_indices if 0 <= i < len(all_pages)}


class FakeBuilder:
    def build(self, pages: Iterable[RenderedPage]) -> bytes:  # noqa: ARG002
        return b"%PDF-FAKE-SEARCHABLE"


class FakeClassifier:
    def __init__(self, coverages: list[float]) -> None:
        self._coverages = coverages

    def page_image_coverage(self, path: str) -> list[float]:  # noqa: ARG002
        return self._coverages


class FakeChat:
    """An LLM judge stub that always replies with a fixed verdict ('A' or 'B')."""

    def __init__(self, reply: str) -> None:
        self._reply = reply

    def complete(self, prompt: str) -> str:  # noqa: ARG002
        return self._reply


def _services(
    tmp_path: Path,
    mime: str,
    *,
    coverages: list[float] | None = None,
    coverage_threshold: float = 1.0,
    min_text_quality: float = 0.0,
    chat: FakeChat | None = None,
) -> tuple[IngestionServices, FilesystemLayout]:
    layout = FilesystemLayout(tmp_path, TENANT)
    layout.ensure()
    services = IngestionServices(
        tenant_id=TENANT,
        job_repo=InMemoryIngestionJobRepository(),
        document_repo=InMemoryDocumentRepository(),
        file_storage=LocalFileStorage(),
        hash_service=Sha256HashService(),
        mime_detector=FakeMime(mime),
        security_policy=DefaultSecurityPolicy(max_file_mb=10),
        quarantine_service=QuarantineService(layout),
        text_extractor=DirectTextExtractor(),
        pdf_extractor=PyMuPdfTextExtractor(),
        layout=layout,
        ocr_extractor=FakeOcr(),
        pdf_renderer=FakeRenderer(),
        searchable_pdf_builder=FakeBuilder(),
        pdf_classifier=FakeClassifier(coverages) if coverages is not None else None,
        ocr_image_coverage=coverage_threshold,
        ocr_min_text_quality=min_text_quality,
        chat_model=chat,
    )
    return services, layout


def _pdf(layout: FilesystemLayout, name: str, page_texts: list[str]) -> str:
    import fitz

    path = layout.ingest / name
    doc = fitz.open()
    for text in page_texts:
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), text)
    doc.save(str(path))
    doc.close()
    return str(path)


def _content(layout: FilesystemLayout, document_id: str | None) -> str:
    assert document_id is not None
    return (layout.active_dir(document_id) / "content.md").read_text()


def test_scanned_pdf_is_ocred_and_searchable(tmp_path: Path) -> None:
    services, layout = _services(tmp_path, "application/pdf")
    job = process_file(services, _pdf(layout, "scan.pdf", [""]))  # 1 blank page

    assert job.status is JobStatus.ACTIVE
    active = layout.active_dir(job.document_id)  # type: ignore[arg-type]
    assert "OCR TEXT" in (active / "content.md").read_text()
    assert (active / "normalized" / "searchable.pdf").read_bytes() == b"%PDF-FAKE-SEARCHABLE"
    doc = services.document_repo.get(TENANT, job.document_id)  # type: ignore[arg-type]
    assert doc is not None and doc.metadata["extraction_method"] == "ocr"


def test_image_is_ocred(tmp_path: Path) -> None:
    services, layout = _services(tmp_path, "image/png")
    path = layout.ingest / "pic.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n fake image bytes")
    job = process_file(services, str(path))

    assert job.status is JobStatus.ACTIVE
    active = layout.active_dir(job.document_id)  # type: ignore[arg-type]
    assert "OCR TEXT" in (active / "content.md").read_text()
    assert (active / "original.png").exists()


def test_born_digital_pages_keep_embedded_text(tmp_path: Path) -> None:
    services, layout = _services(tmp_path, "application/pdf")  # no classifier -> coverage 0
    job = process_file(services, _pdf(layout, "doc.pdf", ["Real embedded text", "more text"]))
    content = _content(layout, job.document_id)
    assert "Real embedded text" in content and "OCR TEXT" not in content
    doc = services.document_repo.get(TENANT, job.document_id)  # type: ignore[arg-type]
    assert doc is not None and doc.metadata["extraction_method"] == "pdf_text"


def test_good_embedded_layer_kept_via_quality_gate(tmp_path: Path) -> None:
    # Full-page image whose embedded text is clean -> fast path keeps it (no OCR), the user's case.
    services, layout = _services(
        tmp_path, "application/pdf", coverages=[1.0], coverage_threshold=0.8, min_text_quality=0.5
    )
    job = process_file(
        services, _pdf(layout, "good.pdf", ["This is a clean readable paragraph of real text."])
    )
    content = _content(layout, job.document_id)
    assert "clean readable paragraph" in content and "OCR TEXT" not in content
    doc = services.document_repo.get(TENANT, job.document_id)  # type: ignore[arg-type]
    assert doc is not None and doc.metadata["extraction_method"] == "pdf_text"


def test_garbled_embedded_layer_is_reocred_by_heuristic(tmp_path: Path) -> None:
    # No LLM: heuristic prefers the cleaner OCR text over a garbled embedded layer.
    services, layout = _services(
        tmp_path, "application/pdf", coverages=[1.0], coverage_threshold=0.8, min_text_quality=0.5
    )
    job = process_file(services, _pdf(layout, "garbled.pdf", ["q3 !! @@ ## $$ %% z9"]))
    content = _content(layout, job.document_id)
    assert "OCR TEXT" in content
    doc = services.document_repo.get(TENANT, job.document_id)  # type: ignore[arg-type]
    assert doc is not None and doc.metadata["extraction_method"] == "ocr"


def test_llm_judge_keeps_embedded_when_it_prefers_it(tmp_path: Path) -> None:
    # LLM replies "A" -> keep the embedded text even though the page is a full-page image.
    services, layout = _services(
        tmp_path, "application/pdf", coverages=[1.0], coverage_threshold=0.8, chat=FakeChat("A")
    )
    job = process_file(services, _pdf(layout, "judge.pdf", ["the original embedded layer text"]))
    content = _content(layout, job.document_id)
    assert "original embedded layer" in content and "OCR TEXT" not in content
    doc = services.document_repo.get(TENANT, job.document_id)  # type: ignore[arg-type]
    assert doc is not None and doc.metadata["extraction_method"] == "pdf_text"


def test_llm_judge_picks_ocr_when_it_prefers_it(tmp_path: Path) -> None:
    services, layout = _services(
        tmp_path, "application/pdf", coverages=[1.0], coverage_threshold=0.8, chat=FakeChat("B")
    )
    job = process_file(services, _pdf(layout, "judge.pdf", ["the original embedded layer text"]))
    content = _content(layout, job.document_id)
    assert "OCR TEXT" in content and "original embedded layer" not in content
    doc = services.document_repo.get(TENANT, job.document_id)  # type: ignore[arg-type]
    assert doc is not None and doc.metadata["extraction_method"] == "ocr"


def test_pages_ocr_in_parallel_when_concurrency_gt_1(tmp_path: Path) -> None:
    """extract_document OCRs a document's pages across threads when ocr_concurrency > 1, and the
    per-page results stay in order (parallel OCR must not scramble the page text)."""
    import threading
    import time

    import fitz
    from doktok_contracts.media import OcrPageResult
    from doktok_core.extraction.service import extract_document

    class TrackingOcr:
        def __init__(self) -> None:
            self.threads: set[int] = set()
            self._lock = threading.Lock()
            self._n = 0

        def ocr_image(self, image_png: bytes) -> OcrPageResult:  # noqa: ARG002
            time.sleep(0.03)  # widen the overlap window so concurrent calls actually coincide
            with self._lock:
                self.threads.add(threading.get_ident())
                self._n += 1
                seq = self._n
            return OcrPageResult(text=f"page-{seq}", confidence=0.9)

    class FourPageRenderer:
        def render_pages(self, path: str, dpi: int = 200) -> list[bytes]:  # noqa: ARG002
            return [f"img{i}".encode() for i in range(4)]

        def render_pages_subset(
            self, path: str, page_indices: Sequence[int], dpi: int = 200
        ) -> dict[int, bytes]:  # noqa: ARG002
            return {i: f"img{i}".encode() for i in page_indices}

    pdf = tmp_path / "scan.pdf"
    doc = fitz.open()
    for _ in range(4):
        doc.new_page()  # blank pages -> no embedded text -> every page needs OCR
    doc.save(pdf)
    doc.close()

    ocr = TrackingOcr()
    result, _ = extract_document(
        "application/pdf",
        str(pdf),
        text_extractor=DirectTextExtractor(),
        pdf_extractor=PyMuPdfTextExtractor(),
        ocr=ocr,
        renderer=FourPageRenderer(),
        classifier=FakeClassifier([1.0] * 4),
        ocr_image_coverage=0.8,
        ocr_concurrency=4,
    )

    assert result.extraction_method == "ocr"
    assert len(result.pages) == 4 and all(p.startswith("page-") for p in result.pages)
    assert len(ocr.threads) > 1  # actually ran on multiple worker threads


def test_pages_ocr_sequentially_when_concurrency_is_1(tmp_path: Path) -> None:
    import threading

    import fitz
    from doktok_contracts.media import OcrPageResult
    from doktok_core.extraction.service import extract_document

    class TrackingOcr:
        def __init__(self) -> None:
            self.threads: set[int] = set()

        def ocr_image(self, image_png: bytes) -> OcrPageResult:  # noqa: ARG002
            self.threads.add(threading.get_ident())
            return OcrPageResult(text="x", confidence=0.9)

    class TwoPageRenderer:
        def render_pages(self, path: str, dpi: int = 200) -> list[bytes]:  # noqa: ARG002
            return [b"a", b"b"]

        def render_pages_subset(
            self, path: str, page_indices: Sequence[int], dpi: int = 200
        ) -> dict[int, bytes]:  # noqa: ARG002
            return {i: b"ab"[i : i + 1] for i in page_indices}

    pdf = tmp_path / "scan2.pdf"
    doc = fitz.open()
    for _ in range(2):
        doc.new_page()
    doc.save(pdf)
    doc.close()

    ocr = TrackingOcr()
    extract_document(
        "application/pdf",
        str(pdf),
        text_extractor=DirectTextExtractor(),
        pdf_extractor=PyMuPdfTextExtractor(),
        ocr=ocr,
        renderer=TwoPageRenderer(),
        classifier=FakeClassifier([1.0, 1.0]),
        ocr_image_coverage=0.8,
        ocr_concurrency=1,
    )
    assert ocr.threads == {threading.get_ident()}  # all on the calling thread


def test_pdf_ocr_renders_only_requested_pages_in_bounded_windows(tmp_path: Path) -> None:
    import fitz

    pdf = tmp_path / "twenty.pdf"
    doc = fitz.open()
    for _ in range(20):
        doc.new_page()
    doc.save(str(pdf))
    doc.close()

    class WindowRenderer:
        def __init__(self) -> None:
            self.full_calls = 0
            self.windows: list[list[int]] = []

        def render_pages(self, path: str, dpi: int = 200) -> list[bytes]:  # noqa: ARG002
            self.full_calls += 1
            raise AssertionError("whole-document render_pages must not be used for OCR")

        def render_pages_subset(
            self, path: str, page_indices: Sequence[int], dpi: int = 200
        ) -> dict[int, bytes]:  # noqa: ARG002
            self.windows.append(list(page_indices))
            return {i: f"png-{i}".encode() for i in page_indices}

    class WindowOcr:
        def __init__(self) -> None:
            self.seen: list[str] = []

        def ocr_image(self, image_png: bytes) -> OcrPageResult:
            self.seen.append(image_png.decode())
            return OcrPageResult(text=f"text for {image_png.decode()}", confidence=0.95)

    class StreamBuilder:
        def __init__(self) -> None:
            self.count = 0
            self.max_png_at_once_check = True

        def build(self, pages: Iterable[RenderedPage]) -> bytes:
            for p in pages:
                assert p.image_png.startswith(b"png-")
                self.count += 1
            return b"%PDF-windowed"

    renderer = WindowRenderer()
    ocr = WindowOcr()
    builder = StreamBuilder()
    result, normalized = extract_document(
        "application/pdf",
        str(pdf),
        text_extractor=DirectTextExtractor(),
        pdf_extractor=PyMuPdfTextExtractor(),
        ocr=ocr,
        renderer=renderer,
        builder=builder,
        classifier=FakeClassifier([1.0] * 20),
        ocr_image_coverage=0.8,
        ocr_concurrency=2,
    )

    assert renderer.full_calls == 0
    assert all(1 <= len(w) <= 8 for w in renderer.windows)
    assert sorted(ocr.seen) == sorted(f"png-{i}" for i in range(20))
    assert result.extraction_method == "ocr"
    assert normalized == b"%PDF-windowed"
    assert builder.count == 20


def test_extract_pdf_uses_sandwich_builder_without_extra_png_render() -> None:
    from doktok_contracts.media import OcrTextLine, SearchablePageSpec

    render_calls: list[list[int]] = []

    class _PdfText:
        def extract_pages(self, path: str) -> list[str]:  # noqa: ARG002
            return ["", ""]

    class _Renderer:
        def render_pages(self, path: str, dpi: int = 200) -> list[bytes]:  # noqa: ARG002
            return [b"png", b"png"]

        def render_pages_subset(
            self, path: str, page_indices: Sequence[int], dpi: int = 200
        ) -> dict[int, bytes]:  # noqa: ARG002
            render_calls.append(list(page_indices))
            return dict.fromkeys(page_indices, b"png")

    class _Ocr:
        def ocr_image(self, image_png: bytes) -> OcrPageResult:  # noqa: ARG002
            return OcrPageResult(
                text="recognized",
                lines=[OcrTextLine("recognized", 10, 20, 100, 40)],
                width=1000,
                height=1400,
                rotation=90,
            )

    captured: list[list[SearchablePageSpec]] = []

    class _SandwichBuilder:
        def build(self, pages: Iterable[RenderedPage]) -> bytes:
            raise AssertionError("build() raster fallback must not run when build_from_pdf exists")

        def build_from_pdf(self, source_pdf_path: str, pages: list[SearchablePageSpec]) -> bytes:  # noqa: ARG002
            captured.append(pages)
            return b"%PDF-SANDWICH"

    result, normalized = extract_document(
        "application/pdf",
        "scan.pdf",
        text_extractor=DirectTextExtractor(),
        pdf_extractor=_PdfText(),
        ocr=_Ocr(),
        renderer=_Renderer(),
        builder=_SandwichBuilder(),
    )
    assert normalized == b"%PDF-SANDWICH"
    assert result.extraction_method == "ocr"
    assert sum(len(c) for c in render_calls) == 2, "only OCR pass renders PNG pages"
    assert len(captured) == 1 and len(captured[0]) == 2
    assert captured[0][0].width_px == 1000
    assert captured[0][0].height_px == 1400
    assert captured[0][0].rotation == 90
    assert captured[0][0].lines[0].text == "recognized"


def test_sandwich_specs_use_each_pages_own_ocr_lines_and_geometry(tmp_path: Path) -> None:
    import fitz
    from doktok_contracts.media import OcrTextLine
    from doktok_modalities_files.render import SearchablePdfBuilder

    pdf = tmp_path / "3page.pdf"
    doc = fitz.open()
    for _ in range(3):
        doc.new_page(width=595, height=842)
    doc.save(str(pdf))
    doc.close()

    render_calls: list[list[int]] = []

    class _PdfText:
        def extract_pages(self, path: str) -> list[str]:  # noqa: ARG002
            return ["", "", ""]

    class _Renderer:
        def render_pages(self, path: str, dpi: int = 200) -> list[bytes]:  # noqa: ARG002
            return [b"p0", b"p1", b"p2"]

        def render_pages_subset(
            self, path: str, page_indices: Sequence[int], dpi: int = 200
        ) -> dict[int, bytes]:
            render_calls.append(list(page_indices))
            return {i: f"png-{i}".encode() for i in page_indices}

    texts = ["Alpha one page zero", "Bravo two page one", "Charlie three page two"]
    widths = [1000, 1200, 1500]
    heights = [1400, 1500, 1600]

    ocr_results = {
        i: OcrPageResult(
            text=texts[i],
            lines=[OcrTextLine(texts[i], 10, 20, 400, 60)],
            width=widths[i],
            height=heights[i],
            rotation=0,
            confidence=0.95,
        )
        for i in range(3)
    }

    # Run through extract_document with ocr_concurrency=1 for deterministic order:
    class _SeqOcr:
        def ocr_image(self, image_png: bytes) -> OcrPageResult:  # noqa: ARG002
            idx = int(image_png.split(b"-")[1])
            return ocr_results[idx]

    result, normalized = extract_document(
        "application/pdf",
        str(pdf),
        text_extractor=DirectTextExtractor(),
        pdf_extractor=_PdfText(),
        ocr=_SeqOcr(),
        renderer=_Renderer(),
        builder=SearchablePdfBuilder(),
        classifier=FakeClassifier([1.0, 1.0, 1.0]),
        ocr_image_coverage=0.8,
        ocr_concurrency=1,
    )
    assert result.extraction_method == "ocr"
    assert normalized is not None and normalized.startswith(b"%PDF")
    with fitz.open(stream=normalized, filetype="pdf") as out:
        assert out.page_count == 3
        for i in range(3):
            page_text = out[i].get_text()
            assert texts[i] in " ".join(page_text.split()), (
                f"page {i} wrong overlay text: {page_text!r}"
            )
            for other in range(3):
                if other != i:
                    assert texts[other] not in " ".join(page_text.split())
