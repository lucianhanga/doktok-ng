"""Real-Postgres checks for #1240 items 3 (contextual chunk vectors + version backfill) and
metadata-before-embedding ordering."""

from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from datetime import UTC, datetime, timedelta

from doktok_contracts.schemas import (
    Document,
    DocumentChunk,
    DocumentStatus,
    FeatureStatus,
)
from doktok_core.features.processors import (
    ChunkEmbedFeature,
    DocMetadataFeature,
)
from doktok_core.indexing.chunker import FixedWindowChunker
from doktok_retrieval_hybrid import HybridPostgresRetriever
from doktok_storage_postgres import (
    Database,
    PostgresChunkRepository,
    PostgresDocumentRepository,
    PostgresFeatureRepository,
)

TENANT = "test-ctx-embed-1240"


def _fold_tokens(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", text)
    folded = "".join(c for c in folded if not unicodedata.combining(c)).lower()
    return re.findall(r"[a-z]{3,}", folded)


class BowEmbeddingProvider:
    """Deterministic local bag-of-words 1024-dim embedder for semantic overlap testing."""

    dim = 1024

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for text in texts:
            vec = [0.0] * self.dim
            for tok in _fold_tokens(text):
                digest = hashlib.sha256(tok.encode("utf-8")).digest()
                idx = int.from_bytes(digest[:4], "big") % self.dim
                vec[idx] += 1.0
            norm = math.sqrt(sum(x * x for x in vec)) or 1.0
            out.append([x / norm for x in vec])
        return out


class _MemFileStorage:
    def __init__(self, page_text: str) -> None:
        self._blob = json.dumps({"pages": [{"text": page_text}]}).encode("utf-8")

    def read_bytes(self, path: str) -> bytes:
        return self._blob

    def write_bytes(self, path: str, data: bytes) -> None:
        raise AssertionError("not expected in test")

    def write_text(self, path: str, text: str) -> None:
        raise AssertionError("not expected in test")

    def move(self, source: str, destination: str) -> None:
        raise AssertionError("not expected in test")


def _active_doc(doc_id: str, filename: str, title: str | None, summary: str | None) -> Document:
    return Document(
        id=doc_id,
        tenant_id=TENANT,
        sha256=(hashlib.sha256(doc_id.encode()).hexdigest())[:64],
        original_filename=filename,
        title=title,
        summary=summary,
        status=DocumentStatus.ACTIVE,
        storage_path=f"/data/files/{TENANT}/docs.active/{doc_id}",
        created_at=datetime.now(UTC),
        activated_at=datetime.now(UTC),
    )


def test_version_bump_reembeds_chunk_embed_only_and_never_metadata(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    feats = PostgresFeatureRepository(db)
    for doc_id in ("test-ctx-bf-1", "test-ctx-bf-2"):
        docs.add(_active_doc(doc_id, f"{doc_id}.pdf", "Brief", "Kurzbrief"))
        feats.record_done(TENANT, doc_id, "chunk_embed", 2)
        feats.record_done(TENANT, doc_id, "doc_metadata", DocMetadataFeature.version)

    feats.ensure_for_active(
        TENANT,
        [
            ("chunk_embed", ChunkEmbedFeature.version),
            ("doc_metadata", DocMetadataFeature.version),
        ],
    )
    for doc_id in ("test-ctx-bf-1", "test-ctx-bf-2"):
        rows = {r.feature: r for r in feats.list_for_document(TENANT, doc_id)}
        assert rows["chunk_embed"].status is FeatureStatus.PENDING
        assert rows["chunk_embed"].feature_version == ChunkEmbedFeature.version == 3
        assert rows["doc_metadata"].status is FeatureStatus.DONE
        assert rows["doc_metadata"].feature_version == DocMetadataFeature.version == 2


def test_chunk_embed_not_claimable_before_doc_metadata_done(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    feats = PostgresFeatureRepository(db)
    doc_id = "test-ctx-order-1"
    docs.add(_active_doc(doc_id, f"{doc_id}.pdf", None, None))
    feats.record_done(TENANT, doc_id, "extract", 1)
    feats.ensure_for_active(
        TENANT,
        [
            ("chunk_embed", ChunkEmbedFeature.version),
            ("doc_metadata", DocMetadataFeature.version),
        ],
    )

    now = datetime.now(UTC)
    first = feats.claim_next(
        TENANT,
        now=now,
        reclaim_before=now - timedelta(seconds=300),
        dependencies=(
            ("chunk_embed", "extract"),
            ("chunk_embed", "doc_metadata"),
            ("doc_metadata", "extract"),
        ),
        lane_limits={"chunk_embed": 2},
    )
    assert first is not None and first.feature == "doc_metadata"
    feats.mark_done(first.id, feature_version=DocMetadataFeature.version)

    second = feats.claim_next(
        TENANT,
        now=now,
        reclaim_before=now - timedelta(seconds=300),
        dependencies=(
            ("chunk_embed", "extract"),
            ("chunk_embed", "doc_metadata"),
            ("doc_metadata", "extract"),
        ),
        lane_limits={"chunk_embed": 2},
    )
    assert second is not None and second.feature == "chunk_embed"


def test_contextual_embeddings_retrieve_title_matched_card_and_keep_body_clean(
    db: Database,
) -> None:
    docs = PostgresDocumentRepository(db)
    target_id = "test-ctx-card-karin"
    raw_body = (
        "BUNDESREPUBLIK DEUTSCHLAND 1.Lehmann 2.KarinSofia 3.14.03.08 4a.12.05.25 "
        "Klasse B FMZ 123456789 IC Kartennummer"
    )
    summary = "Deutscher Führerschein für Karin Sofia Lehmann, ausgestellt im Mai 2025."

    # Several unrelated distractor documents sharing generic card terms in body only.
    for i in range(6):
        did = f"test-ctx-noise-{i}"
        docs.add(_active_doc(did, f"scan-{i}.jpg", f"Schreiben Nr. {i}", "Allgemeines Schreiben."))
    docs.add(
        _active_doc(
            target_id,
            "0005899.jpg",
            "Deutscher Führerschein von Karin Sofia Lehmann",
            summary,
        )
    )

    embedder = BowEmbeddingProvider()
    feature = ChunkEmbedFeature(
        docs,
        _MemFileStorage(raw_body),
        FixedWindowChunker(),
        embedder,
        PostgresChunkRepository(db),
        batch_size=4,
    )

    # Run feature for target with real contextual title/summary; distractors get plain body-only
    # embeddings with the same model (simulating v2 vs v3 mixed backfill state safely).
    feature.process(TENANT, target_id)
    for i in range(6):
        noise_id = f"test-ctx-noise-{i}"
        body_text = f"Versicherung und Fahrzeug Haftpflicht Aktenzeichen {i} Schreiben"
        PostgresChunkRepository(db).add_chunks(
            [
                DocumentChunk(
                    id=f"{noise_id}-c0",
                    tenant_id=TENANT,
                    document_id=noise_id,
                    version_id="",
                    page_start=1,
                    page_end=1,
                    heading_path=[],
                    text=body_text,
                    token_count=10,
                )
            ],
            embedder.embed([body_text]),
        )

    retr = HybridPostgresRetriever(db, embedder)
    hits = retr.search(TENANT, "Führerschein Karin Sofia Lehmann", limit=5)
    assert hits, "expected vector/retrieval hits"
    top_ids = [h.document_id for h in hits[:3]]
    assert target_id in top_ids, f"target card not in top 3: {top_ids}"

    rows = db.connection()
    with rows as conn:
        stored = [
            r[0]
            for r in conn.execute(
                "SELECT text FROM document_chunks WHERE document_id = %s", (target_id,)
            ).fetchall()
        ]
    assert stored and all("Title:" not in t and "Summary:" not in t for t in stored)
    assert all(t.strip() in raw_body for t in stored)
