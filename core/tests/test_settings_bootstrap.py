"""Headless AI-settings bootstrap (APP-2): seed-if-absent from env."""

from __future__ import annotations

from doktok_contracts.schemas import AiSettings
from doktok_core.config import Settings
from doktok_core.settings.bootstrap import seed_ai_settings
from doktok_core.settings.inmemory import InMemoryAppSettingsRepository


def _settings(
    *,
    pipeline_provider: str = "",
    pipeline_model: str = "",
    rag_provider: str = "",
    rag_model: str = "",
    ner_provider: str = "",
    ner_model: str = "",
    no_egress: bool = False,
) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        no_egress=no_egress,
        pipeline_provider=pipeline_provider,
        pipeline_model=pipeline_model,
        rag_provider=rag_provider,
        rag_model=rag_model,
        ner_provider=ner_provider,
        ner_model=ner_model,
    )


def test_seeds_hybrid_split_on_fresh_repo() -> None:
    repo = InMemoryAppSettingsRepository()
    settings = _settings(
        pipeline_provider="openai",
        pipeline_model="test-openai-model",
        rag_provider="openai",
        rag_model="test-openai-model",
    )

    assert seed_ai_settings(repo, settings) is True
    ai = repo.get_ai_settings()
    assert ai.pipeline.provider == "openai" and ai.pipeline.model == "test-openai-model"
    assert ai.rag.provider == "openai" and ai.rag.model == "test-openai-model"


def test_model_defaults_from_catalog_when_omitted() -> None:
    repo = InMemoryAppSettingsRepository()
    # Provider only -> the catalog's first option for that provider supplies model + context.
    assert seed_ai_settings(repo, _settings(rag_provider="openai")) is True
    rag = repo.get_ai_settings().rag
    assert rag.provider == "openai" and rag.model and rag.num_ctx > 0


def test_noop_when_already_saved() -> None:
    repo = InMemoryAppSettingsRepository()
    repo.set_ai_settings(repo.get_ai_settings())  # operator already saved (defaults here)

    assert seed_ai_settings(repo, _settings(pipeline_provider="openai")) is False
    assert repo.get_ai_settings().pipeline.provider == "ollama"  # not overwritten


def test_noop_when_no_env_requested() -> None:
    repo = InMemoryAppSettingsRepository()
    assert seed_ai_settings(repo, _settings()) is False
    assert repo.has_ai_settings() is False


def test_seed_skipped_under_no_egress_when_a_purpose_would_egress() -> None:
    # F-42 (#654): the env seed must not store a config the PUT boundary would reject - the saved
    # settings stay honest (the runtime sinks remain the fail-closed backstop).
    repo = InMemoryAppSettingsRepository()
    assert seed_ai_settings(repo, _settings(pipeline_provider="openai", no_egress=True)) is False
    assert repo.has_ai_settings() is False


def test_seed_still_applies_under_no_egress_for_local_providers() -> None:
    repo = InMemoryAppSettingsRepository()
    assert seed_ai_settings(repo, _settings(pipeline_provider="ollama", no_egress=True)) is True
    assert repo.get_ai_settings().pipeline.provider == "ollama"


# ---------------------------------------------------------------------------
# #696: the "original system values" the Model stack defaults card shows
# ---------------------------------------------------------------------------


def test_env_default_ai_settings_without_env_is_the_schema_defaults() -> None:
    from doktok_core.settings.bootstrap import env_default_ai_settings

    assert env_default_ai_settings(_settings()) == AiSettings()


def test_env_default_ai_settings_reflects_env_providers() -> None:
    from doktok_core.settings.bootstrap import env_default_ai_settings

    defaults = env_default_ai_settings(_settings(pipeline_provider="openai", rag_provider="openai"))
    assert defaults.pipeline.provider == "openai"
    assert defaults.rag.provider == "openai"
    # Untouched purposes keep the schema defaults.
    assert defaults.ner == AiSettings().ner


def test_ner_env_override_seeds_luna_without_changing_pipeline_or_rag() -> None:
    from doktok_core.settings.bootstrap import env_default_ai_settings

    repo = InMemoryAppSettingsRepository()
    settings = _settings(ner_provider="openai", ner_model="gpt-6-luna")

    assert seed_ai_settings(repo, settings) is True
    ai = repo.get_ai_settings()
    assert ai.ner.provider == "openai" and ai.ner.model == "gpt-6-luna"
    assert ai.pipeline == AiSettings().pipeline
    assert ai.rag == AiSettings().rag
    assert env_default_ai_settings(settings).ner.model == "gpt-6-luna"
    assert AiSettings().ner.model == "gpt-6-luna"


def test_ner_openai_seed_is_skipped_under_no_egress() -> None:
    repo = InMemoryAppSettingsRepository()
    settings = _settings(ner_provider="openai", ner_model="gpt-6-luna", no_egress=True)

    assert seed_ai_settings(repo, settings) is False
    assert repo.has_ai_settings() is False
