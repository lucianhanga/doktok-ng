"""#913: prod compose resource limits are env-parameterized with N95 defaults unchanged."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[3]
COMPOSE = ROOT / "docker-compose.prod.yml"
LIMIT_ENVS = (
    "DOKTOK_DB_MEM_LIMIT",
    "DOKTOK_DB_CPUS",
    "DOKTOK_WORKER_MEM_LIMIT",
    "DOKTOK_WORKER_CPUS",
    "DOKTOK_BACKEND_CPUS",
    "DOKTOK_PG_SHARED_BUFFERS",
    "DOKTOK_PG_WORK_MEM",
    "DOKTOK_PG_MAINT_WORK_MEM",
    "DOKTOK_PG_WAL_COMPRESSION",
)


def _render(tmp_path: Path, extra: dict[str, str]) -> dict[str, Any]:
    empty_env = tmp_path / "empty.env"
    empty_env.write_text("")
    env = {k: v for k, v in os.environ.items() if k not in LIMIT_ENVS}
    env.update(
        {
            "DOKTOK_DB_PASSWORD": "test-db-pass",
            "DOKTOK_PGBACKREST_CIPHER_PASS": "test-cipher-pass",
            "DOKTOK_RESTIC_PASSWORD": "test-restic-pass",
            "DOKTOK_TENANT_TOKENS": '{"tok":"tenant-a"}',
        }
    )
    env.update(extra)
    proc = subprocess.run(
        [
            "docker",
            "compose",
            "--env-file",
            str(empty_env),
            "-f",
            str(COMPOSE),
            "config",
            "--format",
            "json",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    data: dict[str, Any] = json.loads(proc.stdout)
    return data


def _compose_available() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        return (
            subprocess.run(
                ["docker", "compose", "version"], capture_output=True, timeout=10
            ).returncode
            == 0
        )
    except OSError:
        return False


_COMPOSE_AVAILABLE = _compose_available()


@pytest.mark.skipif(not _COMPOSE_AVAILABLE, reason="docker compose unavailable")
def test_compose_limits_keep_n95_defaults(tmp_path: Path) -> None:
    data = _render(tmp_path, {})
    db_lim = data["services"]["db"]["deploy"]["resources"]["limits"]
    w_lim = data["services"]["worker"]["deploy"]["resources"]["limits"]
    assert int(db_lim["memory"]) == 768 * 1024 * 1024
    assert float(db_lim["cpus"]) == 1.0
    assert int(w_lim["memory"]) == 4096 * 1024 * 1024
    assert float(w_lim["cpus"]) == 2.0
    cmd = " ".join(data["services"]["db"]["command"])
    b_lim = data["services"]["backend"]["deploy"]["resources"]["limits"]
    assert float(b_lim["cpus"]) == 1.0
    assert "shared_buffers=128MB" in cmd and "work_mem=4MB" in cmd
    assert "maintenance_work_mem=64MB" in cmd and "wal_compression=off" in cmd


@pytest.mark.skipif(not _COMPOSE_AVAILABLE, reason="docker compose unavailable")
def test_compose_limits_honor_env_overrides(tmp_path: Path) -> None:
    data = _render(
        tmp_path,
        {
            "DOKTOK_DB_MEM_LIMIT": "1536m",
            "DOKTOK_DB_CPUS": "2.0",
            "DOKTOK_WORKER_MEM_LIMIT": "6g",
            "DOKTOK_WORKER_CPUS": "4.0",
            "DOKTOK_BACKEND_CPUS": "2.0",
            "DOKTOK_PG_SHARED_BUFFERS": "256MB",
            "DOKTOK_PG_WORK_MEM": "8MB",
            "DOKTOK_PG_MAINT_WORK_MEM": "256MB",
            "DOKTOK_PG_WAL_COMPRESSION": "on",
        },
    )
    db_lim = data["services"]["db"]["deploy"]["resources"]["limits"]
    w_lim = data["services"]["worker"]["deploy"]["resources"]["limits"]
    b_lim = data["services"]["backend"]["deploy"]["resources"]["limits"]
    assert int(db_lim["memory"]) == 1536 * 1024 * 1024
    assert float(db_lim["cpus"]) == 2.0
    assert int(w_lim["memory"]) == 6 * 1024**3
    assert float(w_lim["cpus"]) == 4.0
    assert float(b_lim["cpus"]) == 2.0
    cmd = " ".join(data["services"]["db"]["command"])
    assert "shared_buffers=256MB" in cmd and "work_mem=8MB" in cmd
    assert "maintenance_work_mem=256MB" in cmd and "wal_compression=on" in cmd
