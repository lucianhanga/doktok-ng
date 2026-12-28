from __future__ import annotations

from doktok_contracts.schemas import EntityType, KgEntity
from doktok_core.knowledge_graph.hygiene import (
    employment_evidence_verdict,
    org_merge_key,
    plan_org_duplicate_folds,
)
from doktok_core.knowledge_graph.person_name import (
    choose_auto_person_display,
    clean_person_name,
    collapse_ocr_spaced_letters,
    person_name_metadata,
)


def _org(oid: str, nv: str, disp: str | None = None) -> KgEntity:
    return KgEntity(
        id=oid, tenant_id="t1", entity_type=EntityType.ORG, normalized_value=nv, display_name=disp
    )


def test_collapse_ocr_spaced_letters_and_hanga_surname() -> None:
    assert collapse_ocr_spaced_letters("Daniel Dennis H a n g a") == "Daniel Dennis Hanga"
    assert collapse_ocr_spaced_letters("J R Smith") == "J R Smith"  # 2-letter initials untouched

    clean = clean_person_name("l u c i a n h a n g a")
    meta = person_name_metadata(clean)
    assert meta.get("family_name") != "A"
    # Either cleanly merged or rejected family — never surname 'A'

    clean2 = clean_person_name("daniel dennis h a n g a", "Daniel Dennis H a n g a")
    assert clean2.display_name == "Daniel Dennis Hanga"
    assert clean2.family_name == "Hanga"
    assert person_name_metadata(clean2)["family_name"] == "Hanga"

    # Lone initial never becomes a surname
    lone = clean_person_name("Fallaha A")
    assert lone.family_name is None
    assert "family_name" not in person_name_metadata(lone)


def test_display_name_prefers_clean_normalized_spelling_over_ocr_typo() -> None:
    best1, votes = choose_auto_person_display(None, {}, "Viviana Cotirlea", "viviana cotirlea")
    assert best1 == "Viviana Cotirlea"
    assert votes == {"Viviana Cotirlea": 1}
    best2, _ = choose_auto_person_display(best1, votes, "Viviana Cortirlea", "viviana cotirlea")
    assert best2 == "Viviana Cotirlea"
    best3, _ = choose_auto_person_display(
        None, {}, "frau dr. med. Magdalena (Ioan) Cotirlea", "magdalena cotirlea"
    )
    assert best3 is not None and "(" not in best3 and "Dr" not in best3


def test_prod_failure_strings_never_choose_typo_or_inverted_label() -> None:
    def pick(disp: str | None, votes: dict[str, int], nv: str) -> str | None:
        return choose_auto_person_display(disp, votes, None, nv)[0]

    assert pick("Viviana Cortirlea", {}, "viviana cotirlea") == "Viviana Cotirlea"
    assert pick("Gfegor Wimbauer", {"Gfegor Wimbauer": 5}, "gregor wimbauer") == "Gregor Wimbauer"
    assert (
        pick("Klaus Peter Rdhler", {"Klaus Peter Rdhler": 9}, "klaus-peter röhler")
        == "Klaus Peter Röhler"
    )
    assert pick("Mahmogd Bares", {"Mahmogd Bares": 7}, "mahmood bares") == "Mahmood Bares"
    # Even a high-vote inverted label must not override canonical natural order
    inv = {"Cotarlea Magdalena": 20, "Magdalena Cotirlea": 1}
    assert pick("Cotarlea Magdalena", inv, "magdalena cotirlea") == "Magdalena Cotirlea"
    # High-vote typo labels never crowd out clean fallback in top-12 pruning
    lots_of_typos = {f"Zypo {i:02d}": 50 for i in range(15)}
    assert pick(None, lots_of_typos, "magdalena cotirlea") == "Magdalena Cotirlea"


def test_employment_evidence_verdict_distinguishes_employer_customer_and_patient() -> None:
    assert employment_evidence_verdict("Alice works at ACME.") == "EMPLOYED_BY"
    assert employment_evidence_verdict("Max Mustermann arbeitet bei Siemens AG.") == "EMPLOYED_BY"
    assert employment_evidence_verdict("Arbeitgeber: Firma GmbH") == "EMPLOYED_BY"
    assert employment_evidence_verdict("Kunde: Viviana Cotirlea") == "CUSTOMER_OF"
    # Real production patient-letterhead false positive -> dropped, NOT reclassified
    assert (
        employment_evidence_verdict("Frau Viviana cotirlea geb.17.09.1974 Herberger & Kollegen")
        is None
    )
    assert employment_evidence_verdict("PATIENT: Cotirlea, Viviana-Cornelia") is None


def test_org_duplicate_planner_folds_only_obvious_space_variants() -> None:
    orgs = [
        _org("a1", "signaliduna gruppe hauptverwaltungen", "signaliduna gruppe hauptverwaltungen"),
        _org(
            "a2", "signal iduna gruppe hauptverwaltungen", "signal iduna gruppe hauptverwaltungen"
        ),
        _org("b1", "stadtsparkasse münchen"),
        _org("b2", "deutsche bank ag"),
        _org("n1", "12345678"),
        _org("s1", "allianz"),
    ]
    pairs = plan_org_duplicate_folds(orgs)
    assert len(pairs) == 1
    survivor, alias = pairs[0]
    assert {survivor, alias} == {"a1", "a2"}
    assert survivor == "a2"  # spaced readable label wins over concatenated blob
    assert org_merge_key("AB") is None
    assert org_merge_key("12345678") is None


def test_merge_entities_never_creates_self_loops() -> None:
    from doktok_contracts.schemas import KgEdge
    from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository

    kg2 = InMemoryKnowledgeGraphRepository()
    kg2.upsert_entities([_org("oa", "acme"), _org("ob", "acme")])
    kg2.add_edges(
        [
            KgEdge(
                id="between",
                tenant_id="t1",
                src_entity_id="oa",
                predicate="CONTRACTS_WITH",
                dst_entity_id="ob",
            )
        ],
        [],
    )
    assert kg2.merge_entities("t1", "oa", "ob", method="manual_unite") is True
    assert kg2.edge_count("t1") == 0  # inter-merge edge dropped, no self-loop
    assert all(e.src_entity_id != e.dst_entity_id for e in kg2.edges_for_entity("t1", "oa"))
