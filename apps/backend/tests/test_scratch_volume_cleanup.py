"""Scratch Postgres cleanup must remove anonymous PGDATA volumes too (#1361)."""

from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def test_verify_backup_restore_removes_scratch_container_with_volumes() -> None:
    text = (REPO / "deploy" / "verify-backup-restore.sh").read_text(encoding="utf-8")
    assert 'doktok-verify-pg-*) docker rm -fv "$SCRATCH_NAME"' in text
    assert 'doktok-verify-pg-*) docker rm -f "$SCRATCH_NAME"' not in text


def test_restore_drill_removes_scratch_container_with_volumes() -> None:
    text = (REPO / "deploy" / "restore-drill.sh").read_text(encoding="utf-8")
    assert 'doktok-drill-pg-*) docker rm -fv "$SCRATCH_NAME"' in text
    assert 'doktok-drill-pg-*) docker rm -f "$SCRATCH_NAME"' not in text
