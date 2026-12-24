"""Migration 0060 closes legacy pending/running feature rows on failed documents."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from doktok_contracts.schemas import Document, DocumentStatus, FeatureStatus
from doktok_storage_postgres import Database, PostgresDocumentRepository, PostgresFeatureRepository
from doktok_storage_postgres.db import MIGRATIONS_DIR

TENANT = "test-a"


def test_0060_closes_leftover_open_features_of_failed_docs_idempotently(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    docs.add(
        Document(
            id="legacy-failed",
            tenant_id=TENANT,
            sha256="legacy-a" * 8,
            original_filename="legacy.pdf",
            status=DocumentStatus.FAILED,
            created_at=datetime.now(UTC),
        )
    )
    feats = PostgresFeatureRepository(db)
    feats.seed_for_document(TENANT, "legacy-failed", [("extract", 1), ("entities", 1)])

    sql = (Path(MIGRATIONS_DIR) / "0060_close_failed_doc_features.sql").read_text(encoding="utf-8")
    with db.connection() as conn:
        conn.execute(sql)
        conn.execute(sql)  # idempotent second run

    rows = feats.list_for_document(TENANT, "legacy-failed")
    assert len(rows) == 2
    assert all(r.status is FeatureStatus.FAILED and r.attempts == r.max_attempts for r in rows)
