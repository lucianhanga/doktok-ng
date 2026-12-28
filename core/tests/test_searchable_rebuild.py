"""Tests for safe rebuild/recompression of existing searchable.pdf artifacts."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
from doktok_modalities_files.searchable_rebuild import rebuild_document


def _make_scan_source(tmp_path: Path) -> tuple[Path, list[Any]]:
    """Create a 2-page scanned PDF + matching page PIL images at 200 DPI."""
    import fitz
    from PIL import Image, ImageDraw, ImageFilter

    pages: list[Any] = []
    doc = fitz.open()
    import numpy as np

    rng = np.random.default_rng(42)
    for pidx in range(2):
        grain = np.clip(rng.normal(242, 14, (2339, 1654)), 0, 255).astype(np.uint8)
        im = Image.fromarray(grain).convert("RGB").filter(ImageFilter.GaussianBlur(1.2))
        draw = ImageDraw.Draw(im)
        # Draw text-like bars at distinct positions per page (avoid rotation symmetry):
        y0 = 500 + pidx * 300
        draw.rectangle([250, y0, 1100, y0 + 60], fill=(15, 15, 15))
        draw.rectangle([250, y0 + 150, 1400, y0 + 205], fill=(15, 15, 15))
        jpg = io.BytesIO()
        im.save(jpg, format="JPEG", quality=80)
        page = doc.new_page(width=595.44, height=842.04)
        page.insert_image(page.rect, stream=jpg.getvalue())
    src = tmp_path / "original.pdf"
    doc.save(str(src))
    doc.close()

    doc = fitz.open(str(src))
    for page in doc:
        pix = page.get_pixmap(dpi=200)
        png = pix.tobytes("png")
        im = Image.open(io.BytesIO(png)).convert("RGB")
        pages.append(im)
    doc.close()
    return src, pages


def _write_old_searchable(path: Path, images: list[Any], rotations: list[int]) -> None:
    """Mimic the legacy builder: rotate PNG, page rect from PNG fitz doc, raw PNG insert."""
    import fitz

    out = fitz.open()
    for im, rot in zip(images, rotations, strict=True):
        if rot:
            im = im.rotate(-rot, expand=True)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        png_bytes = buf.getvalue()
        fdoc = fitz.open(stream=png_bytes, filetype="png")
        rect = fdoc[0].rect
        fdoc.close()
        np = out.new_page(width=rect.width, height=rect.height)
        np.insert_image(rect, stream=png_bytes)
        np.insert_text((10, 10), "x", render_mode=3)
    path.parent.mkdir(parents=True, exist_ok=True)
    out.save(str(path), garbage=4)
    out.close()


def test_rebuild_pdf_overlay_recovers_ocr_rotation_and_aligns_boxes(tmp_path: Path) -> None:
    import fitz

    doc_dir = tmp_path / "dev" / "docs.active" / "doc1"
    doc_dir.mkdir(parents=True)
    _, images = _make_scan_source(tmp_path)
    (doc_dir / "original.pdf").write_bytes((tmp_path / "original.pdf").read_bytes())

    ocr_rotations = [90, 0]
    _write_old_searchable(doc_dir / "normalized" / "searchable.pdf", images, ocr_rotations)
    old_size = (doc_dir / "normalized" / "searchable.pdf").stat().st_size
    assert old_size > 5_000_000  # legacy builder produced a huge uncompressed-RGB PDF

    # Horizontal line boxes in the upright OCR frame (post-rotation image pixels):
    entries = []
    for pidx, (im, rot) in enumerate(zip(images, ocr_rotations, strict=True)):
        frame = im.rotate(-rot, expand=True) if rot else im
        bx0, by0, bw, bh = 400 + pidx * 60, 300 + pidx * 250, 620, 48
        entries.append(
            {
                "page_number": pidx + 1,
                "text": "HELLO",
                "width_px": frame.width,
                "height_px": frame.height,
                "lines": [{"text": "HELLO", "bbox": [bx0, by0, bx0 + bw, by0 + bh]}],
            }
        )
    (doc_dir / "content.json").write_text(
        json.dumps({"page_count": 2, "pages": entries}), encoding="utf-8"
    )

    dry = rebuild_document(doc_dir, apply=False, skip_recent_seconds=0)
    assert dry.status == "dry_run_ok", dry.detail
    assert dry.method == "pdf_overlay"
    assert (doc_dir / "normalized" / "searchable.pdf").stat().st_size == old_size

    res = rebuild_document(doc_dir, apply=True, skip_recent_seconds=0)
    assert res.status == "rebuilt", f"{res.status}: {res.detail}"
    assert res.new_bytes < old_size * 0.15, f"{res.old_bytes} -> {res.new_bytes}"
    assert not list((doc_dir / "normalized").glob("*.tmp*"))
    assert res.visual_mad < 5.0

    with fitz.open(doc_dir / "normalized" / "searchable.pdf") as out_doc:
        assert out_doc.page_count == 2
        for i, e in enumerate(entries):
            words = [w for w in out_doc[i].get_text("words") if w[4] == "HELLO"]
            assert words, f"page {i} missing HELLO text"
            wx0, wy0 = words[0][0], words[0][1]
            pw, ph = out_doc[i].rect.width, out_doc[i].rect.height
            bx0, by0 = e["lines"][0]["bbox"][0], e["lines"][0]["bbox"][1]
            # Box origin mapped back into OCR image pixel coordinates must match (within 4px):
            assert wx0 * (e["width_px"] / pw) == pytest.approx(bx0, abs=4.0)
            assert wy0 * (e["height_px"] / ph) == pytest.approx(by0, abs=6.0)


def test_rebuild_fallback_recompresses_when_no_original_pdf(tmp_path: Path) -> None:
    import fitz

    doc_dir = tmp_path / "dev" / "docs.active" / "office1"
    doc_dir.mkdir(parents=True)
    (doc_dir / "original.docx").write_bytes(b"fake office doc")
    _, images = _make_scan_source(tmp_path)
    _write_old_searchable(doc_dir / "normalized" / "searchable.pdf", images, [0, 0])

    entries = []
    for i, im in enumerate(images):
        entries.append(
            {
                "page_number": i + 1,
                "text": "fallback line",
                "width_px": im.width,
                "height_px": im.height,
                "lines": [{"text": "fallback line", "bbox": [100, 200, 900, 240]}],
            }
        )
    (doc_dir / "content.json").write_text(
        json.dumps({"page_count": 2, "pages": entries}), encoding="utf-8"
    )
    res = rebuild_document(doc_dir, apply=True, skip_recent_seconds=0)
    assert res.status == "rebuilt", res.detail
    assert res.method == "image_recompress"
    with fitz.open(doc_dir / "normalized" / "searchable.pdf") as doc:
        assert len(doc) == 2
        assert doc.extract_image(doc[0].get_images(full=True)[0][0])["ext"] == "jpeg"
        assert "fallback line" in doc[0].get_text()


def test_rebuild_skips_recent_and_already_small(tmp_path: Path) -> None:
    doc_dir = tmp_path / "dev" / "docs.active" / "fresh"
    doc_dir.mkdir(parents=True)
    _, images = _make_scan_source(tmp_path)
    target = doc_dir / "normalized" / "searchable.pdf"
    _write_old_searchable(target, images, [0, 0])
    (doc_dir / "content.json").write_text(json.dumps({"pages": []}), encoding="utf-8")

    recent = rebuild_document(doc_dir, apply=True, skip_recent_seconds=3600)
    assert recent.status == "skipped_recent"

    before = target.read_bytes()
    skipped = rebuild_document(doc_dir, apply=True, skip_recent_seconds=0, min_savings_ratio=0.0)
    assert skipped.status == "skipped_already_small"
    assert target.read_bytes() == before


def test_rebuild_repairs_wrong_page_text_overlay_even_without_size_savings(tmp_path: Path) -> None:
    import fitz
    from doktok_contracts.media import SearchablePageSpec
    from doktok_modalities_files.render import SearchablePdfBuilder

    doc_dir = tmp_path / "dev" / "docs.active" / "doc-bug"
    (doc_dir / "normalized").mkdir(parents=True)
    _, images = _make_scan_source(tmp_path)
    (doc_dir / "original.pdf").write_bytes((tmp_path / "original.pdf").read_bytes())

    texts = ["First unique alpha line", "Second unique bravo line"]
    entries = []
    specs_good = []
    for i, im in enumerate(images):
        entries.append(
            {
                "page_number": i + 1,
                "text": texts[i],
                "width_px": im.width,
                "height_px": im.height,
                "lines": [{"text": texts[i], "bbox": [100, 200 + i * 50, 800, 250 + i * 50]}],
            }
        )
        specs_good.append(
            SearchablePageSpec(
                page_index=i,
                text=texts[i],
                lines=[],
                rotation=0,
                width_px=im.width,
                height_px=im.height,
            )
        )

    # Simulate the stale-variable bug: every page got page 2's lines/boxes.
    from doktok_contracts.media import OcrTextLine

    bad_specs = [
        SearchablePageSpec(
            page_index=i,
            text=texts[1],
            lines=[OcrTextLine(texts[1], 100, 250, 800, 300)],
            rotation=0,
            width_px=images[1].width,
            height_px=images[1].height,
        )
        for i in range(2)
    ]
    bad_bytes = SearchablePdfBuilder().build_from_pdf(str(tmp_path / "original.pdf"), bad_specs)
    target = doc_dir / "normalized" / "searchable.pdf"
    target.write_bytes(bad_bytes)
    (doc_dir / "content.json").write_text(
        json.dumps({"page_count": 2, "pages": entries}), encoding="utf-8"
    )

    # Old size-compression mode would skip this (size barely changes, not smaller by ratio).
    comp = rebuild_document(doc_dir, apply=False, skip_recent_seconds=0)
    assert comp.status == "skipped_already_small"

    dry = rebuild_document(doc_dir, apply=False, skip_recent_seconds=0, repair_text=True)
    assert dry.status == "dry_run_ok", f"{dry.status}: {dry.detail}"
    assert dry.mismatched_pages == 1

    res = rebuild_document(doc_dir, apply=True, skip_recent_seconds=0, repair_text=True)
    assert res.status == "rebuilt", f"{res.status}: {res.detail}"
    with fitz.open(str(target)) as out:
        assert out.page_count == 2
        p0 = " ".join(out[0].get_text().split())
        p1 = " ".join(out[1].get_text().split())
        assert texts[0] in p0 and texts[1] not in p0
        assert texts[1] in p1 and texts[0] not in p1

    again = rebuild_document(doc_dir, apply=False, skip_recent_seconds=0, repair_text=True)
    assert again.status == "skipped_text_ok"


def test_old_page_gray_thumb_handles_alpha_pixmap_error_via_pil_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:

    import fitz
    from doktok_modalities_files import searchable_rebuild as sr
    from PIL import Image

    doc_dir = tmp_path / "doc-alpha"
    doc_dir.mkdir()
    im = Image.new("RGBA", (200, 300), (200, 120, 50, 255))
    png = tmp_path / "rgba.png"
    im.save(png, format="PNG")
    pdf = fitz.open()
    page = pdf.new_page(width=200, height=300)
    page.insert_image(page.rect, filename=str(png))
    pdf_path = tmp_path / "doc.pdf"
    pdf.save(str(pdf_path))
    pdf.close()

    doc = fitz.open(str(pdf_path))
    real_pixmap = fitz.Pixmap

    def fake_pixmap(*args: Any, **kwargs: Any) -> Any:
        if len(args) == 2 and args[1] == 0:
            raise ValueError("cannot drop alpha for 'NULL' colorspace")
        return real_pixmap(*args, **kwargs)

    monkeypatch.setattr(fitz, "Pixmap", fake_pixmap)
    got = sr._old_page_gray_thumb(doc, 0)
    assert got is not None
    thumb, aspect = got
    assert thumb.size == sr.THUMB_SIZE
    assert aspect == pytest.approx(200 / 300, abs=0.01)
    doc.close()


def test_repair_text_skips_legacy_old_char_ratio_but_still_checks_per_page_match(
    tmp_path: Path,
) -> None:
    import fitz
    from doktok_modalities_files import searchable_rebuild as sr

    doc_dir = tmp_path / "dev" / "docs.active" / "doc-inflated"
    (doc_dir / "normalized").mkdir(parents=True)
    _, images = _make_scan_source(tmp_path)
    (doc_dir / "original.pdf").write_bytes((tmp_path / "original.pdf").read_bytes())

    # Build old searchable with inflated filler text and wrong page text:
    out = fitz.open()
    for im in images:
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=80)
        np = out.new_page(width=im.width, height=im.height)
        np.insert_image(np.rect, stream=buf.getvalue())
        for k in range(25):
            np.insert_text(
                (20, 40 + k * 20),
                "WRONGPAGE FILLER TEXT LONG LINE REPEATED",
                fontsize=10,
                render_mode=3,
            )
    target = doc_dir / "normalized" / "searchable.pdf"
    out.save(str(target))
    out.close()

    entry_lines = []
    for i, im in enumerate(images):
        txt = f"Correct page {i} clean line"
        entry_lines.append(
            {
                "page_number": i + 1,
                "text": txt,
                "width_px": im.width,
                "height_px": im.height,
                "lines": [{"text": txt, "bbox": [50, 200 + i * 100, 700, 240 + i * 100]}],
            }
        )
    (doc_dir / "content.json").write_text(
        json.dumps({"page_count": 2, "pages": entry_lines}), encoding="utf-8"
    )

    # Old ratio gate would reject (new text much shorter than inflated filler):
    with fitz.open(str(target)) as old_doc:
        ok_old, _, reason_old = sr.verify_candidate(old_doc, target.read_bytes(), len(old_doc))
        assert ok_old  # same file passes ratio vs itself

    res = rebuild_document(doc_dir, apply=True, skip_recent_seconds=0, repair_text=True)
    assert res.status == "rebuilt", f"{res.status}: {res.detail}"
    with fitz.open(str(target)) as out_doc:
        for i in range(2):
            t = " ".join(out_doc[i].get_text().split())
            assert f"Correct page {i} clean line" in t
            assert "WRONGPAGE" not in t
