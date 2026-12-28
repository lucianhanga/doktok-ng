from __future__ import annotations

from doktok_contracts.schemas import EntityType, FamilyFocusPerson, KgEntity, KgSurnameGroup
from doktok_core.knowledge_graph.family_focus import (
    apply_focus_filter,
    focus_matches_entity,
    name_matches_focus,
)


def _person(pid: str, name: str, surname: str, display: str | None = None) -> KgEntity:
    return KgEntity(
        id=pid,
        tenant_id="t1",
        entity_type=EntityType.PERSON,
        normalized_value=name,
        display_name=display,
        metadata={"family_name": surname},
    )


def test_name_matches_exact_diacritics_and_titles() -> None:
    assert name_matches_focus("Lucian Hanga", ["Lucian Hanga"])
    assert name_matches_focus("Führer Cotîrlea", ["Fuhrer Cotirlea"])
    assert name_matches_focus("dr. med. Viviana Cotirlea", ["Cotirlea, Viviana"])
    assert not name_matches_focus("", ["Viviana Cotirlea"])


def test_name_matches_partial_names_and_initials() -> None:
    # Partial names from the list: surname only or given+surname subset of fuller name.
    assert name_matches_focus("Cotirlea", ["Viviana Cotirlea"])
    assert name_matches_focus("Lucian Hanga", ["Lucian Cosmin Hanga"])
    assert name_matches_focus("Viviana Cotirlea", ["Viviana Cotirlea Hanga"])
    # Initial + surname ("K Aigner" vs "Kirsten Aigner").
    assert name_matches_focus("K Aigner", ["Kirsten Aigner"])
    assert name_matches_focus("L. Hanga", ["Lucian Cosmin Hanga"])


def test_name_matches_misspellings_not_unrelated() -> None:
    # OCR/typo variants ("Cortirlea" extra r, "Cotirela" transposed/missing l).
    assert name_matches_focus("Viviana Cotirlea", ["Viviana Cortirlea"])
    assert name_matches_focus("Viviana Cotirlea", ["Viviane Cotirela"])
    assert name_matches_focus("Kirsten Aigner", ["Kirstin Aigner"])
    assert not name_matches_focus("Viviana Cotirlea", ["Kirsten Aigner"])
    assert not name_matches_focus("Ion Pop", ["Ana Popescu"])


def test_focus_matches_entity_by_linked_canonical_id_across_renames() -> None:
    ent = _person("surv1", "kirsten aigner", "Aigner", display="Kirsten Aigner")
    entry = FamilyFocusPerson(id="f1", label="Old Spelling Zzz", entity_id="merged-away-id")
    assert focus_matches_entity(entry, ent, resolved_ids=["surv1"])
    assert not focus_matches_entity(entry, ent, resolved_ids=["someone-else"])


def test_apply_focus_filter_keeps_only_pairs_touching_focus_and_undecided() -> None:
    viv = _person("p1", "Viviana Cotirlea", "Cotirlea")
    ioan = _person("p2", "Ioan Cotirlea", "Cotirlea")
    vlad = _person("p3", "Vlad Cotirlea", "Cotirlea")
    g = KgSurnameGroup(
        family_name="Cotirlea",
        members=[viv, ioan, vlad],
        hidden_pairs=[["p1", "p3"]],  # already dismissed pair stays hidden
    )
    focus = [FamilyFocusPerson(id="f1", label="Viviana")]

    filtered = apply_focus_filter([g], focus)
    assert len(filtered) == 1
    assert filtered[0].focus_pairs == [["p1", "p2"]]

    # Non-matching focus person yields empty result (group omitted).
    other = apply_focus_filter([g], [FamilyFocusPerson(id="f2", label="Merkel")])
    assert other == []

    # Empty focus leaves groups untouched (focus_pairs is None).
    unfiltered = apply_focus_filter([g], [])
    assert len(unfiltered) == 1 and unfiltered[0].focus_pairs is None
