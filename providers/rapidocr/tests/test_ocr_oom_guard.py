from __future__ import annotations

import io
import sys
import types
from typing import Any

import doktok_provider_rapidocr.ocr as ocr_mod
from PIL import Image


def _png(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), "white").save(buf, format="PNG")
    return buf.getvalue()


def test_make_engine_caps_detector_max_side_and_threads(monkeypatch: Any) -> None:
    def _make_cls(sink: dict[str, Any]) -> type:
        class _Rapid:
            def __init__(self, **kwargs: Any) -> None:
                sink.update(kwargs)

        return _Rapid

    for backend, thread_key in (
        ("openvino", "inference_num_threads"),
        ("onnxruntime", "intra_op_num_threads"),
    ):
        seen: dict[str, Any] = {}
        _Rapid = _make_cls(seen)

        mod_name = f"rapidocr_{backend}"
        fake_mod = types.ModuleType(mod_name)
        fake_mod.RapidOCR = _Rapid  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, mod_name, fake_mod)

        eng = ocr_mod._make_engine(backend, cpu_threads=1)
        assert isinstance(eng, _Rapid)
        assert seen.get("det_limit_type") == "max"
        assert seen.get("det_limit_side_len", 99999) <= 2000
        assert seen.get(thread_key) == 1


def test_run_ocr_downscales_huge_page_and_scales_boxes_back(monkeypatch: Any) -> None:
    monkeypatch.setattr(ocr_mod, "_MAX_INPUT_PIXELS", 100_000)

    class _Engine:
        def __init__(self) -> None:
            self.seen_shape: tuple[int, int] | None = None

        def __call__(self, img: Any) -> tuple[list[Any], float]:
            h, w = img.shape[:2]
            self.seen_shape = (w, h)
            # Full-frame box on the downscaled image -> should map back to full 1200x900 original.
            box = [[0, 0], [w, 0], [w, h], [0, h]]
            return [[box, "Invoice", 0.9]], 0.01

    eng = _Engine()
    page = ocr_mod._run_ocr(eng, _png(1200, 900))
    assert eng.seen_shape is not None and (eng.seen_shape[0] * eng.seen_shape[1]) <= 105_000
    assert page.width == 1200 and page.height == 900
    assert abs(page.lines[0].x1 - 1200) <= 3 and abs(page.lines[0].y1 - 900) <= 3


def test_pool_recycles_children_and_discard_kills_leftovers(monkeypatch: Any) -> None:
    captured: dict[str, Any] = {}
    killed: list[str] = []

    class _Proc:
        def is_alive(self) -> bool:
            return True

        def kill(self) -> None:
            killed.append("killed")

    class _Pool:
        _processes = {0: _Proc()}

        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

        def submit(self, fn: Any, payload: bytes) -> Any:
            raise TimeoutError

        def shutdown(self, wait: bool = True) -> None:
            pass

    monkeypatch.setattr(ocr_mod, "ProcessPoolExecutor", _Pool)
    ocr = ocr_mod.RapidOcr(pool_size=2, backend="onnxruntime")
    import pytest

    with pytest.raises(TimeoutError):
        ocr.ocr_image(_png(20, 20))
    assert captured.get("max_tasks_per_child", 0) > 0
    assert killed == ["killed"]
