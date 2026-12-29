from __future__ import annotations

from typing import Any

from doktok_contracts.schemas import AiPurposeSettings, AiSettings, TenantAiSettings
from doktok_core.config import Settings
from doktok_core.settings.effective import effective_ai_settings


class _MemRepo:
    def __init__(
        self, stored: dict[str, Any] | None, override: TenantAiSettings | None = None
    ) -> None:
        self._stored = stored
        self._override = override

    def has_ai_settings(self) -> bool:
        return self._stored is not None

    def get_ai_settings(self) -> AiSettings:
        return AiSettings.model_validate(self._stored)

    def get_tenant_ai_settings(self, _tid: str) -> TenantAiSettings | None:
        return self._override


def _env() -> Settings:
    return Settings(env="test", _env_file=None)  # type: ignore[call-arg]


def test_quick_inherits_rag_when_not_stored_and_keg_is_local_relations() -> None:
    stored = {
        "rag": {"provider": "openai", "model": "gpt-6-luna", "num_ctx": 128000, "reasoning": "off"},
        "keg": {"provider": "openai", "model": "gpt-6-luna", "num_ctx": 128000, "reasoning": "off"},
    }
    ai = effective_ai_settings(_MemRepo(stored), "dev", _env())  # type: ignore[arg-type]
    assert ai.quick.model == "gpt-6-luna" and ai.quick.provider == "openai"
    assert ai.keg.model == "gpt-6-luna"


def test_explicit_quick_wins_over_rag_and_keg_independent() -> None:
    stored = {
        "rag": {"provider": "openai", "model": "gpt-6-luna", "num_ctx": 128000, "reasoning": "off"},
        "quick": {
            "provider": "openai",
            "model": "gpt-5-mini",
            "num_ctx": 128000,
            "reasoning": "low",
        },
        "keg": {
            "provider": "gliner-relex",
            "model": "knowledgator/gliner-relex-large-v1.0",
            "num_ctx": 8192,
        },
    }
    ai = effective_ai_settings(_MemRepo(stored), "dev", _env())  # type: ignore[arg-type]
    assert ai.quick.model == "gpt-5-mini"
    assert ai.keg.provider == "gliner-relex"


def test_tenant_quick_override_independent_of_keg() -> None:
    q = AiPurposeSettings(provider="openai", model="gpt-6-luna", num_ctx=128000, reasoning="off")
    override = TenantAiSettings(quick=q)
    ai = effective_ai_settings(_MemRepo({}, override), "dev", _env())  # type: ignore[arg-type]
    assert ai.quick.model == "gpt-6-luna"
