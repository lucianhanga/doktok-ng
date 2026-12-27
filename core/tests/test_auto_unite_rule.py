from doktok_core.knowledge_graph.resolver import (
    ResolutionCluster,
    cluster_group_docs,
    qualifies_for_auto_unite,
)


def _cl(
    canon_docs: int, alias_docs: tuple[int, ...], n_aliases: int | None = None
) -> ResolutionCluster:
    aliases = tuple(f"a{i}" for i in range(n_aliases if n_aliases is not None else len(alias_docs)))
    labels = tuple(f"A{i}" for i in range(len(aliases)))
    return ResolutionCluster(
        canonical_id="canon",
        canonical_label="Canon",
        canonical_value="canon",
        alias_ids=aliases,
        alias_labels=labels,
        methods=("token_set",),
        tier="tier_a",
        canonical_docs=canon_docs,
        alias_docs=alias_docs,
    )


def test_docs_threshold_is_strictly_greater_than_5() -> None:
    # Total 5 docs with 80% on survivor: NOT eligible (needs > 5).
    c5 = _cl(4, (1,))
    assert cluster_group_docs(c5) == 5
    assert qualifies_for_auto_unite(c5) is False
    # Total 6 docs with > 75% on survivor: eligible.
    c6 = _cl(5, (1,))
    assert cluster_group_docs(c6) == 6
    assert qualifies_for_auto_unite(c6) is True


def test_share_threshold_is_strictly_greater_than_75_percent() -> None:
    # Exactly 0.75 (6 of 8) is NOT eligible; above 0.75 is eligible.
    eq = _cl(6, (2,))
    assert eq.canonical_docs / cluster_group_docs(eq) == 0.75
    assert qualifies_for_auto_unite(eq) is False
    above = _cl(7, (1,))
    assert qualifies_for_auto_unite(above) is True


def test_zero_docs_and_empty_aliases_never_auto_unite() -> None:
    assert qualifies_for_auto_unite(_cl(0, (0,))) is False
    assert qualifies_for_auto_unite(_cl(10, (), n_aliases=0)) is False


def test_custom_thresholds_respected() -> None:
    c = _cl(3, (1,))
    assert qualifies_for_auto_unite(c, min_docs_exclusive=3, min_share_exclusive=0.5) is True
    assert qualifies_for_auto_unite(c, min_docs_exclusive=4, min_share_exclusive=0.5) is False
