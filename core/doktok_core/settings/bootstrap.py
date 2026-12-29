"""Headless bootstrap of the AI provider split (APP-2).

A fresh deployment (e.g. the hybrid N95 setup, ADR-0020) needs the pipeline/RAG provider selection
in ``app_settings`` without anyone opening the Settings UI. When ``DOKTOK_PIPELINE_PROVIDER`` /
``DOKTOK_RAG_PROVIDER`` are set and no AI settings have been saved yet, seed them on startup.

Seed-if-absent: it never overwrites settings an operator has already saved (``has_ai_settings``), so
it is safe to call on every start. The OpenAI key itself is resolved separately (APP-7).
"""

from __future__ import annotations

import logging

from doktok_contracts.ports import AppSettingsRepository
from doktok_contracts.schemas import AiPurposeSettings, AiSettings

from doktok_core.config import Settings
from doktok_core.settings.catalog import MODEL_CATALOG

logger = logging.getLogger("doktok.settings.bootstrap")


def _resolve_purpose(
    purpose: str, provider: str, model: str, default: AiPurposeSettings
) -> AiPurposeSettings:
    """Build the purpose settings from env, filling model/context from the catalog when omitted."""
    options = getattr(MODEL_CATALOG, purpose)
    candidates = [o for o in options if o.provider == provider]
    match = (
        next((o for o in candidates if o.model == model), None)
        if model
        else (candidates[0] if candidates else None)
    )
    chosen_model = model or (match.model if match else default.model)
    num_ctx = match.contexts[0] if (match and match.contexts) else default.num_ctx
    return AiPurposeSettings(
        provider=provider, model=chosen_model, num_ctx=num_ctx, reasoning=default.reasoning
    )


def env_default_ai_settings(settings: Settings) -> AiSettings:
    """The AI settings a fresh install with this environment would start from (#696): the schema
    defaults with any env-requested purpose providers (DOKTOK_PIPELINE_PROVIDER /
    DOKTOK_RAG_PROVIDER / DOKTOK_NER_PROVIDER) resolved - the same values seed_ai_settings writes
    on first boot. Served as the \"original system values\" in the Model stack defaults card."""
    defaults = AiSettings()
    pipeline = (
        _resolve_purpose(
            "pipeline", settings.pipeline_provider, settings.pipeline_model, defaults.pipeline
        )
        if settings.pipeline_provider
        else defaults.pipeline
    )
    rag = (
        _resolve_purpose("rag", settings.rag_provider, settings.rag_model, defaults.rag)
        if settings.rag_provider
        else defaults.rag
    )
    ner = (
        _resolve_purpose("ner", settings.ner_provider, settings.ner_model, defaults.ner)
        if settings.ner_provider
        else defaults.ner
    )
    return defaults.model_copy(update={"pipeline": pipeline, "rag": rag, "ner": ner, "quick": rag})


def seed_ai_settings(repo: AppSettingsRepository, settings: Settings) -> bool:
    """Seed the AI provider split from env if none is saved yet. Returns True if it wrote."""
    if not (settings.pipeline_provider or settings.rag_provider or settings.ner_provider):
        return False
    if repo.has_ai_settings():
        return False

    seeded = env_default_ai_settings(settings)
    # F-42 (#654): under no-egress the env seed must not store a config the PUT boundary would
    # reject - the saved settings stay honest (the runtime sinks remain the fail-closed backstop).
    if settings.no_egress:
        from doktok_core.security.egress import purpose_requires_egress

        requested = [
            purpose
            for purpose, configured in (
                (seeded.pipeline, settings.pipeline_provider),
                (seeded.rag, settings.rag_provider),
                (seeded.ner, settings.ner_provider),
            )
            if configured
        ]
        if any(
            purpose_requires_egress(
                purpose.provider,
                purpose.ollama_base_url,
                default_url=settings.ollama_base_url,
            )
            for purpose in requested
        ):
            logger.warning(
                "DOKTOK_NO_EGRESS is on: skipping the env AI-settings seed (a seeded purpose "
                "would egress); keeping the local defaults"
            )
            return False
    repo.set_ai_settings(seeded)
    logger.info(
        "seeded AI settings from env: pipeline=%s/%s rag=%s/%s ner=%s/%s",
        seeded.pipeline.provider,
        seeded.pipeline.model,
        seeded.rag.provider,
        seeded.rag.model,
        seeded.ner.provider,
        seeded.ner.model,
    )
    return True
