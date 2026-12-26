"""Answer-in-question-language resolution and localized refusals (#1003)."""

from __future__ import annotations

from doktok_contracts.schemas import QueryFilters, SearchHit
from doktok_core.chat.language import (
    DEFAULT_REFUSAL,
    REFUSAL_BY_LANG,
    is_refusal_text,
    normalize_lang_code,
    resolve_answer_language,
)
from doktok_core.chat.pipeline_common import REFUSAL, build_answer_prompt
from doktok_core.chat.quick import run_quick_stream


class _Model:
    def __init__(self, out: str) -> None:
        self.out = out
        self.prompts: list[str] = []

    def complete(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.out


class _Retr:
    def __init__(self, hits: list[SearchHit]) -> None:
        self.hits = hits

    def search(
        self, tenant_id: str, query: str, limit: int = 10, *, filters: QueryFilters | None = None
    ) -> list[SearchHit]:
        return list(self.hits)


def _hit() -> SearchHit:
    return SearchHit(
        document_id="d1",
        chunk_id="c1",
        snippet="Einbürgerung 12. Mai 2020",
        text="Einbürgerung erfolgte am 12. Mai 2020.",
        score=0.9,
        original_filename="pass.pdf",
    )


def test_default_refusal_matches_pipeline_constant() -> None:
    assert DEFAULT_REFUSAL == REFUSAL


def test_normalize_and_resolve() -> None:
    assert normalize_lang_code("de-DE") == "de"
    assert normalize_lang_code("RO-ro") == "ro"
    assert normalize_lang_code("fr-FR") is None
    # Explicit BCP-47 hint wins over question text
    assert resolve_answer_language("Wann wurde sie eingebürgert?", "ro-RO") == "ro"
    # No hint -> None (legacy prompt unchanged)
    assert resolve_answer_language("Wann?", None) is None
    # Empty hint string falls back to text detection / en
    assert resolve_answer_language("Wann wurde Viviana in Deutschland eingebürgert?", "") in (
        "de",
        "en",
    )


def test_localized_refusals_detected_for_all_languages() -> None:
    for code in ("de", "en", "ro"):
        assert is_refusal_text(REFUSAL_BY_LANG[code], code)
        assert is_refusal_text(f'"{REFUSAL_BY_LANG[code]}"', "en")
    assert not is_refusal_text("Sie wurde am 12. Mai 2020 eingebürgert [1].", "de")


def test_build_answer_prompt_unchanged_without_language_and_localized_with_it() -> None:
    p_default = build_answer_prompt("Q?", [_hit()], ())
    assert "respond entirely in German" not in p_default
    assert DEFAULT_REFUSAL in p_default

    p_ro = build_answer_prompt("Q?", [_hit()], (), answer_language="ro")
    assert "respond entirely in Romanian" in p_ro
    assert REFUSAL_BY_LANG["ro"] in p_ro
    assert "even when document excerpts or graph relations are in another language" in p_ro


def test_quick_stream_emits_localized_answer_and_handles_localized_refusal() -> None:
    # Case 1: localized answer marked grounded
    m = _Model("Sie wurde am 12. Mai 2020 eingebürgert [1].")
    evs = list(
        run_quick_stream(
            "t1",
            "Wann wurde sie eingebürgert?",
            understand_model=_Model("{}"),
            answer_model=m,
            retriever=_Retr([_hit()]),
            answer_language="de",
            reasoning=False,
        )
    )
    done = [e for e in evs if e.type == "done"][-1]
    assert done.grounded is True
    assert "respond entirely in German" in m.prompts[-1]

    # Case 2: model answers with the localized refusal -> done(grounded=False), empty sources
    m_ref = _Model(REFUSAL_BY_LANG["ro"])
    evs2 = list(
        run_quick_stream(
            "t1",
            "Când a fost naturalizată?",
            understand_model=_Model("{}"),
            answer_model=m_ref,
            retriever=_Retr([_hit()]),
            answer_language="ro",
            reasoning=False,
        )
    )
    assert [e for e in evs2 if e.type == "done"][-1].grounded is False
    assert [e for e in evs2 if e.type == "sources"][-1].citations == []
