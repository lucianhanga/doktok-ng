"""PDF page rendering and searchable-PDF assembly (PyMuPDF), used by the OCR path (M3)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any, Protocol

from doktok_contracts.errors import RenderLimitExceededError
from doktok_contracts.media import OcrTextLine, RenderedPage, SearchablePageSpec


def rotate_source(data: bytes, mime: str | None, degrees: int) -> bytes:
    """Rotate a document clockwise by 90/180/270 degrees and return the new bytes.

    PDFs get a lossless ``/Rotate`` bump (no re-rasterization), which both renders upright for OCR
    and displays upright in a viewer; images are re-encoded rotated. Raises ``ValueError`` for an
    unsupported type or a non-multiple-of-90 angle.
    """
    degrees %= 360
    if degrees == 0:
        return data
    if degrees not in (90, 180, 270):
        raise ValueError("degrees must be a multiple of 90")

    if mime == "application/pdf":
        import fitz

        doc = fitz.open(stream=data, filetype="pdf")
        try:
            for page in doc:
                page.set_rotation((page.rotation + degrees) % 360)
            return bytes(doc.tobytes())
        finally:
            doc.close()

    if mime and mime.startswith("image/"):
        import io

        from PIL import Image

        with Image.open(io.BytesIO(data)) as image:
            fmt = image.format or "PNG"
            # PIL rotates counter-clockwise; negate for clockwise. expand keeps the full content.
            rotated = image.rotate(-degrees, expand=True)
            buffer = io.BytesIO()
            rotated.save(buffer, format=fmt)
            return buffer.getvalue()

    raise ValueError(f"cannot rotate {mime}")


# Rasterization safety bounds (audit v2 D-01): a hostile PDF can declare a huge MediaBox, and even
# a legit long scan can exhaust the worker's memory cgroup when every page PNG is held in memory.
MAX_PAGE_PIXELS = 50_000_000  # ~150 MB RGB per page; larger pages are downscaled to fit
MAX_TOTAL_PNG_BYTES = 1_000_000_000  # legacy whole-document PNG list cap
MAX_WINDOW_PNG_BYTES = 256_000_000  # per-window byte budget (max of PNG size & w*h*3 RGB) (#932)
MIN_EFFECTIVE_DPI = 25  # below this OCR is useless; fail the document instead


class _RectLike(Protocol):
    """Structural type for a page rect (keeps ``fitz`` a lazy import)."""

    width: float
    height: float


def _bounded_zoom(rect: _RectLike, dpi: int) -> float:
    """Zoom for ``dpi``, clamped so the rasterized page stays within ``MAX_PAGE_PIXELS``."""
    width = float(rect.width)
    height = float(rect.height)
    zoom = dpi / 72.0
    if width * height * zoom * zoom <= MAX_PAGE_PIXELS:
        return zoom
    clamped: float = (MAX_PAGE_PIXELS / (width * height)) ** 0.5
    # fitz rounds the raster dimensions up to whole pixels, which can overshoot the cap slightly;
    # shrink the zoom until the rounded pixel count fits.
    while (int(width * clamped) + 1) * (int(height * clamped) + 1) > MAX_PAGE_PIXELS:
        clamped -= 1.0 / max(width, height)
    if clamped * 72.0 < MIN_EFFECTIVE_DPI:
        raise RenderLimitExceededError(
            f"page is {width:.0f}x{height:.0f} pt; even {MIN_EFFECTIVE_DPI} DPI "
            f"exceeds {MAX_PAGE_PIXELS} pixels"
        )
    return clamped


class PyMuPdfRenderer:
    """``PdfRenderer`` that rasterizes PDF pages to PNG bytes."""

    def render_pages_subset(
        self, path: str, page_indices: Sequence[int], dpi: int = 200
    ) -> dict[int, bytes]:
        """Render only the requested 0-based page indices keyed by page index (bounded window)."""
        import fitz

        out: dict[int, bytes] = {}
        total_bytes = 0
        with fitz.open(path) as doc:
            for i in page_indices:
                if i < 0 or i >= doc.page_count:
                    continue
                page = doc[i]
                zoom = _bounded_zoom(page.rect, dpi)
                pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom))
                data = pix.tobytes("png")
                # Flat-color giant pages compress to tiny PNGs but decode into huge RGB buffers;
                # budget uncompressed RGB estimate (w*h*3) as well as PNG bytes (#1221).
                total_bytes += max(len(data), pix.width * pix.height * 3)
                if total_bytes > MAX_WINDOW_PNG_BYTES:
                    raise RenderLimitExceededError(
                        f"render window exceeds {MAX_WINDOW_PNG_BYTES} byte budget (PNG/RGB)"
                    )
                out[i] = data
        return out

    def render_pages(self, path: str, dpi: int = 200) -> list[bytes]:
        import fitz

        images: list[bytes] = []
        total_bytes = 0
        with fitz.open(path) as doc:
            for page in doc:
                zoom = _bounded_zoom(page.rect, dpi)
                pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom))
                data = pix.tobytes("png")
                total_bytes += len(data)
                if total_bytes > MAX_TOTAL_PNG_BYTES:
                    raise RenderLimitExceededError(
                        f"rendered pages exceed {MAX_TOTAL_PNG_BYTES} PNG bytes; "
                        "refusing to rasterize further"
                    )
                images.append(data)
        return images


class PyMuPdfThumbnailer:
    """``Thumbnailer`` that renders document pages to small WebP previews.

    Renders straight from the canonical (normalized) PDF at roughly the target size - so it is
    uniform for born-digital PDFs and OCR'd scans alike - then does a precise Lanczos downscale and
    WebP encode. fitz/Pillow are imported lazily so importing this class needs no native deps.
    """

    @staticmethod
    def _render(source_path: str, page_index: int, max_edge: int) -> bytes:
        import io

        import fitz
        from PIL import Image

        with fitz.open(source_path) as doc:
            if not 0 <= page_index < doc.page_count:
                raise ValueError(f"page {page_index} out of range ({doc.page_count} pages)")
            page = doc[page_index]
            rect = page.rect
            longest = max(rect.width, rect.height) or 1.0
            # Render near the target size (cap upscaling of tiny pages), then exact-fit below.
            zoom = min(max_edge / longest, 4.0)
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

        image.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, format="WEBP", quality=80, method=6)
        return buffer.getvalue()

    def thumbnail(self, source_path: str, *, max_edge: int = 800) -> bytes:
        return self._render(source_path, 0, max_edge)

    def page_thumbnail(self, source_path: str, page_index: int, *, max_edge: int = 320) -> bytes:
        return self._render(source_path, page_index, max_edge)


def _image_png_to_jpeg(image_png: bytes, quality: int) -> tuple[bytes, int, int]:
    import io

    from PIL import Image

    with Image.open(io.BytesIO(image_png)) as im:
        rgb = im.convert("RGB")
        w_px, h_px = rgb.size
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=quality, optimize=True)
        return buf.getvalue(), w_px, h_px


class SearchablePdfBuilder:
    """``SearchablePdfBuilder`` assembling a searchable sandwich PDF (original page content plus an
    invisible OCR text layer).

    For PDF inputs, ``build_from_pdf`` keeps the original PDF page streams (JPEG images stay JPEG)
    and overlays OCR line boxes in matching page coordinates. For plain images or raster fallback,
    ``build`` embeds JPEG-encoded pages instead of uncompressed RGB bitmaps. Text is placed with a
    Unicode font (Noto Serif via PyMuPDF) so non-Latin-1 diacritics (Romanian
    ``ș``/``ț``/``ă``) survive extraction intact.
    """

    # Noto Serif Regular vertical metrics (fraction of font size): baseline sits 1.069 above the
    # box top and 0.293 above the box bottom when fontsize = box_height / 1.362.
    _FONT_ASCENT = 1.069
    _FONT_DESCENT = 0.293

    def __init__(self, jpeg_quality: int = 88) -> None:
        self.jpeg_quality = jpeg_quality

    def build(self, pages: Iterable[RenderedPage]) -> bytes:
        import fitz

        out = fitz.open()
        font = fitz.Font()
        for page in pages:
            image_png = (
                rotate_source(page.image_png, "image/png", page.rotation)
                if page.rotation
                else page.image_png
            )
            jpeg_bytes, w_px, h_px = _image_png_to_jpeg(image_png, self.jpeg_quality)
            new_page = out.new_page(width=float(w_px), height=float(h_px))
            new_page.insert_image(new_page.rect, stream=jpeg_bytes)
            self._overlay_text(new_page, page.text, page.lines, w_px, h_px, font)
        return self._finish(out)

    def build_from_pdf(self, source_pdf_path: str, pages: Sequence[SearchablePageSpec]) -> bytes:
        import fitz

        out = fitz.open()
        font = fitz.Font()
        src = fitz.open(source_pdf_path)
        try:
            for spec in pages:
                idx = spec.page_index
                if idx < 0 or idx >= src.page_count:
                    continue
                sp = src[idx]
                orig_rot = sp.rotation % 360
                # Normalize in-memory rotation to 0 so show_pdf_page maps the unrotated page
                # deterministically (the file on disk is never written to). Never pass clip here:
                # show_pdf_page expects clip in rotated space and mismatched boxes shift content.
                sp.set_rotation(0)
                pw, ph = sp.rect.width, sp.rect.height
                total_cw = (orig_rot + spec.rotation) % 360
                tw = pw if total_cw in (0, 180) else ph
                th = ph if total_cw in (0, 180) else pw
                new_page = out.new_page(width=tw, height=th)
                new_page.show_pdf_page(new_page.rect, src, idx, rotate=(360 - total_cw) % 360)
                self._overlay_text(
                    new_page, spec.text, spec.lines, spec.width_px, spec.height_px, font
                )
        finally:
            src.close()
        return self._finish(out)

    @classmethod
    def _overlay_text(
        cls,
        page: Any,
        text: str,
        lines: Sequence[OcrTextLine],
        frame_w_px: float,
        frame_h_px: float,
        font: Any,
    ) -> None:
        import fitz

        rect = page.rect
        page_w, page_h = float(rect.width), float(rect.height)
        clean_text = text.replace("\x00", "")
        if not lines:
            if clean_text.strip():
                page.insert_textbox(rect, clean_text, fontsize=8, render_mode=3)
            return

        sx = page_w / frame_w_px if frame_w_px > 0 else 1.0
        sy = page_h / frame_h_px if frame_h_px > 0 else 1.0
        tw = fitz.TextWriter(rect)
        appended = False
        for ln in lines:
            content = ln.text.replace("\x00", "")
            if not content.strip():
                continue
            bw_px = ln.x1 - ln.x0
            bh_px = ln.y1 - ln.y0
            if bw_px <= 1 or bh_px <= 1:
                continue
            x_pt = ln.x0 * sx
            y0_pt = ln.y0 * sy
            y1_pt = ln.y1 * sy
            w_pt = bw_px * sx
            h_pt = y1_pt - y0_pt
            if x_pt >= page_w or y0_pt >= page_h or y1_pt <= 0 or x_pt + w_pt <= 0:
                continue
            fontsize = max(1.0, h_pt / (cls._FONT_ASCENT + cls._FONT_DESCENT))
            text_w = font.text_length(content, fontsize=fontsize)
            if w_pt > 0 and text_w > w_pt:
                fontsize = max(1.0, fontsize * (w_pt / text_w))
            baseline = (y0_pt + y1_pt) / 2 + (cls._FONT_ASCENT - cls._FONT_DESCENT) / 2 * fontsize
            tw.append((x_pt, baseline), content, font=font, fontsize=fontsize)
            appended = True
        if appended:
            tw.write_text(page, render_mode=3)
        elif clean_text.strip():
            page.insert_textbox(rect, clean_text, fontsize=8, render_mode=3)

    @staticmethod
    def _finish(out: Any) -> bytes:
        import contextlib
        import tempfile
        from pathlib import Path

        try:
            with contextlib.suppress(Exception):
                out.subset_fonts()
            with tempfile.TemporaryDirectory() as tmpdir:
                target = Path(tmpdir) / "searchable.pdf"
                out.save(str(target), garbage=4, deflate=True)
                return target.read_bytes()
        finally:
            out.close()
