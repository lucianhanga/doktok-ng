"""Static checks for new systemd units, lifecycle policy JSON, and legacy script safety."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
SYSTEMD = REPO_ROOT / "deploy" / "systemd"


def test_new_systemd_units_match_required_cadence_and_security_shape() -> None:
    local_svc = (SYSTEMD / "doktok-local-backup.service").read_text()
    local_timer = (SYSTEMD / "doktok-local-backup.timer").read_text()
    assert "ExecStart=/opt/doktok/deploy/backup-local.sh" in local_svc
    assert "WorkingDirectory=/opt/doktok" in local_svc
    assert "EnvironmentFile=/etc/doktok/backup.env" in local_svc
    assert "Type=oneshot" in local_svc
    assert "OnCalendar=*-*-* 00,04,08,12,16,20:10:00" in local_timer
    assert "Persistent=true" in local_timer
    assert "WantedBy=timers.target" in local_timer

    az_svc = (SYSTEMD / "doktok-azure-backup.service").read_text()
    az_timer = (SYSTEMD / "doktok-azure-backup.timer").read_text()
    assert "ExecStart=/opt/doktok/deploy/azure-daily-backup.sh" in az_svc
    assert "TimeoutStartSec=7200" in az_svc
    assert "EnvironmentFile=/etc/doktok/backup.env" in az_svc
    assert "OnCalendar=*-*-* 03:30:00" in az_timer
    assert "Persistent=true" in az_timer


def test_install_systemd_enables_new_and_retires_legacy_timers() -> None:
    text = (REPO_ROOT / "deploy" / "install-systemd.sh").read_text()
    assert "doktok-local-backup.timer" in text and "doktok-azure-backup.timer" in text
    legacy_block = text.split("legacy_units=(", 1)[1].split(")", 1)[0]
    for legacy in (
        "doktok-azure-sync.timer",
        "doktok-backup-diff.timer",
        "doktok-backup-full.timer",
        "doktok-pg-wal-freshness.timer",
        "doktok-check-backup.timer",
    ):
        assert legacy in legacy_block


def test_lifecycle_policy_protects_objects_and_purges_legacy_with_versions() -> None:
    policy = json.loads(
        (REPO_ROOT / "deploy" / "azure-lifecycle-policy.json").read_text(encoding="utf-8")
    )
    rules = {r["name"]: r for r in policy["rules"]}
    assert len(rules) == 2

    db_rule = rules["db-daily-archives-30d"]["definition"]
    assert db_rule["filters"]["prefixMatch"] == ["db/"]
    assert set(db_rule["actions"].keys()) == {"baseBlob"}
    assert db_rule["actions"]["baseBlob"]["delete"]["daysAfterModificationGreaterThan"] == 30

    purge = rules["purge-legacy-restic-and-healthcheck"]["definition"]
    assert set(purge["filters"]["prefixMatch"]) == {"pg/", "files/", "healthcheck/"}
    assert set(purge["actions"].keys()) == {"baseBlob", "version", "snapshot"}
    # objects/ never matched by ANY lifecycle rule -> versions stay in Hot, un-tiered
    for rule in policy["rules"]:
        prefixes = rule["definition"]["filters"]["prefixMatch"]
        assert not any(p.startswith("objects") or p == "" for p in prefixes)
        assert "tierToCool" not in rule["definition"]["actions"]
        assert "tierToArchive" not in rule["definition"]["actions"]


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_new_and_modified_bash_scripts_parse_cleanly() -> None:
    for rel in (
        "deploy/backup-local.sh",
        "deploy/azure-daily-backup.sh",
        "deploy/verify-backup-restore.sh",
        "deploy/azure-sync.sh",
        "deploy/install-systemd.sh",
        "deploy/backup.sh",
    ):
        proc = subprocess.run(["bash", "-n", str(REPO_ROOT / rel)], capture_output=True, text=True)
        assert proc.returncode == 0, f"{rel}: {proc.stderr}"


def test_scripts_never_use_prune_sas_or_delete_azure_or_tmp_pg_staging() -> None:
    local = (REPO_ROOT / "deploy" / "backup-local.sh").read_text()
    daily = (REPO_ROOT / "deploy" / "azure-daily-backup.sh").read_text()
    blob_io = (REPO_ROOT / "deploy" / "azure_blob_io.py").read_text()
    for text in (local, daily):
        assert "DOKTOK_AZURE_SAS_PRUNE" not in text
        assert "/tmp/pg-repo" not in text
    assert "DOKTOK_AZURE_SAS_PRUNE" not in blob_io
    # Python uploader never issues HTTP DELETE
    assert '"DELETE"' not in blob_io and "'DELETE'" not in blob_io
    # azcopy sync forbids destination deletion and excludes thumbnails via regex
    assert "--delete-destination=false" in daily
    assert "--exclude-regex='(^|/)thumbnails(/|$)'" in daily
    assert "objects/" in daily and "db/" in daily


def test_drp_config_rpo_matches_new_schedules() -> None:
    schemas = (REPO_ROOT / "contracts" / "doktok_contracts" / "schemas.py").read_text()
    assert "rpo_files_seconds: int = 14400" in schemas
    assert "rpo_pg_seconds: int = 14400" in schemas
    assert "rpo_offsite_seconds: int = 86400" in schemas


def test_runbook_embedded_lifecycle_json_matches_repo_file() -> None:
    doc = (REPO_ROOT / "docs" / "operations" / "backup-and-recovery.md").read_text()
    lc = (REPO_ROOT / "deploy" / "azure-lifecycle-policy.json").read_text()
    assert lc.strip() in doc
    assert "deploy/azure-lifecycle-policy.json" in doc
