"""KAG-2 (#969): Postgres list_merge_suggestions parity with InMemory + sub-0.6 recall."""

from __future__ import annotations

import uuid

from doktok_contracts.schemas import EntityType, KgEntity, KgMergeSuggestion
from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository
from doktok_storage_postgres import Database, PostgresKnowledgeGraphRepository

TENANT = "test-kg-cascade-969"


def _seed(repo: object) -> None:
    values = [
        "viviana-cornelia cotirlea",
        "cotirleaviviana",
        "cotirlea viviana-corne1ia",
        "frauvivianacotirlea",
        "frau viviana cotirlea",
        "magdalena cotirlea",
        "magdalenacotirlea",
        "daniel dennis cotirlea",
        "cotirlea",
    ]
    repo.upsert_entities(  # type: ignore[attr-defined]
        [
            KgEntity(
                id=f"{uuid.uuid5(uuid.NAMESPACE_OID, v).hex}",
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value=v,
            )
            for v in values
        ]
    )


def test_postgres_matches_inmemory_and_finds_sub_trigram_candidates(db: Database) -> None:
    pg = PostgresKnowledgeGraphRepository(db)
    im = InMemoryKnowledgeGraphRepository()
    _seed(pg)
    _seed(im)

    pg_sugs = pg.list_merge_suggestions(TENANT, limit=200)
    im_sugs = im.list_merge_suggestions(TENANT, limit=200)

    def key(s: KgMergeSuggestion) -> tuple[str, str, str, float]:
        return (s.canonical_id, s.alias_id, s.method, round(s.score, 3))

    assert [key(s) for s in pg_sugs] == [key(s) for s in im_sugs]
    assert pg_sugs, "expected variant candidates"

    canon_id = next(
        n.id for n in pg.list_entities(TENANT) if n.normalized_value == "viviana-cornelia cotirlea"
    )
    partners = {
        (s.alias_id if s.canonical_id == canon_id else s.canonical_id)
        for s in pg_sugs
        if canon_id in (s.canonical_id, s.alias_id)
    }
    names_by_id = {n.id: n.normalized_value for n in pg.list_entities(TENANT)}
    partner_names = {names_by_id[pid] for pid in partners}
    assert "cotirleaviviana" in partner_names
    assert "cotirlea viviana-corne1ia" in partner_names
    assert "frauvivianacotirlea" in partner_names
    assert "magdalena cotirlea" not in partner_names
    assert "daniel dennis cotirlea" not in partner_names
    assert "cotirlea" not in partner_names

    # Magdalena's concatenated variant proposes Magdalena as its canonical target.
    mag_sugs = [s for s in pg_sugs if "magdalena cotirlea" in (s.canonical_value, s.alias_value)]
    assert mag_sugs and all("magdalena" in s.canonical_value for s in mag_sugs)
