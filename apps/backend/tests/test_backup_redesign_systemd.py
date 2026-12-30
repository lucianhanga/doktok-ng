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
    assert len(rules) == 3

    db_rule = rules["db-daily-archives-30d"]["definition"]
    assert db_rule["filters"]["prefixMatch"] == ["db/"]
    assert set(db_rule["actions"].keys()) == {"baseBlob"}
    assert db_rule["actions"]["baseBlob"]["delete"]["daysAfterModificationGreaterThan"] == 30

    purge = rules["purge-legacy-restic-and-healthcheck"]["definition"]
    assert set(purge["filters"]["prefixMatch"]) == {"pg/", "files/", "healthcheck/"}
    assert set(purge["actions"].keys()) == {"baseBlob", "version", "snapshot"}

    kit = rules["recovery-kit-keep-14d"]["definition"]
    assert kit["filters"]["prefixMatch"] == ["kit/"]
    assert kit["actions"]["baseBlob"]["delete"]["daysAfterModificationGreaterThan"] == 14
    assert kit["actions"]["version"]["delete"]["daysAfterCreationGreaterThan"] == 14

    # objects/ never matched by ANY lifecycle rule -> versions stay in Hot, un-tiered
    for rule in policy["rules"]:
        prefixes = rule["definition"]["filters"]["prefixMatch"]
        assert not any(p.startswith("objects") or p == "" for p in prefixes)
        assert "tierToCool" not in rule["definition"]["actions"]
        assert "tierToArchive" not in rule["definition"]["actions"]
        if rule["name"] != "recovery-kit-keep-14d":
            assert "kit/" not in prefixes


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_new_and_modified_bash_scripts_parse_cleanly() -> None:
    for rel in (
        "deploy/backup-local.sh",
        "deploy/azure-daily-backup.sh",
        "deploy/verify-backup-restore.sh",
        "deploy/azure-sync.sh",
        "deploy/install-systemd.sh",
        "deploy/backup.sh",
        "deploy/cutover-backup-v2.sh",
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


def test_runbook_references_lifecycle_policy_file() -> None:
    # The embedded JSON block in docs/operations/backup-and-recovery.md is maintained by the docs
    # change (outside this slice's owned files); the policy file itself is authoritative here.
    doc = (REPO_ROOT / "docs" / "operations" / "backup-and-recovery.md").read_text()
    lc = (REPO_ROOT / "deploy" / "azure-lifecycle-policy.json").read_text()
    assert json.loads(lc)["rules"]
    assert "deploy/azure-lifecycle-policy.json" in doc
    start = doc.index("Saved in repo as [`deploy/azure-lifecycle-policy.json`]")
    block_start = doc.index("```json\n", start) + len("```json\n")
    block_end = doc.index("\n```", block_start)
    assert json.loads(doc[block_start:block_end]) == json.loads(lc)


def test_new_ondemand_systemd_units_match_contract() -> None:
    def read(name: str) -> str:
        return (SYSTEMD / name).read_text(encoding="utf-8")

    b_path = read("doktok-backup-ondemand.path")
    assert "PathExists=/var/lib/doktok/backups/status/requests/backup.request" in b_path
    assert "Unit=doktok-backup-ondemand.service" in b_path
    assert "WantedBy=paths.target" in b_path

    b_svc = read("doktok-backup-ondemand.service")
    for line in (
        "Type=oneshot",
        "WorkingDirectory=/opt/doktok",
        "EnvironmentFile=/etc/doktok/backup.env",
        "After=docker.service",
        "Requires=docker.service",
        "ExecStart=/usr/bin/python3 /opt/doktok/deploy/consume_backup_request.py "
        "${DOKTOK_BACKUP_DIR}/status/requests/backup.request",
        "StartLimitIntervalSec=600",
        "StartLimitBurst=2",
        "Nice=10",
        "IOSchedulingClass=best-effort",
        "MemoryMax=2G",
    ):
        assert line in b_svc

    rp_path = read("doktok-refresh-points.path")
    assert "PathExists=/var/lib/doktok/backups/status/requests/refresh-points.request" in rp_path
    assert "Unit=doktok-refresh-points.service" in rp_path
    assert "WantedBy=paths.target" in rp_path

    rp_svc = read("doktok-refresh-points.service")
    assert "Type=oneshot" in rp_svc
    assert (
        "ExecStart=/usr/bin/python3 /opt/doktok/deploy/restore_points_index.py --strict "
        "--request-file ${DOKTOK_BACKUP_DIR}/status/requests/refresh-points.request"
    ) in rp_svc

    r_path = read("doktok-recovery-ondemand.path")
    assert "PathExists=/var/lib/doktok/backups/status/requests/recovery.request" in r_path
    assert "Unit=doktok-recovery-ondemand.service" in r_path
    assert "WantedBy=paths.target" in r_path

    r_svc = read("doktok-recovery-ondemand.service")
    for line in (
        "After=docker.service",
        "Requires=docker.service",
        "StartLimitIntervalSec=3600",
        "StartLimitBurst=1",
        "Type=oneshot",
        "WorkingDirectory=/opt/doktok",
        "EnvironmentFile=/etc/doktok/backup.env",
        "ExecStartPre=/usr/bin/python3 /opt/doktok/deploy/validate_recovery_request.py "
        "${DOKTOK_BACKUP_DIR}/status/requests/recovery.request /run/doktok-recovery-current.json",
        "ExecStart=/opt/doktok/deploy/recover-point.sh /run/doktok-recovery-current.json",
        "Nice=10",
        "IOSchedulingClass=best-effort",
        "CPUQuota=200%",
        "MemoryMax=4G",
    ):
        assert line in r_svc
    assert "EnvironmentFile=-" not in r_svc and "EnvironmentFile=/run/" not in r_svc


def test_install_systemd_renders_path_units_from_backup_env_without_root(
    tmp_path: Path,
) -> None:
    import os
    import stat

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    sys_log = tmp_path / "systemctl.log"
    systemctl = bin_dir / "systemctl"
    systemctl.write_text(
        f'#!/usr/bin/env bash\nprintf "SYSTEMCTL %s\\n" "$*" >> "{sys_log}"\nexit 0\n',
        encoding="utf-8",
    )
    systemctl.chmod(0o755)

    backup_env = tmp_path / "backup.env"
    custom_backup = tmp_path / "custom-backups"
    backup_env.write_text(f"DOKTOK_BACKUP_DIR={custom_backup}\n", encoding="utf-8")
    unit_dir = tmp_path / "units"

    env = dict(os.environ)
    env.update(
        SYSTEMD_UNIT_DIR=str(unit_dir),
        BACKUP_ENV_FILE=str(backup_env),
        PATH=f"{bin_dir}:{env.get('PATH', '/usr/bin:/bin')}",
    )
    proc = subprocess.run(
        ["bash", str(REPO_ROOT / "deploy" / "install-systemd.sh")],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr

    expected_paths = {
        "doktok-restore-drill-ondemand.path": "drill.request",
        "doktok-restore-import-ondemand.path": "restore.request",
        "doktok-backup-ondemand.path": "backup.request",
        "doktok-refresh-points.path": "refresh-points.request",
        "doktok-recovery-ondemand.path": "recovery.request",
    }
    for unit, req in expected_paths.items():
        p = unit_dir / unit
        assert p.is_file(), unit
        assert stat.S_IMODE(p.stat().st_mode) == 0o644
        assert f"PathExists={custom_backup}/status/requests/{req}" in p.read_text()

    for svc in (
        "doktok-backup-ondemand.service",
        "doktok-refresh-points.service",
        "doktok-recovery-ondemand.service",
    ):
        assert (unit_dir / svc).is_file()

    sys_calls = sys_log.read_text()
    for u in (
        "doktok-backup-ondemand.path",
        "doktok-refresh-points.path",
        "doktok-recovery-ondemand.path",
        "doktok-local-backup.timer",
    ):
        assert f"enable --now {u}" in sys_calls
    assert "disable --now" in sys_calls and "doktok-azure-sync.timer" in sys_calls
    assert (custom_backup / "status" / "requests").is_dir()
