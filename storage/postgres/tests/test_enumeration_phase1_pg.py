from __future__ import annotations

from datetime import UTC, datetime

from doktok_contracts.schemas import (
    Document,
    DocumentChunk,
    DocumentEntity,
    DocumentStatus,
    EntityType,
)
from doktok_core.aggregation.enumeration import (
    EnumerationPlan,
    run_enumeration,
    run_tool_type_enumeration,
)
from doktok_storage_postgres import (
    Database,
    PostgresChunkRepository,
    PostgresDocumentRepository,
    PostgresEntityRepository,
)

TENANT = "test-enum-p1"


def _emb() -> list[float]:
    return [0.0] * 1024


def test_pg_exact_enumeration_related_fts_and_person_owners(db: Database) -> None:
    docs = PostgresDocumentRepository(db)
    ents = PostgresEntityRepository(db)
    rows = [
        (
            "pd1",
            "Deutscher Reisepass von Daniel Hanga",
            "Passnummer 12345 gueltig bis 2030",
            "Daniel Hanga",
        ),
        (
            "pd2",
            "Deutscher Reisepass von Lucian Hanga",
            "Passnummer 67890 gueltig bis 2031",
            "Lucian Hanga",
        ),
        (
            "pd3",
            "Deutscher Reisepass von Viviana Cotirlea",
            "Passnummer 11111 gueltig bis 2032",
            "Viviana Cotirlea",
        ),
        (
            "px1",
            "Abholschein für einen beantragten Reisepass",
            "Bitte Abholschein vorlegen",
            None,
        ),
        (
            "px2",
            "Quittung für einen Reisepass",
            "Gebuehr bezahlt",
            None,
        ),
    ]
    chunks = []
    embs = []
    entities = []
    for i, (did, title, body, owner) in enumerate(rows):
        docs.add(
            Document(
                id=did,
                tenant_id=TENANT,
                sha256=(str(i + 1) * 64)[:64],
                original_filename=f"{did}.pdf",
                title=title,
                status=DocumentStatus.ACTIVE,
                created_at=datetime.now(UTC),
            )
        )
        cid = f"c-{did}"
        chunks.append(
            DocumentChunk(
                id=cid,
                tenant_id=TENANT,
                document_id=did,
                version_id="",
                page_start=1,
                page_end=1,
                heading_path=[],
                text=f"{title} {body}",
                token_count=20,
            )
        )
        embs.append(_emb())
        if owner:
            entities.append(
                DocumentEntity(
                    id=f"e-{did}",
                    tenant_id=TENANT,
                    document_id=did,
                    version_id="",
                    entity_text=owner,
                    entity_type=EntityType.PERSON,
                    normalized_value=owner,
                    frequency=1,
                )
            )
    PostgresChunkRepository(db).add_chunks(chunks, embs)
    ents.add_entities(entities)

    # Related body-FTS lens counts non-strict docs mentioning Reisepass in text.
    plan = EnumerationPlan(
        is_enumeration=True,
        kind="type",
        doc_type="passport",
        type_terms=["Reisepass", "Passport"],
        entity=None,
        exclude_terms=[],
        wants_list=True,
    )
    ans = run_enumeration(TENANT, plan, documents=docs, entities=ents)
    assert ans is not None and ans.grounded
    assert "3" in ans.answer
    # The 2 ancillary docs mention Reisepass in text -> related-only count is 2.
    assert "2" in ans.answer
    assert len(ans.citations) == 3

    res = docs.enumerate_documents(
        TENANT,
        title_regexes=["Reisepass"],
        exclude_regexes=["Abholschein", "Quittung"],
        related_tsquery="reisepass:* | einburgerung:*",
        max_items=50,
    )
    assert res.strict_total == 3
    assert any("Daniel" in (o or "") for it in res.items for o in it.owner_names)

    # Filtered by owner PERSON entity or title: only Viviana's 1.
    t_ans = run_tool_type_enumeration(TENANT, "passport", "Viviana", documents=docs, entities=ents)
    assert t_ans is not None and "1" in t_ans.answer and "3" not in t_ans.answer

    # Zero-match type on PG returns exact 0 RagAnswer (never None).
    zero = run_tool_type_enumeration(
        TENANT, "scooter_registration_xyz", None, documents=docs, entities=ents
    )
    assert zero is not None and "0" in zero.answer
