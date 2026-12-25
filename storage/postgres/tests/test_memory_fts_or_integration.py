from __future__ import annotations

from datetime import UTC, datetime

from doktok_contracts.schemas import Document, DocumentChunk, DocumentStatus, Memory
from doktok_retrieval_hybrid import HybridPostgresRetriever
from doktok_storage_postgres import (
    Database,
    PostgresChunkRepository,
    PostgresDocumentRepository,
    PostgresMemoryRepository,
)

TENANT = "test-a"


class _Emb:
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[1.0] + [0.0] * 1023 for _ in texts]


def test_postgres_memory_threshold_supersede_and_fts_or(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    docs.add(
        Document(
            id="mdoc",
            tenant_id=TENANT,
            sha256="m" * 64,
            original_filename="m.pdf",
            status=DocumentStatus.ACTIVE,
            created_at=datetime.now(UTC),
        )
    )
    vec = [1.0] + [0.0] * 1023
    with db.connection() as conn:
        conn.execute("DELETE FROM chat_memories WHERE tenant_id LIKE 'test%'")
    mem = PostgresMemoryRepository(db)
    mem.remember(TENANT, Memory(id="mm1", text="near fact", kind="user_fact"), vec)
    got = mem.recall(TENANT, vec, limit=5, min_similarity=0.9)
    assert [m.id for m in got] == ["mm1"]
    # Orthogonal query vector has cosine 0 -> filtered out by min_similarity 0.5.
    far = [0.0, 1.0] + [0.0] * 1022
    assert mem.recall(TENANT, far, limit=5, min_similarity=0.5) == []
    assert mem.supersede(TENANT, ["mm1"]) == 1
    assert mem.recall(TENANT, vec, limit=5, min_similarity=0.0) == []

    PostgresChunkRepository(db).add_chunks(
        [
            DocumentChunk(
                id="fc1",
                tenant_id=TENANT,
                document_id="mdoc",
                version_id="",
                page_start=1,
                page_end=1,
                heading_path=[],
                text="Kfz-Versicherung Beitrag",
                token_count=3,
            ),
            DocumentChunk(
                id="fc2",
                tenant_id=TENANT,
                document_id="mdoc",
                version_id="",
                page_start=2,
                page_end=2,
                heading_path=[],
                text="car insurance premium",
                token_count=3,
            ),
        ],
        [vec, [0.5] + [0.0] * 1023],
    )
    hits = HybridPostgresRetriever(db, _Emb()).fts_or_search(
        TENANT, ["Kfz-Versicherung Beitrag", "car insurance premium"], limit=10
    )
    assert {h.chunk_id for h in hits} == {"fc1", "fc2"}
