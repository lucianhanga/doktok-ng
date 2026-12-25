from __future__ import annotations

import pytest
from doktok_core.knowledge_graph.person_name import clean_person_name, person_name_metadata


@pytest.mark.parametrize(
    "surface",
    [
        "frau viviana cotirlea",
        "Frau Viviana Cotirlea",
        "cotirlea, viviana mrs",
        "cotirlea,vivianamrs",
        "cotirlea/viviana mrs",
        "Mrs. Viviana Cotirlea",
        "Viviana Cotirlea",
    ],
)
def test_title_and_honorific_variants_share_key(surface: str) -> None:
    clean = clean_person_name(surface, surface)
    assert clean.is_joint is False
    assert clean.sort_key == "cotirlea viviana"
    assert clean.display_name == "Viviana Cotirlea"


def test_canonical_middle_name_display_format() -> None:
    clean = clean_person_name("cotirlea, viviana-cornelia", "Cotirlea, Viviana-Cornelia")
    assert clean.sort_key == "cornelia cotirlea viviana"
    assert clean.node_value == "Viviana Cornelia Cotirlea"
    assert clean.display_name == "Viviana (Cornelia) Cotirlea"
    assert clean.given_name == "Viviana-Cornelia"
    assert clean.family_name == "Cotirlea"


def test_hyphen_and_space_produce_same_sort_key() -> None:
    a = clean_person_name("viviana-cornelia cotirlea")
    b = clean_person_name("viviana cornelia cotirlea")
    assert a.sort_key == b.sort_key == "cornelia cotirlea viviana"
    assert a.display_name == b.display_name == "Viviana (Cornelia) Cotirlea"


def test_ocr_digit_kept_in_kag1_key_for_kag2_fuzzy() -> None:
    clean = clean_person_name("cotirlea viviana-corne1ia", "Cotirlea Viviana-Corne1ia")
    assert clean.sort_key == "corne1ia cotirlea viviana"


def test_glued_frau_concatenation_left_to_segmentation() -> None:
    clean = clean_person_name("frauvivianacotirlea")
    assert clean.is_joint is False
    assert clean.sort_key == "frauvivianacotirlea"


def test_particle_family_name() -> None:
    clean = clean_person_name("Johann Wolfgang von Goethe", "Johann Wolfgang von Goethe")
    assert clean.family_name == "von Goethe"
    assert clean.given_name == "Johann"
    assert clean.middle_names == ("Wolfgang",)
    assert clean.display_name == "Johann (Wolfgang) von Goethe"


def test_joint_blobs_flagged_and_skipped() -> None:
    for blob in (
        "lucian cosmin hanga und viviana cornelia cotirlea",
        "hanga u. cotirlea",
        "viviana cotirlea & magdalena cotirlea",
        "hanga und cotirlea",
    ):
        clean = clean_person_name(blob, blob)
        assert clean.is_joint is True
        assert clean.sort_key == ""


def test_bare_surname_kept_without_given() -> None:
    clean = clean_person_name("frau cotirlea", "Frau Cotirlea")
    assert clean.is_joint is False
    assert clean.words == ("Cotirlea",)
    assert clean.display_name == "Cotirlea"
    assert clean.family_name is None
    meta = person_name_metadata(clean)
    assert meta["display_name_auto"] is True
    assert "family_name" not in meta


def test_non_person_metadata_shape() -> None:
    clean = clean_person_name("Viviana Cornelia Cotirlea", "Viviana Cornelia Cotirlea")
    meta = person_name_metadata(clean)
    assert meta["given_name"] == "Viviana"
    assert meta["middle_names"] == ["Cornelia"]
    assert meta["family_name"] == "Cotirlea"


def test_empty_after_title_strip_has_fallback_key() -> None:
    clean = clean_person_name("frau", "Frau")
    assert clean.is_joint is False
    assert clean.words == ()
