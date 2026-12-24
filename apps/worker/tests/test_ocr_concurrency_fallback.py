"""#912: DB ocr_concurrency when saved in DB, else env DOKTOK_OCR_CONCURRENCY."""

from __future__ import annotations

from doktok_contracts.schemas import OcrSettings
from doktok_core.settings.inmemory import InMemoryAppSettingsRepository
from doktok_worker.composition import _reconciler_lanes, _resolve_ocr_settings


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


def test_extract_lane_and_threads_use_db_ocr_concurrency_above_env() -> None:
    repo = InMemoryAppSettingsRepository()
    repo.set_ocr_settings(OcrSettings(ocr_concurrency=3, engine="rapidocr"))
    resolved = _resolve_ocr_settings(repo, env_concurrency=2).ocr_concurrency

    lane_limits, _, _, reconcile_concurrency = _reconciler_lanes(resolved, llm_cap=10)

    assert lane_limits["extract"] == 3
    assert reconcile_concurrency == 3 + 1 + 2 + 2 + 10


def test_extract_lane_and_threads_use_db_ocr_concurrency_below_env() -> None:
    repo = InMemoryAppSettingsRepository()
    repo.set_ocr_settings(OcrSettings(ocr_concurrency=1, engine="rapidocr"))
    resolved = _resolve_ocr_settings(repo, env_concurrency=4).ocr_concurrency

    lane_limits, _, _, reconcile_concurrency = _reconciler_lanes(resolved, llm_cap=6)

    assert lane_limits["extract"] == 1
    assert reconcile_concurrency == 1 + 1 + 2 + 2 + 6


def test_extract_lane_falls_back_to_env_when_db_ocr_settings_absent() -> None:
    repo = InMemoryAppSettingsRepository()
    resolved = _resolve_ocr_settings(repo, env_concurrency=2).ocr_concurrency

    lane_limits, lane_groups, lane_group_limits, reconcile_concurrency = _reconciler_lanes(
        resolved, llm_cap=10
    )

    assert lane_limits["extract"] == 2
    assert lane_limits["entity_graph"] == 1
    assert lane_group_limits["llm"] == 10
    assert lane_groups["entities"] == "llm"
    assert reconcile_concurrency == 2 + 1 + 2 + 2 + 10
