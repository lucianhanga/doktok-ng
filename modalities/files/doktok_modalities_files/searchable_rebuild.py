"""Rebuild/recompress existing ``normalized/searchable.pdf`` files safely.

Two strategies, both avoiding any OCR/LLM calls:

1. ``pdf_overlay`` (preferred): ``original.pdf`` page count matches the existing searchable PDF.
   Overlays ``content.json`` line boxes onto ``original.pdf`` page streams via
   ``SearchablePdfBuilder`` (reusing original JPEG streams). Per-page OCR rotation is recovered
   deterministically by matching
   rendered ``original.pdf`` pages against the embedded images of the old searchable PDF.
2. ``image_recompress`` (fallback for non-PDF originals, e.g. Office docs, or page-count mismatch):
   re-encodes the existing upright searchable page images to JPEG and overlays ``content.json``
   line boxes mapped from their ``width_px``/``height_px`` frame onto the page rect.

Every candidate file is verified before replacement (page count, text layer retention, rendered
image MAD similarity) and swapped atomically with ``os.replace`` in the same directory.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from doktok_contracts.media import OcrTextLine, SearchablePageSpec

from doktok_modalities_files.render import SearchablePdfBuilder

THUMB_SIZE = (96, 96)


def _norm_text(text: str) -> str:
    return " ".join((text or "").lower().split())


def overlay_text_mismatch_pages(doc: Any, page_entries: list[dict[str, Any]]) -> list[int]:
    """Return 0-based page indices whose embedded PDF text does not match content.json lines.

    Catches the stale-loop-variable corruption where every page carries the last page's OCR
    lines: pages with expected non-empty text are checked for their own sample lines (first /
    middle / last) inside the extracted PDF text for that page.
    """
    out: list[int] = []
    n = min(len(doc), len(page_entries))
    for i in range(n):
        entry = page_entries[i] or {}
        raw_lines = [
            str(ln.get("text") or "").strip()
            for ln in (entry.get("lines") or [])
            if isinstance(ln, dict) and str(ln.get("text") or "").strip()
        ]
        expected_text = str(entry.get("text") or "").strip()
        pdf_text = _norm_text(doc[i].get_text())
        if not raw_lines and not expected_text:
            continue  # blank page — nothing expected in the text layer
        if not pdf_text:
            out.append(i)
            continue
        if raw_lines:
            candidates = [s for s in raw_lines if len(s) >= 3]
            picks: list[str] = []
            for idx in (0, len(candidates) // 2, len(candidates) - 1):
                if 0 <= idx < len(candidates) and candidates[idx] not in picks:
                    picks.append(candidates[idx])
            probes = [_norm_text(p) for p in picks] or [_norm_text(raw_lines[0])]
            found = sum(1 for p in probes if p in pdf_text)
            if found * 2 < len(probes):
                out.append(i)
        elif _norm_text(expected_text[:40]) not in pdf_text:
            out.append(i)
    return out


@dataclass
class DocRebuildResult:
    document_id: str
    status: str
    old_bytes: int = 0
    new_bytes: int = 0
    method: str = ""
    visual_mad: float = 0.0
    detail: str = ""
    mismatched_pages: int = 0


def _pil_gray_thumb(image_bytes: bytes | None = None, fitz_pix: Any = None) -> Any:
    import io

    from PIL import Image

    if image_bytes is not None:
        im = Image.open(io.BytesIO(image_bytes)).convert("L")
    else:
        im = Image.frombytes("RGB", (fitz_pix.width, fitz_pix.height), fitz_pix.samples).convert(
            "L"
        )
    return im.resize(THUMB_SIZE, Image.Resampling.BILINEAR)


def _mean_abs_diff(a: Any, b: Any) -> float:
    from PIL import ImageChops, ImageStat

    return float(ImageStat.Stat(ImageChops.difference(a, b)).mean[0])


def _largest_image_bytes(doc: Any, page_index: int) -> bytes | None:
    imgs = doc[page_index].get_images(full=True)
    if not imgs:
        return None
    best = max(imgs, key=lambda im: (im[2] or 0) * (im[3] or 0))
    extracted = doc.extract_image(best[0])
    data = extracted.get("image")
    return bytes(data) if isinstance(data, (bytes, bytearray)) else None


def _render_page_thumb(page: Any) -> Any:
    pix = page.get_pixmap(dpi=36)
    return _pil_gray_thumb(fitz_pix=pix)


def _old_page_gray_thumb(doc: Any, page_index: int) -> tuple[Any, float] | None:
    """Grayscale thumbnail + true pixel aspect ratio of the largest page image.

    Uses ``fitz.Pixmap`` samples directly (avoids slow PNG re-encoding of large raw RGB streams in
    ``extract_image`` during per-page rotation matching).
    """
    import fitz
    from PIL import Image

    imgs = doc[page_index].get_images(full=True)
    if not imgs:
        return None
    best = max(imgs, key=lambda im: (im[2] or 0) * (im[3] or 0))
    try:
        pix = fitz.Pixmap(doc, best[0])
        if pix.colorspace is None:
            raise ValueError("null colorspace image")
        if pix.colorspace.n != 3:
            pix = fitz.Pixmap(fitz.csRGB, pix)
        if pix.alpha:
            pix = fitz.Pixmap(pix, 0)
        im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples).convert("L")
    except Exception:
        # Stencil / SMask images can have a NULL colorspace where fitz.Pixmap(pix, 0) raises
        # ValueError ('cannot drop alpha for NULL colorspace'); decode via PIL instead (#1163).
        try:
            extracted = doc.extract_image(best[0]).get("image")
            if not isinstance(extracted, (bytes, bytearray)):
                return None
            im = Image.open(io.BytesIO(bytes(extracted))).convert("L")
        except Exception:
            return None
    aspect = im.width / max(1, im.height)
    return im.resize(THUMB_SIZE, Image.Resampling.BILINEAR), aspect


def recover_ocr_rotation(
    orig_page: Any, old_page: Any, frame_w_px: int, frame_h_px: int
) -> tuple[int, float]:
    """Find the clockwise rotation R (0/90/180/270) that turns rendered ``orig_page`` into the
    upright image embedded in ``old_page``.

    Candidates are filtered by aspect ratio against the stored image (and OCR frame size), then
    compared by mean absolute grayscale difference. Returns ``(best_rotation, best_mad)``.
    """
    from PIL import Image

    pix = orig_page.get_pixmap(dpi=36)
    base = Image.frombytes("RGB", (pix.width, pix.height), pix.samples).convert("L")
    base_w, base_h = base.size
    target_aspect = 0.0
    ref = None
    got = _old_page_gray_thumb(old_page.parent, old_page.number)
    if got is not None:
        ref, target_aspect = got
    if target_aspect <= 0 and frame_w_px > 0 and frame_h_px > 0:
        target_aspect = frame_w_px / frame_h_px

    candidates = []
    for rot in (0, 90, 180, 270):
        rot_aspect = (base_w / base_h) if rot in (0, 180) else (base_h / base_w)
        if target_aspect > 0 and abs(rot_aspect / target_aspect - 1.0) > 0.06:
            continue
        rotated = base.rotate(-rot, expand=True) if rot else base
        thumb = rotated.resize(THUMB_SIZE, Image.Resampling.BILINEAR)
        mad = _mean_abs_diff(thumb, ref) if ref is not None else 0.0
        candidates.append((mad, rot))

    if not candidates:
        return 0, 0.0
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1], candidates[0][0]


def _page_overlay_fields(page_entry: dict[str, Any]) -> tuple[list[OcrTextLine], int, int, str]:
    lines: list[OcrTextLine] = []
    for raw in page_entry.get("lines") or []:
        try:
            bbox = raw["bbox"]
            text = str(raw["text"])
            lines.append(
                OcrTextLine(
                    text=text,
                    x0=float(bbox[0]),
                    y0=float(bbox[1]),
                    x1=float(bbox[2]),
                    y1=float(bbox[3]),
                )
            )
        except (KeyError, TypeError, ValueError, IndexError):
            continue
    w_px = int(page_entry.get("width_px") or 0)
    h_px = int(page_entry.get("height_px") or 0)
    text = str(page_entry.get("text") or "")
    return lines, w_px, h_px, text


def build_candidate_pdf(
    doc_dir: Path, old_doc: Any, page_entries: list[dict[str, Any]]
) -> tuple[bytes, str] | None:
    import fitz

    old_count = len(old_doc)
    orig_path = doc_dir / "original.pdf"
    if orig_path.exists() and orig_path.stat().st_size > 0:
        try:
            src_probe = fitz.open(str(orig_path))
            src_count = len(src_probe)
            src_probe.close()
        except Exception:
            src_count = -1
        if src_count == old_count:
            specs: list[SearchablePageSpec] = []
            src = fitz.open(str(orig_path))
            try:
                for i in range(old_count):
                    entry = page_entries[i] if i < len(page_entries) else {}
                    lines, w_px, h_px, text = _page_overlay_fields(entry)
                    rot, _mad = recover_ocr_rotation(src[i], old_doc[i], w_px, h_px)
                    specs.append(
                        SearchablePageSpec(
                            page_index=i,
                            text=text,
                            lines=lines,
                            rotation=rot,
                            width_px=w_px,
                            height_px=h_px,
                        )
                    )
            finally:
                src.close()
            data = SearchablePdfBuilder().build_from_pdf(str(orig_path), specs)
            return data, "pdf_overlay"

    # Fallback: recompress stored page images and map content.json boxes into the page rect.
    out = fitz.open()
    font = fitz.Font()
    try:
        for i in range(old_count):
            old_page = old_doc[i]
            rect = old_page.rect
            img_bytes = _largest_image_bytes(old_doc, i)
            if img_bytes is not None:
                jpeg_bytes, img_w, img_h = _pil_to_jpeg(img_bytes)
            else:
                pix = old_page.get_pixmap(dpi=150)
                img_bytes_png = pix.tobytes("png")
                jpeg_bytes, img_w, img_h = _pil_to_jpeg(img_bytes_png)
            new_page = out.new_page(width=rect.width, height=rect.height)
            new_page.insert_image(new_page.rect, stream=jpeg_bytes)
            entry = page_entries[i] if i < len(page_entries) else {}
            lines, w_px, h_px, text = _page_overlay_fields(entry)
            SearchablePdfBuilder._overlay_text(
                new_page, text, lines, w_px or img_w, h_px or img_h, font
            )
        with contextlib.suppress(Exception):
            out.subset_fonts()
        data = out.tobytes(garbage=4, deflate=True)
        return data, "image_recompress"
    finally:
        out.close()


def _pil_to_jpeg(image_bytes: bytes, quality: int = 88) -> tuple[bytes, int, int]:
    import io

    from PIL import Image

    with Image.open(io.BytesIO(image_bytes)) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue(), w, h


def verify_candidate(
    old_doc: Any,
    new_bytes: bytes,
    page_count: int,
    *,
    check_old_text_ratio: bool = True,
) -> tuple[bool, float, str]:
    """Verify candidate bytes: page count, text-layer retention, and visual image similarity.

    ``check_old_text_ratio=False`` (repair_text mode) skips comparing against the old overlay's
    char count because corrupt overlays often contain inflated/duplicated wrong-page text; the
    caller still verifies per-page match to ``content.json``.
    """
    import fitz

    data = new_bytes
    try:
        new_doc = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        return False, 0.0, f"invalid PDF: {exc}"
    try:
        if len(new_doc) != page_count:
            return False, 0.0, f"page count mismatch ({len(new_doc)} != {page_count})"
        old_text_chars = sum(len(old_doc[i].get_text().strip()) for i in range(min(page_count, 10)))
        new_text_chars = sum(len(new_doc[i].get_text().strip()) for i in range(min(page_count, 10)))
        if check_old_text_ratio and old_text_chars >= 100 and new_text_chars < 0.6 * old_text_chars:
            return False, 0.0, f"text layer lost ({new_text_chars} < 0.6*{old_text_chars})"

        check_indices = sorted({0, page_count // 2, page_count - 1})
        mads: list[float] = []
        for idx in check_indices:
            a = _render_page_thumb(old_doc[idx])
            b = _render_page_thumb(new_doc[idx])
            mads.append(_mean_abs_diff(a, b))
        max_mad = max(mads)
        if max_mad > 20.0:
            return False, max_mad, f"rendered page differs (MAD {max_mad:.2f} > 20)"
        return True, max_mad, ""
    finally:
        new_doc.close()


def rebuild_document(
    doc_dir: Path,
    *,
    apply: bool,
    min_savings_ratio: float = 0.95,
    skip_recent_seconds: float = 900.0,
    now_ts: float | None = None,
    repair_text: bool = False,
    force: bool = False,
) -> DocRebuildResult:
    import time

    import fitz

    doc_id = doc_dir.name
    target = doc_dir / "normalized" / "searchable.pdf"
    content_path = doc_dir / "content.json"
    if not target.is_file() or target.stat().st_size == 0:
        return DocRebuildResult(doc_id, "skipped_no_searchable")
    st = target.stat()
    if skip_recent_seconds > 0 and not force:
        now = time.time() if now_ts is None else now_ts
        recent = now - st.st_mtime < skip_recent_seconds
        if content_path.exists():
            recent = recent or (now - content_path.stat().st_mtime < skip_recent_seconds)
        if recent:
            return DocRebuildResult(doc_id, "skipped_recent", old_bytes=st.st_size)
    if not content_path.is_file():
        return DocRebuildResult(doc_id, "skipped_no_content_json", old_bytes=st.st_size)

    try:
        content = json.loads(content_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return DocRebuildResult(
            doc_id, "skipped_bad_content_json", old_bytes=st.st_size, detail=str(exc)
        )
    page_entries = content.get("pages") or []

    try:
        old_doc = fitz.open(str(target))
    except Exception as exc:
        return DocRebuildResult(doc_id, "error_open_old", old_bytes=st.st_size, detail=str(exc))

    try:
        if len(old_doc) == 0:
            return DocRebuildResult(doc_id, "skipped_empty_pdf", old_bytes=st.st_size)
        mismatch = overlay_text_mismatch_pages(old_doc, page_entries) if repair_text else []
        needs_text_repair = repair_text and bool(mismatch)
        if repair_text and not needs_text_repair and not force:
            return DocRebuildResult(
                doc_id,
                "skipped_text_ok",
                old_bytes=st.st_size,
                method="already_matching",
            )
        candidate = build_candidate_pdf(doc_dir, old_doc, page_entries)
        if candidate is None:
            return DocRebuildResult(doc_id, "skipped_no_method", old_bytes=st.st_size)
        new_bytes, method = candidate
        if not needs_text_repair and not force and len(new_bytes) >= st.st_size * min_savings_ratio:
            return DocRebuildResult(
                doc_id,
                "skipped_already_small",
                old_bytes=st.st_size,
                new_bytes=len(new_bytes),
                method=method,
                mismatched_pages=len(mismatch),
            )
        ok, mad, reason = verify_candidate(
            old_doc,
            new_bytes,
            len(old_doc),
            check_old_text_ratio=not (repair_text or needs_text_repair),
        )
        if ok and (needs_text_repair or repair_text):
            import fitz

            with fitz.open(stream=new_bytes, filetype="pdf") as new_doc:
                still_bad = overlay_text_mismatch_pages(new_doc, page_entries)
            if still_bad:
                ok = False
                reason = f"candidate text still mismatched on {len(still_bad)} pages"
        if not ok:
            return DocRebuildResult(
                doc_id,
                "skipped_verification_failed",
                old_bytes=st.st_size,
                new_bytes=len(new_bytes),
                method=method,
                visual_mad=mad,
                detail=reason,
                mismatched_pages=len(mismatch),
            )
        if apply:
            fd, tmp_name = tempfile.mkstemp(
                prefix=".searchable-", suffix=".pdf.tmp", dir=str(target.parent)
            )
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(new_bytes)
                try:
                    os.chmod(tmp_name, st.st_mode & 0o777)
                    os.chown(tmp_name, st.st_uid, st.st_gid)
                except PermissionError:
                    pass
                os.replace(tmp_name, target)
            finally:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
        return DocRebuildResult(
            doc_id,
            "rebuilt" if apply else "dry_run_ok",
            old_bytes=st.st_size,
            new_bytes=len(new_bytes),
            method=method,
            visual_mad=mad,
            mismatched_pages=len(mismatch),
        )
    finally:
        old_doc.close()
