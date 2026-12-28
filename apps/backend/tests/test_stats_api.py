import os
from collections.abc import Sequence
from pathlib import Path
from typing import cast

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import StatsRepository
from doktok_contracts.schemas import StatsSummary
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from fastapi import FastAPI
from fastapi.testclient import TestClient

TOKENS = {"tok-a": "tenant-a"}


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


class FakeStatsRepository:
    def summary(
        self, tenant_id: str, *, dependencies: Sequence[tuple[str, str]] = ()
    ) -> StatsSummary:  # noqa: ARG002
        return StatsSummary(
            documents=3,
            jobs={"active": 2, "failed": 1},
            entities=5,
            documents_failed=2,
            documents_duplicate=4,
        )


def _client() -> TestClient:
    registry = build_registry()
    registry.register(StatsRepository, FakeStatsRepository())  # type: ignore[type-abstract]
    settings = Settings(env="test", tenant_tokens=TOKENS, _env_file=None)  # type: ignore[call-arg]
    return TestClient(create_app(settings=settings, registry=registry))


def test_requires_token() -> None:
    assert _client().get("/api/v1/stats").status_code == 401


def test_returns_summary() -> None:
    body = _client().get("/api/v1/stats", headers={"Authorization": "Bearer tok-a"}).json()
    assert body == {
        "documents": 3,
        "jobs": {"active": 2, "failed": 1},
        "entities": 5,
        "pending_ingest": 0,  # no ingest dir for this tenant under the default files_root
        "documents_pending_features": 0,
        "documents_processing_features": 0,
        "documents_failed": 2,
        "documents_duplicate": 4,
        "stage_queues": [],  # no feature rows for this tenant
    }


def test_pending_ingest_counts_files_in_the_ingest_folder(tmp_path: Path) -> None:
    ingest = tmp_path / "tenant-a" / "ingest"
    ingest.mkdir(parents=True)
    (ingest / "a.pdf").write_text("x")
    (ingest / "b.txt").write_text("y")
    (ingest / ".hidden").write_text("z")  # ignored, like the worker
    (ingest / "sub").mkdir()  # ignored

    registry = build_registry()
    registry.register(StatsRepository, FakeStatsRepository())  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test", tenant_tokens=TOKENS, files_root=str(tmp_path), _env_file=None
    )
    client = TestClient(create_app(settings=settings, registry=registry))
    body = client.get("/api/v1/stats", headers={"Authorization": "Bearer tok-a"}).json()
    assert body["pending_ingest"] == 2


class CountingStatsRepo:
    def __init__(self, delay: float = 0.0) -> None:
        self.calls = 0
        self.delay = delay

    def summary(
        self, tenant_id: str, *, dependencies: Sequence[tuple[str, str]] = ()
    ) -> StatsSummary:  # noqa: ARG002
        self.calls += 1
        if self.delay:
            import time as _t

            _t.sleep(self.delay)
        return StatsSummary(
            documents=10 + self.calls,
            jobs={},
            entities=42,
            documents_failed=0,
            documents_duplicate=0,
        )


def _client_with_repo(
    repo: object, tmp_path: Path | None = None, tokens: dict[str, str] | None = None
) -> TestClient:
    registry = build_registry()
    registry.register(StatsRepository, repo)
    settings = Settings(  # type: ignore[call-arg]
        env="test",
        tenant_tokens=tokens or {"tok-a": "tenant-a"},
        files_root=str(tmp_path) if tmp_path is not None else "/nonexistent",
        _env_file=None,
    )
    return TestClient(create_app(settings=settings, registry=registry))


def test_stats_cache_coalesces_repeats_but_keeps_pending_ingest_live(tmp_path: Path) -> None:
    repo = CountingStatsRepo()
    client = _client_with_repo(repo, tmp_path)
    ingest = tmp_path / "tenant-a" / "ingest"
    ingest.mkdir(parents=True)
    h = {"Authorization": "Bearer tok-a"}
    first = client.get("/api/v1/stats", headers=h).json()
    (ingest / "new.pdf").write_text("x")
    second = client.get("/api/v1/stats", headers=h).json()
    assert first["documents"] == second["documents"] == 11
    assert repo.calls == 1  # cached DB summary
    assert first["pending_ingest"] == 0 and second["pending_ingest"] == 1  # live folder count


def test_stats_cache_is_per_tenant_and_expires() -> None:
    from doktok_core.caching import BoundedTtlCache

    repo = CountingStatsRepo()
    client = _client_with_repo(repo, tokens={"tok-a": "tenant-a", "tok-b": "tenant-b"})
    clock = [100.0]
    cast(FastAPI, client.app).state.stats_summary_cache = BoundedTtlCache(
        10.0, max_entries=16, clock=lambda: clock[0]
    )
    ha, hb = {"Authorization": "Bearer tok-a"}, {"Authorization": "Bearer tok-b"}
    client.get("/api/v1/stats", headers=ha)
    client.get("/api/v1/stats", headers=hb)
    assert repo.calls == 2
    clock[0] += 5.0
    client.get("/api/v1/stats", headers=ha)
    assert repo.calls == 2
    clock[0] += 6.0  # 11s since tenant-a compute -> expires
    client.get("/api/v1/stats", headers=ha)
    assert repo.calls == 3


def test_stats_cache_single_flight_under_concurrency() -> None:
    from concurrent.futures import ThreadPoolExecutor

    repo = CountingStatsRepo(delay=0.08)
    client = _client_with_repo(repo)
    h = {"Authorization": "Bearer tok-a"}
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: client.get("/api/v1/stats", headers=h), range(8)))
    assert all(r.status_code == 200 for r in results)
    assert repo.calls == 1
