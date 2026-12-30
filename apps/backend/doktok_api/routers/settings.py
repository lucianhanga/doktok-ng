"""System settings (the Settings tab). Global config; token-protected.

These are single-user system settings (not tenant-scoped) - any authenticated caller reads/writes
them. Changes are persisted and take effect on the next worker/backend restart. The OpenAI key is
write-only: it is never returned, only set/cleared, and GET reports only whether one is configured.
"""

from __future__ import annotations

import contextlib
import hmac
import ipaddress
import logging
import os
import shutil
import socket
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlparse

from doktok_contracts.ports import (
    AppSettingsRepository,
    AuditLogRepository,
    ChatModelProvider,
    RagAnswerer,
)
from doktok_contracts.schemas import (
    OCR_ENGINES,
    AiSettings,
    AiSettingsResponse,
    AiSettingsUpdate,
    AuditEventType,
    AzureRestorePoint,
    BackupEvent,
    BackupExportInfo,
    BackupLegStatus,
    DrillRequestBody,
    DrillTriggerResponse,
    DrpBackupRequest,
    DrpBackupTriggerResponse,
    DrpConfig,
    DrpHistoryResponse,
    DrpSimpleResponse,
    DrpStatus,
    DrpStatusResponse,
    EgressBlockReason,
    LocalRestorePoint,
    ModelCatalog,
    OcrRecommendation,
    OcrSettings,
    OcrSettingsResponse,
    OllamaStatus,
    OllamaTestRequest,
    OllamaTestResult,
    OllamaWarmupRequest,
    OllamaWarmupResult,
    OpenAiTestRequest,
    OpenAiTestResult,
    PurposeEgressStatus,
    RecoveryApplyRequest,
    RecoveryPreviewRequest,
    RecoveryPreviewResponse,
    RestoreApplyRequest,
    RestorePointsResponse,
    RestorePreview,
    RestoreResult,
    RestoreStatus,
    TenantAiSettings,
    TenantAiSettingsUpdate,
    TenantContext,
)
from doktok_core.audit.logger import actor_identity, record_activity
from doktok_core.backup.export import ExportPaths
from doktok_core.backup.fingerprint import secrets_key_fingerprint
from doktok_core.security.egress import (
    effective_no_egress,
    is_loopback_url,
    purpose_requires_egress,
)
from doktok_core.settings.bootstrap import env_default_ai_settings
from doktok_core.settings.catalog import MODEL_CATALOG
from doktok_core.settings.effective import (
    effective_ai_settings,
    effective_openai_api_key,
    effective_tenant_no_egress,
)
from doktok_core.settings.ocr_recommend import recommend_ocr
from doktok_core.settings.runtime import local_ollama_needed
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from pydantic import Field as PydField

from doktok_api import drp_support
from doktok_api.dependencies import (
    AdminUser,
    DrpOperator,
    PlatformAdmin,
    Tenant,
    get_app_settings_repository,
    get_audit_repository,
)

logger = logging.getLogger("doktok.settings")

router = APIRouter(prefix="/api/v1/settings", tags=["settings"])

Repo = Annotated[AppSettingsRepository, Depends(get_app_settings_repository)]
Audit = Annotated[AuditLogRepository, Depends(get_audit_repository)]


def _purpose_status(
    provider: str,
    ollama_base_url: str | None,
    *,
    no_egress: bool,
    default_url: str,
    key_set: bool,
) -> PurposeEgressStatus:
    """Resolve one purpose's runtime egress status against the active posture (used by GET and the
    egress_active indicator). Policy blocks (egress refused) are distinct from a missing key."""
    requires = purpose_requires_egress(provider, ollama_base_url, default_url=default_url)
    if no_egress and requires:
        reason = (
            EgressBlockReason.OPENAI_SELECTED
            if provider == "openai"
            else EgressBlockReason.REMOTE_OLLAMA_URL
        )
        return PurposeEgressStatus(requires_egress=True, usable=False, blocked_reason=reason)
    if provider == "openai" and not key_set:
        return PurposeEgressStatus(
            requires_egress=True, usable=False, blocked_reason=EgressBlockReason.OPENAI_KEY_MISSING
        )
    return PurposeEgressStatus(requires_egress=requires, usable=True)


def _purpose_statuses(
    ai: AiSettings, *, no_egress: bool, default_url: str, key_set: bool
) -> dict[str, PurposeEgressStatus]:
    def status(provider: str, url: str | None) -> PurposeEgressStatus:
        return _purpose_status(
            provider, url, no_egress=no_egress, default_url=default_url, key_set=key_set
        )

    return {
        "pipeline": status(ai.pipeline.provider, ai.pipeline.ollama_base_url),
        "ner": status(ai.ner.provider, ai.ner.ollama_base_url),
        "keg": status(ai.keg.provider, ai.keg.ollama_base_url),
        "quick": status(ai.quick.provider, ai.quick.ollama_base_url),
        "rerank": status(ai.rerank.provider, ai.rerank.ollama_base_url),
        "rag": status(ai.rag.provider, ai.rag.ollama_base_url),
        # Embedding has no provider switch - only the URL vector can egress.
        "embedding": status("ollama", ai.embedding.ollama_base_url),
    }


def _egress_violations(
    ai: AiSettings, *, no_egress: bool, default_url: str
) -> list[dict[str, str]]:
    """Per-field violations when a config would egress under no-egress (drives the PUT 422)."""
    if not no_egress:
        return []
    purposes = (
        ("pipeline", ai.pipeline.provider, ai.pipeline.ollama_base_url),
        ("ner", ai.ner.provider, ai.ner.ollama_base_url),
        ("keg", ai.keg.provider, ai.keg.ollama_base_url),
        ("quick", ai.quick.provider, ai.quick.ollama_base_url),
        ("rerank", ai.rerank.provider, ai.rerank.ollama_base_url),
        ("rag", ai.rag.provider, ai.rag.ollama_base_url),
        ("embedding", "ollama", ai.embedding.ollama_base_url),
    )
    violations: list[dict[str, str]] = []
    for purpose, provider, url in purposes:
        if purpose_requires_egress(provider, url, default_url=default_url):
            if provider == "openai":
                violations.append(
                    {
                        "purpose": purpose,
                        "reason": EgressBlockReason.OPENAI_SELECTED.value,
                        "value": provider,
                    }
                )
            else:
                violations.append(
                    {
                        "purpose": purpose,
                        "reason": EgressBlockReason.REMOTE_OLLAMA_URL.value,
                        "value": url or default_url,
                    }
                )
    return violations


def _resolve_no_egress(repo: AppSettingsRepository, settings: Any) -> tuple[bool, bool]:
    """The effective no-egress posture + whether the host has hard-locked it (toggle disabled)."""
    locked = bool(settings.no_egress_lock)
    no_egress = effective_no_egress(
        repo.get_no_egress(), env_default=settings.no_egress, lock=locked
    )
    return no_egress, locked


def _refuse_egress_probe(
    repo: AppSettingsRepository, settings: Any, tenant_id: str, *, remote: bool
) -> None:
    """Egress gate for the AI test/probe endpoints (#622, F-07). Probing api.openai.com - or a
    remote Ollama URL - opens a connection OFF this host; under the TENANT's no-egress posture
    (epic #708) that violates the deployment's guarantee, and it made these endpoints a blind
    SSRF into the host's network (connect/timeout/status oracle plus a reflected error-body
    snippet). Refused with 422, the same contract the PUT /ai boundary uses."""
    if remote and effective_tenant_no_egress(repo, tenant_id, settings):
        raise HTTPException(
            status_code=422,
            detail="egress is not permitted by the no-egress policy (probe targets must be local)",
        )


def _response(
    repo: AppSettingsRepository, tenant: TenantContext, request: Request
) -> AiSettingsResponse:
    """The tenant-effective AI settings response (epic #708, T3): the caller's tenant's resolved
    stack (override -> console global -> env), the env defaults block, the tenant's own override,
    and the tenant's egress posture."""
    settings = request.app.state.settings
    ai = effective_ai_settings(repo, tenant.tenant_id, settings)
    no_egress = effective_tenant_no_egress(repo, tenant.tenant_id, settings)
    locked = bool(settings.no_egress_lock)
    # The "key missing" status is tenant-aware (#719): the tenant's own key counts first.
    key_set = bool(effective_openai_api_key(repo, tenant.tenant_id, settings))
    status = _purpose_statuses(
        ai, no_egress=no_egress, default_url=settings.ollama_base_url, key_set=key_set
    )
    env_defaults = env_default_ai_settings(settings)
    # The tenant's default layer (#721): console-global saved settings over env, WITHOUT the
    # tenant's override - the per-purpose "Use default" target. Keep legacy rows saved before the
    # explicit `quick` field in sync with effective_ai_settings (quick inherits rag when unset).
    global_saved = repo.get_ai_settings() if repo.has_ai_settings() else None
    tenant_defaults = global_saved or env_defaults
    if global_saved is not None and "quick" not in global_saved.model_fields_set:
        tenant_defaults = tenant_defaults.model_copy(update={"quick": tenant_defaults.rag})
    return AiSettingsResponse(
        **ai.model_dump(),
        openai_api_key_set=bool(repo.get_openai_api_key()),
        tenant_openai_api_key_set=bool(repo.get_tenant_openai_api_key(tenant.tenant_id)),
        embedding_model=settings.embedding_model,
        embedding_num_ctx=settings.embedding_num_ctx,
        ollama_base_url_default=settings.ollama_base_url,
        no_egress=no_egress,
        no_egress_locked=locked,
        purpose_status=status,
        # The "original system values" for the Model stack defaults card (#696).
        defaults=env_defaults,
        tenant_defaults=tenant_defaults,
        # The tenant's own override layer (None when nothing is overridden).
        override=repo.get_tenant_ai_settings(tenant.tenant_id),
        egress_active=any(s.requires_egress and s.usable for s in status.values()),
    )


def _ollama_url_has_forbidden_host(value: str) -> bool:
    """True when the host is (or resolves to) a link-local/metadata or unspecified IP (#1213).

    Unresolvable hostnames are left to the HTTP client to report (so docker compose service names
    not resolvable from this process are still valid settings values)."""
    host = urlparse(value).hostname
    if not host:
        return True
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (OSError, ValueError):
        try:
            ips = [ipaddress.ip_address(host)]
        except ValueError:
            return False
    else:
        ips = []
        for info in infos:
            try:
                ips.append(ipaddress.ip_address(info[4][0]))
            except ValueError:
                continue
    for ip in ips:
        candidate = getattr(ip, "ipv4_mapped", None) or ip
        if candidate.is_link_local or candidate.is_unspecified:
            return True
    return False


def _validate_ollama_url(value: str | None, field: str) -> None:
    """Per-purpose Ollama URL overrides must be a well-formed http(s) URL (M13 #369) and must not
    target link-local/cloud-metadata or unspecified addresses (#1213). Empty/None is fine (it
    means "inherit the default")."""
    if not value:
        return
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(
            status_code=422, detail=f"{field} must be an http(s) URL, got {value!r}"
        )
    if _ollama_url_has_forbidden_host(value):
        raise HTTPException(
            status_code=422,
            detail=f"{field} host must not be link-local/metadata or unspecified",
        )


@router.get("/ai/catalog", response_model=ModelCatalog)
def ai_model_catalog(request: Request, tenant: Tenant, repo: Repo) -> ModelCatalog:
    """The selectable models per AI purpose + the reasoning-density levels, plus the active
    no-egress posture so the UI can disable/badge the egress-requiring options."""
    _ = tenant  # auth-gated; the catalog is the same for everyone
    no_egress, _locked = _resolve_no_egress(repo, request.app.state.settings)
    return MODEL_CATALOG.model_copy(update={"no_egress": no_egress})


@router.get("/ai", response_model=AiSettingsResponse)
def get_ai_settings(request: Request, tenant: Tenant, repo: Repo) -> AiSettingsResponse:
    """The caller's tenant-effective AI model selection + env defaults + the tenant's own
    override (epic #708). The OpenAI key is never returned, only whether it is set."""
    return _response(repo, tenant, request)


@router.get("/ollama-status", response_model=OllamaStatus)
def ollama_status(request: Request, tenant: Tenant, repo: Repo) -> OllamaStatus:
    """Whether the in-stack Ollama container is needed (M16 #374). A host timer reads this to stop
    the container when every Ollama consumer is offloaded, and start it again when one is local."""
    _ = tenant
    settings = request.app.state.settings
    ai = repo.get_ai_settings()
    return OllamaStatus(
        local_ollama_needed=local_ollama_needed(
            ai, default_url=settings.ollama_base_url, ocr_engine=settings.ocr_engine
        ),
        embedding_url=ai.embedding.ollama_base_url or settings.ollama_base_url,
    )


@router.put("/ai", response_model=AiSettingsResponse)
def put_ai_settings(
    update: AiSettingsUpdate, request: Request, tenant: PlatformAdmin, repo: Repo, audit: Audit
) -> AiSettingsResponse:
    """Persist the AI model selection and apply it immediately for the RAG/chat path.

    The backend caches the chat model + answerer in the registry; dropping those bindings makes the
    next chat request rebuild them with the new selection - no backend restart. (Worker-side
    pipeline extraction still picks up the new model on its next reconcile/restart.)
    """
    _validate_ollama_url(update.pipeline.ollama_base_url, "pipeline.ollama_base_url")
    _validate_ollama_url(update.ner.ollama_base_url, "ner.ollama_base_url")
    _validate_ollama_url(update.keg.ollama_base_url, "keg.ollama_base_url")
    _validate_ollama_url(update.quick.ollama_base_url, "quick.ollama_base_url")
    _validate_ollama_url(update.rerank.ollama_base_url, "rerank.ollama_base_url")
    _validate_ollama_url(update.rag.ollama_base_url, "rag.ollama_base_url")
    _validate_ollama_url(update.embedding.ollama_base_url, "embedding.ollama_base_url")
    settings = request.app.state.settings
    prior_no_egress, locked = _resolve_no_egress(repo, settings)
    # The in-app no-egress toggle: None leaves it unchanged. A host lock forbids turning it off.
    if update.no_egress is False and locked:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "no_egress_locked",
                "message": (
                    "No-egress is enforced by the host (DOKTOK_NO_EGRESS_LOCK) and cannot be "
                    "turned off here."
                ),
            },
        )
    new_no_egress = prior_no_egress if (update.no_egress is None or locked) else update.no_egress
    if "quick" in update.model_fields_set:
        quick_cfg = update.quick
    elif repo.has_ai_settings():
        quick_cfg = repo.get_ai_settings().quick
    else:
        quick_cfg = effective_ai_settings(repo, tenant.tenant_id, settings).quick
    ai = AiSettings(
        pipeline=update.pipeline,
        ner=update.ner,
        keg=update.keg,
        rerank=update.rerank,
        rag=update.rag,
        quick=quick_cfg,
        embedding=update.embedding,
    )
    # Boundary gate: refuse a selection that would send content off-host while no-egress is on,
    # evaluated against the posture THIS save applies. The sinks re-check (defense-in-depth).
    violations = _egress_violations(
        ai, no_egress=new_no_egress, default_url=settings.ollama_base_url
    )
    if violations:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "egress_not_permitted",
                "message": (
                    "No-egress is on; these selections would send document content off-host. "
                    "Turn off no-egress in Settings > AI to allow remote models."
                ),
                "violations": violations,
            },
        )
    # Capture the prior egress posture so we can audit a false->true transition (the opt-in).
    prior_key_set = bool(repo.get_openai_api_key() or settings.openai_api_key)
    prior_active = any(
        s.requires_egress and s.usable
        for s in _purpose_statuses(
            repo.get_ai_settings(),
            no_egress=prior_no_egress,
            default_url=settings.ollama_base_url,
            key_set=prior_key_set,
        ).values()
    )
    if update.no_egress is not None and not locked:
        repo.set_no_egress(update.no_egress)
    repo.set_ai_settings(ai)
    new_key = update.openai_api_key  # None leaves it unchanged; "" clears it
    key_changed = new_key is not None
    if new_key is not None:
        repo.set_openai_api_key(new_key)
    registry = request.app.state.registry
    registry.unregister(ChatModelProvider)
    registry.unregister(RagAnswerer)
    # Activity log (M15 #373): a non-secret summary of the change - never the key itself.
    summary = (
        f"AI settings: pipeline {ai.pipeline.provider}/{ai.pipeline.model}, "
        f"Quick {ai.quick.provider}/{ai.quick.model}, KEG {ai.keg.provider}/{ai.keg.model}, "
        f"NER {ai.ner.provider}/{ai.ner.model}, "
        f"reranker {ai.rerank.provider}/{ai.rerank.model}, RAG {ai.rag.provider}/{ai.rag.model}"
    )
    if key_changed:
        summary += ", OpenAI key updated"
    if update.no_egress is not None and not locked and update.no_egress != prior_no_egress:
        summary += f", no-egress turned {'on' if update.no_egress else 'off'}"
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.SETTINGS_CHANGED,
        actor=actor_identity(tenant),
        actor_kind="user",
        description=summary,
        details={"setting": "ai"},
    )
    response = _response(repo, tenant, request)
    # Audit the security-significant opt-in: egress went off->on (content now leaves the host).
    if response.egress_active and not prior_active:
        leaving = [p for p, s in response.purpose_status.items() if s.requires_egress and s.usable]
        record_activity(
            audit,
            tenant.tenant_id,
            AuditEventType.EGRESS_ENABLED,
            actor=actor_identity(tenant),
            actor_kind="user",
            severity="warning",
            description=f"Remote egress enabled for: {', '.join(sorted(leaving))}",
            details={"purposes": sorted(leaving)},
        )
    return response


_OVERRIDE_PURPOSES = ("pipeline", "rag", "ner", "keg", "rerank", "quick")


@router.put("/ai/override", response_model=AiSettingsResponse)
def put_tenant_ai_override(
    update: TenantAiSettingsUpdate, request: Request, tenant: AdminUser, repo: Repo, audit: Audit
) -> AiSettingsResponse:
    """Write the caller's TENANT model-stack override (epic #708, T3): a per-purpose partial -
    unset purposes fall through to the console/env layers. Validated against the tenant's
    RESULTING egress posture; the host lock forbids turning no-egress off here. The tenant's own
    OpenAI key (#719) is write-only: None leaves it unchanged, "" clears it, a value sets it."""
    settings = request.app.state.settings
    if settings.no_egress_lock and update.no_egress is False:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "no_egress_locked",
                "message": "No-egress is enforced by the host (DOKTOK_NO_EGRESS_LOCK).",
            },
        )
    for purpose in _OVERRIDE_PURPOSES:
        candidate = getattr(update, purpose)
        if candidate is not None:
            _validate_ollama_url(candidate.ollama_base_url, f"{purpose}.ollama_base_url")
    # Validate the RESULTING stack against the tenant's RESULTING posture (the sinks re-check at
    # runtime; this is the same boundary shape the console's global PUT uses).
    current = effective_ai_settings(repo, tenant.tenant_id, settings)
    merged = AiSettings(
        pipeline=update.pipeline or current.pipeline,
        rag=update.rag or current.rag,
        quick=update.quick or current.quick,
        ner=update.ner or current.ner,
        keg=update.keg or current.keg,
        rerank=update.rerank or current.rerank,
        embedding=current.embedding,
    )
    prior_posture = effective_tenant_no_egress(repo, tenant.tenant_id, settings)
    new_posture = update.no_egress if update.no_egress is not None else prior_posture
    violations = _egress_violations(
        merged, no_egress=new_posture, default_url=settings.ollama_base_url
    )
    if violations:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "egress_not_permitted",
                "message": (
                    "No-egress is on for your tenant; these selections would send document "
                    "content off-host. Turn no-egress off to allow remote models."
                ),
                "violations": violations,
            },
        )
    # The prior egress state, so an off->on transition is audited (same as the console's PUT).
    prior_active = any(
        s.requires_egress and s.usable
        for s in _purpose_statuses(
            current,
            no_egress=prior_posture,
            default_url=settings.ollama_base_url,
            key_set=bool(effective_openai_api_key(repo, tenant.tenant_id, settings)),
        ).values()
    )
    repo.set_tenant_ai_settings(
        tenant.tenant_id, TenantAiSettings(**update.model_dump(exclude={"openai_api_key"}))
    )
    new_key = update.openai_api_key  # None leaves it unchanged; "" clears it (#719)
    if new_key is not None:
        repo.set_tenant_openai_api_key(tenant.tenant_id, new_key)
    # Activity log: a non-secret summary of the change - never the key itself.
    summary = "Tenant AI override saved"
    if new_key:
        summary += ", OpenAI key updated"
    elif new_key is not None:
        summary += ", OpenAI key cleared"
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.SETTINGS_CHANGED,
        actor=actor_identity(tenant),
        actor_kind="user",
        description=summary,
        details={"setting": "tenant_ai_override"},
    )
    response = _response(repo, tenant, request)
    # Audit the security-significant opt-in: egress went off->on (content now leaves the host).
    if response.egress_active and not prior_active:
        leaving = [p for p, s in response.purpose_status.items() if s.requires_egress and s.usable]
        record_activity(
            audit,
            tenant.tenant_id,
            AuditEventType.EGRESS_ENABLED,
            actor=actor_identity(tenant),
            actor_kind="user",
            severity="warning",
            description=f"Remote egress enabled for: {', '.join(sorted(leaving))}",
            details={"purposes": sorted(leaving)},
        )
    return response


@router.delete("/ai/override", response_model=AiSettingsResponse)
def delete_tenant_ai_override(
    request: Request, tenant: AdminUser, repo: Repo, audit: Audit
) -> AiSettingsResponse:
    """Reset the tenant to the console/env default layers (epic #708) - the override AND the
    tenant's own OpenAI key (#719) are dropped."""
    repo.delete_tenant_ai_settings(tenant.tenant_id)
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.SETTINGS_CHANGED,
        actor=actor_identity(tenant),
        actor_kind="user",
        description="Tenant AI override removed (back to defaults)",
        details={"setting": "tenant_ai_override"},
    )
    return _response(repo, tenant, request)


def _probe_ollama(url: str) -> tuple[bool, str, list[str]]:
    """Ping an Ollama server's /api/tags (M13 #369). Returns (ok, short detail, installed model
    names); never raises. Connection/timeout failures get an actionable hint instead of a raw errno
    so the UI tells "unreachable" from "model missing". /api/tags does NOT load a model."""
    import httpx

    base = url.rstrip("/")
    try:
        resp = httpx.get(f"{base}/api/tags", timeout=5.0)
    except httpx.ConnectError:
        return (False, "could not connect - is Ollama running and bound to 0.0.0.0:11434 here?", [])
    except httpx.TimeoutException:
        return (False, "timed out - the server did not respond within 5s", [])
    except Exception as exc:  # noqa: BLE001 - a probe reports failure, never raises
        logger.warning("ollama probe failed: %s", type(exc).__name__, exc_info=True)
        return (False, f"connection failed ({type(exc).__name__})", [])
    if resp.status_code >= 400:
        logger.warning("ollama probe upstream status=%s", resp.status_code)
        return (False, f"HTTP {resp.status_code}", [])
    try:
        payload = resp.json()
        models = payload.get("models", []) if isinstance(payload, dict) else []
        names = [str(m.get("name", "")) for m in models if isinstance(m, dict) and m.get("name")]
    except Exception:  # noqa: BLE001
        return (False, "invalid response from server", [])
    return (True, f"reachable - {len(names)} model(s) installed", names)


def _model_installed(model: str, names: list[str]) -> bool:
    """Whether ``model`` is among the installed Ollama model names. Exact match wins; a name with no
    explicit ``:tag`` matches any installed tag of that repo (e.g. 'qwen3' -> 'qwen3:latest')."""
    wanted = model.strip()
    if not wanted:
        return False
    if wanted in names:
        return True
    if ":" not in wanted:
        return any(n.split(":")[0] == wanted for n in names)
    return False


def _warmup_ollama(url: str, model: str) -> tuple[bool, str]:
    """Preload a model into Ollama via an empty /api/generate (no prompt -> the model is just loaded
    into memory). Slow on a cold large model; never raises. Returns (ok, short detail)."""
    import httpx

    base = url.rstrip("/")
    try:
        resp = httpx.post(
            f"{base}/api/generate",
            json={"model": model},
            timeout=httpx.Timeout(20.0, connect=5.0),
        )
    except httpx.ConnectError:
        return (False, "could not connect - is Ollama running and reachable here?")
    except httpx.TimeoutException:
        return (False, "timed out loading the model (>20s)")
    except Exception as exc:  # noqa: BLE001 - report failure, never raise
        logger.warning("ollama warm-up failed: %s", type(exc).__name__, exc_info=True)
        return (False, f"warm-up failed ({type(exc).__name__})")
    if resp.status_code >= 400:
        # Log upstream body server-side ONLY (#1213): never reflect internal error bodies to caller.
        logger.warning(
            "ollama warm-up upstream status=%s body=%s", resp.status_code, resp.text[:500]
        )
        return (False, f"HTTP {resp.status_code} (warm-up rejected by server)")
    return (True, f"model '{model}' loaded")


@router.post("/ai/test-ollama", response_model=OllamaTestResult)
def test_ollama_url(
    req: OllamaTestRequest, request: Request, tenant: PlatformAdmin, repo: Repo
) -> OllamaTestResult:
    """Probe an Ollama server (the override, or the configured default if blank) before saving. When
    a model is supplied, also report whether it is installed (a fast check; no model is loaded).
    Platform-admin only (#1213, SSRF guard); remote targets refused under no-egress (#622)."""
    settings = request.app.state.settings
    url = (req.url or "").strip() or settings.ollama_base_url
    _validate_ollama_url(url, "url")
    _refuse_egress_probe(repo, settings, tenant.tenant_id, remote=not is_loopback_url(url))
    ok, detail, names = _probe_ollama(url)
    model = req.model.strip()
    model_present: bool | None = None
    if ok and model:
        model_present = _model_installed(model, names)
        if model_present:
            detail = f"{detail}; model '{model}' is installed"
        else:
            detail = f"{detail}; model '{model}' is NOT installed (run: ollama pull {model})"
    return OllamaTestResult(ok=ok, detail=detail, url=url, model=model, model_present=model_present)


@router.post("/ai/warmup-ollama", response_model=OllamaWarmupResult)
def warmup_ollama(
    req: OllamaWarmupRequest, request: Request, tenant: PlatformAdmin, repo: Repo
) -> OllamaWarmupResult:
    """Preload a model into an Ollama server so the first real request is not cold (M13 follow-up).
    Platform-admin only (#1213, SSRF guard); remote targets refused under no-egress (#622)."""
    settings = request.app.state.settings
    url = (req.url or "").strip() or settings.ollama_base_url
    _validate_ollama_url(url, "url")
    _refuse_egress_probe(repo, settings, tenant.tenant_id, remote=not is_loopback_url(url))
    model = req.model.strip()
    ok, detail = _warmup_ollama(url, model)
    return OllamaWarmupResult(ok=ok, detail=detail, url=url, model=model)


def _probe_openai(key: str, base_url: str = "https://api.openai.com/v1") -> tuple[bool, str]:
    """Validate an OpenAI key by listing models (M13). Returns (ok, short detail); never raises and
    never includes the key in the message. Targets the configured base URL, so the probe also works
    against OpenAI-compatible servers (e.g. a local vLLM /v1 endpoint)."""
    import httpx

    try:
        resp = httpx.get(
            f"{base_url.rstrip('/')}/models",
            headers={"Authorization": f"Bearer {key}"},
            timeout=10.0,
        )
        if resp.status_code == 200:
            return (True, f"valid - {len(resp.json().get('data', []))} models available")
        if resp.status_code in (401, 403):
            return (False, f"invalid or unauthorized key (HTTP {resp.status_code})")
        return (False, f"HTTP {resp.status_code}")
    except Exception as exc:  # noqa: BLE001 - a probe reports failure, never raises
        return (False, str(exc).splitlines()[0][:200] or "connection failed")


@router.post("/ai/test-openai", response_model=OpenAiTestResult)
def test_openai_key(
    req: OpenAiTestRequest, request: Request, tenant: Tenant, repo: Repo
) -> OpenAiTestResult:
    """Validate the candidate OpenAI key (or the stored one if blank) before saving (M13). The
    stored-key fallback is the TENANT's effective key chain (#719): tenant key -> console-global
    -> env. With no key at all the probe reports failure WITHOUT a network call; with one, it is
    refused under the tenant's no-egress posture (#622, F-07): the probe itself is an egress call
    to api.openai.com."""
    settings = request.app.state.settings
    key = (req.api_key or "").strip() or effective_openai_api_key(repo, tenant.tenant_id, settings)
    if not key:
        return OpenAiTestResult(ok=False, detail="no API key provided or stored")
    _refuse_egress_probe(repo, settings, tenant.tenant_id, remote=True)
    ok, detail = _probe_openai(key, base_url=settings.openai_base_url)
    return OpenAiTestResult(ok=ok, detail=detail)


def _probe_hardware() -> tuple[str, int, float, bool]:
    """Best-effort host snapshot for the OCR recommendation (M17 #375): CPU vendor, logical cores,
    total RAM (GB), NVIDIA GPU presence. Reads /proc; never raises."""
    import os
    import shutil

    cores = os.cpu_count() or 1
    vendor = ""
    try:
        with open("/proc/cpuinfo") as f:
            for line in f:
                if line.lower().startswith("vendor_id"):
                    vendor = line.split(":", 1)[1].strip()
                    break
    except OSError:
        pass
    total_ram_gb = 0.0
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    total_ram_gb = int(line.split()[1]) / (1024 * 1024)
                    break
    except OSError:
        pass
    has_gpu = shutil.which("nvidia-smi") is not None or os.path.exists(
        "/proc/driver/nvidia/version"
    )
    return vendor, cores, total_ram_gb, has_gpu


@router.get("/ocr/recommendation", response_model=OcrRecommendation)
def ocr_recommendation(tenant: Tenant) -> OcrRecommendation:
    """Device-aware OCR suggestion for this host (M17 #375): engine + concurrency + a short why."""
    _ = tenant
    vendor, cores, ram, gpu = _probe_hardware()
    rec = recommend_ocr(cpu_vendor=vendor, logical_cores=cores, total_ram_gb=ram, has_gpu=gpu)
    return OcrRecommendation(engine=rec.engine, concurrency=rec.concurrency, reason=rec.reason)


@router.get("/ocr", response_model=OcrSettingsResponse)
def get_ocr_settings(request: Request, tenant: Tenant, repo: Repo) -> OcrSettingsResponse:
    """Current OCR processing settings (parallel OCR processes) plus the read-only system
    defaults for the Model stack defaults card (#696)."""
    _ = tenant
    settings = request.app.state.settings
    current = (
        repo.get_ocr_settings()
        if repo.has_ocr_settings()
        else OcrSettings(ocr_concurrency=settings.ocr_concurrency)
    )
    return OcrSettingsResponse(
        **current.model_dump(),
        defaults=OcrSettings(ocr_concurrency=settings.ocr_concurrency, engine=settings.ocr_engine),
    )


@router.put("/ocr", response_model=OcrSettings)
def put_ocr_settings(
    update: OcrSettings, tenant: PlatformAdmin, repo: Repo, audit: Audit
) -> OcrSettings:
    """Persist OCR settings. Concurrency live-reloads between ingest scans; an engine change applies
    on the next worker restart (M17 #375). Platform admins only (#619): these are deployment-global
    defaults, not per-tenant preferences."""
    if update.engine and update.engine not in OCR_ENGINES:
        raise HTTPException(
            status_code=422,
            detail=f"engine must be one of {OCR_ENGINES} or empty, got {update.engine!r}",
        )
    repo.set_ocr_settings(update)
    desc = f"OCR parallelism set to {update.ocr_concurrency}"
    if update.engine:
        desc += f", engine {update.engine}"
    record_activity(  # activity log (M15 #373)
        audit,
        tenant.tenant_id,
        AuditEventType.SETTINGS_CHANGED,
        actor=actor_identity(tenant),
        actor_kind="user",
        description=desc,
        details={
            "setting": "ocr",
            "ocr_concurrency": update.ocr_concurrency,
            "engine": update.engine,
        },
    )
    return update


def _leg_status(raw: dict[str, object] | None, rpo_seconds: int, now: datetime) -> BackupLegStatus:
    """Derive a read-only leg status from a sentinel dict (DRP, #368). Missing -> unknown (neutral);
    ok:false -> failed; age > 3x RPO -> stale; else ok. Mirrors the worker-heartbeat tolerance."""
    if not raw or not raw.get("last_run_at"):
        return BackupLegStatus(state="unknown", detail=str(raw.get("detail", "")) if raw else "")
    try:
        ts = datetime.fromisoformat(str(raw["last_run_at"]).replace("Z", "+00:00"))
    except ValueError:
        return BackupLegStatus(state="unknown")
    age = int((now - ts).total_seconds())
    detail = str(raw.get("detail", ""))
    if raw.get("ok") is False:
        state = "failed"
    elif age > 3 * rpo_seconds:
        state = "stale"
    else:
        state = "ok"
    fc = raw.get("file_count")
    return BackupLegStatus(
        state=state,
        last_run_at=ts,
        age_seconds=age,
        detail=detail,
        size=str(raw.get("size", "")),
        file_count=int(fc) if isinstance(fc, int | float) else None,
        backup_id=str(raw.get("backup_id", "")),
    )


def _str_dict(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _offsite_subleg(
    offsite: dict[str, Any],
    leg: str,
    fallback: BackupLegStatus,
    rpo_seconds: int,
    now: datetime,
) -> BackupLegStatus:
    ok_key = "files_sync_ok" if leg == "files" else "db_archive_ok"
    at_key = "files_sync_at" if leg == "files" else "db_archive_at"
    bytes_key = "files_synced_bytes" if leg == "files" else "db_archive_bytes"
    if ok_key not in offsite and at_key not in offsite:
        return fallback.model_copy()
    ok_raw = offsite.get(ok_key)
    ok = ok_raw if isinstance(ok_raw, bool) else bool(offsite.get("ok"))
    at_raw = offsite.get(at_key)
    last_run_at = at_raw if isinstance(at_raw, str) and at_raw else offsite.get("last_run_at")
    detail = (
        ("objects sync ok" if leg == "files" else "db archive ok")
        if ok
        else str(
            offsite.get("detail")
            or ("objects sync failed" if leg == "files" else "db archive failed")
        )
    )
    size = drp_support.human_bytes(offsite.get(bytes_key)) or str(offsite.get("size") or "")
    synthetic: dict[str, object] = {
        "ok": ok,
        "last_run_at": last_run_at,
        "detail": detail,
        "size": size,
    }
    return _leg_status(synthetic, rpo_seconds, now)


@router.get("/drp", response_model=DrpStatusResponse)
def get_drp(request: Request, tenant: Tenant, repo: Repo) -> DrpStatusResponse:
    """Read-only Disaster Recovery Plan status + config (#368): backup freshness from the host
    sentinels (outside the DB) plus static targets/config. Never returns a secret value."""
    _ = tenant
    settings = request.app.state.settings
    raw = repo.get_backup_status()
    cfg = DrpConfig()  # defaults carry the RPO/RTO targets
    now = datetime.now(UTC)
    status_dir = drp_support.status_dir_for(settings.backup_dir)
    status = DrpStatus(
        status_source_available=raw is not None,
        next_local_at=drp_support.next_local_run(now),
        next_azure_at=drp_support.next_azure_run(now),
        maintenance=drp_support.maintenance_active(settings.backup_dir),
        active_backup=drp_support.active_backup_leg(status_dir, now=now),
    )
    offsite_raw: dict[str, Any] = {}
    files_raw: dict[str, Any] = {}
    if raw is not None:
        files_raw = _str_dict(raw.get("files"))
        offsite_raw = _str_dict(raw.get("offsite"))
        status.files = _leg_status(files_raw, cfg.rpo_files_seconds, now)
        status.pg = _leg_status(raw.get("pg"), cfg.rpo_pg_seconds, now)
        status.offsite = _leg_status(raw.get("offsite"), cfg.rpo_offsite_seconds, now)
        status.offsite_files = _offsite_subleg(
            offsite_raw, "files", status.offsite, cfg.rpo_offsite_seconds, now
        )
        status.offsite_db = _offsite_subleg(
            offsite_raw, "db", status.offsite, cfg.rpo_offsite_seconds, now
        )
        status.drill = _leg_status(raw.get("drill"), 3_024_000, now)  # ~35 days
        kit_ok = offsite_raw.get("recovery_kit_ok")
        status.recovery_kit_ok = kit_ok if isinstance(kit_ok, bool) else None
        pg_raw = _str_dict(raw.get("pg"))
        wal = pg_raw.get("wal_lag_s")
        status.wal_lag_seconds = int(wal) if isinstance(wal, int | float) else None
        base_at_raw = pg_raw.get("base_backup_at")
        if isinstance(base_at_raw, str) and base_at_raw:
            try:
                base_ts = datetime.fromisoformat(base_at_raw.replace("Z", "+00:00"))
                status.pg_base_backup_at = base_ts
                status.pg_base_backup_age_seconds = int((now - base_ts).total_seconds())
            except ValueError:
                pass
        base_ok_raw = pg_raw.get("base_backup_ok")
        if isinstance(base_ok_raw, bool):
            status.pg_base_backup_ok = base_ok_raw
            if not base_ok_raw:
                status.pg.state = "failed"
    if "restic_key_configured" in offsite_raw:
        restic_ok = bool(offsite_raw.get("restic_key_configured"))
    elif files_raw:
        restic_ok = bool(files_raw.get("ok"))
    else:
        restic_ok = bool(settings.restic_password)
    archive_ok = (
        bool(offsite_raw.get("archive_key_configured"))
        if "archive_key_configured" in offsite_raw
        else bool(settings.azure_sas)
    )
    versioning_raw = offsite_raw.get("versioning_enabled")
    config = DrpConfig(
        deploy_mode=settings.deploy_mode,
        repo_location=settings.backup_dir,
        azure_container=settings.azure_container,
        immutability_enabled=settings.azure_immutable,
        encryption_keys_configured=restic_ok and archive_ok,
        azure_credentials_configured=bool(settings.azure_sas),
        versioning_enabled=versioning_raw if isinstance(versioning_raw, bool) else True,
    )
    return DrpStatusResponse(status=status, config=config)


# Valid history legs (matches the host-side log_event whitelist). A bad leg is a 422, not a silent
# empty result, so a typo in a client surfaces loudly.
_HISTORY_LEGS = ("files", "pg", "offsite", "drill", "prune", "portable", "restore")

# How each history event maps onto an activity-log AuditEventType when we mirror it (M12 DRP
# hardening). Only terminal/meaningful events are mirrored; transient ``start`` events are skipped
# (they are noise in the activity table). Drill outcomes collapse to DRILL_COMPLETED.
_MIRROR_EVENT_TYPES = {
    "success": AuditEventType.BACKUP_COMPLETED,
    "failure": AuditEventType.BACKUP_FAILED,
    "drill_fail": AuditEventType.BACKUP_FAILED,
    "drill_pass": AuditEventType.DRILL_COMPLETED,
    "drill_completed": AuditEventType.DRILL_COMPLETED,
}

_DRILL_COOLDOWN_SECONDS = 600  # 10 min: backend rate-limit for on-demand drills


def _to_backup_event(raw: dict[str, object]) -> BackupEvent | None:
    """Project one raw history dict onto the wire model, whitelisting only the exposed fields (never
    prev_sha256/schema). Returns None when the line is too malformed to render (no leg/event)."""
    leg = raw.get("leg")
    event = raw.get("event")
    ts = raw.get("ts")
    if not isinstance(leg, str) or not isinstance(event, str) or not isinstance(ts, str):
        return None
    try:
        return BackupEvent(
            ts=datetime.fromisoformat(ts.replace("Z", "+00:00")),
            leg=leg,
            event=event,
            ok=bool(raw.get("ok", False)),
            size=str(raw.get("size", "")),
            item_count=_as_int(raw.get("item_count")),
            backup_id=str(raw.get("backup_id", "")),
            duration_ms=_as_int(raw.get("duration_ms")),
            detail=str(raw.get("detail", "")),
            seq=_as_int(raw.get("seq")),
        )
    except (ValueError, TypeError):
        return None


def _as_int(value: object) -> int | None:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _mirror_history_to_activity(
    audit: AuditLogRepository, tenant_id: str, events: list[BackupEvent]
) -> None:
    """Mirror the returned history window into the activity log, idempotently (M12 DRP hardening).

    Forward-only and cheap: only the events surfaced by THIS read are mirrored (we never replay the
    whole file - that would re-flood the table after a DB restore). Each row gets a DETERMINISTIC id
    derived from (seq, ts, leg, event), so re-reads collapse to one row via the audit repository's
    insert-if-absent (ON CONFLICT DO NOTHING) semantics. The activity rows are explicitly marked
    non-authoritative; the history.jsonl is the source of truth."""
    import hashlib

    for ev in events:
        event_type = _MIRROR_EVENT_TYPES.get(ev.event)
        # The restore leg gets its own dedicated event types (a restore is more significant than a
        # routine backup). success/failure on the restore leg -> RESTORE_COMPLETED/RESTORE_FAILED.
        if ev.leg == "restore" and ev.event in ("success", "failure"):
            event_type = (
                AuditEventType.RESTORE_COMPLETED
                if ev.event == "success"
                else AuditEventType.RESTORE_FAILED
            )
        if event_type is None:
            continue  # skip start/prune-noise; only terminal outcomes are worth an activity row
        seed = f"{ev.seq}|{ev.ts.isoformat()}|{ev.leg}|{ev.event}"
        event_id = "drp-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]
        desc = f"{ev.leg} backup {ev.event}"
        if ev.event in ("drill_pass", "drill_fail", "drill_completed"):
            desc = f"restore drill {'passed' if ev.ok else 'failed'}"
        elif ev.leg == "restore":
            desc = f"portable restore {'completed' if ev.ok else 'failed'}"
        record_activity(
            audit,
            tenant_id,
            event_type,
            actor="system",
            actor_kind="system",
            description=desc,
            event_id=event_id,
            details={"source": "drp", "authoritative": False},
        )


@router.get("/drp/history", response_model=DrpHistoryResponse)
def get_drp_history(
    request: Request,
    tenant: Tenant,
    repo: Repo,
    audit: Audit,
    limit: int = Query(100, ge=1, le=500),
    leg: str | None = Query(None),
) -> DrpHistoryResponse:
    """Read-only window over the append-only backup history (M12 DRP hardening), newest-first.

    Sourced OUTSIDE Postgres (a host-written ``history.jsonl``) so a DB restore can't roll it back.
    ``integrity_ok`` is False when the prev_sha256 hash chain is broken over the read window, which
    surfaces tampering. Surfaced events are also mirrored into the activity log idempotently."""
    if leg is not None and leg not in _HISTORY_LEGS:
        raise HTTPException(status_code=422, detail=f"leg must be one of {_HISTORY_LEGS}")
    raw_events, source_available, truncated, integrity_ok = repo.get_backup_history(
        limit=limit, leg=leg
    )
    events = [ev for ev in (_to_backup_event(r) for r in raw_events) if ev is not None]
    # Mirror only what this read surfaced (cheap, forward-only, idempotent).
    _mirror_history_to_activity(audit, tenant.tenant_id, events)
    return DrpHistoryResponse(
        events=events,
        source_available=source_available,
        total_returned=len(events),
        truncated=truncated,
        integrity_ok=integrity_ok,
    )


@router.post("/drp/drill", response_model=DrillTriggerResponse)
def trigger_drp_drill(
    request: Request,
    tenant: DrpOperator,
    repo: Repo,
    audit: Audit,
    payload: DrillRequestBody | None = None,
) -> DrillTriggerResponse:
    """Request an on-demand restore drill (M12 DRP hardening). The backend NEVER runs the drill - it
    only drops a request file a root systemd path-unit watches. Rate-limited: 429 if a request is
    already pending OR the last drill completed within the cooldown window."""
    settings = request.app.state.settings
    requests_dir = drp_support.status_dir_for(settings.backup_dir) / "requests"
    scope = payload.scope if payload is not None else "all"

    # Rate-limit 1: a request is already pending (the host has not consumed it yet).
    last_drill_at = _last_drill_at(repo)
    if (requests_dir / "drill.request").exists():
        raise HTTPException(
            status_code=429,
            detail="a restore drill is already requested and pending",
        )
    # Rate-limit 2: the last drill ran within the cooldown window.
    if last_drill_at is not None:
        age = (datetime.now(UTC) - last_drill_at).total_seconds()
        if age < _DRILL_COOLDOWN_SECONDS:
            raise HTTPException(
                status_code=429,
                detail=f"a drill ran {int(age)}s ago; wait {_DRILL_COOLDOWN_SECONDS}s before retry",
            )

    try:
        drp_support.write_request_file_exclusive(
            requests_dir,
            "drill.request",
            {
                "scope": scope,
                "requested_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "actor": actor_identity(tenant),
            },
            tmp_prefix=".drill-",
        )
    except FileExistsError:
        raise HTTPException(
            status_code=429, detail="a restore drill is already requested and pending"
        ) from None
    except OSError:
        # Don't leak the host path/errno detail to the client.
        raise HTTPException(status_code=503, detail="could not queue the drill request") from None

    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.SETTINGS_CHANGED,
        actor=actor_identity(tenant),
        actor_kind="user",
        description="On-demand restore drill requested",
        details={"setting": "drp", "action": "drill_requested", "scope": scope},
    )
    return DrillTriggerResponse(
        accepted=True, detail="restore drill requested", last_drill_at=last_drill_at
    )


def _last_drill_at(repo: AppSettingsRepository) -> datetime | None:
    """The drill sentinel's last_run_at, if any (for the drill cooldown). None if unavailable."""
    raw = repo.get_backup_status()
    if not raw:
        return None
    drill = raw.get("drill") or {}
    last = drill.get("last_run_at")
    if not isinstance(last, str):
        return None
    try:
        return datetime.fromisoformat(last.replace("Z", "+00:00"))
    except ValueError:
        return None


def _int_or_none(value: object) -> int | None:
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else None


def _point_key_matches(entry: dict[str, Any], current_fp: str) -> bool:
    fp = entry.get("secrets_key_fingerprint")
    return not fp or (isinstance(fp, str) and fp == current_fp)


@router.get("/drp/restore-points", response_model=RestorePointsResponse)
def get_drp_restore_points(
    request: Request,
    tenant: Tenant,
    source: str | None = Query(None),
    limit: int = Query(20, ge=1, le=100),
) -> RestorePointsResponse:
    """Read restore points from the host-written restore-points.json index (no secrets/paths)."""
    _ = tenant
    if source is not None and source not in ("local", "azure"):
        raise HTTPException(status_code=422, detail="source must be local or azure")
    settings = request.app.state.settings
    status_dir = drp_support.status_dir_for(settings.backup_dir)
    index = drp_support.load_restore_points_index(status_dir)
    if index is None:
        return RestorePointsResponse(source_available=False)
    now = datetime.now(UTC)
    current_fp = secrets_key_fingerprint(settings.secrets_key)
    local_points: list[LocalRestorePoint] = []
    azure_points: list[AzureRestorePoint] = []
    if source in (None, "local"):
        for item in index.get("local", []):
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            entry = _str_dict(item)
            created = drp_support.parse_iso_dt(entry.get("created_at"))
            short_id = entry.get("short_id")
            files_id = entry.get("files_snapshot_id")
            local_points.append(
                LocalRestorePoint(
                    id=str(entry["id"]),
                    short_id=short_id if isinstance(short_id, str) else str(entry["id"])[:8],
                    files_snapshot_id=files_id if isinstance(files_id, str) else None,
                    created_at=created,
                    age_seconds=drp_support.age_seconds(created, now),
                    size_bytes=_int_or_none(entry.get("size_bytes")),
                    migration_head=str(entry.get("migration_head") or ""),
                    secrets_key_match=_point_key_matches(entry, current_fp),
                )
            )
            if len(local_points) >= limit:
                break
    if source in (None, "azure"):
        for item in index.get("azure", []):
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            entry = _str_dict(item)
            created = drp_support.parse_iso_dt(entry.get("created_at"))
            azure_points.append(
                AzureRestorePoint(
                    id=str(entry["id"]),
                    created_at=created,
                    age_seconds=drp_support.age_seconds(created, now),
                    manifest_blob=str(entry.get("manifest_blob") or ""),
                    archive_blob=str(entry.get("archive_blob") or ""),
                    archive_bytes=_int_or_none(entry.get("archive_bytes")) or 0,
                    archive_sha256=str(entry.get("archive_sha256") or ""),
                    migration_head=str(entry.get("migration_head") or ""),
                    secrets_key_match=_point_key_matches(entry, current_fp),
                )
            )
            if len(azure_points) >= limit:
                break
    return RestorePointsResponse(
        source_available=True,
        updated_at=drp_support.parse_iso_dt(index.get("updated_at")),
        local=local_points[:limit],
        azure=azure_points[:limit],
    )


@router.post("/drp/restore-points/refresh", response_model=DrpSimpleResponse)
def refresh_drp_restore_points(
    request: Request, tenant: DrpOperator, audit: Audit
) -> DrpSimpleResponse:
    """Queue an out-of-band refresh of restore-points.json via the root systemd path unit."""
    settings = request.app.state.settings
    requests_dir = drp_support.status_dir_for(settings.backup_dir) / "requests"
    try:
        drp_support.write_request_file_exclusive(
            requests_dir,
            "refresh-points.request",
            {"requested_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")},
            tmp_prefix=".refresh-points-",
        )
    except FileExistsError:
        raise HTTPException(
            status_code=429, detail="restore points refresh already pending"
        ) from None
    except OSError:
        raise HTTPException(status_code=503, detail="could not queue the refresh request") from None
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.SETTINGS_CHANGED,
        actor=actor_identity(tenant),
        actor_kind="user",
        description="Restore points refresh requested",
        details={"setting": "drp", "action": "drp_restore_points_refresh"},
    )
    return DrpSimpleResponse(accepted=True, detail="restore points refresh queued")


@router.post("/drp/backup", response_model=DrpBackupTriggerResponse)
def trigger_drp_backup(
    body: DrpBackupRequest,
    request: Request,
    tenant: DrpOperator,
    repo: Repo,
    audit: Audit,
) -> DrpBackupTriggerResponse:
    """Queue an on-demand local or Azure backup; the backend never runs backup scripts itself."""
    _ = repo
    settings = request.app.state.settings
    status_dir = drp_support.status_dir_for(settings.backup_dir)
    requests_dir = status_dir / "requests"
    if (requests_dir / "backup.request").exists():
        raise HTTPException(status_code=429, detail="a backup request is already pending")
    active_leg = drp_support.active_backup_leg(status_dir)
    if active_leg is not None:
        raise HTTPException(status_code=429, detail=f"{active_leg} backup already running")
    if drp_support.systemd_units_active(
        ("doktok-local-backup.service", "doktok-azure-backup.service")
    ):
        raise HTTPException(status_code=429, detail="a backup is already running")

    request_id = uuid.uuid4().hex
    try:
        drp_support.write_request_file_exclusive(
            requests_dir,
            "backup.request",
            {
                "leg": body.leg,
                "request_id": request_id,
                "requested_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "actor": actor_identity(tenant),
            },
            tmp_prefix=".backup-req-",
        )
    except FileExistsError:
        raise HTTPException(status_code=429, detail="a backup request is already pending") from None
    except OSError:
        raise HTTPException(status_code=503, detail="could not queue the backup request") from None

    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.SETTINGS_CHANGED,
        actor=actor_identity(tenant),
        actor_kind="user",
        description=f"On-demand {body.leg} backup requested",
        details={"setting": "drp", "action": "backup_requested", "leg": body.leg},
    )
    return DrpBackupTriggerResponse(
        accepted=True,
        leg=body.leg,
        detail=f"{body.leg} backup queued",
        request_id=request_id,
    )


def _preview_hmac_key(settings: Any) -> str:
    return settings.secrets_key or settings.restic_password or "doktok-drp-preview-fallback"


def _confirmation_phrase(source: str, canonical_id: str) -> str:
    short_tag = canonical_id[:8] if source == "local" else canonical_id[:10]
    return f"RESTORE {short_tag}"


def _resolve_recovery_point(
    settings: Any, status_dir: Path, source: str, point_id: str
) -> tuple[dict[str, Any], str, bool]:
    if not drp_support.valid_point_id(source, point_id):
        raise HTTPException(status_code=422, detail="invalid restore point id format")
    index = drp_support.load_restore_points_index(status_dir)
    found = drp_support.find_restore_point(index, source, point_id)
    if found is None:
        raise HTTPException(
            status_code=404,
            detail="restore point not found in index (refresh restore points first)",
        )
    entry, canonical_id = found
    match = _point_key_matches(entry, secrets_key_fingerprint(settings.secrets_key))
    return entry, canonical_id, match


@router.post("/drp/recovery/preview", response_model=RecoveryPreviewResponse)
def preview_drp_recovery(
    body: RecoveryPreviewRequest, request: Request, tenant: DrpOperator
) -> RecoveryPreviewResponse:
    """Non-destructively preview a point-in-time recovery and mint its bound HMAC preview token."""
    _ = tenant
    settings = request.app.state.settings
    status_dir = drp_support.status_dir_for(settings.backup_dir)
    entry, canonical_id, key_match = _resolve_recovery_point(
        settings, status_dir, body.source, body.point_id
    )
    token = drp_support.sign_preview_token(
        _preview_hmac_key(settings), body.source, canonical_id, body.scope
    )
    fp = entry.get("secrets_key_fingerprint")
    warnings: list[str] = []
    ok = True
    if not fp:
        warnings.append("backup did not record a secrets-key fingerprint; verify key manually")
    elif not key_match:
        ok = False
        warnings.append(
            "DOKTOK_SECRETS_KEY fingerprint mismatch — encrypted settings would not decrypt"
        )
    free_disk: int | None = None
    try:
        free_disk = shutil.disk_usage(status_dir).free
    except OSError:
        free_disk = None
    estimated = _int_or_none(entry.get("size_bytes"))
    if body.source == "azure":
        estimated = _int_or_none(entry.get("archive_bytes"))
        if body.scope in ("files", "both"):
            warnings.append("files restore downloads Azure objects to the files volume via azcopy")
    steps = ["Pre-restore local safety snapshot", "Enter maintenance mode & quiesce worker"]
    if body.scope in ("database", "both"):
        steps.append("Restore database from point")
    if body.scope in ("files", "both"):
        steps.append("Restore files from point")
    steps.append("Verify table counts, migrate & restart services")
    short_id = canonical_id[:8] if body.source == "local" else canonical_id[:10]
    return RecoveryPreviewResponse(
        ok=ok,
        preview_token=token,
        source=body.source,
        point_id=canonical_id,
        scope=body.scope,
        point_label=(
            f"local snapshot {short_id}"
            if body.source == "local"
            else f"Azure daily backup {canonical_id}"
        ),
        secrets_key_match=key_match,
        free_disk_bytes=free_disk,
        estimated_bytes=estimated,
        warnings=warnings,
        steps=steps,
        confirmation=_confirmation_phrase(body.source, canonical_id),
    )


@router.post("/drp/recovery/apply", response_model=RestoreResult)
def apply_drp_recovery(
    body: RecoveryApplyRequest,
    request: Request,
    tenant: DrpOperator,
    audit: Audit,
) -> RestoreResult:
    """Queue a DESTRUCTIVE point-in-time recovery request for the root host helper.

    Re-verifies point id, HMAC token, confirmation phrase, and secrets-key fingerprint server-side;
    never trusts a client-supplied non-canonical point id and never writes secrets to the request.
    """
    from doktok_core.backup import restore as restore_mod

    if body.confirm is not True:
        raise HTTPException(status_code=422, detail="confirm must be true to apply a recovery")
    settings = request.app.state.settings
    status_dir = drp_support.status_dir_for(settings.backup_dir)
    requests_dir = status_dir / "requests"
    request_file = requests_dir / "recovery.request"

    entry, canonical_id, key_match = _resolve_recovery_point(
        settings, status_dir, body.source, body.point_id
    )
    _ = entry
    expected_token = drp_support.sign_preview_token(
        _preview_hmac_key(settings), body.source, canonical_id, body.scope
    )
    if not hmac.compare_digest(body.preview_token, expected_token):
        raise HTTPException(status_code=422, detail="preview token mismatch — re-run preview")
    if body.confirmation.strip() != _confirmation_phrase(body.source, canonical_id):
        raise HTTPException(status_code=422, detail="confirmation phrase does not match")
    if not key_match:
        raise HTTPException(
            status_code=409, detail="secrets key fingerprint mismatch — refusing point recovery"
        )

    if drp_support.maintenance_active(settings.backup_dir):
        raise HTTPException(
            status_code=409, detail="service is already in maintenance / a restore is in progress"
        )
    current = restore_mod.read_restore_status(status_dir)
    if str(current.get("state", "")) in ("validating", "applying"):
        raise HTTPException(status_code=409, detail="a restore is already in progress")
    if request_file.exists():
        raise HTTPException(status_code=409, detail="a recovery request is already pending")
    if drp_support.systemd_units_active(("doktok-recovery-ondemand.service",)):
        raise HTTPException(status_code=409, detail="a recovery is already running")

    request_id = uuid.uuid4().hex
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        # Write status BEFORE the request: systemd PathExists= can fire the instant it appears.
        # Sentinel write is best-effort; the request file below is authoritative.
        with contextlib.suppress(OSError):
            drp_support.write_json_atomic(
                status_dir / "restore.json",
                {
                    "state": "applying",
                    "step": "precheck",
                    "detail": "recovery request queued",
                    "restore_id": request_id,
                    "request_id": request_id,
                    "started_at": now_iso,
                    "updated_at": now_iso,
                    "finished_at": "",
                    "kind": "point",
                    "progress": 0.0,
                },
                mode=0o644,
            )
        drp_support.write_request_file_exclusive(
            requests_dir,
            "recovery.request",
            {
                "request_id": request_id,
                "source": body.source,
                "point_id": canonical_id,
                "scope": body.scope,
                "confirm": True,
                "preview_token": body.preview_token,
                "requested_at": now_iso,
                "actor": actor_identity(tenant),
            },
            tmp_prefix=".recovery-",
        )
    except FileExistsError:
        raise HTTPException(
            status_code=409, detail="a recovery request is already pending"
        ) from None
    except OSError:
        restore_mod.write_restore_status(
            status_dir,
            state="failed",
            step="queue",
            detail="could not write recovery request",
            restore_id=request_id,
        )
        raise HTTPException(
            status_code=503, detail="could not queue the recovery request"
        ) from None

    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.RESTORE_REQUESTED,
        actor=actor_identity(tenant),
        actor_kind="user",
        description="Point-in-time recovery queued",
        details={
            "source": body.source,
            "point_id": canonical_id[:12],
            "scope": body.scope,
            "restore_id": request_id,
        },
    )
    return RestoreResult(
        accepted=True,
        restore_id=request_id,
        detail="recovery queued; the system will enter maintenance and restore the selected point",
    )


# --------------------------------------------------------------------------------------------------
# Portable one-file backup (M12 portable backup, Phase 1: export + encrypted download). Restore
# (upload/validate/wipe/import) is Phase 2, appended further below.
# --------------------------------------------------------------------------------------------------

_EXPORT_MIN_INTERVAL_SECONDS = 60  # backend rate-limit: don't allow back-to-back build storms


class BackupExportDownloadRequest(BaseModel):
    """Download body. The passphrase is POSTed (never a URL/query) so it can't leak into access
    logs; it is piped to openssl via stdin and is never written to disk or logged."""

    passphrase: str = PydField(min_length=12, max_length=1024)


def _export_dir(request: Request) -> Path:
    """The WRITABLE staging dir for portable exports. Defaults to ``<backup_dir>/exports`` but is
    overridable (the backend mounts backup_dir read-only, so deployments point this at a writable
    volume via DOKTOK_BACKUP_EXPORT_DIR)."""
    settings = request.app.state.settings
    configured = (settings.backup_export_dir or "").strip()
    if configured:
        return Path(configured)
    return Path(f"{settings.backup_dir.rstrip('/')}/exports")


def _export_paths(request: Request, export_dir: Path) -> ExportPaths:
    from doktok_api import __version__

    settings = request.app.state.settings
    return ExportPaths(
        export_dir=export_dir,
        files_root=Path(settings.files_root),
        database_url=settings.database_url,
        secrets_key=settings.secrets_key,
        app_version=__version__,
        app_schema_version=_running_schema_version(),
    )


def _record_portable(
    audit: AuditLogRepository,
    tenant_id: str,
    *,
    actor: str,
    ok: bool,
    description: str,
    export_id: str,
) -> None:
    """Mirror a portable-export lifecycle event into the activity log (M12 portable backup Phase 1).

    The authoritative DRP history.jsonl is host-written and the backend mounts it read-only, so the
    backend cannot append there; instead portable events are recorded into the activity log using
    the existing BackupEvent vocabulary with a ``portable`` leg marker. Never carries a secret.
    ``actor`` is the authenticated caller's identity (#560).
    """
    record_activity(
        audit,
        tenant_id,
        AuditEventType.BACKUP_COMPLETED if ok else AuditEventType.BACKUP_FAILED,
        actor=actor,
        actor_kind="user",
        description=description,
        details={"setting": "backup", "leg": "portable", "export_id": export_id},
    )


@router.post("/backup/export", response_model=BackupExportInfo)
def start_backup_export(
    request: Request, tenant: DrpOperator, audit: Audit, background: BackgroundTasks
) -> BackupExportInfo:
    """Start an ASYNC portable backup build and return immediately with status='building' (M12
    portable backup, Phase 1). Single-flight + rate-limited: 429 if a build is already running or
    one started in the last minute. The build is read-only (pg_dump + a read of files_root).
    Platform admins only (#613): the archive spans EVERY tenant's data."""
    import uuid

    from doktok_core.backup import export as export_mod

    export_dir = _export_dir(request)
    # Single-flight: never run two concurrent builds (they are heavy and write the same dir).
    if export_mod.is_build_in_progress(export_dir):
        raise HTTPException(status_code=429, detail="a backup export is already building")
    # Rate-limit: don't allow back-to-back rebuild storms.
    latest = export_mod.latest_export_status(export_dir)
    if latest is not None and latest.created_at is not None:
        age = (datetime.now(UTC) - latest.created_at).total_seconds()
        if age < _EXPORT_MIN_INTERVAL_SECONDS:
            raise HTTPException(
                status_code=429,
                detail=f"a backup export started {int(age)}s ago; "
                f"wait {_EXPORT_MIN_INTERVAL_SECONDS}s",
            )

    export_mod.sweep_stale_exports(
        export_dir
    )  # opportunistic TTL cleanup of old plaintext archives
    export_id = uuid.uuid4().hex
    paths = _export_paths(request, export_dir)
    settings = request.app.state.settings
    app_version = paths.app_version
    # Atomic single-flight claim (#629, F-24): the build slot is claimed HERE with a
    # create-exclusive lock, so a concurrent starter loses instantly - no check-then-act window
    # where parallel pg_dumps could start. The background task frees it in a finally.
    claim = export_mod.claim_build(export_dir, export_id, app_version)
    if claim is None:
        raise HTTPException(status_code=429, detail="a backup export is already building")

    def _run() -> None:
        try:
            result = export_mod.build_export(paths, export_id)
            ok = result.status == "ready"
            desc = (
                f"Portable backup export ready ({result.member_count} members)"
                if ok
                else f"Portable backup export failed: {result.error}"
            )
            _record_portable(
                audit, tenant.tenant_id, actor=caller, ok=ok, description=desc, export_id=export_id
            )
        finally:
            export_mod.release_build(export_dir)  # free the slot even on failure (#629)

    caller = actor_identity(tenant)
    background.add_task(_run)
    _record_portable(
        audit,
        tenant.tenant_id,
        actor=caller,
        ok=True,
        description="Portable backup export started",
        export_id=export_id,
    )
    _ = settings
    return BackupExportInfo(
        export_id=export_id,
        status="building",
        created_at=datetime.now(UTC),
        app_version=app_version,
    )


@router.get("/backup/export/status", response_model=BackupExportInfo)
def get_backup_export_status(
    request: Request, tenant: DrpOperator, export_id: str | None = Query(None)
) -> BackupExportInfo:
    """Poll the status of a portable backup build. With ``export_id`` returns that build; otherwise
    the most recent one. 404 if there is no matching build (M12 portable backup, Phase 1)."""
    _ = tenant
    from doktok_core.backup import export as export_mod

    export_dir = _export_dir(request)
    info = (
        export_mod.read_export_status(export_dir, export_id)
        if export_id
        else export_mod.latest_export_status(export_dir)
    )
    if info is None:
        raise HTTPException(status_code=404, detail="no such backup export")
    return info


@router.post("/backup/export/{export_id}/download")
def download_backup_export(
    export_id: str,
    request: Request,
    tenant: DrpOperator,
    audit: Audit,
    body: BackupExportDownloadRequest,
) -> StreamingResponse:
    """Stream the staged plaintext archive through ``openssl enc`` and return the AES-256
    ciphertext (M12 portable backup, Phase 1). POST so the passphrase is in the body, never a
    URL/log. The passphrase is piped to openssl on stdin and is never written to disk or logged.
    The download filename ends ``.tgz.enc``; decrypt with ``openssl enc -d -aes-256-cbc -pbkdf2
    -iter 600000 -md sha256 -salt -pass stdin -in <file> -out <plain>`` (F-17 #632). The staged
    plaintext archive is discarded when the stream finishes (F-20 #634)."""
    from doktok_core.backup import export as export_mod

    export_dir = _export_dir(request)
    info = export_mod.read_export_status(export_dir, export_id)
    if info is None or info.status != "ready":
        raise HTTPException(status_code=404, detail="backup export is not ready")
    staged = export_mod.staged_archive_path(export_dir, export_id)
    if not staged.exists():
        raise HTTPException(status_code=404, detail="backup export is not ready")

    stream = _encrypt_stream(staged, body.passphrase)

    def _stream_and_discard() -> Iterator[bytes]:
        # F-20 (#634): the staged PLAINTEXT archive (and its status file) must not linger until
        # the 24h TTL sweep once it has been downloaded - delete it when the response finishes,
        # whether the stream completed or the client disconnected.
        try:
            yield from stream
        finally:
            export_mod.discard_export(export_dir, export_id)

    ts = (info.created_at or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    filename = f"doktok-backup-{ts}.tgz.enc"
    _record_portable(
        audit,
        tenant.tenant_id,
        actor=actor_identity(tenant),
        ok=True,
        description="Portable backup export downloaded",
        export_id=export_id,
    )
    return StreamingResponse(
        _stream_and_discard(),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _encrypt_stream(staged: Path, passphrase: str) -> Iterator[bytes]:
    """Yield the AES-256 ciphertext of ``staged``.

    The staged plaintext is encrypted by ``openssl enc`` into a sibling temp file (``-in``/``-out``)
    with the passphrase piped on stdin as a single line (``-pass stdin``) - so the passphrase is
    never on the command line, never written to disk, and never logged. We then stream that temp
    ciphertext file out in bounded chunks and delete it (best-effort) when the response finishes, so
    neither plaintext nor ciphertext is ever buffered whole in memory. Encrypting to a file (rather
    than mixing the passphrase line and data on one stdin pipe) is the robust, openssl-version-
    portable invocation - the passphrase line can never be mistaken for archive bytes.
    """
    import subprocess
    import tempfile

    from doktok_core.backup import export as export_mod

    fd, enc_name = tempfile.mkstemp(dir=str(staged.parent), suffix=".enc")
    enc_path = Path(enc_name)
    os.close(fd)
    os.chmod(enc_path, 0o600)
    try:
        proc = subprocess.run(
            export_mod.encrypt_argv(staged, enc_path),
            input=(passphrase + "\n").encode("utf-8"),
            capture_output=True,
            timeout=600,
            check=False,
        )
        if proc.returncode != 0:
            enc_path.unlink(missing_ok=True)
            # openssl stderr can be empty or generic; never surface or log the passphrase.
            raise HTTPException(status_code=500, detail="failed to encrypt the backup export")
    except BaseException:
        enc_path.unlink(missing_ok=True)
        raise

    def _iter() -> Iterator[bytes]:
        try:
            with enc_path.open("rb") as fh:
                while chunk := fh.read(1024 * 1024):
                    yield chunk
        finally:
            enc_path.unlink(missing_ok=True)

    return _iter()


# --------------------------------------------------------------------------------------------------
# Portable one-file RESTORE (M12 portable restore, Phase 2: upload -> validate -> wipe -> import).
#
# Topology (LOCKED): the NON-destructive preview/validate runs IN THE BACKEND (it has openssl + the
# pg client). The DESTRUCTIVE apply runs via a ROOT systemd path-unit (deploy/restore-import.sh) -
# the backend NEVER execs root/docker; it only drops a fixed request file (the same argument-free
# request-file pattern as the on-demand drill), so a live backend never runs pg_restore --clean on
# the DB it is connected to. This is the most dangerous feature in the app; every guardrail matters.
# --------------------------------------------------------------------------------------------------

# Upload chunk size for streaming the multipart body to disk (never buffer the archive in memory).
_RESTORE_UPLOAD_CHUNK = 4 * 1024 * 1024


def _status_dir(request: Request) -> Path:
    """The host-written status dir (DRP sentinels + the restore status + the request files). This is
    the read-only-mounted backup dir's ``status/`` - the backend reads sentinels here and writes
    request files into ``status/requests/`` (a writable sub-path provisioned for it)."""
    settings = request.app.state.settings
    return Path(f"{settings.backup_dir.rstrip('/')}/status")


def _running_schema_version() -> int:
    """The running code's DB schema generation (latest migration number) for the restore version
    gate. Read from the shipped migrations dir; 0 (gate disabled) if it cannot be located."""
    from doktok_core.backup.schema import schema_version_from_migrations

    try:
        import doktok_storage_postgres.db as pg_db

        return schema_version_from_migrations(pg_db.MIGRATIONS_DIR)
    except Exception:  # noqa: BLE001 - a missing migrations dir disables the gate, never crashes
        return 0


def _record_restore(
    audit: AuditLogRepository,
    tenant_id: str,
    event_type: AuditEventType,
    *,
    actor: str,
    description: str,
    restore_id: str = "",
    staged_id: str = "",
) -> None:
    """Audit a restore lifecycle event into the activity log (M12 portable restore Phase 2). Never
    carries the passphrase, a secret, a DSN, or a host path - only ids + a short description.
    ``actor`` is the authenticated caller's identity (#560)."""
    record_activity(
        audit,
        tenant_id,
        event_type,
        actor=actor,
        actor_kind="user",
        description=description,
        details={
            "setting": "backup",
            "leg": "restore",
            "restore_id": restore_id,
            "staged_id": staged_id,
        },
    )


@router.post("/backup/restore/preview", response_model=RestorePreview)
async def preview_backup_restore(
    request: Request,
    tenant: DrpOperator,
    audit: Audit,
    file: Annotated[UploadFile, File()],
    passphrase: Annotated[str, Form(min_length=12, max_length=1024)],
) -> RestorePreview:
    """Upload + NON-destructively validate an encrypted portable archive (M12 portable restore
    Phase 2). Streams the upload to disk (never buffers it in memory), decrypts it with the
    passphrase (stdin only; never logged), safely extracts it behind the hostile-archive gate, and
    verifies the manifest + version compatibility. Returns a RestorePreview; on a hard failure
    ``ok`` is False with ``errors`` populated and NO apply is allowed. This route is EXEMPT from the
    global body-size limit and is capped instead by DOKTOK_MAX_RESTORE_GB (413 if larger)."""
    import uuid

    from doktok_core.backup import restore as restore_mod

    settings = request.app.state.settings
    export_dir = _export_dir(request)
    # Single-flight (#630, F-25): ONE staged validation at a time - concurrent previews would
    # stage N x (ciphertext + plaintext tgz + extracted tree) and exhaust the exports volume.
    # The slot is held for the whole preview and freed in the finally (also on errors).
    if not restore_mod.claim_preview(export_dir):
        raise HTTPException(status_code=429, detail="a restore preview is already in progress")
    try:
        staged_id = uuid.uuid4().hex
        sdir = restore_mod.staging_dir(export_dir, staged_id)
        enc = restore_mod.upload_path(export_dir, staged_id)
        # A non-positive cap means "uploads disabled" (0 bytes allowed -> any upload is a 413).
        max_bytes = max(0, settings.max_restore_gb) * 1024 * 1024 * 1024

        # Opportunistic TTL cleanup of old decrypted trees.
        restore_mod.sweep_stale_restores(export_dir)

        # Stream the upload to disk in bounded chunks, enforcing the size cap as we go (a
        # client can lie about Content-Length, so cap the streamed bytes, not the header).
        try:
            sdir.mkdir(parents=True, exist_ok=True)
            os.chmod(sdir, 0o700)
            written = 0
            fd = os.open(enc, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                with os.fdopen(fd, "wb") as out:
                    while chunk := await file.read(_RESTORE_UPLOAD_CHUNK):
                        written += len(chunk)
                        if written > max_bytes:
                            raise HTTPException(
                                status_code=413,
                                detail=(
                                    f"upload exceeds the {settings.max_restore_gb} GB restore limit"
                                ),
                            )
                        out.write(chunk)
            finally:
                await file.close()
        except HTTPException:
            restore_mod.discard_staged(export_dir, staged_id)
            raise
        except OSError:
            restore_mod.discard_staged(export_dir, staged_id)
            raise HTTPException(status_code=503, detail="could not stage the upload") from None

        # Flip the status sentinel to 'validating' (best-effort) so the UI poll sees the work.
        restore_mod.write_restore_status(
            _status_dir(request), state="validating", step="validate", restore_id=staged_id
        )

        # The multi-GB decrypt + extract + hash used to run synchronously in this async
        # handler, stalling the event loop for minutes (#623, F-11). It runs in a worker thread
        # instead; the streamed upload above already uses async IO.
        result = await run_in_threadpool(
            restore_mod.validate_staged_upload,
            export_dir,
            staged_id,
            passphrase,
            secrets_key=settings.secrets_key,
            running_schema_version=_running_schema_version(),
            actor=actor_identity(tenant),
            allow_break_glass=settings.backup_restore_break_glass,
        )
        # Restore the status to idle after a NON-destructive preview (nothing was applied).
        restore_mod.write_restore_status(_status_dir(request), state="idle")

        _record_restore(
            audit,
            tenant.tenant_id,
            AuditEventType.RESTORE_PREVIEWED,
            actor=actor_identity(tenant),
            description=(
                f"Portable restore previewed: {'valid' if result.ok else 'rejected'} "
                f"({result.member_count} members)"
            ),
            staged_id=staged_id,
        )
        return RestorePreview(
            staged_id=staged_id,
            ok=result.ok,
            compatible=result.compatible,
            app_version=result.app_version,
            pg_version=result.pg_version,
            created_at=result.created_at,
            member_count=result.member_count,
            total_bytes=result.total_bytes,
            secrets_key_match=result.secrets_key_match,
            warnings=result.warnings,
            errors=result.errors,
        )
    finally:
        restore_mod.release_preview(export_dir)


@router.post("/backup/restore/{staged_id}/apply", response_model=RestoreResult)
def apply_backup_restore(
    staged_id: str,
    body: RestoreApplyRequest,
    request: Request,
    tenant: DrpOperator,
    audit: Audit,
) -> RestoreResult:
    """Trigger the DESTRUCTIVE apply of a PRE-VALIDATED staged archive (M12 portable restore Phase
    2). Requires ``confirm:true`` (422 otherwise; confirm-to-destroy) and a staged_id that passed
    preview (404/409 otherwise). Single-flight: 409 if a restore is already applying. The backend
    NEVER runs the destructive import - it drops a fixed request file the root systemd path-unit
    consumes; the apply is async and the UI polls GET /backup/restore/status."""
    import json as _json
    import uuid

    from doktok_core.backup import restore as restore_mod

    if not body.confirm:
        raise HTTPException(status_code=422, detail="confirm must be true to apply a restore")

    export_dir = _export_dir(request)
    validated_by = restore_mod.validated_actor(export_dir, staged_id)
    if validated_by is None:
        # Either it never existed, or it failed preview (the tree is cleaned on failure).
        raise HTTPException(
            status_code=409, detail="no validated staged restore with that id; run preview first"
        )
    # F-34 (#646): the destructive apply is bound to the operator who validated the preview -
    # possession of the staged_id alone is not enough for another platform admin to fire it.
    if validated_by != actor_identity(tenant):
        raise HTTPException(
            status_code=403,
            detail="this staged restore was validated by another platform admin; "
            "re-run the preview as the same operator",
        )

    import contextlib
    import fcntl
    import tempfile as _tempfile
    import time as _time

    status_dir = _status_dir(request)
    requests_dir = status_dir / "requests"
    request_file = requests_dir / "restore.request"
    restore_json = status_dir / "restore.json"

    def _unit_active() -> bool:
        import subprocess as _sp

        try:
            proc = _sp.run(
                ["systemctl", "is-active", "doktok-restore-import-ondemand.service"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, _sp.SubprocessError):
            return False
        return proc.returncode == 0 and proc.stdout.strip() in ("active", "activating")

    def _lock_free() -> bool:
        default_lock = "/run/doktok-restore-import.lock"
        lock_path = Path(os.environ.get("DOKTOK_RESTORE_LOCK_FILE", default_lock))
        if not os.access(lock_path.parent, os.W_OK):
            lock_path = status_dir / ".restore-import.lock"
        try:
            fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        except OSError:
            return True
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fd, fcntl.LOCK_UN)
            return True
        except OSError:
            return False
        finally:
            os.close(fd)

    def _age_s(raw_ts: str, path: Path) -> float:
        now = _time.time()
        if raw_ts:
            with contextlib.suppress(ValueError):
                ts = datetime.fromisoformat(raw_ts.replace("Z", "+00:00")).timestamp()
                return max(0.0, now - ts)
        with contextlib.suppress(OSError):
            return max(0.0, now - path.stat().st_mtime)
        return 1e9

    def _atomic_json(path: Path, payload: dict[str, Any], mode: int) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = _tempfile.mkstemp(dir=str(path.parent), prefix=".restore-", suffix=".tmp")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(_json.dumps(payload))
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, mode)
            os.replace(tmp, path)
            with contextlib.suppress(OSError):
                dfd = os.open(str(path.parent), os.O_RDONLY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
        except BaseException:
            with contextlib.suppress(OSError):
                tmp.unlink(missing_ok=True)
            raise

    # Single-flight: refuse while unit active or state is fresh; reconcile stale applying/queued
    # (unit inactive + age past timeout) instead of wedging in 409 forever (#1228).
    current = restore_mod.read_restore_status(status_dir)
    try:
        raw_status = _json.loads(restore_json.read_text(encoding="utf-8"))
        if not isinstance(raw_status, dict):
            raw_status = {}
    except (OSError, ValueError):
        raw_status = {}
    cur_state = str(current.get("state", ""))
    cur_step = str(current.get("step", ""))
    unit_active = _unit_active()
    lock_free = _lock_free()
    busy = unit_active or not lock_free
    req_age = _age_s("", request_file)
    if request_file.exists() and (busy or req_age < 30.0):
        raise HTTPException(status_code=409, detail="a restore is already in progress")
    if cur_state in ("applying", "queued"):
        timeout_s = 30.0 if (cur_state == "queued" or cur_step == "queued") else 90.0
        ts_val = str(raw_status.get("updated_at") or current.get("started_at") or "")
        state_age = _age_s(ts_val, restore_json)
        if busy or state_age < timeout_s:
            raise HTTPException(status_code=409, detail="a restore is already in progress")

    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    restore_id = uuid.uuid4().hex
    try:
        requests_dir.mkdir(parents=True, exist_ok=True)
        # Write status BEFORE request: systemd PathExists= can fire the moment request appears.
        # `applying` + step `queued` stays in _VALID_STATES; script flips step after holding flock.
        _atomic_json(
            restore_json,
            {
                "state": "applying",
                "step": "queued",
                "detail": "restore request queued",
                "restore_id": restore_id,
                "request_id": restore_id,
                "started_at": now_iso,
                "updated_at": now_iso,
                "finished_at": "",
            },
            0o644,
        )
        # The request file carries ONLY ids/timestamps (no passphrase/DSN). 0600, atomic replace.
        payload = {
            "staged_id": staged_id,
            "restore_id": restore_id,
            "request_id": restore_id,
            "requested_at": now_iso,
            "actor": tenant.tenant_id,
        }
        _atomic_json(request_file, payload, 0o600)
    except OSError:
        restore_mod.write_restore_status(
            status_dir,
            state="failed",
            step="queue",
            detail="could not write restore request",
            restore_id=restore_id,
        )
        raise HTTPException(status_code=503, detail="could not queue the restore request") from None
    _record_restore(
        audit,
        tenant.tenant_id,
        AuditEventType.RESTORE_REQUESTED,
        actor=actor_identity(tenant),
        description="Portable restore requested (destructive apply queued)",
        restore_id=restore_id,
        staged_id=staged_id,
    )
    return RestoreResult(
        accepted=True,
        restore_id=restore_id,
        detail="restore queued; the system will enter maintenance and apply it",
    )


@router.get("/backup/restore/status", response_model=RestoreStatus)
def get_backup_restore_status(request: Request, tenant: Tenant) -> RestoreStatus:
    """Poll the current portable-restore state (M12 portable restore Phase 2). Sourced from the
    host-written ``restore.json`` sentinel OUTSIDE Postgres (the DB is rewritten mid-restore, so a
    DB-backed status would be unreadable/rolled-back). Returns idle when nothing is in flight."""
    _ = tenant
    from doktok_core.backup import restore as restore_mod

    status_dir = _status_dir(request)
    raw = restore_mod.read_restore_status(status_dir)
    extra = drp_support.read_json_object(status_dir / "restore.json") or {}
    kind_val = extra.get("kind")

    def _ts(value: str) -> datetime | None:
        if not value:
            return None
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None

    return RestoreStatus(
        state=raw["state"],
        step=raw["step"],
        detail=raw["detail"],
        restore_id=raw["restore_id"],
        started_at=_ts(raw.get("started_at", "")),
        finished_at=_ts(raw.get("finished_at", "")),
        kind=kind_val if isinstance(kind_val, str) else "",
        progress=drp_support.restore_progress(extra.get("progress")),
        steps=drp_support.restore_steps(extra.get("steps")),
    )
