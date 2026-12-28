"""Integration tests for the projection recompute queue (ADR-0016, M7.1; test* tenants only)."""

from __future__ import annotations

from doktok_storage_postgres import Database, PostgresProjectionRequestRepository

TENANT = "test-a"


def test_request_is_idempotent_per_tenant(db: Database) -> None:
    repo = PostgresProjectionRequestRepository(db)
    repo.request(TENANT)
    repo.request(TENANT)  # repeat press while one is pending -> no second row

    assert repo.has_pending(TENANT) is True
    first = repo.claim_next()
    assert first is not None and first.tenant_id == TENANT
    assert repo.claim_next() is None  # only one was ever queued


def test_claim_then_complete_clears_the_queue(db: Database) -> None:
    repo = PostgresProjectionRequestRepository(db)
    repo.request(TENANT)

    claimed = repo.claim_next()
    assert claimed is not None and claimed.status == "running"
    assert repo.has_pending(TENANT) is True  # still queued (running) until completed
    repo.complete(claimed.id)
    assert repo.has_pending(TENANT) is False
    # A new request can be enqueued once the prior one is cleared.
    repo.request(TENANT)
    assert repo.has_pending(TENANT) is True
    repo.complete(repo.claim_next().id)  # type: ignore[union-attr]


def test_claim_is_fifo_across_tenants(db: Database) -> None:
    repo = PostgresProjectionRequestRepository(db)
    repo.request("test-a")
    repo.request("test-b")

    first = repo.claim_next()
    second = repo.claim_next()
    assert first is not None and second is not None
    assert {first.tenant_id, second.tenant_id} == {"test-a", "test-b"}
    assert first.requested_at <= second.requested_at  # oldest first
    repo.complete(first.id)
    repo.complete(second.id)


def test_stale_running_request_is_reclaimed_and_fresh_running_is_not(db: Database) -> None:
    repo = PostgresProjectionRequestRepository(db)
    repo.request(TENANT)
    claimed = repo.claim_next()
    assert claimed is not None and claimed.status == "running"

    # A fresh running lease is not reclaimed by another worker or by a repeat request().
    repo.request(TENANT)
    assert repo.claim_next() is None

    # Simulate worker SIGKILL: row stuck in 'running' with an old claimed_at heartbeat.
    with db.connection() as conn:
        conn.execute(
            "UPDATE projection_requests SET claimed_at = now() - interval '20 minutes' WHERE id=%s",
            (claimed.id,),
        )
    # User presses Recompute while wedged (ON CONFLICT no-op), then worker claim reclaims.
    repo.request(TENANT)
    reclaimed = repo.claim_next()
    assert reclaimed is not None and reclaimed.id == claimed.id and reclaimed.tenant_id == TENANT
    with db.connection() as conn:
        row = conn.execute(
            "SELECT status, claimed_at > now() - interval '1 minute' FROM projection_requests "
            "WHERE id=%s",
            (claimed.id,),
        ).fetchone()
    assert row is not None and row[0] == "running" and row[1] is True
    repo.complete(reclaimed.id)
    assert repo.has_pending(TENANT) is False
