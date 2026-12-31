"""OpenAI metadata extractor prompt and schema guidance (#1240 item 4)."""

from __future__ import annotations

from typing import Any

from doktok_provider_openai import metadata as mod


def test_openai_metadata_prompt_and_schema_forbid_birthdate(monkeypatch: Any) -> None:
    captured: dict[str, Any] = {}

    def fake_openai_chat(**kwargs: Any) -> str:
        captured.update(kwargs)
        return (
            '{"title":"Fuehrerschein","document_date":"2026-01-08",'
            '"document_location":"München","summary":"Karte"}'
        )

    monkeypatch.setattr(mod, "openai_chat", fake_openai_chat)
    ex = mod.OpenAiMetadataExtractor("test-model", "test-key")
    meta = ex.extract("3 Geburtsdatum 17.04.08; 4a Ausstellungsdatum 08.01.26")

    assert meta.document_date == "2026-01-08"
    system = str(captured["system"])
    assert "the date the document is ABOUT" not in system
    start = system.index("- document_date:")
    end = system.index("- document_location:", start)
    bullet = system[start:end].lower()
    for token in (
        "issue date",
        "4a",
        "ausstellungsdatum",
        "birthdate",
        "geboren am",
        "never",
        "'n/a'",
    ):
        assert token in bullet, (token, bullet)
    for preserved in ("SAME language", "- title:", "- summary:", "- document_location:"):
        assert preserved in system

    desc = captured["json_schema"]["properties"]["document_date"]["description"].lower()
    for token in ("issue date", "4a", "birthdate", "'n/a'"):
        assert token in desc, (token, desc)
