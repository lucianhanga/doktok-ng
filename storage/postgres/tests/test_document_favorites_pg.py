from __future__ import annotations

import uuid
from datetime import UTC, datetime

from doktok_contracts.schemas import Document, DocumentStatus
from doktok_storage_postgres import (
    Database,
    PostgresDocumentFavoriteRepository,
    PostgresDocumentRepository,
)

TENANT = "test-doc-fav"


def _doc(db: Database, tenant_id: str, doc_id: str) -> None:
    PostgresDocumentRepository(db).add(
        Document(
            id=doc_id,
            tenant_id=tenant_id,
            sha256=(uuid.uuid4().hex + uuid.uuid4().hex)[:64],
            original_filename=f"{doc_id}.pdf",
            title=doc_id,
            status=DocumentStatus.ACTIVE,
            created_at=datetime.now(UTC),
        )
    )


def test_per_user_and_tenant_isolation_and_unfavorite(db: Database) -> None:
    repo = PostgresDocumentFavoriteRepository(db)
    d1, d2 = uuid.uuid4().hex, uuid.uuid4().hex
    _doc(db, TENANT, d1)
    _doc(db, TENANT, d2)

    assert repo.set_favorites(TENANT, "user-a", [d1, d2], True) == 2
    assert repo.set_favorites(TENANT, "user-a", [d1], True) == 0  # idempotent insert
    assert repo.favorite_ids_for_documents(TENANT, "user-a", [d1, d2]) == {d1, d2}
    assert repo.favorite_ids_for_documents(TENANT, "user-b", [d1, d2]) == set()

    # user-b favorites only d2; user-a unaffected
    repo.set_favorites(TENANT, "user-b", [d2], True)
    assert repo.favorite_ids_for_documents(TENANT, "user-b", [d1, d2]) == {d2}
    assert repo.set_favorites(TENANT, "user-a", [d2], False) == 1
    assert repo.favorite_ids_for_documents(TENANT, "user-a", [d1, d2]) == {d1}
    assert repo.favorite_ids_for_documents(TENANT, "user-b", [d1, d2]) == {d2}


def test_set_favorites_ignores_foreign_or_missing_doc_ids_and_cascades_delete(db: Database) -> None:
    repo = PostgresDocumentFavoriteRepository(db)
    d_local = uuid.uuid4().hex
    d_other = uuid.uuid4().hex
    _doc(db, TENANT, d_local)
    _doc(db, f"{TENANT}-other", d_other)

    n = repo.set_favorites(TENANT, "user-a", [d_local, d_other, "missing-doc"], True)
    assert n == 1
    assert repo.favorite_ids_for_documents(TENANT, "user-a", [d_local, d_other]) == {d_local}

    with db.connection() as conn:
        conn.execute("DELETE FROM documents WHERE id = %s", (d_local,))
    assert repo.favorite_ids_for_documents(TENANT, "user-a", [d_local]) == set()
