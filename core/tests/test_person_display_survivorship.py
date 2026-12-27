from doktok_contracts.schemas import AuditEvent, EntityType, KgEntity, KgEntityMention
from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository
from doktok_core.knowledge_graph.person_match import PersonOcrCascade
from doktok_core.knowledge_graph.person_name import (
    best_person_display_label,
    clean_person_name,
    entity_display_label,
    plain_label,
)
from doktok_core.knowledge_graph.resolver import plan_person_merges, run_auto_unite_pass

T = "tenant-a"


def test_dotted_title_prefix_stripped_and_initials_preserved() -> None:
    c = clean_person_name("dr.med.grigorecipriandeaconescu")
    assert "dr" not in [w.lower() for w in c.words]
    assert "med" not in [w.lower() for w in c.words]
    assert c.words == ("grigorecipriandeaconescu",)

    t = clean_person_name("J. R. R. Tolkien")
    assert t.words == ("J", "R", "R", "Tolkien")


def test_plain_space_display_names() -> None:
    assert (
        clean_person_name("Grigore Ciprian Deaconescu").display_name == "Grigore Ciprian Deaconescu"
    )
    assert (
        clean_person_name("Viviana (Cornelia) Cotirlea").display_name == "Viviana Cornelia Cotirlea"
    )
    assert plain_label("Johann (Wolfgang) von Goethe") == "Johann Wolfgang von Goethe"


def _grigore() -> tuple[KgEntity, KgEntity]:
    clean = KgEntity(
        id="clean",
        tenant_id=T,
        entity_type=EntityType.PERSON,
        normalized_value="Grigore Ciprian Deaconescu",
        display_name="Grigore (Ciprian) Deaconescu",
    )
    blob = KgEntity(
        id="blob",
        tenant_id=T,
        entity_type=EntityType.PERSON,
        normalized_value="dr.med.grigorecipriandeaconescu",
        display_name="Dr.med.grigorecipriandeaconescu",
    )
    return clean, blob


def test_grigore_pair_direction_and_best_label_are_clean() -> None:
    clean, blob = _grigore()
    sugs = PersonOcrCascade().propose([clean, blob], threshold=0.5, limit=10)
    assert len(sugs) == 1
    assert sugs[0].canonical_value == "Grigore Ciprian Deaconescu"
    assert sugs[0].alias_value == "dr.med.grigorecipriandeaconescu"

    plan = plan_person_merges([clean, blob], {}, rejected_keys=set())
    assert plan.clusters
    assert plan.clusters[0].canonical_id == "clean"

    best = best_person_display_label([entity_display_label(blob), entity_display_label(clean)])
    assert best == "Grigore Ciprian Deaconescu"


class _Audit:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    def record(self, event: AuditEvent) -> None:
        self.events.append(event)

    def list_events(self, tenant_id: str, **kwargs: object) -> list[AuditEvent]:
        return [e for e in self.events if e.tenant_id == tenant_id]


def test_auto_unite_writes_plain_clean_display_name_even_from_legacy_parens() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    clean, blob = _grigore()
    kg.upsert_entities([clean, blob])
    for i in range(6):
        doc = f"d{i}"
        kg.replace_mentions_for_document(
            T,
            doc,
            [
                KgEntityMention(
                    mention_id=f"m{i}",
                    tenant_id=T,
                    canonical_entity_id="clean",
                    document_id=doc,
                    entity_type=EntityType.PERSON,
                    normalized_value="grigore ciprian deaconescu",
                )
            ],
        )
    audit = _Audit()
    summary = run_auto_unite_pass(
        kg, audit, T, actor="tester", actor_kind="user", trigger="duplicates_inbox"
    )
    assert summary.merged_groups == 1
    final = kg.get_entity(T, "clean")
    assert final is not None
    assert final.display_name == "Grigore Ciprian Deaconescu"
