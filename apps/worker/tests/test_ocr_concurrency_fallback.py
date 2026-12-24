"""#912: DB ocr_concurrency when saved in DB, else env DOKTOK_OCR_CONCURRENCY."""

from __future__ import annotations

from doktok_contracts.schemas import OcrSettings
from doktok_core.settings.inmemory import InMemoryAppSettingsRepository
from doktok_worker.composition import _resolve_ocr_settings


def test_inmemory_has_ocr_settings_tracks_explicit_save() -> None:
    repo = InMemoryAppSettingsRepository()
    assert repo.has_ocr_settings() is False
    repo.set_ocr_settings(OcrSettings(ocr_concurrency=3))
    assert repo.has_ocr_settings() is True


def test_env_concurrency_used_when_db_ocr_settings_absent() -> None:
    repo = InMemoryAppSettingsRepository()
    s = _resolve_ocr_settings(repo, env_concurrency=2)
    assert s.ocr_concurrency == 2
    assert s.engine == ""  # empty inherits env DOKTOK_OCR_ENGINE in composition


def test_saved_db_ocr_concurrency_wins_over_env() -> None:
    repo = InMemoryAppSettingsRepository()
    repo.set_ocr_settings(OcrSettings(ocr_concurrency=3, engine="rapidocr"))
    s = _resolve_ocr_settings(repo, env_concurrency=2)
    assert s.ocr_concurrency == 3
    assert s.engine == "rapidocr"
