"""Additive DRP / recovery contract models and backward-compatible defaults (#1348)."""

import pytest
from doktok_contracts.schemas import (
    BackupLegStatus,
    DrillRequestBody,
    DrpBackupRequest,
    DrpConfig,
    DrpStatus,
    RecoveryApplyRequest,
    RestoreStatus,
    RestoreStepStatus,
)
from pydantic import ValidationError


def test_new_fields_have_backward_compatible_defaults() -> None:
    status = DrpStatus()
    assert status.offsite_files == BackupLegStatus()
    assert status.offsite_db == BackupLegStatus()
    assert status.next_local_at is None and status.next_azure_at is None
    assert status.maintenance is False and status.active_backup is None
    assert status.recovery_kit_ok is None

    cfg = DrpConfig()
    assert cfg.local_schedule_label == "Every 4 hours"
    assert cfg.azure_schedule_label == "Daily 03:30"
    assert cfg.versioning_enabled is True

    legacy_status = RestoreStatus.model_validate(
        {"state": "done", "step": "", "detail": "ok", "restore_id": "r1"}
    )
    assert legacy_status.kind == "" and legacy_status.progress is None and legacy_status.steps == []
    assert RestoreStepStatus().state == "pending"


def test_literal_and_strict_confirm_validation() -> None:
    assert DrillRequestBody().scope == "all"
    assert DrillRequestBody(scope="azure").scope == "azure"
    with pytest.raises(ValidationError):
        DrillRequestBody(scope="mars")  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        DrpBackupRequest(leg="offsite")  # type: ignore[arg-type]

    good = {
        "source": "local",
        "point_id": "9f3c2a1b9f3c2a1b",
        "scope": "both",
        "preview_token": "a" * 64,
    }
    assert RecoveryApplyRequest.model_validate({**good, "confirm": True}).confirm is True
    for bad_confirm in ("true", 1, None):
        with pytest.raises(ValidationError):
            RecoveryApplyRequest.model_validate({**good, "confirm": bad_confirm})
    with pytest.raises(ValidationError):
        RecoveryApplyRequest.model_validate({**good, "point_id": "../etc", "confirm": True})
