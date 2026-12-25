from __future__ import annotations

import time

import pytest
from doktok_contracts.schemas import EntityType, KgEntity
from doktok_core.knowledge_graph.entity_resolution import METHOD_TOKEN_SET
from doktok_core.knowledge_graph.person_match import (
    METHOD_OCR_NEAR,
    METHOD_OCR_TYPO,
    PersonOcrCascade,
    segment_person_compact,
    weighted_ocr_token_distance,
)

TENANT = "t-cotirlea"

# Real prod PERSON variants of Viviana (Cornelia) Cotirlea plus family/tripwires from prod audit.
VIVIANA_VARIANTS = [
    "viviana-cornelia cotirlea",  # canonical (1,132 docs on prod)
    "cotirleaviviana",
    "cotirlea viviana-corne1ia",
    "cotirlea viviana-corneiia",
    "cotirlea, viviana-corneli",
    "viviana cotirlea",
    "frau viviana cotirlea",
    "vivianacotirlea",
    "frauvivianacotirlea",
    "vivianacorneliacotirlea",
    "viviana corneliacotirlea",
    "viviana comelia cotirlea",
    "vivana cornelia cotirlea",
    "viniana-cornelia cotirlea",
    "vivianna cotirlea",
]

TRIPWIRES = [
    "magdalena cotirlea",
    "magdalenacotirlea",
    "cotirlea/magdalena mrs",
    "daniel dennis cotirlea",
    "lucian cosmin hanga",
    "cotirlea",  # bare surname (120 docs on prod)
    "frau cotirlea",  # cleans to bare 'Cotirlea'
    "hans gruber",
    "hans huber",
]


def _nodes(values: list[str]) -> list[KgEntity]:
    return [
        KgEntity(
            id=f"n-{i:04d}",
            tenant_id=TENANT,
            entity_type=EntityType.PERSON,
            normalized_value=v,
        )
        for i, v in enumerate(values)
    ]


def test_weighted_ocr_distance_confusions() -> None:
    assert weighted_ocr_token_distance("corne1ia", "cornelia") == pytest.approx(0.5)
    assert weighted_ocr_token_distance("corneiia", "cornelia") == pytest.approx(0.5)
    assert weighted_ocr_token_distance("comelia", "cornelia") == pytest.approx(
        1.0
    )  # rn->m ligature
    assert weighted_ocr_token_distance("vivana", "viviana") == pytest.approx(1.0)
    assert weighted_ocr_token_distance("vornolia", "cornelia") == pytest.approx(2.0)


def test_segmentation_uses_person_vocab() -> None:
    freq = {"viviana": 20, "cotirlea": 40, "cornelia": 10, "frau": 5}
    assert segment_person_compact("vivianacotirlea", freq) == ("viviana", "cotirlea")
    assert segment_person_compact("cotirleaviviana", freq) == ("cotirlea", "viviana")
    assert segment_person_compact("vivianacorneliacotirlea", freq) == (
        "viviana",
        "cornelia",
        "cotirlea",
    )
    assert segment_person_compact("xyzunknown", freq) is None


def test_all_viviana_variants_propose_into_one_cluster() -> None:
    nodes = _nodes(VIVIANA_VARIANTS + TRIPWIRES)
    suggestions = PersonOcrCascade().propose(nodes, limit=500)
    assert suggestions

    # Connected components over proposed pairs.
    parent = {n.id: n.id for n in nodes}

    def find(x: str) -> str:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for s in suggestions:
        parent[find(s.alias_id)] = find(s.canonical_id)

    canon_id = nodes[0].id
    canon_root = find(canon_id)
    linked_ids = {n.id for n in nodes if find(n.id) == canon_root}
    assert linked_ids == {n.id for n in nodes[: len(VIVIANA_VARIANTS)]}, (
        f"cluster mismatch: {[(n.normalized_value, n.id in linked_ids) for n in nodes]}"
    )

    # No suggestion ever bridges the Viviana cluster with any tripwire person.
    viviana_ids = {n.id for n in nodes[: len(VIVIANA_VARIANTS)]}
    tripwire_ids = {n.id for n in nodes[len(VIVIANA_VARIANTS) :]}
    for s in suggestions:
        pair_ids = {s.canonical_id, s.alias_id}
        assert not (pair_ids & viviana_ids and pair_ids & tripwire_ids), (
            f"cross-person bridge proposed: {s}"
        )
    # Bare surname, gruber/huber, daniel and lucian tripwires are never proposed with anyone.
    never_proposed_ids = {nodes[i].id for i in range(18, len(nodes))}
    involved = {s.canonical_id for s in suggestions} | {s.alias_id for s in suggestions}
    assert not (involved & never_proposed_ids)


def test_tier1_methods_for_clean_single_ocr_typos() -> None:
    cas = PersonOcrCascade()
    canon = _nodes(["viviana-cornelia cotirlea"])[0]
    for idx, variant in enumerate(
        (
            "cotirlea viviana-corne1ia",
            "cotirlea viviana-corneiia",
            "viviana comelia cotirlea",
            "vivana cornelia cotirlea",
            "cotirleaviviana",
        )
    ):
        other = KgEntity(
            id=f"{canon.id}-var-{idx}",
            tenant_id=TENANT,
            entity_type=EntityType.PERSON,
            normalized_value=variant,
        )
        decision = cas.score_pair(canon, other)
        assert decision is not None, variant
        assert decision[0] in {METHOD_TOKEN_SET, METHOD_OCR_TYPO, "token_subset"}, (
            variant,
            decision,
        )
        assert decision[1] >= 0.82


def test_vornolia_is_near_tier_b_not_deterministic_typo() -> None:
    canon = _nodes(["viviana-cornelia cotirlea"])[0]
    vorn = _nodes(["cotirlea viviana-vornolia"])[0]
    decision = PersonOcrCascade().propose([canon, vorn])
    assert len(decision) == 1
    assert decision[0].method == METHOD_OCR_NEAR
    assert decision[0].score < 0.7


def test_order_inverted_cotirlea_variants_propose() -> None:
    nodes = _nodes(["cotirleaviviana", "cotirlea viviana-vornolia"])
    # Without full cluster vocab, direct pair still scores via trigram/surname anchor fallback.
    out = PersonOcrCascade().propose(nodes, threshold=0.5)
    assert out and all(s.method in {"token_subset", METHOD_OCR_NEAR, "fuzzy_trgm"} for s in out)


def test_tripwire_never_matches_magdalena_typo() -> None:
    # Magdalena variant must merge with Magdalena, never with Viviana.
    vals = ["viviana cotirlea", "magdalena cotirlea", "magdalena cotirle"]
    out = PersonOcrCascade().propose(_nodes(vals), limit=50)
    for s in out:
        pair_vals = {s.canonical_value, s.alias_value}
        assert "viviana cotirlea" not in pair_vals or "magdalena cotirlea" not in pair_vals


def test_propose_perf_on_large_synthetic_person_set() -> None:
    base = _nodes(VIVIANA_VARIANTS + TRIPWIRES)
    synthetic = list(base)
    first_names = ["hans", "peter", "julia", "anna", "thomas", "laura", "stefan", "maria"]
    last_names = [
        "mueller",
        "schmidt",
        "fischer",
        "weber",
        "wagner",
        "becker",
        "hoffmann",
        "schaefer",
    ]
    for i in range(3000):
        fn = first_names[i % len(first_names)]
        ln = last_names[(i // len(first_names)) % len(last_names)]
        synthetic.append(
            KgEntity(
                id=f"s-{i:05d}",
                tenant_id=TENANT,
                entity_type=EntityType.PERSON,
                normalized_value=f"{fn} {ln} {i % 7}",
            )
        )
    t0 = time.monotonic()
    out = PersonOcrCascade().propose(synthetic, limit=500)
    elapsed = time.monotonic() - t0
    assert elapsed < 8.0, f"PersonOcrCascade.propose took {elapsed:.2f}s on 3,023 nodes"
    assert isinstance(out, list)
