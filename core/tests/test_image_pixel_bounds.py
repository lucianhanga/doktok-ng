"""Direct image pixel bounds and uncompressed render window budget tests (#1221)."""

from __future__ import annotations

import io
from collections.abc import Iterable, Sequence
from pathlib import Path

import pytest
from doktok_contracts.errors import RenderLimitExceededError
from doktok_contracts.media import OcrPageResult, OcrTextLine, RenderedPage
from doktok_core.extraction.service import MAX_DIRECT_IMAGE_PIXELS, extract_document
from PIL import Image


class _Text:
    def extract(self, path: str) -> str:
        return ""


class _PdfText:
    def extract_pages(self, path: str) -> list[str]:
        return ["", "", "", ""]


class _Classifier:
    def page_image_coverage(self, path: str) -> list[float]:
        return [1.0, 1.0, 1.0, 1.0]


def _png_size(png: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(png)) as im:
        return im.size


def test_direct_image_downscaled_consistently_for_ocr_and_builder(tmp_path: Path) -> None:
    path = tmp_path / "huge.png"
    Image.new("RGB", (4500, 3000), "white").save(path, format="PNG")  # 13.5 MP
    original = path.read_bytes()

    seen_ocr: list[bytes] = []
    seen_builder: list[bytes] = []

    class _Ocr:
        def ocr_image(self, image_png: bytes) -> OcrPageResult:
            seen_ocr.append(image_png)
            w, h = _png_size(image_png)
            return OcrPageResult(
                text="hello",
                lines=[OcrTextLine("hello", 10, 10, 100, 40)],
                width=w,
                height=h,
            )

    class _Builder:
        def build(self, pages: Iterable[RenderedPage]) -> bytes:
            for p in pages:
                seen_builder.append(p.image_png)
            return b"%PDF-scaled"

    result, normalized = extract_document(
        "image/png",
        str(path),
        text_extractor=_Text(),
        pdf_extractor=_PdfText(),
        ocr=_Ocr(),
        builder=_Builder(),
    )
    assert normalized == b"%PDF-scaled"
    assert len(seen_ocr) == 1 and seen_builder == seen_ocr  # exact same downscaled bytes
    nw, nh = _png_size(seen_ocr[0])
    assert nw * nh <= MAX_DIRECT_IMAGE_PIXELS
    assert (nw, nh) != (4500, 3000)
    assert len(result.page_layouts) == 1 and result.page_layouts[0] is not None
    layout = result.page_layouts[0]
    assert (layout.width_px, layout.height_px) == (nw, nh)
    assert seen_ocr[0] != original


def test_direct_small_image_not_reencoded(tmp_path: Path) -> None:
    path = tmp_path / "small.png"
    Image.new("RGB", (640, 480), "white").save(path, format="PNG")
    original = path.read_bytes()

    seen: list[bytes] = []

    class _Ocr:
        def ocr_image(self, image_png: bytes) -> OcrPageResult:
            seen.append(image_png)
            return OcrPageResult(text="ok", width=640, height=480)

    result, normalized = extract_document(
        "image/png",
        str(path),
        text_extractor=_Text(),
        pdf_extractor=_PdfText(),
        ocr=_Ocr(),
        builder=None,
    )
    assert result.content_md == "ok" and normalized is None
    assert seen == [original]


def test_render_window_budget_counts_uncompressed_rgb(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fitz
    from doktok_modalities_files import PyMuPdfRenderer

    path = tmp_path / "flat.pdf"
    doc = fitz.open()
    for _ in range(2):
        doc.new_page(width=400, height=400)  # flat white -> tiny PNG, 400*400*3 = 480 KB RGB
    doc.save(str(path))
    doc.close()

    # PNG sum for 2 pages is only a few KB; uncompressed RGB sum is ~960 KB. Budget of 700 KB passes
    # a single page and must reject two pages despite tiny compressed PNGs.
    monkeypatch.setattr("doktok_modalities_files.render.MAX_WINDOW_PNG_BYTES", 700_000)
    one = PyMuPdfRenderer().render_pages_subset(str(path), [0], dpi=72)
    assert len(one) == 1
    with pytest.raises(RenderLimitExceededError):
        PyMuPdfRenderer().render_pages_subset(str(path), [0, 1], dpi=72)


def test_extract_pdf_halves_windows_on_budget_limit(tmp_path: Path) -> None:
    import fitz

    pdf = tmp_path / "four.pdf"
    doc = fitz.open()
    for _ in range(4):
        doc.new_page()
    doc.save(str(pdf))
    doc.close()

    seen_windows: list[list[int]] = []

    class _BudgetRenderer:
        def render_pages(self, path: str, dpi: int = 200) -> list[bytes]:
            return []

        def render_pages_subset(
            self, path: str, page_indices: Sequence[int], dpi: int = 200
        ) -> dict[int, bytes]:
            seen_windows.append(list(page_indices))
            if len(page_indices) > 2:
                raise RenderLimitExceededError("window too big")
            return {i: f"png-{i}".encode() for i in page_indices}

    class _Ocr:
        def ocr_image(self, image_png: bytes) -> OcrPageResult:
            return OcrPageResult(text=image_png.decode())

    result, _ = extract_document(
        "application/pdf",
        str(pdf),
        text_extractor=_Text(),
        pdf_extractor=_PdfText(),
        ocr=_Ocr(),
        renderer=_BudgetRenderer(),
        classifier=_Classifier(),
        ocr_concurrency=1,  # sequential window path
    )
    assert result.extraction_method == "ocr"
    assert "png-0" in result.pages[0] and "png-3" in result.pages[3]
    assert any(len(w) <= 2 for w in seen_windows)
