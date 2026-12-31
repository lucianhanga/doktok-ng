"""Cross-provider metadata prompt parity and non-forced version guard (#1240)."""

from __future__ import annotations

from doktok_core.features.processors import DocMetadataFeature
from doktok_provider_ollama import metadata as ollama_meta
from doktok_provider_openai import metadata as openai_meta


def _date_bullet(system: str) -> str:
    start = system.index("- document_date:")
    end = system.index("- document_location:", start)
    return system[start:end]


def test_both_metadata_providers_share_issue_date_rule_and_unchanged_version() -> None:
    assert _date_bullet(ollama_meta._SYSTEM) == _date_bullet(openai_meta._SYSTEM)
    assert (
        ollama_meta._SCHEMA["properties"]["document_date"]["description"]
        == openai_meta._SCHEMA["properties"]["document_date"]["description"]
    )
    assert "the date the document is ABOUT" not in ollama_meta._SYSTEM
    assert "the date the document is ABOUT" not in openai_meta._SYSTEM
    assert DocMetadataFeature.version == 2
