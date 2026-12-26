"""Real PyMuPDF renderer + searchable-PDF builder tests (no LLM required)."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from doktok_contracts.media import OcrTextLine, RenderedPage, SearchablePageSpec
from doktok_modalities_files import (
    PyMuPdfClassifier,
    PyMuPdfRenderer,
    SearchablePdfBuilder,
    rotate_source,
)


def _make_pdf(tmp_path: Path, text: str) -> str:
    import fitz

    path = tmp_path / "doc.pdf"
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), text)
    doc.save(str(path))
    doc.close()
    return str(path)


def test_renderer_produces_png_pages(tmp_path: Path) -> None:
    images = PyMuPdfRenderer().render_pages(_make_pdf(tmp_path, "hello"), dpi=120)
    assert len(images) == 1
    assert images[0].startswith(b"\x89PNG")  # PNG signature


def test_searchable_pdf_contains_text_layer(tmp_path: Path) -> None:
    import fitz

    image = PyMuPdfRenderer().render_pages(_make_pdf(tmp_path, "anything"), dpi=120)[0]
    pdf_bytes = SearchablePdfBuilder().build(
        [RenderedPage(image_png=image, text="searchable words")]
    )

    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        assert doc.page_count == 1
        assert "searchable words" in doc[0].get_text()


def test_searchable_pdf_positions_text_at_line_boxes(tmp_path: Path) -> None:
    import fitz

    image = PyMuPdfRenderer().render_pages(_make_pdf(tmp_path, "x"), dpi=120)[0]
    line = OcrTextLine(text="positioned", x0=100, y0=200, x1=400, y1=240)
    pdf_bytes = SearchablePdfBuilder().build(
        [RenderedPage(image_png=image, text="ignored when lines are present", lines=[line])]
    )

    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        # get_text("words") -> [x0, y0, x1, y1, word, ...]; the invisible layer still has positions.
        hits = [w for w in doc[0].get_text("words") if w[4] == "positioned"]
        assert hits, "expected the positioned line to be searchable"
        x0, y0, _x1, _y1 = hits[0][:4]
        # Sits at the line box (image px == PDF points), not whole-page flowed at the top-left.
        assert 90 <= x0 <= 410 and 190 <= y0 <= 260


def test_rotate_source_pdf_bumps_page_rotation(tmp_path: Path) -> None:
    import fitz

    data = Path(_make_pdf(tmp_path, "hello")).read_bytes()
    rotated = rotate_source(data, "application/pdf", 90)
    with fitz.open(stream=rotated, filetype="pdf") as doc:
        assert doc[0].rotation == 90  # lossless /Rotate bump
    assert rotate_source(data, "application/pdf", 0) == data  # no-op


def test_rotate_source_image_swaps_dimensions() -> None:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (40, 10), "white").save(buffer, format="PNG")
    rotated = rotate_source(buffer.getvalue(), "image/png", 90)
    with Image.open(io.BytesIO(rotated)) as image:
        assert image.size == (10, 40)  # a 90deg turn swaps width/height


def test_rotate_source_rejects_unsupported_type() -> None:
    with pytest.raises(ValueError, match="cannot rotate"):
        rotate_source(b"x", "text/plain", 90)


def test_classifier_flags_full_page_image_and_ignores_plain_text(tmp_path: Path) -> None:
    # A full-page image page (image + text layer) -> high coverage; a text-only page -> ~0.
    image = PyMuPdfRenderer().render_pages(_make_pdf(tmp_path, "scanned"), dpi=120)[0]
    scanned_pdf = SearchablePdfBuilder().build([RenderedPage(image_png=image, text="layer")])
    scanned_path = tmp_path / "scanned.pdf"
    scanned_path.write_bytes(scanned_pdf)

    coverage = PyMuPdfClassifier().page_image_coverage(str(scanned_path))
    assert coverage[0] >= 0.8

    text_only = PyMuPdfClassifier().page_image_coverage(_make_pdf(tmp_path, "just text"))
    assert text_only[0] < 0.5


def _make_sized_pdf(tmp_path: Path, width: float, height: float) -> str:
    import fitz

    path = tmp_path / "sized.pdf"
    doc = fitz.open()
    doc.new_page(width=width, height=height)
    doc.save(str(path))
    doc.close()
    return str(path)


def test_absurd_mediabox_page_raises_render_limit(tmp_path: Path) -> None:
    # A crafted 100k x 100k pt MediaBox cannot be rasterized even at the minimum useful DPI.
    from doktok_contracts.errors import RenderLimitExceededError

    path = _make_sized_pdf(tmp_path, 100_000, 100_000)
    with pytest.raises(RenderLimitExceededError):
        PyMuPdfRenderer().render_pages(path, dpi=200)


def test_oversized_page_is_downscaled_within_pixel_cap(tmp_path: Path) -> None:
    # 20k x 20k pt at 200 DPI would be ~3.1 Gpx; the renderer must clamp under the cap instead.
    from doktok_modalities_files.render import MAX_PAGE_PIXELS
    from PIL import Image

    path = _make_sized_pdf(tmp_path, 20_000, 20_000)
    (png,) = PyMuPdfRenderer().render_pages(path, dpi=200)
    image = Image.open(io.BytesIO(png))
    assert image.width * image.height <= MAX_PAGE_PIXELS


def test_render_pages_subset_renders_only_requested_pages(tmp_path: Path) -> None:
    import fitz

    path = tmp_path / "five.pdf"
    doc = fitz.open()
    for i in range(5):
        page = doc.new_page()
        page.insert_text((72, 72), f"page {i}")
    doc.save(str(path))
    doc.close()

    out = PyMuPdfRenderer().render_pages_subset(str(path), [4, 1, 2], dpi=110)
    assert set(out) == {4, 1, 2}
    for png in out.values():
        assert png.startswith(b"\x89PNG")


def test_render_pages_subset_enforces_window_byte_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import doktok_modalities_files.render as render_mod
    from doktok_contracts.errors import RenderLimitExceededError

    monkeypatch.setattr(render_mod, "MAX_WINDOW_PNG_BYTES", 10)
    path = _make_pdf(tmp_path, "some text")
    with pytest.raises(RenderLimitExceededError):
        PyMuPdfRenderer().render_pages_subset(path, [0], dpi=120)


def test_searchable_pdf_builder_accepts_generator(tmp_path: Path) -> None:
    image = PyMuPdfRenderer().render_pages(_make_pdf(tmp_path, "gen"), dpi=120)[0]
    gen = (RenderedPage(image_png=image, text=f"word {i}") for i in range(2))
    data = SearchablePdfBuilder().build(gen)
    import fitz

    with fitz.open(stream=data, filetype="pdf") as doc:
        assert doc.page_count == 2
        assert "word 1" in doc[1].get_text()


def _make_scanned_pdf(tmp_path: Path, width_pt: float = 595.0, height_pt: float = 842.0) -> str:
    import fitz
    from PIL import Image, ImageDraw

    im = Image.new("RGB", (1654, 2339), "white")
    draw = ImageDraw.Draw(im)
    # Simulated scan grain + crisp dark bar (JPEG-compressible, not flat-color PNG).
    import random

    rng = random.Random(42)
    for y in range(0, 2339, 2):
        for x in range(0, 1654, 7):
            v = rng.randint(235, 255)
            draw.rectangle([x, y, x + 5, y + 1], fill=(v, v, v))
    # Known printed bar whose pixel box we can locate exactly after rendering (word-like aspect):
    draw.rectangle([400, 600, 1000, 660], fill=(20, 20, 20))
    jpg = io.BytesIO()
    im.save(jpg, format="JPEG", quality=85)

    doc = fitz.open()
    page = doc.new_page(width=width_pt, height=height_pt)
    page.insert_image(page.rect, stream=jpg.getvalue())
    path = tmp_path / "scan.pdf"
    doc.save(str(path))
    doc.close()
    return str(path)


def _dark_bbox(png_bytes: bytes) -> tuple[int, int, int, int]:
    import numpy as np
    from PIL import Image

    arr = np.array(Image.open(io.BytesIO(png_bytes)).convert("L")) < 100
    ys, xs = arr.nonzero()
    return int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())


@pytest.mark.parametrize("orig_pdf_rot", [0, 90, 180, 270])
@pytest.mark.parametrize("ocr_rotation", [0, 90, 180, 270])
def test_build_from_pdf_overlay_aligns_with_visible_page_pixels(
    tmp_path: Path, orig_pdf_rot: int, ocr_rotation: int
) -> None:
    import fitz

    src_path = _make_scanned_pdf(tmp_path)
    with fitz.open(src_path) as doc:
        doc[0].set_rotation(orig_pdf_rot)
        rotated_bytes = doc.tobytes()
    src_path_rot = tmp_path / f"scan_rot{orig_pdf_rot}.pdf"
    src_path_rot.write_bytes(rotated_bytes)

    # Render exactly as the OCR renderer does, then apply the OCR vote rotation:
    png = PyMuPdfRenderer().render_pages_subset(str(src_path_rot), [0], dpi=200)[0]
    from PIL import Image

    im = Image.open(io.BytesIO(png)).convert("RGB")
    if ocr_rotation:
        im = im.rotate(-ocr_rotation, expand=True)
    w_px, h_px = im.size
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    bx0, by0, bx1, by1 = _dark_bbox(buf.getvalue())

    spec = SearchablePageSpec(
        page_index=0,
        text="INVOICE",
        lines=[OcrTextLine("INVOICE", bx0, by0, bx1, by1)],
        rotation=ocr_rotation,
        width_px=w_px,
        height_px=h_px,
    )
    out_bytes = SearchablePdfBuilder().build_from_pdf(str(src_path_rot), [spec])

    # Small: JPEG background preserved, not expanded into ~11 MB raw RGB per page.
    assert len(out_bytes) < 2_500_000
    with fitz.open(stream=out_bytes, filetype="pdf") as out_doc:
        page = out_doc[0]
        assert page.rotation == 0
        imgs = page.get_images(full=True)
        assert imgs, "expected embedded page image"
        assert imgs[0][7].startswith("DCTDecode") or imgs[0][8] == "DCTDecode"
        # Visible page content is the rotated scan (DCTDecode JPEG), not a shifted/clipped bitmap:
        assert page.rect.width / page.rect.height == pytest.approx(w_px / h_px, rel=1e-3)
        words = [w for w in page.get_text("words") if w[4] == "INVOICE"]
        assert words
        wx0, wy0, wx1, wy1 = words[0][:4]
        # Convert extracted word rect back to OCR image pixels:
        px_per_pt_x = w_px / page.rect.width
        px_per_pt_y = h_px / page.rect.height
        word_px = (wx0 * px_per_pt_x, wy0 * px_per_pt_y, wx1 * px_per_pt_x, wy1 * px_per_pt_y)
        assert word_px[0] == pytest.approx(bx0, abs=4.0)
        assert word_px[1] >= by0 - 8
        assert word_px[3] <= by1 + 8


def test_build_from_pdf_preserves_romanian_and_german_diacritics(tmp_path: Path) -> None:
    import fitz

    src = _make_scanned_pdf(tmp_path)
    text = "Büro für Größen: șofer în țară, înăuntru"
    line = OcrTextLine(text, 100, 100, 900, 132)
    out = SearchablePdfBuilder().build_from_pdf(
        src,
        [SearchablePageSpec(page_index=0, text=text, lines=[line], width_px=1654, height_px=2339)],
    )
    with fitz.open(stream=out, filetype="pdf") as doc:
        extracted = doc[0].get_text()
        assert "șofer" in extracted
        assert "țară" in extracted
        assert "înăuntru" in extracted
        assert "Büro" in extracted and "Größen" in extracted


def test_build_from_pdf_page_count_and_physical_size_match_original(tmp_path: Path) -> None:
    import fitz

    src = _make_pdf(tmp_path, "hello world")
    with fitz.open(src) as doc:
        orig_w, orig_h = doc[0].rect.width, doc[0].rect.height
    out = SearchablePdfBuilder().build_from_pdf(
        src,
        [SearchablePageSpec(page_index=0, text="hello world", lines=[])],
    )
    with fitz.open(stream=out, filetype="pdf") as doc:
        assert doc.page_count == 1
        assert doc[0].rect.width == pytest.approx(orig_w, rel=1e-3)
        assert doc[0].rect.height == pytest.approx(orig_h, rel=1e-3)
        assert "hello world" in doc[0].get_text()


def test_build_image_input_embeds_jpeg_not_lossless_bitmap(tmp_path: Path) -> None:
    import fitz
    from PIL import Image

    im = Image.new("RGB", (1600, 2200), "white")
    from PIL import ImageDraw

    ImageDraw.Draw(im).rectangle([200, 300, 900, 350], fill=(30, 30, 30))
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    line = OcrTextLine("test", 200, 300, 900, 350)
    out = SearchablePdfBuilder().build(
        [RenderedPage(image_png=buf.getvalue(), text="test", lines=[line])]
    )
    with fitz.open(stream=out, filetype="pdf") as doc:
        assert doc.page_count == 1
        xref = doc[0].get_images(full=True)[0][0]
        assert doc.extract_image(xref)["ext"] == "jpeg"
        words = [w for w in doc[0].get_text("words") if w[4] == "test"]
        assert words and words[0][0] == pytest.approx(200, abs=3.0)
