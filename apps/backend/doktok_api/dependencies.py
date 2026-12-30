"""FastAPI dependencies: tenant authentication and lazy composition.

``require_tenant`` enforces bearer-token auth and resolves the caller's tenant (ADR-0008).
Repositories are resolved from the app's DI registry; if nothing is bound (production),
Postgres-backed repositories are created lazily on first use over a single shared database handle,
so the health endpoint and tests that inject in-memory repositories never touch a database.
"""

from __future__ import annotations

import copy
import logging
import os
import threading
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Annotated, Any, cast

from doktok_contracts.ports import (
    AppSettingsRepository,
    AuditLogRepository,
    CategoryRepository,
    ChatModelProvider,
    ChatThreadRepository,
    ChunkRepository,
    DocumentFavoriteRepository,
    DocumentNoteRepository,
    DocumentRepository,
    EmbeddingProjectionRepository,
    EmbeddingProvider,
    EntityMergeAdjudicator,
    EntityRepository,
    FeatureRepository,
    GraphRetriever,
    IngestionJobRepository,
    KnowledgeGraphRepository,
    MemoryRepository,
    ProjectionRequestRepository,
    RagAnswerer,
    RecordRepository,
    Reranker,
    Retriever,
    StatsRepository,
    TagRepository,
    TenantRegistry,
    UserPreferenceRepository,
)
from doktok_contracts.schemas import AiPurposeSettings, TenantContext
from doktok_core.knowledge_graph.adjudication import EgressGuardedEntityMergeAdjudicator
from doktok_core.security.auth import resolve_credential
from doktok_core.security.egress import (
    EgressBlocked,
    openai_egress_allowed,
    purpose_requires_egress,
    url_requires_egress,
)
from doktok_core.security.roles import Role, parse_role, role_at_least
from doktok_core.settings.effective import (
    effective_ai_settings,
    effective_openai_api_key,
    effective_tenant_no_egress,
)
from fastapi import Depends, Header, HTTPException, Request, status

if TYPE_CHECKING:
    from doktok_contracts.ports import LongTermMemoryService
    from doktok_core.config import Settings
    from doktok_core.memory.service import MemoryStatusTracker
    from doktok_core.tools import ToolRegistry
    from doktok_core.visualizations.map_service import EmbeddingMapService
    from doktok_storage_postgres import Database, PostgresSearchHistoryRepository

logger = logging.getLogger("doktok.api")

_BEARER_PREFIX = "Bearer "


def require_tenant(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> TenantContext:
    """Authenticate the request and return its tenant. Fail-closed if no auth is configured.

    Resolution tries the DB-backed registry first (hashed ``api_tokens`` lookup, #554) and falls
    back to the static ``DOKTOK_TENANT_TOKENS`` map (ADR-0008). The registry is opt-in: only used
    when one has been registered (e.g. a DB-backed deployment), so static-only deployments keep
    their exact prior behavior.
    """
    tokens = request.app.state.settings.tenant_tokens
    registry = _maybe_tenant_registry(request)
    if not tokens and registry is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="authentication is not configured (set DOKTOK_TENANT_TOKENS)",
        )
    if not authorization or not authorization.startswith(_BEARER_PREFIX):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="missing bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    presented = authorization[len(_BEARER_PREFIX) :]
    resolution = resolve_credential(
        presented,
        registry=registry,
        static_tokens=tokens,
        jwt_secret=effective_jwt_secret(request.app.state.settings),
    )
    if resolution is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    # Deactivation enforcement (#557): a credential that resolves to a specific user is only valid
    # while that user is active. This is the authoritative revocation lever - it blocks a
    # deactivated (or not-yet-accepted 'invited') user's session JWT AND api-tokens immediately,
    # regardless of token TTL. Tenant-scoped tokens (no user) and registry-less deployments skip it.
    # Platform tier (#700): the flag is True ONLY for host-provisioned static tokens - the
    # platform surfaces are host-console territory (scripts use the static token); a user-bound
    # credential (session JWT / user api token) never is, so the deactivation check below is the
    # only use of the fetched user row.
    platform_admin = resolution.via == "static"
    if resolution.user_id is not None and registry is not None:
        user = registry.get_user(resolution.tenant_id, resolution.user_id)
        if user is None or user.status != "active":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="user is not active",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if resolution.via == "jwt":
            # Session revocation on password reset (#1137): a JWT carries the token_version minted
            # at login (absent on pre-upgrade tokens = 0). A password change bumps the user's
            # stored token_version, immediately invalidating every older JWT regardless of TTL.
            from doktok_core.security.sessions import session_token_version

            current_version = session_token_version(
                registry, resolution.tenant_id, resolution.user_id
            )
            if int(resolution.token_version or 0) != current_version:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="session is no longer valid",
                    headers={"WWW-Authenticate": "Bearer"},
                )
    from doktok_core.logging_setup import tenant_id_var

    tenant_id_var.set(resolution.tenant_id)  # correlate log lines by tenant (APP-12)
    return TenantContext(
        tenant_id=resolution.tenant_id,
        user_id=resolution.user_id,
        platform_admin=platform_admin,
        token_role=resolution.role,
        token_id=resolution.token_id,
        via=resolution.via,
    )


MIN_JWT_SECRET_BYTES = 32  # HS256 keys below this are offline-crackable (F-35)

# Environments where a weak JWT secret is tolerated (never wedge a local-first dev box or the
# test suite); everywhere else a short dedicated secret disables login entirely (F-35, #647).
WEAK_SECRET_EXEMPT_ENVS = frozenset({"local", "dev", "test"})


def effective_jwt_secret(settings: object) -> str:
    """The secret used to sign/verify login session JWTs (#555): the dedicated
    ``DOKTOK_AUTH_JWT_SECRET`` if set, else the purpose-separated ``jwt`` subkey of
    ``DOKTOK_SECRETS_KEY`` (#631, F-16 - not the raw master key), else empty (login disabled).

    F-35 (#647): a dedicated secret shorter than :data:`MIN_JWT_SECRET_BYTES` is
    offline-crackable from a single captured token. Outside ``WEAK_SECRET_EXEMPT_ENVS`` it is
    refused here - returned as empty, so neither issuing nor verification can use it (login
    reports 503; API/static tokens keep working). The derived jwt subkey is always 32 bytes, so
    only the dedicated secret can trip this gate.
    """
    dedicated = getattr(settings, "auth_jwt_secret", "")
    if dedicated:
        env = getattr(settings, "env", "local")
        if env not in WEAK_SECRET_EXEMPT_ENVS and len(dedicated.encode()) < MIN_JWT_SECRET_BYTES:
            return ""
        return dedicated
    fallback = getattr(settings, "secrets_key", "")
    if not fallback:
        return ""
    import base64

    from doktok_core.security.keys import derive_key

    return base64.urlsafe_b64encode(derive_key(fallback, "jwt")).decode("ascii")


def require_user(tenant: Annotated[TenantContext, Depends(require_tenant)]) -> TenantContext:
    """Like :func:`require_tenant`, but requires an authenticated *user* identity (#555).

    A user-scoped session JWT or a user-bound API token carries ``user_id``; a tenant-scoped static
    token (``DOKTOK_TENANT_TOKENS``) does not. Routes that must attribute an action to a person
    (per-user preferences #558, audit actor #560) depend on this and reject the tenant-only case
    with 403 rather than silently acting without a user.
    """
    if tenant.user_id is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="user authentication required (log in via /api/v1/auth/login)",
        )
    return tenant


def _maybe_tenant_registry(request: Request) -> TenantRegistry | None:
    """The registered ``TenantRegistry``, or ``None`` if none is wired (static-only deployment).

    Deliberately does NOT build one on demand: the auth path must not require a database for
    static-token deployments. A DB-backed deployment registers the registry at startup (or via
    :func:`get_tenant_registry`) to activate the ``api_tokens`` resolution path.
    """
    registry = request.app.state.registry
    if registry.is_registered(TenantRegistry):
        return cast(TenantRegistry, registry.resolve(TenantRegistry))
    return None


def get_tenant_registry(request: Request) -> TenantRegistry:
    """DB-backed ``TenantRegistry`` (lazy build + register) for admin/auth routes (#554)."""
    registry = request.app.state.registry
    if registry.is_registered(TenantRegistry):
        return cast(TenantRegistry, registry.resolve(TenantRegistry))

    from doktok_storage_postgres import PostgresTenantRegistry

    tenant_registry = PostgresTenantRegistry(_get_database(request))
    registry.register(TenantRegistry, tenant_registry)
    return tenant_registry


_DB_LOCK = threading.Lock()


def open_database(settings: Settings) -> Database:
    """Create + migrate + seed the shared DB pool (APP-2). Used by the request-time lazy path
    (:func:`_get_database`) and the startup pre-warm (#637, F-23)."""
    from doktok_core.settings.bootstrap import seed_ai_settings
    from doktok_storage_postgres import Database, PostgresAppSettingsRepository, migrate

    # Size the pool to expected concurrency: sync routes each hold a connection during a slow
    # Ollama call, so the default (4) starves under a handful of concurrent requests.
    database = Database(settings.database_url, max_size=settings.api_db_pool_size)
    migrate(database)
    # Headless bootstrap: seed the AI provider split from env on a fresh DB (APP-2).
    seed_ai_settings(
        PostgresAppSettingsRepository(database, secrets_key=settings.secrets_key), settings
    )
    return database


def _get_database(request: Request) -> Database:
    database: Database | None = getattr(request.app.state, "database", None)
    if database is not None:
        return database
    # Guard creation so concurrent first-requests don't each build a pool + run migrate twice
    # (double-checked: re-read state inside the lock).
    with _DB_LOCK:
        database = getattr(request.app.state, "database", None)
        if database is None:
            database = open_database(request.app.state.settings)
            request.app.state.database = database
    return database


def get_job_repository(request: Request) -> IngestionJobRepository:
    registry = request.app.state.registry
    if registry.is_registered(IngestionJobRepository):
        return cast(IngestionJobRepository, registry.resolve(IngestionJobRepository))

    from doktok_storage_postgres import PostgresIngestionJobRepository

    repository = PostgresIngestionJobRepository(_get_database(request))
    registry.register(IngestionJobRepository, repository)
    return repository


def get_document_repository(request: Request) -> DocumentRepository:
    registry = request.app.state.registry
    if registry.is_registered(DocumentRepository):
        return cast(DocumentRepository, registry.resolve(DocumentRepository))

    from doktok_storage_postgres import PostgresDocumentRepository

    repository = PostgresDocumentRepository(_get_database(request))
    registry.register(DocumentRepository, repository)
    return repository


def get_document_note_repository(request: Request) -> DocumentNoteRepository:
    registry = request.app.state.registry
    if registry.is_registered(DocumentNoteRepository):
        return cast(DocumentNoteRepository, registry.resolve(DocumentNoteRepository))

    from doktok_storage_postgres import PostgresDocumentNoteRepository

    repository = PostgresDocumentNoteRepository(_get_database(request))
    registry.register(DocumentNoteRepository, repository)
    return repository


def get_tag_repository(request: Request) -> TagRepository:
    registry = request.app.state.registry
    if registry.is_registered(TagRepository):
        return cast(TagRepository, registry.resolve(TagRepository))

    from doktok_storage_postgres import PostgresTagRepository

    repository = PostgresTagRepository(_get_database(request))
    registry.register(TagRepository, repository)
    return repository


def history_principal(tenant: TenantContext) -> str | None:
    """Principal key for per-user search history (#1203): ``tenant.user_id`` for named users;
    ``token:<token_id>`` when a token caller carries a specific token id; ``None`` for pure
    operator tokens with neither (never recorded in search history)."""
    if tenant.user_id:
        return tenant.user_id
    token_id = getattr(tenant, "token_id", None)
    if isinstance(token_id, str) and token_id:
        return f"token:{token_id}"
    return None


def memory_principal(tenant: TenantContext) -> str:
    """Principal key for personal long-term memory (#1255), matching ``preference_subject``:
    ``tenant.user_id`` for named users (incl. user-bound tokens), ``token:<token_id>`` for a
    specific DB API token without a user, and ``tenant.tenant_id`` only for operator/static
    callers with neither. Pass this as ``user_id`` to ``LongTermMemoryService`` so every pool
    (chat recall, auto-learn, Memory tab) resolves the same ``scope_user_id``."""
    if tenant.user_id is not None:
        return tenant.user_id
    if tenant.token_id and tenant.via != "static":
        return f"token:{tenant.token_id}"
    return tenant.tenant_id


def get_document_favorite_repository(request: Request) -> DocumentFavoriteRepository:
    registry = request.app.state.registry
    if registry.is_registered(DocumentFavoriteRepository):
        return cast(DocumentFavoriteRepository, registry.resolve(DocumentFavoriteRepository))

    from doktok_core.documents.favorites_inmemory import InMemoryDocumentFavoriteRepository
    from doktok_core.documents.inmemory import InMemoryDocumentRepository

    doc_repo = (
        registry.resolve(DocumentRepository) if registry.is_registered(DocumentRepository) else None
    )
    if isinstance(doc_repo, InMemoryDocumentRepository):
        mem_repo = InMemoryDocumentFavoriteRepository()
        registry.register(DocumentFavoriteRepository, mem_repo)
        return mem_repo

    from doktok_storage_postgres import PostgresDocumentFavoriteRepository
    from doktok_storage_postgres.repositories import PostgresDocumentRepository

    # Reuse the document repository's Database pool when Postgres-backed so a custom injected
    # repository (custom DSN in tests or multi-pool setups) never opens a mismatched second pool.
    db = doc_repo.db if isinstance(doc_repo, PostgresDocumentRepository) else _get_database(request)
    repository = PostgresDocumentFavoriteRepository(db)
    registry.register(DocumentFavoriteRepository, repository)
    return repository


def get_search_history_repository(request: Request) -> PostgresSearchHistoryRepository:
    from doktok_storage_postgres import PostgresSearchHistoryRepository

    return PostgresSearchHistoryRepository(_get_database(request))


def get_search_history_provider(
    request: Request,
) -> Callable[[], PostgresSearchHistoryRepository]:
    """Lazy provider so ``GET /search`` never opens a DB pool when recording is skipped
    (``record=false``, ``incognito=true``, or a principal-less operator token)."""

    def _load() -> PostgresSearchHistoryRepository:
        return get_search_history_repository(request)

    return _load


def get_audit_repository(request: Request) -> AuditLogRepository:
    registry = request.app.state.registry
    if registry.is_registered(AuditLogRepository):
        return cast(AuditLogRepository, registry.resolve(AuditLogRepository))

    from doktok_storage_postgres import PostgresAuditLogRepository

    repository = PostgresAuditLogRepository(_get_database(request))
    registry.register(AuditLogRepository, repository)
    return repository


def get_user_preference_repository(request: Request) -> UserPreferenceRepository:
    registry = request.app.state.registry
    if registry.is_registered(UserPreferenceRepository):
        return cast(UserPreferenceRepository, registry.resolve(UserPreferenceRepository))

    from doktok_storage_postgres import PostgresUserPreferenceRepository

    repository = PostgresUserPreferenceRepository(_get_database(request))
    registry.register(UserPreferenceRepository, repository)
    return repository


def get_entity_repository(request: Request) -> EntityRepository:
    registry = request.app.state.registry
    if registry.is_registered(EntityRepository):
        return cast(EntityRepository, registry.resolve(EntityRepository))

    from doktok_storage_postgres import PostgresEntityRepository

    repository = PostgresEntityRepository(_get_database(request))
    registry.register(EntityRepository, repository)
    return repository


def get_knowledge_graph_repository(request: Request) -> KnowledgeGraphRepository:
    registry = request.app.state.registry
    if registry.is_registered(KnowledgeGraphRepository):
        return cast(KnowledgeGraphRepository, registry.resolve(KnowledgeGraphRepository))

    from doktok_storage_postgres import PostgresKnowledgeGraphRepository

    repository = PostgresKnowledgeGraphRepository(_get_database(request))
    registry.register(KnowledgeGraphRepository, repository)
    return repository


def get_retriever(request: Request) -> Retriever:
    registry = request.app.state.registry
    if registry.is_registered(Retriever):
        return cast(Retriever, registry.resolve(Retriever))

    from doktok_provider_ollama import OllamaEmbeddingProvider
    from doktok_retrieval_hybrid import HybridPostgresRetriever

    settings = request.app.state.settings
    # Per-purpose Ollama URL override (M13 #369): embeddings can target a different Ollama host.
    embedding = get_app_settings_repository(request).get_ai_settings().embedding
    embedding_url = embedding.ollama_base_url or settings.ollama_base_url
    retriever = HybridPostgresRetriever(
        _get_database(request),
        OllamaEmbeddingProvider(
            settings.embedding_model,
            embedding_url,
            timeout=settings.rag_timeout_seconds,
            keep_alive=settings.embedding_keep_alive,
            num_ctx=settings.embedding_num_ctx,
        ),
    )
    registry.register(Retriever, retriever)
    return retriever


def _build_chat_model_for_purpose(
    request: Request, cfg: AiPurposeSettings, label: str
) -> ChatModelProvider:
    """Build a chat model for one AI purpose (rag / keg / ...) for the CALLER'S tenant: tenant
    override -> console global -> env defaults, honoring tenant egress posture."""
    from doktok_core.settings.catalog import ollama_think_for, openai_reasoning_effort

    settings = request.app.state.settings
    app_settings = get_app_settings_repository(request)
    tenant = require_tenant(request, request.headers.get("authorization"))
    openai_key = effective_openai_api_key(app_settings, tenant.tenant_id, settings)
    no_egress = effective_tenant_no_egress(app_settings, tenant.tenant_id, settings)
    use_openai = openai_egress_allowed(key=openai_key, no_egress=no_egress)
    model_provider: ChatModelProvider
    if no_egress and purpose_requires_egress(
        cfg.provider, cfg.ollama_base_url, default_url=settings.ollama_base_url
    ):
        logger.error("%s destination is off-host but DOKTOK_NO_EGRESS is on; blocked", label)
        return EgressBlocked(label)
    if cfg.provider == "openai" and use_openai:
        from doktok_provider_openai import OpenAiChatModelProvider

        effort = openai_reasoning_effort(cfg.reasoning, cfg.model)
        model_provider = OpenAiChatModelProvider(
            cfg.model,
            openai_key,
            base_url=settings.openai_base_url,
            timeout=settings.rag_timeout_seconds,
            reasoning_effort=effort,
        )
    else:
        from doktok_provider_ollama import OllamaChatModelProvider

        if cfg.provider == "openai":
            reason = (
                "no-egress is on; refusing to egress"
                if openai_key and no_egress
                else "no API key is configured"
            )
            logger.warning(
                "%s is set to OpenAI %s but %s; falling back to the local default model %s",
                label,
                cfg.model,
                reason,
                settings.default_model,
            )
        model = cfg.model if cfg.provider == "ollama" else settings.default_model
        model_provider = OllamaChatModelProvider(
            model,
            cfg.ollama_base_url or settings.ollama_base_url,
            timeout=settings.rag_timeout_seconds,
            num_ctx=cfg.num_ctx,
            keep_alive=settings.chat_keep_alive,
            think=ollama_think_for(cfg.reasoning, model, structured=False),
        )
    return model_provider


def _build_rag_chat_model(request: Request) -> ChatModelProvider:
    """Chat model for RAG/interrogation built for the caller's tenant (epic #708)."""
    app_settings = get_app_settings_repository(request)
    tenant = require_tenant(request, request.headers.get("authorization"))
    rag = effective_ai_settings(app_settings, tenant.tenant_id, request.app.state.settings).rag
    return _build_chat_model_for_purpose(request, rag, "Document interrogation")


def get_chat_context_limit(request: Request) -> int:
    """Token context budget for chat history/tool packing on the tenant's effective chat model.

    Uses effective rag.num_ctx rather than env chat_num_ctx (32,768), which ignored a larger
    num_ctx chosen for gpt-6-luna (or any larger-window model) in Model Stack (#1300)."""
    settings = request.app.state.settings
    registry = request.app.state.registry
    # Same rule as get_quick_model: tests injecting a fake ChatModelProvider have no Postgres DB
    # (and often strip DOKTOK_DATABASE_URL, leaving default localhost:5433) -> never open a DB pool.
    if registry.is_registered(ChatModelProvider):
        return int(settings.chat_num_ctx)
    app_settings = get_app_settings_repository(request)
    tenant = require_tenant(request, request.headers.get("authorization"))
    rag = effective_ai_settings(app_settings, tenant.tenant_id, settings).rag
    return rag.num_ctx if rag.num_ctx > 0 else settings.chat_num_ctx


def get_quick_model(request: Request) -> ChatModelProvider:
    """Fast model for question understanding and quick chat (``ai_settings.quick`` purpose).

    Respects a registry-registered ``ChatModelProvider`` so unit tests injecting a fake model
    never touch external providers.
    """
    registry = request.app.state.registry
    if registry.is_registered(ChatModelProvider):
        return cast(ChatModelProvider, registry.resolve(ChatModelProvider))
    settings = request.app.state.settings
    app_settings = get_app_settings_repository(request)
    tenant = require_tenant(request, request.headers.get("authorization"))
    quick_cfg = effective_ai_settings(app_settings, tenant.tenant_id, settings).quick
    return _build_chat_model_for_purpose(request, quick_cfg, "Quick chat understanding")


def get_configured_reranker(request: Request) -> Reranker:
    """Resolve the reranker without ever silently loading the 4B local model or doing LLM listwise
    reranking for ``qwen-reranker``:

    - ``llm`` / ``ollama``: explicit LLM listwise reranker (opt-in).
    - otherwise (``qwen-reranker``, ``cohere``): Cohere Reranker API when an API key is set and
      egress is permitted, else ``RrfPassthroughReranker`` (keeps retrieval RRF order, zero LLM).
    """
    registry = request.app.state.registry
    if registry.is_registered(Reranker):
        return cast(Reranker, registry.resolve(Reranker))

    from doktok_core.rag.reranker import LlmReranker, RrfPassthroughReranker
    from doktok_provider_reranker import CohereReranker

    settings = request.app.state.settings
    app_settings = get_app_settings_repository(request)
    tenant = require_tenant(request, request.headers.get("authorization"))
    ai_settings = effective_ai_settings(app_settings, tenant.tenant_id, settings)
    provider = (ai_settings.rerank.provider or "").lower()
    no_egress = effective_tenant_no_egress(app_settings, tenant.tenant_id, settings)
    if provider in ("llm", "ollama"):
        rag = ai_settings.rag
        openai_key = effective_openai_api_key(app_settings, tenant.tenant_id, settings)
        use_openai = openai_egress_allowed(key=openai_key, no_egress=no_egress)
        if rag.provider == "openai" and use_openai:
            rerank_model: ChatModelProvider = _build_rag_chat_model(request)
        else:
            from doktok_provider_ollama import OllamaChatModelProvider

            model = rag.model if rag.provider == "ollama" else settings.default_model
            rerank_model = OllamaChatModelProvider(
                settings.rerank_model or model,
                rag.ollama_base_url or settings.ollama_base_url,
                timeout=settings.rag_timeout_seconds,
                num_ctx=rag.num_ctx,
                num_predict=settings.rerank_num_predict,
                keep_alive=settings.chat_keep_alive,
            )
        return LlmReranker(rerank_model)

    cohere_key = settings.cohere_api_key or os.environ.get("COHERE_API_KEY")
    if cohere_key and not no_egress:
        return cast(
            Reranker,
            CohereReranker(
                settings.cohere_rerank_model,
                cohere_key,
                base_url=settings.cohere_base_url,
            ),
        )
    return RrfPassthroughReranker()


def get_configured_graph_retriever(request: Request) -> GraphRetriever:
    from doktok_core.knowledge_graph.retrieval import DefaultGraphRetriever

    return DefaultGraphRetriever(
        get_knowledge_graph_repository(request),
        documents=get_document_repository(request),
    )


def get_chat_model(request: Request) -> ChatModelProvider:
    registry = request.app.state.registry
    if registry.is_registered(ChatModelProvider):
        return cast(ChatModelProvider, registry.resolve(ChatModelProvider))
    # No cross-request caching: the model is tenant-specific now (epic #708), so a cached build
    # would leak one tenant's stack into another's. Building a provider wrapper is cheap.
    return _build_rag_chat_model(request)


def get_rag_answerer(request: Request) -> RagAnswerer:
    registry = request.app.state.registry
    if registry.is_registered(RagAnswerer):
        return cast(RagAnswerer, registry.resolve(RagAnswerer))

    from doktok_core.rag.answerer import DefaultRagAnswerer

    settings = request.app.state.settings
    # The caller's tenant-effective model stack (epic #708): tenant override -> console global ->
    # env defaults, and the tenant's own egress posture.
    chat_model = _build_rag_chat_model(request)
    # KAG Phase 3 (additive): a deterministic graph retriever fuses an entity-neighborhood / path
    # subgraph into retrieval on relational questions; non-relational turns are unaffected.
    from doktok_core.knowledge_graph.retrieval import DefaultGraphRetriever

    graph_retriever = DefaultGraphRetriever(
        get_knowledge_graph_repository(request),
        documents=get_document_repository(request),
    )
    reranker = get_configured_reranker(request)
    answerer = DefaultRagAnswerer(
        get_retriever(request),
        chat_model,
        reranker=reranker,
        retrieve_k=settings.rag_retrieve_k,
        min_score=settings.rag_min_score,
        rerank_min_relevance=settings.rerank_min_relevance,
        graph_retriever=graph_retriever,
    )
    # No registry cache: the answerer is tenant-specific (epic #708), so a cached build would leak
    # one tenant's model into another tenant's chat. Provider wrappers are cheap to rebuild.
    return answerer


def get_feature_repository(request: Request) -> FeatureRepository:
    registry = request.app.state.registry
    if registry.is_registered(FeatureRepository):
        return cast(FeatureRepository, registry.resolve(FeatureRepository))

    from doktok_storage_postgres import PostgresFeatureRepository

    repository = PostgresFeatureRepository(_get_database(request))
    registry.register(FeatureRepository, repository)
    return repository


def get_category_repository(request: Request) -> CategoryRepository:
    registry = request.app.state.registry
    if registry.is_registered(CategoryRepository):
        return cast(CategoryRepository, registry.resolve(CategoryRepository))

    from doktok_storage_postgres import PostgresCategoryRepository

    repository = PostgresCategoryRepository(_get_database(request))
    registry.register(CategoryRepository, repository)
    return repository


def get_chunk_repository(request: Request) -> ChunkRepository:
    registry = request.app.state.registry
    if registry.is_registered(ChunkRepository):
        return cast(ChunkRepository, registry.resolve(ChunkRepository))

    from doktok_storage_postgres import PostgresChunkRepository

    repository = PostgresChunkRepository(_get_database(request))
    registry.register(ChunkRepository, repository)
    return repository


def get_chat_thread_repository(request: Request) -> ChatThreadRepository:
    registry = request.app.state.registry
    if registry.is_registered(ChatThreadRepository):
        return cast(ChatThreadRepository, registry.resolve(ChatThreadRepository))

    from doktok_storage_postgres import PostgresChatThreadRepository

    repository = PostgresChatThreadRepository(_get_database(request))
    registry.register(ChatThreadRepository, repository)
    return repository


def get_embedding_projection_repository(request: Request) -> EmbeddingProjectionRepository:
    registry = request.app.state.registry
    if registry.is_registered(EmbeddingProjectionRepository):
        return cast(EmbeddingProjectionRepository, registry.resolve(EmbeddingProjectionRepository))

    from doktok_storage_postgres import PostgresEmbeddingProjectionRepository

    repository = PostgresEmbeddingProjectionRepository(_get_database(request))
    registry.register(EmbeddingProjectionRepository, repository)
    return repository


def get_projection_request_repository(request: Request) -> ProjectionRequestRepository:
    registry = request.app.state.registry
    if registry.is_registered(ProjectionRequestRepository):
        return cast(ProjectionRequestRepository, registry.resolve(ProjectionRequestRepository))

    from doktok_storage_postgres import PostgresProjectionRequestRepository

    repository = PostgresProjectionRequestRepository(_get_database(request))
    registry.register(ProjectionRequestRepository, repository)
    return repository


def get_embedding_map_service(request: Request) -> EmbeddingMapService:
    from doktok_core.visualizations.map_service import EmbeddingMapService

    settings = request.app.state.settings
    return EmbeddingMapService(
        get_embedding_projection_repository(request),
        get_chunk_repository(request),
        get_category_repository(request),
        get_projection_request_repository(request),
        algorithm=settings.projection_algorithm,
        version=settings.projection_version,
    )


def get_app_settings_repository(request: Request) -> AppSettingsRepository:
    registry = request.app.state.registry
    if registry.is_registered(AppSettingsRepository):
        return cast(AppSettingsRepository, registry.resolve(AppSettingsRepository))

    from doktok_storage_postgres import PostgresAppSettingsRepository

    settings = request.app.state.settings
    repository = PostgresAppSettingsRepository(
        _get_database(request),
        secrets_key=settings.secrets_key,
        backup_status_dir=f"{settings.backup_dir.rstrip('/')}/status",
    )
    registry.register(AppSettingsRepository, repository)
    return repository


def get_record_repository(request: Request) -> RecordRepository:
    registry = request.app.state.registry
    if registry.is_registered(RecordRepository):
        return cast(RecordRepository, registry.resolve(RecordRepository))

    from doktok_storage_postgres import PostgresRecordRepository

    repository = PostgresRecordRepository(_get_database(request))
    registry.register(RecordRepository, repository)
    return repository


def get_stats_repository(request: Request) -> StatsRepository:
    registry = request.app.state.registry
    if registry.is_registered(StatsRepository):
        return cast(StatsRepository, registry.resolve(StatsRepository))

    from doktok_storage_postgres import PostgresStatsRepository

    repository = PostgresStatsRepository(_get_database(request))
    registry.register(StatsRepository, repository)
    return repository


def get_embedding_provider(request: Request) -> EmbeddingProvider:
    registry = request.app.state.registry
    if registry.is_registered(EmbeddingProvider):
        return cast(EmbeddingProvider, registry.resolve(EmbeddingProvider))

    from doktok_provider_ollama import OllamaEmbeddingProvider

    settings = request.app.state.settings
    embedding = get_app_settings_repository(request).get_ai_settings().embedding
    provider = OllamaEmbeddingProvider(
        settings.embedding_model,
        embedding.ollama_base_url or settings.ollama_base_url,
        timeout=settings.rag_timeout_seconds,
        keep_alive=settings.embedding_keep_alive,
        num_ctx=settings.embedding_num_ctx,
    )
    registry.register(EmbeddingProvider, provider)
    return provider


def get_memory_repository(request: Request) -> MemoryRepository:
    registry = request.app.state.registry
    if registry.is_registered(MemoryRepository):
        return cast(MemoryRepository, registry.resolve(MemoryRepository))

    from doktok_storage_postgres import PostgresMemoryRepository

    repository = PostgresMemoryRepository(_get_database(request))
    registry.register(MemoryRepository, repository)
    return repository


_MEMORY_TRACKERS_LOCK = threading.Lock()


class _PrincipalTrackerView:
    """Principal-scoped view over a dedicated per-principal ``MemoryStatusTracker`` delegate.

    ``snapshot``/``record_*``/``is_turn_suppressed`` read and write ONLY the principal's own
    tracker, so neither ``last_error``/stats nor turn suppression leak across users or tenants.
    ``suppress_turn``/``unsuppress_turn`` additionally mirror into ``mirror`` (a pre-registered
    Mem0 service's original tracker) so legacy callers holding that raw reference still observe
    suppress/unsuppress calls for the turn; routers and services built via DI share ``delegate``
    for suppression decisions.
    """

    def __init__(self, delegate: Any, mirror: Any = None) -> None:
        self._delegate = delegate
        self._mirror = mirror

    def suppress_turn(self, tenant_id: str, turn_key: str) -> None:
        self._delegate.suppress_turn(tenant_id, turn_key)
        if self._mirror is not None:
            self._mirror.suppress_turn(tenant_id, turn_key)

    def unsuppress_turn(self, tenant_id: str, turn_key: str) -> None:
        self._delegate.unsuppress_turn(tenant_id, turn_key)
        if self._mirror is not None:
            self._mirror.unsuppress_turn(tenant_id, turn_key)

    def is_turn_suppressed(self, tenant_id: str, turn_key: str) -> bool:
        return bool(self._delegate.is_turn_suppressed(tenant_id, turn_key))

    def record_success(self, saved: int) -> None:
        self._delegate.record_success(saved)

    def record_error(self, message: str) -> None:
        self._delegate.record_error(message)

    def snapshot(self) -> dict[str, Any]:
        return dict(self._delegate.snapshot())


def _principal_memory_tracker(request: Request) -> tuple[Any, Any]:
    """Resolve (delegate, view) bound to the authenticated caller's principal scope (#1141).

    The underlying ``MemoryStatusTracker`` instances live in one map per app keyed by
    ``principal_key(tenant_id, user_id)``, so background learning scheduled during the request
    updates the same per-principal state later ``/memories/status`` polls read.
    """
    from doktok_core.memory.service import MemoryStatusTracker, principal_key

    tenant = require_tenant(request, request.headers.get("authorization"))
    pkey = principal_key(tenant.tenant_id, memory_principal(tenant))

    delegate: Any | None = None
    mirror: Any = None
    registry = request.app.state.registry
    with _MEMORY_TRACKERS_LOCK:
        delegates: dict[str, Any] | None = getattr(
            request.app.state, "_principal_memory_trackers", None
        )
        if delegates is None:
            delegates = {}
            request.app.state._principal_memory_trackers = delegates
        delegate = delegates.get(pkey)
        if delegate is None:
            delegate = MemoryStatusTracker()
            delegates[pkey] = delegate

    from doktok_contracts.ports import LongTermMemoryService
    from doktok_core.memory.service import Mem0LongTermMemoryService

    if registry.is_registered(LongTermMemoryService):
        base_svc = registry.resolve(LongTermMemoryService)
        if isinstance(base_svc, Mem0LongTermMemoryService):
            mirror = base_svc.tracker

    view = _PrincipalTrackerView(delegate, mirror)
    return delegate, view


def get_memory_status_tracker(request: Request) -> MemoryStatusTracker:
    """Memory health tracker scoped to the caller's ``(tenant_id, principal_key(user_id))``.

    Previously this was one app-wide singleton, leaking one tenant's ``last_error`` (DB/LLM error
    text) to other tenants' viewers and sharing per-tenant turn suppression across users (#1141).
    Returns a principal-bound view; ``delegate`` remains a ``MemoryStatusTracker`` instance.
    """
    _delegate, view = _principal_memory_tracker(request)
    return cast("MemoryStatusTracker", view)


def get_long_term_memory_service(request: Request) -> LongTermMemoryService:
    """Mem0-backed ``LongTermMemoryService`` (or registry-registered test double).

    ``llm_factory`` resolves ``get_quick_model(request)`` lazily inside each consolidation call,
    so Settings model changes and registry fakes are respected and no client is shared across
    concurrent runs. Store is shared on ``app.state`` (connection pool is shared); the tracker is
    the caller's principal-scoped tracker so ``svc.tracker`` and ``get_memory_status_tracker``
    are the same principal state and cannot diverge (#1141).
    """
    from doktok_contracts.ports import LongTermMemoryService
    from doktok_core.memory.service import Mem0LongTermMemoryService
    from doktok_storage_postgres import PostgresLongTermMemoryStore

    delegate, _view = _principal_memory_tracker(request)
    registry = request.app.state.registry
    if registry.is_registered(LongTermMemoryService):
        base_svc = registry.resolve(LongTermMemoryService)
        if isinstance(base_svc, Mem0LongTermMemoryService):
            # Per-request principal binding: background learn_from_turn checks is_turn_suppressed
            # against THIS principal's tracker only (never another user's suppression). A shallow
            # copy keeps the original service (and its type / store) intact for non-DI callers.
            bound = copy.copy(base_svc)
            bound._tracker = delegate  # noqa: SLF001
            return bound
        return cast(LongTermMemoryService, base_svc)

    store = getattr(request.app.state, "mem0_memory_store", None)
    if store is None:
        store = PostgresLongTermMemoryStore(_get_database(request))
        request.app.state.mem0_memory_store = store

    return Mem0LongTermMemoryService(
        store=store,
        llm_factory=lambda: get_quick_model(request),
        embedder=get_embedding_provider(request),
        tracker=delegate,
    )


def get_doc_gate_model(request: Request) -> ChatModelProvider | None:
    """Fast LLM for pre-rerank document-level gating (#1306).

    Returns None when a fake ChatModelProvider is registered in the app registry (unit tests) so
    gate calls never interfere with scripted test models or require external services."""
    registry = getattr(request.app.state, "registry", None)
    if registry is not None and registry.is_registered(ChatModelProvider):
        return None
    return get_quick_model(request)


def get_tool_registry(
    request: Request, *, enable_memory: bool = False, enable_web: bool = False
) -> ToolRegistry:
    """The agentic-chat tool set (ADR-0022 Phase 2b), wired to this tenant's repositories. Rebuilt
    per request (cheap) so it always reflects the current providers/settings."""
    from doktok_core.aggregation.enumeration import run_tool_type_enumeration
    from doktok_core.aggregation.query_executor import AggregateResult, execute_aggregate
    from doktok_core.aggregation.query_plan import AggregatePlan
    from doktok_core.tools.library import build_default_registry

    settings = request.app.state.settings
    web_searcher = None
    if enable_web:
        from doktok_api.web_search import build_web_searcher

        app_settings = get_app_settings_repository(request)
        tid = require_tenant(request, request.headers.get("authorization")).tenant_id
        no_egress = effective_tenant_no_egress(app_settings, tid, settings)
        web_searcher = build_web_searcher(settings, no_egress=no_egress)

    caller = require_tenant(request, request.headers.get("authorization"))

    def _memory_recall(tid: str, query: str, limit: int) -> list[str]:
        found = get_long_term_memory_service(request).recall(
            tid,
            memory_principal(caller),
            query,
            limit=limit,
            min_score=settings.chat_memory_min_similarity,
        )
        return [m.text for m in found]

    def _aggregate_tool_runner(tid: str, plan: AggregatePlan) -> AggregateResult:
        quick = get_quick_model(request)
        return execute_aggregate(
            plan,
            get_aggregate_query_runner(request),
            judge=quick.complete,
            candidate_cap=settings.chat_aggregate_candidate_cap,
            judge_batch_size=settings.chat_aggregate_judge_batch_size,
            judge_max_calls=settings.chat_aggregate_judge_max_calls,
            tenant_id=tid,
        )

    return build_default_registry(
        documents=get_document_repository(request),
        entities=get_entity_repository(request),
        retriever=get_retriever(request),
        records=get_record_repository(request),
        graph_retriever=get_configured_graph_retriever(request),
        stats=get_stats_repository(request),
        categories=get_category_repository(request),
        reranker=get_configured_reranker(request),
        doc_gate_model=get_doc_gate_model(request),
        memory_recall=_memory_recall if enable_memory else None,
        web_searcher=web_searcher,
        document_enumerator=lambda tid, dt, ent: run_tool_type_enumeration(
            tid,
            dt,
            ent,
            documents=get_document_repository(request),
            entities=get_entity_repository(request),
        ),
        aggregate_query_runner=_aggregate_tool_runner,
    )


def get_aggregate_query_runner(
    request: Request,
) -> Callable[[str, Sequence[Any]], list[dict[str, Any]]]:
    """Parameterized read-only SQL runner injected into core's AggregatePlan executor."""

    def _run(sql: str, params: Sequence[Any]) -> list[dict[str, Any]]:
        from psycopg.rows import dict_row

        with _get_database(request).connection() as conn:
            cur = conn.cursor(row_factory=dict_row)
            return [dict(r) for r in cur.execute(sql, tuple(params)).fetchall()]

    return _run


def get_entity_merge_adjudicator(request: Request) -> EntityMergeAdjudicator | None:
    """Resolve the pipeline-model adjudicator for entity merge suggestions (#510, #1211).

    Tenant-bound adjudicators are built per request (like ``get_chat_model``), NEVER cached in the
    process-global registry: caching bound one tenant's model URL, API key and egress posture to
    every later caller. An explicitly registered ``EntityMergeAdjudicator`` (test/DI injection) is
    still honored.

    Returns None (graceful fallback) when app settings are unavailable or the pipeline
    destination is off-host while no-egress is on. The caller falls back to deterministic
    suggestions when None.
    """
    registry = request.app.state.registry
    if registry.is_registered(EntityMergeAdjudicator):
        return cast(EntityMergeAdjudicator, registry.resolve(EntityMergeAdjudicator))

    try:
        return _build_entity_merge_adjudicator(request)
    except Exception:
        logger.warning(
            "could not build entity merge adjudicator; merge-suggestions will be deterministic",
            exc_info=True,
        )
        return None


def _build_entity_merge_adjudicator(request: Request) -> EntityMergeAdjudicator | None:
    """Build the adjudicator from the caller tenant's pipeline model (no new model required)."""
    from doktok_core.settings.catalog import ollama_think_for, openai_reasoning_effort

    settings = request.app.state.settings
    app_settings = get_app_settings_repository(request)
    tenant = require_tenant(request, request.headers.get("authorization"))
    tenant_id = tenant.tenant_id
    ai = effective_ai_settings(app_settings, tenant_id, settings)
    pl = ai.pipeline
    pl_url: str = pl.ollama_base_url or settings.ollama_base_url
    openai_key: str = effective_openai_api_key(app_settings, tenant_id, settings)
    no_egress = effective_tenant_no_egress(app_settings, tenant_id, settings)
    pipeline_egress_blocked = no_egress and purpose_requires_egress(
        pl.provider, pl.ollama_base_url, default_url=settings.ollama_base_url
    )
    if pipeline_egress_blocked:
        logger.warning(
            "entity merge adjudicator: pipeline destination is off-host while no-egress is on; "
            "merge-suggestions will be deterministic"
        )
        return None

    def _current_no_egress() -> bool:
        current_repo = get_app_settings_repository(request)
        return effective_tenant_no_egress(current_repo, tenant_id, settings)

    use_openai = pl.provider == "openai" and openai_egress_allowed(
        key=openai_key, no_egress=no_egress
    )
    # The adjudicator is REQUEST-scoped (the merge-suggestions GET), so it gets the interactive
    # budget, not the 600s ingestion one (F-15): a hung/slow model can pin a request thread for
    # minutes, never for hours.
    timeout: float = settings.rag_timeout_seconds

    if use_openai:
        from doktok_provider_openai.adjudicator import OpenAiEntityMergeAdjudicator

        # Adjudication is a fast yes/no JSON call - force reasoning OFF regardless of the pipeline
        # density (no reasoning tokens: requirement + cost). The annotation also gives mypy a
        # concrete return type when `providers` isn't in its scope (CI).
        openai_adj: EntityMergeAdjudicator = OpenAiEntityMergeAdjudicator(
            pl.model,
            openai_key,
            base_url=settings.openai_base_url,
            timeout=timeout,
            reasoning_effort=openai_reasoning_effort("off", pl.model),
        )
        return EgressGuardedEntityMergeAdjudicator(
            openai_adj,
            no_egress=_current_no_egress,
            destination_requires_egress=True,
        )
    else:
        from doktok_provider_ollama.adjudicator import OllamaEntityMergeAdjudicator

        p_model = pl.model if pl.provider == "ollama" else settings.default_model
        p_ctx = pl.num_ctx if pl.provider == "ollama" else settings.enrich_num_ctx
        # Force thinking off ("off"), not pl.reasoning, so adjudication never reasons - except a MoE
        # model that cannot disable thinking with structured output (arch limitation).
        p_think = ollama_think_for("off", p_model, structured=True)
        ollama_adj: EntityMergeAdjudicator = OllamaEntityMergeAdjudicator(
            p_model,
            p_model,
            pl_url,
            timeout=timeout,
            num_ctx=p_ctx,
            think=p_think,
            keep_alive=settings.enrich_keep_alive,
        )
        return EgressGuardedEntityMergeAdjudicator(
            ollama_adj,
            no_egress=_current_no_egress,
            destination_requires_egress=url_requires_egress(
                pl_url, default_url=settings.ollama_base_url
            ),
        )


Tenant = Annotated[TenantContext, Depends(require_tenant)]
AuthenticatedUser = Annotated[TenantContext, Depends(require_user)]


def resolve_caller_role(request: Request, tenant: TenantContext) -> Role:
    """The RBAC role of the authenticated caller (#556).

    A user-less DB api_token resolves to the role stored on its row (#645, F-33) - least-privilege
    machine credentials. A static host-provisioned token (``DOKTOK_TENANT_TOKENS``) has no row and
    stays ``admin``: it is the local-first single operator / platform tier (ADR-0025). A
    user-scoped caller's role comes from the registry (authoritative + revocable); if it cannot be
    resolved, we fail closed to ``viewer`` (least privilege).
    """
    if tenant.user_id is None:
        if tenant.token_role is not None:
            return parse_role(tenant.token_role)
        return Role.ADMIN
    registry = _maybe_tenant_registry(request)
    if registry is None:
        return Role.VIEWER
    user = registry.get_user(tenant.tenant_id, tenant.user_id)
    return parse_role(user.role) if user else Role.VIEWER


_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def make_write_guard(minimum: Role) -> Callable[[Request, TenantContext], None]:
    """A router-level dependency that requires ``minimum`` role for unsafe (write) methods (#556).

    Safe methods (GET/HEAD/OPTIONS) pass for any authenticated caller - every authenticated caller
    is at least a viewer - so read endpoints are unaffected. Unsafe methods (POST/PUT/PATCH/DELETE)
    are rejected with 403 unless the caller's role meets ``minimum``. Applied at ``include_router``
    so it gates every write in a router without touching individual handlers.
    """

    def _guard(request: Request, tenant: Tenant) -> None:
        if request.method in _SAFE_METHODS:
            return
        role = resolve_caller_role(request, tenant)
        if not role_at_least(role, minimum):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"this action requires the '{minimum.value}' role",
            )

    return _guard


def require_admin(request: Request, tenant: Tenant) -> TenantContext:
    """Require an admin caller for ANY method (#559). Unlike :func:`make_write_guard`, this also
    gates reads - administration endpoints (member/token listings) must not be readable by
    non-admins. Applied at the admin router's include so it covers every route there."""
    if not role_at_least(resolve_caller_role(request, tenant), Role.ADMIN):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="administrator role required",
        )
    return tenant


AdminUser = Annotated[TenantContext, Depends(require_admin)]


def require_platform_admin(request: Request, tenant: Tenant) -> TenantContext:
    """Require a platform-admin caller for ANY method (#613, ADR-0025).

    Platform admins own deployment-spanning surfaces (tenant provisioning, global AI/OCR
    settings, and — when DOKTOK_DRP_ALLOW_ADMIN_JWT is off — DRP): host-provisioned static tokens
    only (#700/#701). Session JWTs and DB-minted tokens are never platform admins.
    """
    if not tenant.platform_admin or not role_at_least(
        resolve_caller_role(request, tenant), Role.ADMIN
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="platform administrator required",
        )
    return tenant


PlatformAdmin = Annotated[TenantContext, Depends(require_platform_admin)]


def caller_is_drp_operator(request: Request, tenant: TenantContext) -> bool:
    """Whether the caller may run DRP/portable-backup operator actions (#1348)."""
    role = resolve_caller_role(request, tenant)
    if tenant.platform_admin and role_at_least(role, Role.ADMIN):
        return True
    settings = request.app.state.settings
    return bool(
        getattr(settings, "drp_allow_admin_jwt", False)
        and tenant.via == "jwt"
        and role_at_least(role, Role.ADMIN)
    )


def require_drp_operator(request: Request, tenant: Tenant) -> TenantContext:
    """DRP/portable-backup operator gate (#1348).

    Allows host static platform tokens; when the host explicitly enables DOKTOK_DRP_ALLOW_ADMIN_JWT,
    also allows a logged-in session-JWT user with role ADMIN. Never DB-minted API tokens and never
    non-admin roles. Scoped ONLY to DRP/portable-backup endpoints in routers/settings.py.
    """
    if not caller_is_drp_operator(request, tenant):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="platform administrator required",
        )
    return tenant


DrpOperator = Annotated[TenantContext, Depends(require_drp_operator)]


def get_agentic_model_bundle(request: Request) -> tuple[Any, Any] | None:
    """Build a Pydantic AI model + settings for Level 3 Agentic chat for the caller's tenant.

    Uses the tenant's ``rag`` purpose model (frontier model with reasoning effort enabled by
    default — Agentic synthesis needs reasoning). Returns None when off-host egress is blocked
    (caller falls back to Deep which handles EgressBlocked cleanly).
    """
    from pydantic_ai.settings import ModelSettings

    settings = request.app.state.settings
    app_settings = get_app_settings_repository(request)
    tenant = require_tenant(request, request.headers.get("authorization"))
    ai_settings = effective_ai_settings(app_settings, tenant.tenant_id, settings)
    rag = ai_settings.rag
    openai_key = effective_openai_api_key(app_settings, tenant.tenant_id, settings)
    no_egress = effective_tenant_no_egress(app_settings, tenant.tenant_id, settings)
    use_openai = openai_egress_allowed(key=openai_key, no_egress=no_egress)

    if no_egress and purpose_requires_egress(
        rag.provider, rag.ollama_base_url, default_url=settings.ollama_base_url
    ):
        logger.error("Agentic destination is off-host but no-egress is on; refusing")
        return None

    effort = rag.reasoning if rag.reasoning in ("low", "medium", "high") else "medium"

    if rag.provider == "openai" and use_openai:
        from pydantic_ai.models.openai import OpenAIResponsesModel
        from pydantic_ai.providers.openai import OpenAIProvider

        oai_settings = ModelSettings(
            thinking=cast(Any, effort),
            thinking_summary=True,
            max_retries=1,
            timeout=settings.rag_timeout_seconds,
        )
        model: Any = OpenAIResponsesModel(
            rag.model,
            provider=OpenAIProvider(base_url=settings.openai_base_url, api_key=openai_key),
        )
        return model, oai_settings

    from pydantic_ai.models.ollama import OllamaModel
    from pydantic_ai.providers.ollama import OllamaProvider

    model_name = rag.model if rag.provider == "ollama" else settings.default_model
    base_url = (rag.ollama_base_url or settings.ollama_base_url).rstrip("/")
    if not base_url.endswith("/v1"):
        base_url += "/v1"
    model = OllamaModel(model_name, provider=OllamaProvider(base_url=base_url))
    return model, ModelSettings(thinking=True, max_retries=1)
