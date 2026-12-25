from __future__ import annotations

import time

from doktok_contracts.schemas import EntityType, KgEntity
from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository
from doktok_core.knowledge_graph.retrieval import (
    DefaultGraphRetriever,
    invalidate_kg_linking_cache,
    link_entities,
)

TENANT = "t-kag4"


class CountingKgRepo(InMemoryKnowledgeGraphRepository):
    def __init__(self) -> None:
        super().__init__()
        self.list_calls = 0
        self.alias_calls = 0

    def list_entities(self, tenant_id: str) -> list[KgEntity]:
        self.list_calls += 1
        return super().list_entities(tenant_id)

    def alias_map(self, tenant_id: str) -> dict[tuple[str, str], str]:
        self.alias_calls += 1
        return super().alias_map(tenant_id)


def _node(etype: EntityType, value: str, node_id: str | None = None) -> KgEntity:
    return KgEntity(
        id=node_id or f"id-{value}",
        tenant_id=TENANT,
        entity_type=etype,
        normalized_value=value,
    )


def test_dictionary_cached_across_queries_and_new_retriever_instances() -> None:
    repo = CountingKgRepo()
    viv = _node(EntityType.PERSON, "viviana-cornelia cotirlea", "viv-root")
    mag = _node(EntityType.PERSON, "magdalena cotirlea", "mag-root")
    repo.upsert_entities([viv, mag])
    repo.list_calls = 0
    repo.alias_calls = 0

    for _ in range(5):
        # Fresh retriever per call mimics FastAPI per-request Depends construction.
        ret = DefaultGraphRetriever(repo)
        assert hasattr(ret, "_kg")
        linked = link_entities("when did Viviana Cornelia Cotirlea get insured?", repo, TENANT)
        assert [n.id for n in linked] == ["viv-root"]
    assert repo.list_calls == 1
    assert repo.alias_calls == 1

    # Hyphen vs space, optional-middle pair and inverted order all link the canonical node.
    linked_short = link_entities("Viviana Cotirlea", repo, TENANT)
    assert [n.id for n in linked_short] == ["viv-root"]
    assert [n.id for n in link_entities("Cotirlea Viviana", repo, TENANT)] == ["viv-root"]


def test_epoch_bump_invalidates_immediately_on_merge_and_insert() -> None:
    repo = CountingKgRepo()
    viv = _node(EntityType.PERSON, "viviana cornelia cotirlea", "viv-root")
    repo.upsert_entities([viv])
    assert [n.id for n in link_entities("Viviana Cotirlea", repo, TENANT)] == ["viv-root"]

    short = _node(EntityType.PERSON, "viviana cotirlea", "viv-short")
    repo.upsert_entities([short])  # second (given, family) pair -> now ambiguous
    linked = link_entities("Viviana Cotirlea", repo, TENANT)
    # 'viviana cotirlea' is itself a node named exactly that -> links the exact short node only,
    # and epoch invalidation must have reloaded nodes (short exists now).
    assert [n.id for n in linked] == ["viv-short"]

    assert repo.merge_entities(TENANT, viv.id, short.id, method="manual")
    merged_linked = link_entities("Viviana Cotirlea", repo, TENANT)
    assert [n.id for n in merged_linked] == ["viv-root"]


def test_unique_given_family_pair_disambiguation() -> None:
    repo = InMemoryKnowledgeGraphRepository()
    a = _node(EntityType.PERSON, "viviana cornelia cotirlea", "viv-a")
    b = _node(EntityType.PERSON, "viviana maria cotirlea", "viv-b")
    repo.upsert_entities([a, b])
    # Two distinct people share given+family ('viviana','cotirlea') -> optional-middle skipped.
    assert link_entities("how is Viviana Cotirlea insured", repo, TENANT) == []
    # Full 3-token name still matches its exact node.
    full = link_entities("how is Viviana Cornelia Cotirlea insured", repo, TENANT)
    assert [n.id for n in full] == ["viv-a"]


def test_explicit_invalidate_clears_cache() -> None:
    repo = CountingKgRepo()
    repo.upsert_entities([_node(EntityType.ORG, "Acme GmbH", "acme")])
    link_entities("acme gmbh", repo, TENANT)
    repo.list_calls = 0
    invalidate_kg_linking_cache(repo, TENANT)
    link_entities("acme gmbh", repo, TENANT)
    assert repo.list_calls == 1


def test_linking_perf_on_12k_nodes_many_questions() -> None:
    repo = InMemoryKnowledgeGraphRepository()
    nodes = [
        KgEntity(
            id=f"p-{i:05d}",
            tenant_id=TENANT,
            entity_type=EntityType.PERSON,
            normalized_value=f"firstname{i % 200} lastname{i % 500}",
        )
        for i in range(12_000)
    ]
    repo.upsert_entities(nodes)
    t0 = time.monotonic()
    d = link_entities("how is firstname1 lastname1 related to firstname2 lastname2", repo, TENANT)
    assert isinstance(d, list)
    t_build = time.monotonic() - t0

    t1 = time.monotonic()
    for i in range(300):
        link_entities(f"who is related to firstname{i % 200} lastname{i % 500}", repo, TENANT)
    elapsed = time.monotonic() - t1
    assert t_build < 5.0
    assert elapsed < 5.0, f"300 cached link queries took {elapsed:.2f}s"
