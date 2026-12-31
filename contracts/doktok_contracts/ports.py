"""Core ports (interfaces) for DokTok NG.

Core domain logic depends on these Protocols, never on concrete adapters (ADR-0001). Adapters in
providers/, storage/, modalities/, and retrieval/ implement them. For M0 these are interface
declarations only; methods are intentionally unimplemented.

See brief section 9 for the full list.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from datetime import date, datetime
from typing import Any, Protocol, runtime_checkable

from doktok_contracts.media import (
    AgentMessage,
    ChatChunk,
    ExtractedEntity,
    ExtractedMetadata,
    ExtractedRelation,
    ExtractedTerm,
    ExtractedTransaction,
    LlmUsage,
    OcrPageResult,
    ProjectionResult,
    RenderedPage,
    TextChunk,
    ToolCallTurn,
)
from doktok_contracts.schemas import (
    AggregationIntent,
    AggregationResult,
    AiSettings,
    AliasFold,
    ApiToken,
    AuditEvent,
    Category,
    CategoryCoOccurrence,
    CategorySummary,
    ChatEvent,
    ChatMessage,
    ChatThread,
    ChatTurn,
    Citation,
    Document,
    DocumentArtifact,
    DocumentChunk,
    DocumentEntity,
    DocumentEnumeration,
    DocumentFeature,
    DocumentNote,
    DocumentRecordSummary,
    DocumentRelations,
    DocumentSort,
    DocumentStatus,
    DocumentVersion,
    EmbeddingProjection,
    EntityProfile,
    EntitySummary,
    EntityType,
    EntityTypeCount,
    ExtractedRecord,
    FamilyFocusPerson,
    FeatureMetrics,
    GraphRetrieval,
    IngestionJob,
    Invitation,
    KgAdjudicationVerdict,
    KgEdge,
    KgEdgeProvenance,
    KgEntity,
    KgEntityMatch,
    KgEntityMention,
    KgMergeSuggestion,
    KgSurnameGroup,
    ListAnchor,
    Memory,
    MemoryRecall,
    MemoryRevision,
    MemorySource,
    MergeVerdict,
    MessageLearningState,
    OcrSettings,
    ProjectionRequest,
    QueryFilters,
    RagAnswer,
    RankedChunk,
    SearchHit,
    SecurityDecision,
    SimilarDocument,
    SortDir,
    StatsSummary,
    Tag,
    Tenant,
    TenantAiSettings,
    TokenMatch,
    TokenResolution,
    TokenSuggestion,
    TraceStep,
    TurnMetrics,
    User,
    VectorHit,
)

# --- Repositories ---------------------------------------------------------------------------


@runtime_checkable
class DocumentRepository(Protocol):
    def get(self, tenant_id: str, document_id: str) -> Document | None: ...
    def get_many(self, tenant_id: str, document_ids: list[str]) -> list[Document]:
        """Batch-fetch documents by id in ONE query (``id = ANY(...)``), tenant-scoped (#628,
        F-18). Callers with a list of ids must never loop over :meth:`get` - that is an N+1."""
        ...

    def add(self, document: Document) -> None:
        """Insert a document. Raises ``DuplicateActiveDocumentError`` if an active document with the
        same (tenant_id, sha256) already exists (the content-dedup invariant)."""
        ...

    def find_active_by_sha256(self, tenant_id: str, sha256: str) -> str | None:
        """Id of an active document with this content hash, if any. Authoritative content-dedup
        source - matches the uq_documents_active_sha invariant (not the job ledger)."""
        ...

    def find_unfinished_by_sha256(self, tenant_id: str, sha256: str) -> str | None:
        """Id of an active OR still-processing document with this content hash, if any. Dedup at
        intake must see in-flight copies too: without it, re-dropping a file while its first copy
        is still processing creates twin processing documents until the activation race resolves
        (2026-10-25 duplicate in-flight rows)."""
        ...

    def find_processing_by_staged_source(self, tenant_id: str, staged_source: str) -> str | None:
        """Id of a ``processing`` document whose ``metadata.staged_source`` is this path, if any.
        Stale-job recovery uses it to detect that an apparently-abandoned ingestion job already
        handed off to a document (crash inside the intake handoff window) - re-queuing such a
        job's file would strand the document on a path that no longer exists."""
        ...

    def list_documents(
        self,
        tenant_id: str,
        *,
        limit: int = 50,
        cursor: ListAnchor | None = None,
        q: str | None = None,
        status: DocumentStatus | tuple[DocumentStatus, ...] | None = None,
        category: str | tuple[str, ...] | None = None,
        needs_attention: bool = False,
        unidentifiable: bool | None = None,
        sort: DocumentSort = DocumentSort.ACQUIRED,
        direction: SortDir = SortDir.DESC,
        title: str | None = None,
        tokens: tuple[str, ...] = (),
        token_type: EntityType | None = None,
        token_match: TokenMatch = TokenMatch.ALL,
        tag_ids: tuple[str, ...] = (),
        tag_match: TokenMatch = TokenMatch.ALL,
    ) -> tuple[list[Document], int, ListAnchor | None]:
        """Keyset-paginated documents ordered by ``sort``/``direction`` with ``id`` as tie-breaker.

        ``cursor`` is the ``ListAnchor`` of the last row already seen (None = first page); it must
        match the requested ``sort``/``direction``. Null sort values always sort last. Each ``q``
        term matches title, original filename, or normalized entity value; terms are ANDed.
        ``title`` keeps only documents whose title contains it (case-insensitive substring).
        ``tokens`` keeps only documents carrying those entity/keyword values (combined per
        ``token_match``, optionally constrained to ``token_type``); ``needs_attention`` keeps
        documents with a non-done feature. Repeated statuses and categories are ORed within each
        attribute, and all filters compose. Returns ``(items, total, next_anchor)``;
        ``next_anchor`` is None on the last page.
        """
        ...

    def enumerate_documents(
        self,
        tenant_id: str,
        *,
        title_regexes: Sequence[str],
        exclude_regexes: Sequence[str] = (),
        related_tsquery: str | None = None,
        owner_regexes: Sequence[str] = (),
        owner_doc_ids: Sequence[str] = (),
        max_items: int = 100,
    ) -> DocumentEnumeration:
        """Exact SQL count/list of active docs by title regexes with exclusions and owner filter
        (Phase 1 enumeration #957). ``related_only_total`` counts active documents whose chunk text
        matches ``related_tsquery`` but which are NOT in the strict result."""
        ...

    def list_document_ids(
        self,
        tenant_id: str,
        *,
        q: str | None = None,
        status: DocumentStatus | tuple[DocumentStatus, ...] | None = None,
        category: str | tuple[str, ...] | None = None,
        needs_attention: bool = False,
        unidentifiable: bool | None = None,
        title: str | None = None,
        tokens: tuple[str, ...] = (),
        token_type: EntityType | None = None,
        token_match: TokenMatch = TokenMatch.ALL,
        tag_ids: tuple[str, ...] = (),
        tag_match: TokenMatch = TokenMatch.ALL,
        cap: int = 10_000,
    ) -> tuple[list[str], int, bool]:
        """All document ids matching the filters (same filters as ``list_documents``, no paging),
        for 'select all matching' bulk actions. Returns ``(ids, total, truncated)``; when more than
        ``cap`` match, ``ids`` holds the first ``cap`` (by id) and ``truncated`` is True.
        """
        ...

    def delete(self, tenant_id: str, document_id: str) -> None: ...
    def set_metadata(
        self,
        tenant_id: str,
        document_id: str,
        *,
        title: str | None,
        document_date: date | None,
        location: str | None,
        summary: str | None,
    ) -> None:
        """Persist enrichment fields (M6.2). Idempotent overwrite - EXCEPT manual overrides: when
        title_source / document_date_source / location_source is 'manual' (a user edit, #537/#1095),
        that field is left untouched while summary and auto_* shadows still update."""
        ...

    def set_metadata_overrides(
        self,
        tenant_id: str,
        document_id: str,
        *,
        document_date: date | None,
        location: str | None,
        document_date_source: str,
        location_source: str,
        update_date: bool = True,
        update_location: bool = True,
        reset_date: bool = False,
        reset_location: bool = False,
    ) -> Document | None:
        """Atomically apply user-edited date/location values and their sources (#1095).

        Only fields with ``update_*`` or ``reset_*`` set are written, in a single statement;
        a reset restores the row's latest ``auto_*`` value (falling back to the current value)
        and sets ``*_source='auto'``. Returns the updated row, or None if not found (#1222).
        """
        ...

    def set_title(self, tenant_id: str, document_id: str, title: str) -> None:
        """Rename a document (#537): sets the title AND marks title_source='manual' so later
        metadata runs never clobber it."""
        ...

    def clear_manual_title(self, tenant_id: str, document_id: str) -> None:
        """Hand the title back to the auto path (#537): title_source='auto' again; the current
        title stays until the next doc_metadata run re-derives it."""
        ...

    def set_unidentifiable(self, tenant_id: str, document_id: str, *, value: bool | None) -> None:
        """Set the unidentifiable marker (M7.3, ADR-0017). True/False = assessed; None = unassessed.
        Idempotent overwrite, separate from set_metadata so detection can write it independently."""
        ...

    def activate(
        self,
        tenant_id: str,
        document_id: str,
        *,
        storage_path: str,
        metadata: dict[str, object],
    ) -> bool:
        """Flip a ``processing`` document to ``active`` once its content is extracted (ADR-0015):
        sets the storage path + metadata and stamps ``activated_at``/``ingested_at``. Returns False
        if the document is not ``processing`` (already activated or gone). Raises
        ``DuplicateActiveDocumentError`` if another active document already holds this content (the
        content-dedup race, ``uq_documents_active_sha``)."""
        ...

    def prepare_reextract(
        self,
        tenant_id: str,
        document_id: str,
        *,
        sha256: str,
        detected_mime: str | None,
        staged_source: str,
        size_bytes: int,
    ) -> bool:
        """Flip an existing document row to ``processing`` for in-place staged re-extraction (#1157)
        without deleting it or touching notes/tags/links. Returns False when not found in tenant."""
        ...

    def prepare_reextract_with_features(
        self,
        tenant_id: str,
        document_id: str,
        *,
        sha256: str,
        detected_mime: str | None,
        staged_source: str,
        size_bytes: int,
        stages: Sequence[tuple[str, int]],
        feature_repo: FeatureRepository | None = None,
    ) -> bool:
        """Atomically flip the document to ``processing`` with its staged source, seed any missing
        ``stages`` rows, and bulk-reset EVERY feature row for the document to ``pending`` in one
        transaction (#1219). Never commits a half-reset ledger where a downstream row is pending
        while ``extract`` is still ``done``. ``feature_repo`` lets in-memory adapters share the
        caller's ledger; PostgreSQL updates both tables in its own transaction. Returns False
        (without changing anything) when the document is not found in ``tenant_id``."""
        ...

    def fail(
        self,
        tenant_id: str,
        document_id: str,
        *,
        error_code: str,
        error_message: str,
    ) -> bool:
        """Flip a ``processing`` document to ``failed`` (ADR-0015 §5): the terminal outcome for an
        extraction error that retrying can never fix. Records the error in metadata. Returns False
        if the document is not ``processing`` (already activated/failed or gone)."""
        ...

    def list_processing(self, tenant_id: str, *, older_than: datetime) -> list[Document]:
        """All ``processing`` documents created before the cutoff (stale/zombie sweeps)."""


@runtime_checkable
class DocumentVersionRepository(Protocol):
    def get(self, version_id: str) -> DocumentVersion | None: ...
    def add(self, version: DocumentVersion) -> None: ...


@runtime_checkable
class IngestionJobRepository(Protocol):
    def get(self, tenant_id: str, job_id: str) -> IngestionJob | None: ...
    def add(self, job: IngestionJob) -> None: ...
    def update(self, job: IngestionJob) -> None: ...
    def list_jobs(self, tenant_id: str, limit: int = 50, offset: int = 0) -> list[IngestionJob]: ...
    def find_by_sha256(self, tenant_id: str, sha256: str) -> list[IngestionJob]: ...
    def delete_for_document(self, tenant_id: str, document_id: str) -> None:
        """Delete the ingestion jobs that belong to this document, when it is deleted or
        reingested. Scoped by ``document_id`` (not content hash) so purging one document never
        removes the job of another document that happens to share the same content."""
        ...

    def list_in_flight(self, tenant_id: str, *, before: datetime) -> list[IngestionJob]:
        """Jobs stuck in a non-terminal state (created before ``before``) - abandoned mid-pipeline
        when a worker died. Used to re-queue them so they don't linger invisibly forever."""
        ...

    def delete(self, tenant_id: str, job_id: str) -> None:
        """Delete a single job by id (tenant-scoped)."""
        ...


@runtime_checkable
class DocumentArtifactRepository(Protocol):
    def add(self, artifact: DocumentArtifact) -> None: ...
    def list_for_document(self, document_id: str) -> list[DocumentArtifact]: ...


@runtime_checkable
class AppSettingsRepository(Protocol):
    """Persisted global system settings (the Settings tab). Not tenant-scoped - single-user config.

    The OpenAI key is stored separately and write-only: it is never returned, only set/cleared.
    """

    def get_ai_settings(self) -> AiSettings: ...
    def set_ai_settings(self, settings: AiSettings) -> None: ...
    def has_ai_settings(self) -> bool:
        """True if AI settings have been explicitly saved (vs the unset defaults). Lets headless
        bootstrap seed a fresh deployment without overwriting an operator's later edits (APP-2)."""
        ...

    def get_openai_api_key(self) -> str: ...
    def set_openai_api_key(self, key: str) -> None: ...
    def get_no_egress(self) -> bool | None:
        """The in-app no-egress override (the Settings > AI toggle), or None if never set - in which
        case the env default applies. A host lock (DOKTOK_NO_EGRESS_LOCK) overrides both."""
        ...

    def set_no_egress(self, value: bool) -> None: ...
    def has_ocr_settings(self) -> bool:
        """True if OCR settings have been explicitly saved in DB (vs unset env fallback)."""
        ...

    def get_ocr_settings(self) -> OcrSettings: ...
    def set_ocr_settings(self, settings: OcrSettings) -> None: ...

    def get_tenant_ai_settings(self, tenant_id: str) -> TenantAiSettings | None:
        """A tenant's PARTIAL model-stack override (epic #708), or None when the tenant has not
        overridden anything (the global/env layers apply)."""
        ...

    def set_tenant_ai_settings(self, tenant_id: str, settings: TenantAiSettings) -> None:
        """Write (replace) a tenant's partial model-stack override."""
        ...

    def delete_tenant_ai_settings(self, tenant_id: str) -> None:
        """Remove a tenant's override entirely (reset to the global/env default layers). Also
        drops the tenant's own OpenAI key (#719) - a full reset back to the layers below."""
        ...

    def get_tenant_openai_api_key(self, tenant_id: str) -> str:
        """The tenant's own OpenAI API key (#719), decrypted, or "" when the tenant has none
        (the console-global key / env var then apply)."""
        ...

    def set_tenant_openai_api_key(self, tenant_id: str, key: str) -> None:
        """Store the tenant's own OpenAI API key, encrypted at rest (APP-8)."""
        ...

    def set_worker_heartbeat(self) -> None:
        """Stamp the worker liveness timestamp (APP-5). Called periodically by the worker so an
        external probe (the backend /ready) can detect a dead or stuck worker."""
        ...

    def get_worker_heartbeat(self) -> datetime | None:
        """The last worker heartbeat time, or None if the worker has never beaten."""
        ...

    def set_maintenance_mode(self, *, enabled: bool) -> None:
        """Toggle quiesce/maintenance mode (APP-C3). While on, the worker starts no new ingestion or
        reconcile work, letting a backup capture a still DB + files_root pair."""
        ...

    def get_maintenance_mode(self) -> bool:
        """Whether quiesce/maintenance mode is on. The worker reads this each loop."""
        ...

    def get_backup_status(self) -> dict[str, dict[str, object]] | None:
        """Per-leg backup freshness from the host-written sentinels (DRP, #368), keyed by leg
        (files/pg/offsite/drill). Read-only and sourced OUTSIDE the database (a file on the shared
        backup volume) so a Postgres restore can't roll backup status back. None if unavailable."""
        ...

    def get_backup_history(
        self, limit: int = 100, leg: str | None = None
    ) -> tuple[list[dict[str, object]], bool, bool, bool]:
        """A bounded, newest-first window over the host-written append-only backup history
        (``history.jsonl``, M12 DRP hardening). Like ``get_backup_status`` this is sourced OUTSIDE
        Postgres so a DB restore can't roll history back. Optionally filtered to one ``leg``.

        Returns ``(events, source_available, truncated, integrity_ok)`` where ``events`` is a list
        of raw dicts (newest-first, capped at ``limit``), ``source_available`` is False when the
        history file is missing/empty, ``truncated`` is True when older entries were dropped to stay
        within the read cap, and ``integrity_ok`` is False when the ``prev_sha256`` hash chain is
        broken across the read window (tamper signal). Never raises on a missing/corrupt file."""
        ...


@runtime_checkable
class UserPreferenceRepository(Protocol):
    """Per-user server-side UI preference store (#558), keyed by ``(tenant_id, subject, key)``.

    ``subject`` is the authenticated user's id, or the tenant id for a tenant-scoped (login-less)
    caller, so a local-first single-operator deployment keeps one persistent bucket with no login.
    ``value`` is arbitrary JSON. The store is opaque to the backend - the UI owns the keys/shapes.
    """

    def get_all(self, tenant_id: str, subject: str) -> dict[str, Any]:
        """All of this subject's preferences as a ``{key: value}`` map (empty if none)."""
        ...

    def set_many(self, tenant_id: str, subject: str, values: dict[str, Any]) -> None:
        """Upsert each ``key -> value``. A partial map merges (untouched keys are preserved)."""
        ...

    def delete(self, tenant_id: str, subject: str, key: str) -> None:
        """Remove one preference; a no-op if it is not set."""
        ...


@runtime_checkable
class AuditLogRepository(Protocol):
    """Append-only activity/audit trail (record + read only; events are immutable)."""

    def record(self, event: AuditEvent) -> None: ...
    def list_events(
        self,
        tenant_id: str,
        *,
        document_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
        event_type_prefixes: tuple[str, ...] | None = None,
        actor: str | None = None,
    ) -> list[AuditEvent]: ...


# --- File / IO ------------------------------------------------------------------------------


@runtime_checkable
class FileStorage(Protocol):
    def move(self, source: str, destination: str) -> None: ...
    def read_bytes(self, path: str) -> bytes: ...
    def write_bytes(self, path: str, data: bytes) -> None: ...
    def write_text(self, path: str, text: str) -> None: ...


@runtime_checkable
class MimeDetector(Protocol):
    def detect(self, path: str) -> str: ...


@runtime_checkable
class HashService(Protocol):
    def sha256(self, path: str) -> str: ...


# --- Extraction -----------------------------------------------------------------------------


@runtime_checkable
class TextExtractor(Protocol):
    def extract(self, path: str) -> str: ...


@runtime_checkable
class DocumentNormalizer(Protocol):
    """Convert an office/other document (docx/xlsx/pptx/...) to PDF bytes (M8.x #313), so it can
    reuse the canonical PDF extraction/render/OCR/preview path. Runs locally (e.g. a Gotenberg/
    LibreOffice container) - document content never leaves the host."""

    def to_pdf(self, path: str, mime: str) -> bytes: ...


@runtime_checkable
class PdfClassifier(Protocol):
    def page_image_coverage(self, path: str) -> list[float]:
        """Per page, the fraction (0-1) of the page area covered by its largest embedded image."""
        ...


@runtime_checkable
class PdfTextExtractor(Protocol):
    def extract_pages(self, path: str) -> list[str]: ...


@runtime_checkable
class OcrExtractor(Protocol):
    def ocr_image(self, image_png: bytes) -> OcrPageResult: ...


@runtime_checkable
class PdfRenderer(Protocol):
    def render_pages(self, path: str, dpi: int = 200) -> list[bytes]: ...
    def render_pages_subset(
        self, path: str, page_indices: Sequence[int], dpi: int = 200
    ) -> dict[int, bytes]: ...


@runtime_checkable
class SearchablePdfBuilder(Protocol):
    def build(self, pages: Iterable[RenderedPage]) -> bytes: ...


@runtime_checkable
class Thumbnailer(Protocol):
    def thumbnail(self, source_path: str, *, max_edge: int = 800) -> bytes:
        """Render a small preview image (WebP bytes) of the document's first page, with the long
        edge scaled to ``max_edge`` pixels and the page aspect ratio preserved."""
        ...

    def page_thumbnail(self, source_path: str, page_index: int, *, max_edge: int = 320) -> bytes:
        """Render a small preview (WebP bytes) of ONE page (0-based), long edge at ``max_edge`` -
        the per-page thumbnails generated at ingestion (#793)."""
        ...


@runtime_checkable
class ImageExtractor(Protocol):
    def extract(self, path: str) -> str: ...


@runtime_checkable
class MarkdownExtractor(Protocol):
    def extract(self, path: str) -> str: ...


# --- Indexing / AI --------------------------------------------------------------------------


@runtime_checkable
class Chunker(Protocol):
    def chunk(self, text: str) -> list[TextChunk]: ...


@runtime_checkable
class EmbeddingProvider(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


@runtime_checkable
class ChunkRepository(Protocol):
    def add_chunks(self, chunks: list[DocumentChunk], embeddings: list[list[float]]) -> None: ...
    def replace_for_document(
        self,
        tenant_id: str,
        document_id: str,
        chunks: list[DocumentChunk],
        embeddings: list[list[float]],
    ) -> None: ...
    def delete_for_document(self, tenant_id: str, document_id: str) -> None: ...

    def read_embeddings(self, tenant_id: str, limit: int) -> list[tuple[str, str, list[float]]]:
        """Read up to ``limit`` (chunk_id, document_id, embedding) rows for the embed map (M7.1).

        Ordered deterministically (by chunk id) so a truncated read is stable across calls.
        """
        ...

    def embedding_fingerprint(self, tenant_id: str) -> str:
        """A cheap fingerprint of the tenant's embeddings (count + newest row) for staleness (M7.1).

        Lets the Insights tab tell whether a cached projection is stale without re-reading vectors.
        """
        ...

    def read_texts(self, tenant_id: str, chunk_ids: list[str]) -> dict[str, str]:
        """Map each requested chunk id to its text, for embedding-map tooltips (M7.1)."""
        ...

    def chunk_counts_for_documents(self, tenant_id: str, document_ids: list[str]) -> dict[str, int]:
        """Chunk count per document for the list sidecar, batched GROUP BY over the page's ids."""
        ...

    def similar_documents(
        self, tenant_id: str, document_id: str, *, limit: int = 6
    ) -> list[SimilarDocument]:
        """A document's semantic neighbors (#730): other active documents ranked by embedding
        closeness - per candidate chunk the best cosine similarity against any of the source
        document's chunks, averaged per candidate document. Self is excluded; empty when the
        document has no neighbors."""


@runtime_checkable
class EmbeddingProjector(Protocol):
    """Fit the embedding map: PCA pre-reduce -> UMAP per dim + HDBSCAN clustering (M7.1/M7.2)."""

    def project(self, vectors: list[list[float]], dims: Sequence[int]) -> ProjectionResult:
        """Return per-dimension coordinates + one cluster id per vector (same input order).

        The cluster id is shared across dimensions, so 2D and 3D color the same chunk identically.
        """
        ...

    def prewarm(self) -> None:
        """Trigger UMAP/HDBSCAN JIT compilation up front so the first real fit is not slow."""
        ...


@runtime_checkable
class ProjectionRequestRepository(Protocol):
    """The DB-backed recompute queue for embedding projections (ADR-0016, M7.1)."""

    def request(self, tenant_id: str) -> None:
        """Enqueue a recompute for a tenant (idempotent while one is already pending)."""
        ...

    def has_pending(self, tenant_id: str) -> bool:
        """Whether a recompute is queued/running for the tenant (drives the UI busy state)."""
        ...

    def claim_next(self) -> ProjectionRequest | None:
        """Claim the oldest pending request (or a stale running lease), marking it running."""
        ...

    def complete(self, request_id: str) -> None:
        """Remove a finished request from the queue."""
        ...


@runtime_checkable
class EmbeddingProjectionRepository(Protocol):
    """Cache of computed 2D/3D embedding-space projections for the Insights tab (ADR-0016, M7.1)."""

    def upsert(self, projection: EmbeddingProjection) -> None:
        """Replace the cached projection for (tenant_id, dim) with this one (points included)."""
        ...

    def get(self, tenant_id: str, dim: int) -> EmbeddingProjection | None:
        """Latest cached projection for (tenant, dim), points included; None if not computed."""
        ...

    def get_header(self, tenant_id: str, dim: int) -> EmbeddingProjection | None:
        """Projection metadata only (points empty) for status checks; None if not computed."""
        ...


@runtime_checkable
class ChatModelProvider(Protocol):
    def complete(self, prompt: str) -> str: ...


@runtime_checkable
class UsageReportingChatModel(Protocol):
    """Optional capability (M8): a chat provider that records token/timing for its most recent call.

    The answerer checks for it and collects usage after ``complete``/``stream_complete``; providers
    that don't implement it simply yield no metrics. ``get_last_usage`` reflects the last call made
    on this provider instance (None if it has not been called or usage was unavailable)."""

    def get_last_usage(self) -> LlmUsage | None: ...


@runtime_checkable
class StreamingChatModelProvider(Protocol):
    """A chat model that can stream its response (M6.4). Optional capability: the answerer checks
    for it and falls back to ``ChatModelProvider.complete`` when a provider doesn't support it."""

    def stream_complete(self, prompt: str, *, think: bool | None = None) -> Iterator[ChatChunk]:
        """Yield answer (and, if reasoning is on, reasoning) chunks as the model generates them.
        ``think=None`` uses the provider's configured reasoning (from settings); True/False
        overrides it for this call."""
        ...


@runtime_checkable
class ToolCallingChatModel(Protocol):
    """Optional capability (ADR-0022 Phase 2b): provider-native function calling. Given the running
    conversation and the available tool specs, return the model's next turn - final text and/or a
    list of tool calls to execute. The agentic chat loop checks for this capability; providers that
    don't implement it can't drive the agent path. ``tools`` are JSON function specs
    (``{name, description, parameters}``)."""

    def chat_with_tools(
        self, messages: list[AgentMessage], tools: list[dict[str, Any]]
    ) -> ToolCallTurn: ...

    def stream_reply(
        self, messages: list[AgentMessage], *, think: bool | None = None
    ) -> Iterator[ChatChunk]:
        """Stream the final answer from an accumulated message list, yielding reasoning and answer
        chunks (``ChatChunk`` kinds ``"reasoning"`` / ``"answer"``). Called by the agent loop after
        all tool calls are resolved, replacing the blocking ``chat_with_tools(messages, [])`` +
        single token event with a streamed sequence. ``think=None`` uses the provider's configured
        reasoning; True/False overrides it for this call."""
        ...


@runtime_checkable
class MetadataExtractor(Protocol):
    """Extract enrichment fields (title/date/location/summary) from document text (M6.2).

    Returns raw model output; callers validate/normalize in core (e.g. ISO date or n/a).
    """

    def extract(self, text: str) -> ExtractedMetadata: ...


@runtime_checkable
class CategoryClassifier(Protocol):
    """Assign up to 5 category labels, preferring the supplied existing vocabulary (M6.2)."""

    def classify(self, text: str, existing: list[str]) -> list[str]: ...


@runtime_checkable
class EntityMergeAdjudicator(Protocol):
    """Decide whether two entity profiles refer to the same real-world entity (#510).

    Returns a ``MergeVerdict`` with a boolean decision, the preferred canonical name, a confidence
    score 0-1, and a one-sentence reason. Raises on model failure; callers must catch and fall back
    gracefully (never let an adjudicator error break the human-review merge queue).
    """

    def adjudicate(self, a: EntityProfile, b: EntityProfile) -> MergeVerdict: ...


@runtime_checkable
class RecordExtractor(Protocol):
    """Extract structured line items (transactions) from a financial document (M6.3).

    Returns raw rows; core validates/normalizes (money -> minor units, dates, merchant). Returns an
    empty list for non-financial documents.
    """

    def extract(self, text: str) -> list[ExtractedTransaction]: ...


@runtime_checkable
class RecordRepository(Protocol):
    """Structured extracted records + deterministic aggregation (M6.3)."""

    def replace_for_document(
        self, tenant_id: str, document_id: str, records: list[ExtractedRecord]
    ) -> None:
        """Idempotently replace a document's records (delete then insert)."""
        ...

    def list_for_document(self, tenant_id: str, document_id: str) -> list[ExtractedRecord]: ...

    def list_for_document_page(
        self, tenant_id: str, document_id: str, *, limit: int, offset: int
    ) -> tuple[list[ExtractedRecord], int]:
        """One offset page of a document's records (ordered occurred_on NULLS LAST, id) plus the
        total count, for the lazy GET /documents/{id}/records endpoint."""
        ...

    def record_summary(self, tenant_id: str, document_id: str) -> DocumentRecordSummary:
        """Compact per-document rollup for the detail card: per-currency debit/credit totals +
        count, date range, top merchants (by count), record-type counts, and confidence buckets
        (NULL confidence counted as unscored). Money is summed per currency, never across them."""
        ...

    def aggregate(self, tenant_id: str, intent: AggregationIntent) -> AggregationResult:
        """Deterministic typed aggregation (sum/count) over a tenant's records, filtered by the
        intent (merchant fuzzy-match, type, direction, currency, date range). Money is summed per
        currency, never across them."""
        ...


@runtime_checkable
class DocumentNoteRepository(Protocol):
    """User-authored notes on documents (#736): immutable, timestamped, tenant-scoped."""

    def add_note(self, note: DocumentNote, *, embedding: Sequence[float] | None = None) -> None: ...
    def list_for_document(
        self, tenant_id: str, document_id: str, *, limit: int = 100
    ) -> list[DocumentNote]:
        """Newest first."""
        ...

    def get_note(self, tenant_id: str, note_id: str) -> DocumentNote | None: ...
    def delete_note(self, tenant_id: str, note_id: str) -> None: ...


@runtime_checkable
class TagRepository(Protocol):
    """Manual, tenant-level document tags (epic #543): CRUD + assignment, tenant-scoped."""

    def create_tag(self, tag: Tag) -> None: ...
    def get_tag(self, tenant_id: str, tag_id: str) -> Tag | None: ...
    def find_by_normalized(self, tenant_id: str, normalized: str) -> Tag | None: ...
    def list_tags(self, tenant_id: str, *, status: str = "active") -> list[Tag]: ...
    def update_tag(
        self,
        tenant_id: str,
        tag_id: str,
        *,
        name: str | None = None,
        normalized: str | None = None,
        description: str | None = None,
        color: str | None = None,
    ) -> Tag | None: ...
    def set_tag_status(
        self, tenant_id: str, tag_id: str, status: str, *, merged_into: str | None = None
    ) -> None: ...
    def delete_tag(self, tenant_id: str, tag_id: str) -> None: ...
    def find_similar(self, tenant_id: str, normalized: str, *, limit: int = 3) -> list[Tag]:
        """Active tags near the given normalized key (token-set / trigram), for the create-time
        near-miss warning - the exact match is blocked separately via ``find_by_normalized``."""
        ...

    def merge_into(self, tenant_id: str, loser_id: str, survivor_id: str) -> int:
        """Merge one tag into another (#550): repoint the loser's document links to the survivor
        (de-duped on the PK), mark the loser status='merged' with merged_into=survivor, and
        return how many documents were re-tagged."""
        ...

    def link(self, tenant_id: str, document_id: str, tag_id: str) -> None: ...
    def unlink(self, tenant_id: str, document_id: str, tag_id: str) -> None: ...
    def list_for_document(self, tenant_id: str, document_id: str) -> list[Tag]: ...
    def count_for_documents(self, tenant_id: str, document_ids: list[str]) -> dict[str, int]:
        """Tag count per document (batched GROUP BY), for list sidecars."""
        ...

    def tags_for_documents(self, tenant_id: str, document_ids: list[str]) -> dict[str, list[Tag]]:
        """The tags per document (one batched query over the page's ids), for the list/cards
        tag chips (#549)."""
        ...

    def document_count(self, tenant_id: str, tag_id: str) -> int: ...
    def tag_counts(self, tenant_id: str) -> dict[str, int]:
        """Document count per tag id, for the management UI."""
        ...


@runtime_checkable
class CategoryRepository(Protocol):
    """Controlled-vocabulary categories + the document<->category links (M6.2)."""

    def list_active(self, tenant_id: str) -> list[Category]: ...
    def find_by_normalized(self, tenant_id: str, normalized: str) -> Category | None: ...
    def find_similar(
        self, tenant_id: str, normalized: str, *, threshold: float = 0.55
    ) -> Category | None: ...
    def find_nearest(self, tenant_id: str, normalized: str) -> Category | None: ...
    def active_count(self, tenant_id: str) -> int: ...
    def create(self, tenant_id: str, name: str, normalized: str) -> Category | None:
        """Create a category, or return None if the tenant is at the 20-category cap (race-safe)."""
        ...

    def set_document_categories(
        self, tenant_id: str, document_id: str, category_ids: list[str]
    ) -> None: ...
    def list_for_document(self, tenant_id: str, document_id: str) -> list[Category]: ...
    def list_summary(self, tenant_id: str) -> list[CategorySummary]: ...
    def documents_for_category(
        self, tenant_id: str, name: str, *, limit: int = 50, offset: int = 0
    ) -> list[Document]: ...

    def primary_categories(self, tenant_id: str, document_ids: list[str]) -> dict[str, str]:
        """Map each document to its single primary category name, for embedding-map coloring (M7.1).

        The primary is the rank-0 category as stored by set_document_categories (the first element
        of the category_ids list, i.e. the classifier's most-confident label).  Name is the
        tiebreak for backfilled rows that share rank 0.  Documents with no active category are
        omitted (the caller colors them 'Uncategorized').
        """
        ...

    def category_co_occurrence(self, tenant_id: str) -> list[CategoryCoOccurrence]:
        """Return every unordered active-category pair that share at least one document.

        Each pair appears exactly once (a_id < b_id by string ordering).  Results are ordered by
        shared document count descending, then by a_name and b_name for stability.
        """
        ...


@runtime_checkable
class EntityExtractor(Protocol):
    def extract(self, text: str) -> list[ExtractedEntity]: ...


@runtime_checkable
class EntityNerExtractor(Protocol):
    """Named-entity recognition for PERSON / ORG / GPE (LLM-assisted, M7.4).

    Separate port from ``EntityExtractor`` so the rule-based and NER adapters compose independently;
    both return ``ExtractedEntity`` occurrences (NER emits only the PERSON/ORG/GPE types).
    """

    def extract(self, text: str) -> list[ExtractedEntity]: ...


@runtime_checkable
class RelationExtractor(Protocol):
    """Extract directed relation triples between named entities (KAG Phase 2).

    ``entity_list`` is a list of ``(normalized_name, entity_type)`` pairs grounding the extraction
    to entities already known to be in the document. The extractor MUST only return triples whose
    subject and object appear in that list (the circuit-breaker in core enforces this too, but
    well-behaved extractors can filter up front).
    """

    def extract(self, text: str, entity_list: list[tuple[str, str]]) -> list[ExtractedRelation]:
        """Extract relation triples from text, grounded to entity_list (name, type) pairs."""
        ...


@runtime_checkable
class LexicalTermExtractor(Protocol):
    """Extract significant lexemes (stopwords removed) from text, language-aware (M5.7)."""

    def extract_terms(
        self, text: str, *, config: str = "simple", limit: int = 200
    ) -> list[ExtractedTerm]: ...


@runtime_checkable
class TenantRegistry(Protocol):
    """DB-backed tenant/user/api-token registry (#554, ADR-0008).

    ``resolve_token`` is the hot path on every authenticated request: it takes the sha256 of the
    presented bearer token and returns the tenant (+ optional user) it belongs to, or ``None`` when
    no live token matches. The remaining methods provision the registry (tenant admin lands in
    #559; these are the minimal seams the resolver and future auth flows need).
    """

    def resolve_token(self, token_sha256: str) -> TokenResolution | None: ...
    def create_tenant(self, tenant: Tenant) -> None: ...
    def get_tenant(self, tenant_id: str) -> Tenant | None: ...
    def list_tenants(self) -> list[Tenant]:
        """All tenants, ordered by id (admin listing, #559)."""
        ...

    def create_user(self, user: User) -> None: ...
    def get_user(self, tenant_id: str, user_id: str) -> User | None: ...
    def list_users(self, tenant_id: str) -> list[User]:
        """All users in a tenant, ordered by email. Never includes ``password_hash`` (#559)."""
        ...

    def get_user_by_email(self, tenant_id: str, email: str) -> User | None:
        """The user with ``email`` in ``tenant_id``, INCLUDING ``password_hash`` (login, #555).

        Distinct from ``get_user``: this is the only method that returns the credential digest, and
        only credential-verification flows (login, self-service password change) call it. Returns
        ``None`` when no such user exists. Email match is case-insensitive (addresses are stored
        lowercased).
        """
        ...

    def set_user_password(self, tenant_id: str, user_id: str, password_hash: str) -> None:
        """Set (or replace) a user's password digest (scrypt, #555), bumping token_version."""
        ...

    def bump_token_version(self, tenant_id: str, user_id: str) -> int:
        """Increment and return a user's session ``token_version`` without touching their password.

        Invalidates all session JWTs minted at an earlier version (#1204 revoke-sessions).
        """
        ...

    def last_active_by_user(self, tenant_id: str) -> dict[str, datetime]:
        """Map of user id -> last activity timestamp for a tenant, computed in one GROUP BY query.

        Used by admin member listings (#1204) to avoid an N+1 activity query per user.
        """
        ...

    def set_user_role(self, tenant_id: str, user_id: str, role: str) -> None:
        """Assign a user's RBAC role - ``viewer`` | ``editor`` | ``admin`` (#556)."""
        ...

    def set_user_status(self, tenant_id: str, user_id: str, status: str) -> None:
        """Set a user's lifecycle status - ``active`` | ``deactivated`` | ``invited`` (#557).

        A non-active user is refused at authentication (``require_tenant``) and at login, so
        deactivation is an immediate, authoritative revocation of all their credentials; setting
        a non-active status also revokes the user's unaccepted invitations (#1137)."""
        ...

    def create_invitation(self, invitation: Invitation) -> None:
        """Persist a pending invitation (its ``token_sha256`` + expiry), #557."""
        ...

    def get_invitation_by_token(self, token_sha256: str) -> Invitation | None:
        """The invitation for a presented acceptance token's sha256, or ``None`` (#557)."""
        ...

    def mark_invitation_accepted(self, invitation_id: str) -> None:
        """Stamp ``accepted_at`` so the one-time invite token cannot be reused (#557)."""
        ...

    def accept_invitation(
        self, tenant_id: str, user_id: str, invitation_id: str, password_hash: str
    ) -> bool:
        """Claim an invitation AND set the user's password + activate them as ONE unit (#648,
        F-36, #1137). Returns True iff this call claimed a live, unexpired invitation for a user
        still in ``status='invited'`` - exactly one concurrent accept wins and a deactivated user
        can never be reactivated by an invite; a losing call changes nothing and returns False."""
        ...

    def create_api_token(self, token: ApiToken) -> None: ...
    def revoke_api_token(self, tenant_id: str, token_id: str) -> None: ...
    def list_api_tokens(self, tenant_id: str) -> list[ApiToken]:
        """All API tokens in a tenant, newest first. ``token_sha256`` is the stored hash, never the
        plaintext (which exists only at issue time); callers must not return it to clients, #559."""
        ...


@runtime_checkable
class EntityRepository(Protocol):
    def add_entities(self, entities: list[DocumentEntity]) -> None: ...
    def delete_for_document(self, tenant_id: str, document_id: str) -> None: ...
    def delete_for_document_types(
        self,
        tenant_id: str,
        document_id: str,
        entity_types: list[str],
        *,
        source: str | None = None,
        keep_source: str | None = None,
    ) -> None:
        """Delete a document's entity rows of the given types.

        POSTAL_CODE rows have TWO producers (#528): the rule-based feature (libpostal address
        components) and the NER feature (PLZ-place split, marked ``metadata["source"]="ner"``).
        The optional filters keep those delete scopes disjoint so each feature re-runs without
        clobbering or duplicating the other's rows:
        - ``source``: delete ONLY rows whose ``metadata['source']`` equals this value;
        - ``keep_source``: delete rows EXCEPT those whose ``metadata['source']`` equals this
          value (rows without the key are deleted).
        """
        ...

    def list_for_document(self, tenant_id: str, document_id: str) -> list[DocumentEntity]: ...
    def list_distinct(
        self,
        tenant_id: str,
        *,
        entity_type: EntityType | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[EntitySummary]: ...
    def documents_for_entity(
        self,
        tenant_id: str,
        entity_type: EntityType,
        normalized_value: str,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Document]: ...
    def mention_document_ids(
        self,
        tenant_id: str,
        term: str,
        *,
        entity_type: EntityType | None = None,
        cap: int = 10_000,
    ) -> tuple[list[str], int, bool]:
        """Active documents that mention ``term`` - any entity whose ``normalized_value`` contains
        it as a case-insensitive substring (so a surface form like "m-net" matches the CUSTOM_TOKEN
        ``m-net``, the ORG ``m-net telekommunikations gmbh`` and its alias variants alike),
        optionally constrained to ``entity_type``. Returns ``(ids, total, truncated)`` like
        ``DocumentRepository.list_document_ids``: an exact COUNT(DISTINCT document) plus the first
        ``cap`` ids by id. The deterministic "how many documents mention X" count (ADR-0022).
        """
        ...

    def suggest_tokens(
        self,
        tenant_id: str,
        prefix: str,
        *,
        selected: list[str] | None = None,
        limit: int = 10,
    ) -> list[TokenSuggestion]: ...
    def documents_for_tokens(
        self,
        tenant_id: str,
        tokens: list[str],
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[Document]: ...

    def entity_counts_for_documents(
        self, tenant_id: str, document_ids: list[str]
    ) -> dict[str, int]:
        """Entity count per document for the list sidecar, batched GROUP BY over the page's ids."""
        ...


@runtime_checkable
class KnowledgeGraphRepository(Protocol):
    """Canonical entity-node graph built from ``document_entities`` mentions (KAG Phase 1).

    Deterministic, tenant-scoped, idempotent. ``upsert_entities`` creates canonical nodes (existing
    nodes are left untouched - the node identity is a pure function of type+value).
    ``replace_mentions_for_document`` rebuilds one document's mention links in place, so the
    reconciler can re-run a document or backfill the corpus safely.
    """

    def upsert_entities(self, entities: list[KgEntity]) -> None:
        """Insert canonical nodes; nodes that already exist are left unchanged (idempotent)."""
        ...

    def replace_mentions_for_document(
        self, tenant_id: str, document_id: str, mentions: list[KgEntityMention]
    ) -> None:
        """Idempotently replace a document's mention links (delete then insert)."""
        ...

    def get_entity(self, tenant_id: str, entity_id: str) -> KgEntity | None: ...

    def mentions_for_document(self, tenant_id: str, document_id: str) -> list[KgEntityMention]: ...

    def relations_for_document(self, tenant_id: str, document_id: str) -> DocumentRelations:
        """The document's KG footprint (#731): its entity mentions resolved to canonical nodes
        (label + type), and the relation edges touching at least one of those nodes."""
        ...

    def mentions_for_entity(
        self, tenant_id: str, entity_id: str, *, limit: int | None = None, offset: int = 0
    ) -> list[KgEntityMention]:
        """Mentions (across documents) resolving to one canonical node - the cross-document
        readout and a Phase-3 traversal seed. ``limit``/``offset`` page the rows (#628, F-18);
        the default (None) returns all, preserving the pre-pagination behavior."""
        ...

    def entity_count(self, tenant_id: str) -> int:
        """Number of distinct canonical nodes for a tenant."""
        ...

    def purge_document(self, tenant_id: str, document_id: str) -> int:
        """Remove a deleted document's KG footprint; return the number of entities pruned.

        Clears the document's edge provenance (pruning now-evidenceless edges) and deletes canonical
        entities left with no mentions - their edges + provenance cascade. The orphan prune is
        tenant-wide, so it also clears any pre-existing orphaned nodes. Call after the document's
        ``kg_entity_mentions`` rows are gone (they cascade from ``document_entities``)."""
        ...

    def prune_orphan_entities(self, tenant_id: str) -> int:
        """Delete canonical entities with no remaining mentions (tenant-wide); return the count.

        A node loses its last mention when re-extraction changes what a document produces - e.g.
        the PLZ-split (#528) turns "80287 München" into a separate city + postal-code node,
        orphaning the old fused node. ``upsert_entities`` never deletes, so entity_graph reprocess
        must call this to drop the leftovers. Alias nodes (``canonical_id`` set) are intentional
        zero-mention state, kept so a merge stays reversible. Edges + provenance cascade via FK."""
        ...

    def replace_edges_for_document(
        self,
        tenant_id: str,
        document_id: str,
        edges: list[KgEdge],
        provenance: list[KgEdgeProvenance],
    ) -> None:
        """Idempotently replace all edges sourced from this document.

        Deletes all provenance rows for ``document_id``, upserts the new edge rows, inserts the
        new provenance rows, then recomputes ``evidence_count`` and prunes edges whose count drops
        to zero (no remaining provenance from any document).
        """
        ...

    def add_edges(self, edges: list[KgEdge], provenance: list[KgEdgeProvenance]) -> None:
        """Add edges + provenance WITHOUT replacing any document's existing edges.

        Upserts the edge rows, inserts the provenance rows, and recomputes ``evidence_count`` for
        the affected edges. Unlike ``replace_edges_for_document`` this never deletes - used for a
        manual edge (e.g. the ``Split`` decomposition linking the two parts) whose provenance is
        the fused mention's documents."""
        ...

    def edges_for_entity(self, tenant_id: str, entity_id: str) -> list[KgEdge]:
        """All edges where ``entity_id`` is the source or destination (inbound + outbound)."""
        ...

    def edge_count(self, tenant_id: str) -> int:
        """Number of distinct directed edges for a tenant."""
        ...

    # ------------------------------------------------------------------ Phase 3: traversal

    def neighborhood(
        self,
        tenant_id: str,
        entity_ids: Sequence[str],
        *,
        hops: int = 1,
        edge_limit: int = 250,
    ) -> tuple[list[KgEdge], list[KgEdgeProvenance]]:
        """The bounded ``hops``-hop edge neighborhood around the seed ``entity_ids`` (KAG Phase 3).

        Default ``edge_limit`` is 250 (#989); edges directly touching a seed are always ranked
        before neighbor-to-neighbor cross edges so cross links never crowd out star edges.

        Returns the edges of the connected subgraph reachable within ``hops`` of any seed (both
        endpoints inside the reached set), capped at ``edge_limit`` (highest-evidence first), plus
        every provenance row for those edges. Tenant-scoped, cycle-safe, deterministic.
        """
        ...

    def path_between(
        self,
        tenant_id: str,
        src_entity_id: str,
        dst_entity_id: str,
        *,
        max_hops: int = 2,
        edge_limit: int = 64,
    ) -> tuple[list[KgEdge], list[KgEdgeProvenance]]:
        """A shortest edge path (treating edges as undirected) between two entities within
        ``max_hops``, plus the provenance of the edges on it; ``([], [])`` when none exists."""
        ...

    # ------------------------------------------------------------------ alias-folding tier

    def list_entities(self, tenant_id: str) -> list[KgEntity]:
        """Every canonical node for a tenant - the input to the alias-folding pass."""
        ...

    # ------------------------------------------------------------------ Phase 1: traversal API

    def list_entities_page(
        self,
        tenant_id: str,
        *,
        entity_type: EntityType | None = None,
        query: str | None = None,
        limit: int = 100,
        offset: int = 0,
        connected_only: bool = False,
    ) -> list[KgEntity]:
        """Paginated, filterable canonical node list for the KG traversal UI (KAG Phase 1).

        Optional ``entity_type`` filter and case-insensitive ``query`` substring match on
        ``normalized_value`` (``ILIKE '%query%'``). Results are ordered by ``normalized_value``
        ASC. Does not modify ``list_entities``, which the alias pass uses.
        """
        ...

    def get_entities(self, tenant_id: str, entity_ids: Sequence[str]) -> list[KgEntity]:
        """Batch-fetch canonical nodes by id; returns an empty list for empty input.

        Used to resolve the node set referenced by ``neighborhood`` edges.
        """
        ...

    def entity_type_counts(self, tenant_id: str) -> list[EntityTypeCount]:
        """Count of canonical nodes per entity type for a tenant (for the KG stats endpoint)."""
        ...

    def list_shared_surname_groups(
        self, tenant_id: str, *, limit: int = 100
    ) -> list[KgSurnameGroup]:
        """Canonical PERSON nodes grouped by parsed ``family_name`` where two or more share one
        (#532). Grouping is case-insensitive; only nodes whose metadata carries a non-empty
        ``family_name`` participate. A weak hint for the family-discovery panel - never a fact,
        never an input to entity MERGE. Returns at most ``limit`` groups, surname-ordered.

        Each group's ``hidden_pairs`` lists member pairs already resolved - already linked by a
        ``RELATED_TO`` edge (#608) or dismissed as "not family" (#609). A group whose every pair is
        resolved is omitted, so the panel converges to empty.
        """
        ...

    def dismiss_family_pair(self, tenant_id: str, pair_key: str, *, actor: str = "user") -> None:
        """Persist a "not family" dismissal for a shared-surname pair so it is never re-offered
        (#609). ``pair_key`` is the two entity ids sorted and joined by ``|`` (order-independent).
        Idempotent.
        """
        ...

    def dismissed_family_pairs(self, tenant_id: str) -> set[str]:
        """The set of dismissed shared-surname ``pair_key`` values for a tenant (#609)."""
        ...

    def list_family_focus(self, tenant_id: str) -> list[FamilyFocusPerson]:
        """The tenant's family-hints focus person list, ordered by label (#1148)."""
        ...

    def add_family_focus(
        self,
        tenant_id: str,
        label: str,
        *,
        entity_id: str | None = None,
        actor: str = "user",
    ) -> FamilyFocusPerson:
        """Add (or return existing, case-insensitively by label) a focus-list entry (#1148)."""
        ...

    def remove_family_focus(self, tenant_id: str, focus_id: str) -> bool:
        """Remove a focus-list entry by id; returns True if a row was deleted (#1148)."""
        ...

    def alias_map(self, tenant_id: str) -> dict[tuple[str, str], str]:
        """``(entity_type, alias_normalized) -> canonical_entity_id`` for every folded alias.

        The alias-aware resolve path consults this so a mention of a folded surface form points
        straight at the canonical node, making the merge survive document re-ingestion.
        """
        ...

    def resolve_aliases(self, tenant_id: str, folds: list[AliasFold]) -> int:
        """Apply alias folds reversibly under a per-tenant advisory lock; return merged count.

        Routes each fold through lineage-backed ``merge_entities`` (the alias node is KEPT with
        ``canonical_id`` set, never hard-deleted) and returns how many merges were applied.
        """
        ...

    # ------------------------------------------------------------------ entity resolution (#508)

    def find_similar_entities(
        self,
        tenant_id: str,
        entity_type: EntityType,
        normalized_value: str,
        *,
        threshold: float = 0.7,
        limit: int = 10,
    ) -> list[KgEntityMatch]:
        """Canonical same-type nodes whose ``normalized_value`` is trigram-similar to the probe.

        Fuzzy tier of the matching cascade: pg_trgm ``similarity()`` (word-order-insensitive) at
        or above ``threshold``, best first, capped at ``limit``. Only CANONICAL nodes are
        returned (``canonical_id`` unset or self); alias nodes are already merged. Index-backed
        (GIN ``gin_trgm_ops``), never a tenant scan.
        """
        ...

    def merge_entities(
        self,
        tenant_id: str,
        canonical_id: str,
        alias_id: str,
        *,
        method: str,
        score: float | None = None,
        actor: str = "system",
    ) -> bool:
        """Fold ``alias_id`` into ``canonical_id`` reversibly; True when a merge was applied.

        The alias node is KEPT with ``canonical_id`` set, so ``split_entity`` can undo the merge.
        Re-points the alias's
        mentions and edges onto the canonical (merging duplicate edges by moving provenance and
        recomputing evidence counts), records the alias's surface form in ``kg_entity_aliases``
        (so re-ingestion resolves straight to the canonical), flattens chains (nodes pointing at
        the alias now point at the canonical), and writes a ``kg_entity_merge_log`` row with
        ``method``/``score``/``actor``. Same-tenant, same-type only; a self-merge or missing
        node is a no-op returning False. Idempotent: re-merging an already-merged pair re-asserts
        the state and returns False.
        """
        ...

    def split_entity(self, tenant_id: str, alias_id: str, *, actor: str = "system") -> bool:
        """Undo a merge: promote ``alias_id`` back to its own canonical; True when it was an alias.

        Clears ``canonical_id``, removes the merge's own ``kg_entity_aliases`` mappings, and
        logs a ``split`` row. When per-merge lineage was recorded (#970), mentions and edge
        provenance that came from this alias are moved back from the former canonical onto
        ``alias_id`` (restoring merged-away duplicate edges) and chain child aliases are restored
        to point at ``alias_id`` again. Merges made before lineage tracking fall back to the
        legacy behavior (next KG feature reprocess re-derives mentions).
        """
        ...

    def rename_entity(self, tenant_id: str, entity_id: str, display_name: str | None) -> bool:
        """Set (or clear, with ``None``) a node's display-name override; True when the node exists.

        Only the shown label changes - the node id, normalized value, mentions and edges are
        untouched - so an OCR'd name can be corrected without rebuilding the graph."""
        ...

    def list_merge_suggestions(
        self,
        tenant_id: str,
        *,
        threshold: float = 0.6,
        limit: int = 50,
    ) -> list[KgMergeSuggestion]:
        """Propose candidate merges among a tenant's canonical nodes; best-scoring first.

        Blocking is by ``(tenant_id, entity_type)`` and trigram-index-backed (the ``%`` operator
        against the GIN index), NOT an O(n^2) tenant scan. Pairs at or above ``threshold`` are
        labeled by the first cascade stage that fires: ``token_set`` (identical token-sort keys,
        score 1.0), ``token_subset`` (proper token subset, 0.85), ``token_typo`` (one
        single-character-typo token pair, 0.75) or ``fuzzy_trgm``. Proposals only - applying one
        is ``merge_entities``; only ``token_set`` is certain, everything else is LLM-adjudicated.
        """
        ...

    # ------------------------------------------------------------------ adjudication cache (#535)

    def get_cached_verdicts(
        self, tenant_id: str, keys: Sequence[tuple[str, str, str]]
    ) -> dict[tuple[str, str, str], KgAdjudicationVerdict]:
        """Batch-read cached LLM adjudication verdicts for ``(pair_key, method, score_bucket)``.

        Returns a map from each requested key to its cached ``KgAdjudicationVerdict`` (missing keys
        are absent). Lets ``adjudicate_suggestions`` short-circuit the LLM on a cache hit so a
        repeat ``GET /merge-suggestions`` over unchanged candidates makes zero model calls (#535).
        The key is order-independent and normalized (see ``merge_adjudication_pair_key``), so it
        survives a KG rebuild that re-mints the suggestion rows.
        """
        ...

    def put_cached_verdict(
        self,
        tenant_id: str,
        *,
        pair_key: str,
        method: str,
        score_bucket: str,
        verdict: KgAdjudicationVerdict,
    ) -> None:
        """Persist one adjudication verdict, keyed on the normalized pair (#535). Idempotent
        upsert on ``(tenant_id, pair_key, method, score_bucket)`` - a re-adjudication of the same
        bucket overwrites the stored verdict."""
        ...

    # ------------------------------------------------------------------ rejected merges (#530)

    def reject_merge(self, tenant_id: str, pair_key: str, *, actor: str = "user") -> None:
        """Record that a user rejected the merge of a pair, keyed on the normalized, order-
        independent ``merge_adjudication_pair_key`` (#530). Idempotent: re-rejecting the same pair
        is a no-op. Persisted so the pair is never re-proposed, even after a KG rebuild."""
        ...

    def rejected_pair_keys(self, tenant_id: str) -> set[str]:
        """The set of normalized pair keys the user has rejected for this tenant (#530). The
        merge-suggestions endpoint drops any suggestion whose pair key is in this set."""
        ...


@runtime_checkable
class Retriever(Protocol):
    def search(
        self,
        tenant_id: str,
        query: str,
        limit: int = 10,
        *,
        filters: QueryFilters | None = None,
    ) -> list[SearchHit]: ...


@runtime_checkable
class GraphRetriever(Protocol):
    """Retrieve a grounded relationship subgraph for a relational/multi-hop question (KAG Phase 3).

    Deterministic and additive: it links the question's terms to canonical knowledge-graph nodes,
    traverses a bounded neighborhood / path, and returns chunk-grounded hits (to fuse into the
    hybrid candidate pool) plus compact relationship triples (to scaffold the grounded prompt).
    Returns an empty ``GraphRetrieval`` when nothing links or no edges are found - the caller then
    behaves exactly as a plain hybrid-RAG turn.
    """

    def retrieve(self, tenant_id: str, question: str, *, limit: int = 10) -> GraphRetrieval: ...


@runtime_checkable
class Reranker(Protocol):
    """Reorder retrieved hits by relevance to the query and return the best ``top_k`` (M6.1)."""

    def rerank(self, query: str, hits: list[SearchHit], *, top_k: int) -> list[SearchHit]: ...


@runtime_checkable
class RagAnswerer(Protocol):
    def answer(self, tenant_id: str, question: str, limit: int = 8) -> RagAnswer: ...

    def answer_thread(
        self, tenant_id: str, history: list[ChatTurn], question: str, limit: int = 8
    ) -> RagAnswer:
        """Answer a follow-up in a conversation (ADR-0018): rewrite (history + question) into a
        standalone retrieval query, then answer it grounded + cited. ``history`` feeds only the
        rewrite, never the answer prompt. Empty history == single-turn ``answer``."""
        ...

    def answer_thread_stream(
        self,
        tenant_id: str,
        history: list[ChatTurn],
        question: str,
        limit: int = 8,
        *,
        reasoning: bool | None = None,
    ) -> Iterator[ChatEvent]:
        """Streaming variant of ``answer_thread`` (M6.4): yields meta / reasoning / token / sources
        / done events. ``reasoning=None`` follows the configured model reasoning (settings);
        True/False overrides it for this turn."""
        ...


@runtime_checkable
class ChatThreadRepository(Protocol):
    """Server-side persistence of chat conversations (M6.4 #248).

    Scope parameters (#1139): ``user_id`` is the authenticated caller's non-empty user id (or None
    for user-less operator tokens / unscoped internal calls, which retain tenant-wide access).
    Named callers access threads they own; ``is_admin=True`` additionally allows legacy
    ``user_id IS NULL`` threads. ``create_thread(user_id=...)`` sets the new thread's owner."""

    def create_thread(
        self, tenant_id: str, title: str = "", *, user_id: str | None = None
    ) -> ChatThread: ...
    def list_threads(
        self,
        tenant_id: str,
        *,
        limit: int = 50,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> list[ChatThread]: ...
    def get_messages(
        self,
        tenant_id: str,
        thread_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> list[ChatMessage]: ...
    def append_message(
        self,
        tenant_id: str,
        thread_id: str,
        role: str,
        content: str,
        *,
        reasoning: str = "",
        citations: list[Citation] | None = None,
        ranking: list[RankedChunk] | None = None,
        metrics: TurnMetrics | None = None,
        steps: list[TraceStep] | None = None,
        memories: list[MemorySource] | None = None,
        agent_mode: str | None = None,
        grounded: bool | None = None,
        learning_status: str | None = None,
        answer_origin: str | None = None,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> ChatMessage: ...
    def replace_message_with_version(
        self,
        tenant_id: str,
        thread_id: str,
        message_id: str,
        *,
        content: str,
        reasoning: str = "",
        citations: list[Citation] | None = None,
        ranking: list[RankedChunk] | None = None,
        metrics: TurnMetrics | None = None,
        steps: list[TraceStep] | None = None,
        memories: list[MemorySource] | None = None,
        agent_mode: str | None = None,
        grounded: bool | None = None,
        learning_status: str | None = None,
        answer_origin: str | None = None,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> ChatMessage | None:
        """Replace an assistant message with a new version, archiving its current answer in
        ``previous_answers`` (oldest to newest, at most the latest 9 kept). Returns None if the
        message is missing or not an assistant message in this thread."""
        ...

    def thread_exists(
        self,
        tenant_id: str,
        thread_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> bool: ...
    def delete_thread(
        self,
        tenant_id: str,
        thread_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> None: ...
    def delete_messages_from(
        self,
        tenant_id: str,
        thread_id: str,
        message_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> int:
        """Delete ``message_id`` and every message after it in the thread (chronological order).
        Used to truncate a conversation when a question is deleted or edited. Also resets the
        thread's rolling summary (``summary=''``, ``summary_through=0``) atomically. Returns the
        count removed (0 if the message isn't in the caller's thread)."""
        ...

    def update_title(
        self,
        tenant_id: str,
        thread_id: str,
        title: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> ChatThread | None:
        """Rename a thread (sets title_source='manual'). Returns the updated thread, or None when it
        is not accessible to the caller."""
        ...

    def set_auto_title(
        self,
        tenant_id: str,
        thread_id: str,
        title: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> None:
        """Set an auto-generated title (keeps title_source='auto'), but only while the thread is
        still auto-titled - a manual rename is never overwritten. Best-effort; no-op on unknown
        thread or blank title."""
        ...

    def get_summary(
        self,
        tenant_id: str,
        thread_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> tuple[str, int]:
        """The thread's rolling summary and its watermark (ADR-0022 Phase 3): ``(summary,
        summary_through)`` where ``summary_through`` is the number of leading messages already
        folded in. ``("", 0)`` for an inaccessible thread or one with no summary yet."""
        ...

    def update_summary(
        self,
        tenant_id: str,
        thread_id: str,
        summary: str,
        summary_through: int,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> None:
        """Persist the recomputed rolling summary + watermark. Idempotent overwrite."""
        ...

    def set_message_learning_status(
        self,
        tenant_id: str,
        message_id: str,
        status: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> bool:
        """Set ``learning_status`` on a message in a thread visible to the caller.

        Returns True when updated, False when the message is missing, in another tenant or in a
        thread not visible to (``user_id``, ``is_admin``)."""
        ...

    def get_message_learning_state(
        self,
        tenant_id: str,
        message_id: str,
        *,
        user_id: str | None = None,
        is_admin: bool = False,
    ) -> MessageLearningState | None:
        """Return ``MessageLearningState`` (``learning_status``, ``answer_origin``, ``grounded``,
        ``thread_id``) for a visible message, or None when missing or inaccessible to caller."""
        ...


@runtime_checkable
class MemoryRepository(Protocol):
    """Long-term semantic memory store (ADR-0022). Tenant-scoped; recall is cosine-nearest over the
    stored embeddings, skipping superseded rows."""

    def remember(self, tenant_id: str, memory: Memory, embedding: list[float]) -> None:
        """Persist a memory with its embedding (idempotent on ``memory.id``)."""
        ...

    def recall(
        self,
        tenant_id: str,
        embedding: list[float],
        *,
        limit: int = 5,
        min_similarity: float = 0.0,
    ) -> list[Memory]:
        """The ``limit`` non-superseded memories nearest ``embedding`` (cosine), nearest first,
        with cosine similarity >= ``min_similarity``."""
        ...

    def supersede(self, tenant_id: str, memory_ids: Sequence[str]) -> int:
        """Mark the given non-superseded memories for ``tenant_id`` as superseded (kept on disk).
        Returns the number of rows newly superseded."""
        ...

    def list_memories(self, tenant_id: str, *, limit: int = 200) -> list[Memory]:
        """All non-superseded memories for the tenant, newest first - for the management UI."""
        ...

    def delete_memory(self, tenant_id: str, memory_id: str) -> None:
        """Delete one memory by id (tenant-scoped). Idempotent."""
        ...

    def forget_all(self, tenant_id: str) -> int:
        """Delete every memory for the tenant; returns the count removed."""
        ...


@runtime_checkable
class StatsRepository(Protocol):
    def summary(
        self, tenant_id: str, *, dependencies: Sequence[tuple[str, str]] = ()
    ) -> StatsSummary:
        """``dependencies`` = the stage DAG edges (feature, prerequisite): pending rows whose
        prerequisites are not all done are reported as ``blocked``, not ``queued`` (#848)."""
        ...


@runtime_checkable
class FeatureProcessor(Protocol):
    """A named, versioned, idempotent document-processing capability (ADR-0009)."""

    name: str
    version: int

    def process(self, tenant_id: str, document_id: str) -> None: ...


@runtime_checkable
class FeatureRepository(Protocol):
    """The per-document feature ledger; the unit of work for the reconciler (ADR-0009)."""

    def record_done(
        self, tenant_id: str, document_id: str, feature: str, feature_version: int
    ) -> None: ...
    def ensure_for_active(self, tenant_id: str, features: list[tuple[str, int]]) -> int: ...
    def seed_for_document(
        self, tenant_id: str, document_id: str, stages: list[tuple[str, int]]
    ) -> int:
        """Seed pending stage rows for one document before it is active (e.g. a ``processing``
        document at intake). Idempotent: skips stages that already have a row. Returns the count."""
        ...

    def claim_next(
        self,
        tenant_id: str,
        *,
        now: datetime,
        reclaim_before: datetime,
        dependencies: Sequence[tuple[str, str]] = (),
        lane_limits: Mapping[str, int] | None = None,
        lane_groups: Mapping[str, str] | None = None,
        lane_group_limits: Mapping[str, int] | None = None,
        only_features: Sequence[str] | None = None,
    ) -> DocumentFeature | None:
        """Claim the next due feature row (pending / retryable-failed / stale-running). A row is
        only claimable once every ``(feature, prerequisite)`` edge in ``dependencies`` for its
        feature has a ``done`` row on the same document - so a stage waits for its inputs.

        Each stage is its own queue with its own WIP lane (#848): a row is claimable only while
        its feature has fewer running rows than ``lane_limits[feature]`` (default: unlimited).
        ``lane_groups``/``lane_group_limits`` add a SHARED cap across features (e.g. all
        LLM-backed features share one 'llm' budget bounding external API concurrency)."""
        ...

    def mark_done(
        self,
        feature_id: str,
        *,
        feature_version: int,
        metrics: FeatureMetrics | None = None,
        expected_attempts: int | None = None,
    ) -> bool:
        """Mark a feature row done. When ``metrics`` is given (the reconciler measured this run),
        persist it onto the row's ``metrics`` jsonb; when None, leave the column unchanged.
        When ``expected_attempts`` is given the update is fenced on
        ``status='running' AND attempts=expected_attempts`` so a superseded attempt cannot
        overwrite newer state; returns True when the row was updated, False when fenced out
        (or not found)."""
        ...

    def mark_failed(
        self,
        feature_id: str,
        *,
        error: str,
        next_attempt_at: datetime,
        terminal: bool = False,
        expected_attempts: int | None = None,
        dependencies: Sequence[tuple[str, str]] = (),
    ) -> bool:
        """Mark a claimed feature attempt failed. When ``terminal`` is True (e.g. no processor
        registered), exhaust retry attempts so the row is never re-claimed. When
        ``expected_attempts`` is given, fence on ``status='running' AND attempts=expected_attempts``
        and return False without side effects for stale completions. When the row becomes
        terminally failed (``attempts >= max_attempts`` or ``terminal``), transitive dependents
        derived from ``dependencies`` are also marked failed with an ``upstream_failed:<feature>``
        reason so they never starve as ``pending``."""
        ...

    def heartbeat(
        self, feature_id: str, *, expected_attempts: int, at: datetime | None = None
    ) -> bool:
        """Renew the lease on a running feature row (``last_attempt_at`` and ``updated_at``).
        Only updates while the row is still ``running`` with ``attempts == expected_attempts``;
        returns False once the claim was reset or reclaimed (lease lost)."""
        ...

    def feature_counts_for_documents(
        self, tenant_id: str, document_ids: list[str]
    ) -> dict[str, tuple[int, int]]:
        """(done, failed) feature counts per document for the list tooltip, in one batched query.
        Documents with no feature rows are absent from the returned map."""
        ...

    def list_for_document(self, tenant_id: str, document_id: str) -> list[DocumentFeature]: ...
    def list_for_tenant(self, tenant_id: str, *, limit: int = 2000) -> list[DocumentFeature]: ...

    def documents_with_open_features(self, tenant_id: str) -> set[str]:
        """Ids of documents with any feature row still pending/running (#848 in-flight list)."""
        ...

    def list_for_documents(self, tenant_id: str, document_ids: list[str]) -> list[DocumentFeature]:
        """Feature rows for a specific set of documents (the list view's visible page), uncapped.

        The badge view must cover exactly the documents on screen; ``list_for_tenant``'s row cap can
        otherwise silently drop the newest documents' badges once a tenant has many documents.
        """
        ...

    def reset(self, tenant_id: str, document_id: str, feature: str) -> bool:
        """Requeue a feature for another attempt (manual retry). Refuses ``running`` rows (returns
        False): a mid-flight attempt would otherwise double-run and write from stale data while
        the fresh attempt re-runs concurrently. Orphaned ``running`` rows are recovered by
        ``requeue_running`` / lease reclaim instead."""
        ...

    def requeue_running(self, tenant_id: str, *, reclaim_before: datetime) -> int:
        """Reset lease-expired ``running`` rows (``last_attempt_at < reclaim_before`` and
        ``attempts < max_attempts``) back to ``pending`` (returns the count). Safe with live
        sibling workers: rows holding a fresh lease are never touched."""
        ...


# --- Security -------------------------------------------------------------------------------


@runtime_checkable
class SecurityPolicy(Protocol):
    def is_allowed(self, mime: str, size_bytes: int) -> bool: ...
    def decide(self, mime: str, size_bytes: int) -> SecurityDecision: ...


@runtime_checkable
class QuarantineService(Protocol):
    def quarantine(self, path: str, reason: str) -> None: ...


@runtime_checkable
class LongTermMemoryStore(Protocol):
    """Data-plane storage for long-term memory vectors, payloads, revision history and sessions.

    Every method MUST filter by ``tenant_id`` at SQL level; memory rows are additionally scoped by
    ``scope_user_id``. DELETE history events store NULL text so deleted facts are not retained.
    """

    def vector_insert(
        self,
        tenant_id: str,
        scope_user_id: str,
        vectors: list[list[float]],
        ids: list[str],
        payloads: list[dict[str, Any]],
    ) -> None: ...

    def vector_search(
        self,
        tenant_id: str,
        scope_user_id: str,
        vector: list[float],
        *,
        top_k: int = 10,
        filters: dict[str, Any] | None = None,
    ) -> list[VectorHit]: ...

    def vector_keyword_search(
        self,
        tenant_id: str,
        scope_user_id: str,
        query: str,
        *,
        top_k: int = 10,
        filters: dict[str, Any] | None = None,
    ) -> list[VectorHit]: ...

    def vector_get(self, tenant_id: str, vector_id: str) -> VectorHit | None: ...

    def vector_update(
        self,
        tenant_id: str,
        vector_id: str,
        vector: list[float] | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None: ...

    def vector_delete(self, tenant_id: str, vector_id: str) -> None: ...

    def vector_list(
        self,
        tenant_id: str,
        scope_user_id: str,
        *,
        top_k: int = 200,
        filters: dict[str, Any] | None = None,
    ) -> list[VectorHit]: ...

    def touch_vectors(self, tenant_id: str, vector_ids: list[str]) -> None: ...

    def history_add(
        self,
        tenant_id: str,
        *,
        memory_id: str,
        old_memory: str | None,
        new_memory: str | None,
        event: str,
        created_at: str | None = None,
        updated_at: str | None = None,
        is_deleted: int = 0,
        actor_id: str | None = None,
        role: str | None = None,
    ) -> None: ...

    def history_batch_add(self, tenant_id: str, records: list[dict[str, Any]]) -> None: ...

    def history_get(self, tenant_id: str, memory_id: str) -> list[dict[str, Any]]: ...

    def session_save(
        self, tenant_id: str, session_scope: str, messages: list[dict[str, Any]]
    ) -> None: ...

    def session_last(
        self, tenant_id: str, session_scope: str, limit: int = 10
    ) -> list[dict[str, Any]]: ...

    def forget_scope(
        self, tenant_id: str, scope_user_id: str, session_scopes: list[str]
    ) -> int: ...

    def is_message_turn_suppressed(
        self, tenant_id: str, scope_user_id: str, message_id: str
    ) -> bool:
        """Authoritative DB-backed suppression flag for ``(tenant, scope_user_id, message_id)``."""
        ...

    def get_turn_feedback(
        self, tenant_id: str, scope_user_id: str, message_id: str
    ) -> dict[str, Any]:
        """Return ``{"rating": str | None, "suppressed": bool}`` (``None``/``False`` defaults)."""
        ...

    def set_turn_rating(
        self,
        tenant_id: str,
        scope_user_id: str,
        message_id: str,
        thread_id: str | None,
        rating: str | None,
    ) -> None:
        """Upsert rating (``'good'``, ``'bad'`` or ``None``); never changes ``suppressed``."""
        ...

    def set_turn_suppression(
        self,
        tenant_id: str,
        scope_user_id: str,
        message_id: str,
        suppressed: bool,
        *,
        thread_id: str | None = None,
    ) -> None:
        """Set ``suppressed`` on the principal's feedback row, preserving its ``rating``."""
        ...

    def link_turn_explicit_items(
        self,
        tenant_id: str,
        scope_user_id: str,
        memory_ids: list[str],
        message_id: str,
        turn_key: str,
    ) -> None:
        """Tag owned ``origin='explicit'`` items with ``source_message_id`` and ``turn_key``."""
        ...

    def turn_items_by_message(
        self,
        tenant_id: str,
        scope_user_id: str,
        message_id: str,
        *,
        legacy_turn_key: str | None = None,
        legacy_thread_id: str | None = None,
        limit: int = 20,
    ) -> list[VectorHit]:
        """Active (non-superseded) rows tagged ``source_message_id == message_id``, plus rows
        with no ``source_message_id`` matching ``legacy_turn_key`` and ``legacy_thread_id`` when
        both legacy args are supplied. Ordered newest first and capped at ``limit``."""
        ...

    def delete_items_with_tombstones(
        self,
        tenant_id: str,
        memory_ids: list[str],
        *,
        allowed_scope: str | None = None,
    ) -> list[VectorHit]:
        """Atomically delete owned rows (optionally also restricted to ``allowed_scope``) and
        insert redacted ``DELETE`` history rows (NULL text, ``is_deleted=1``). Returns snapshots."""
        ...

    def delete_turn_auto_items_atomic(
        self,
        tenant_id: str,
        scope_user_id: str,
        *,
        message_id: str | None,
        turn_key: str,
    ) -> int:
        """Atomically delete ``origin='auto'`` rows matching ``message_id`` (when given) or
        ``turn_key``, with redacted ``DELETE`` tombstones. Returns count deleted."""
        ...

    def get_latest_forget_journal(
        self,
        tenant_id: str,
        scope_user_id: str,
        message_id: str,
        *,
        forget_token: str | None = None,
    ) -> dict[str, Any] | None:
        """Latest journal row by ``created_at DESC`` for ``(tenant, scope_user_id, message_id)``
        (or exact ``forget_token`` still scoped to that principal/message), else None.

        Returned dict keys: ``forget_token``, ``tenant_id``, ``scope_user_id``, ``message_id``,
        ``turn_key``, ``reason``, ``snapshots`` (list of payload dicts each carrying ``id``, never
        embeddings/vectors), ``restored_at`` (ISO str or None), ``restored_ids`` (list[str] or
        None) and ``created_at`` (ISO str or None)."""
        ...

    def forget_turn_atomic(
        self,
        tenant_id: str,
        scope_user_id: str,
        message_id: str,
        thread_id: str | None,
        turn_key: str,
        reason: str = "chat_not_good",
        explicit_memory_ids: list[str] | None = None,
    ) -> tuple[str, list[VectorHit]]:
        """Single transaction: upsert ``rating='bad', suppressed=true``; lock and delete owned
        auto rows for this message (or legacy ``turn_key``+``thread_id``) and owned supplied
        ``origin='explicit'`` ids linked to ``message_id`` or unlinked in ``thread_id``;
        redacted DELETE
        tombstones; insert journal snapshots.

        Repeated call finding 0 rows and an existing unrestored latest journal returns that
        journal's ``forget_token`` and ``[]`` without overwriting it. Returns ``(forget_token,
        deleted_hits)``."""
        ...

    def restore_turn_atomic(
        self,
        tenant_id: str,
        scope_user_id: str,
        message_id: str,
        vectors: list[list[float]],
        new_ids: list[str],
        previous_rating: str | None,
        forget_token: str | None = None,
    ) -> tuple[list[str], list[VectorHit], bool]:
        """Atomically restore the target journal row (``forget_token`` if given, else latest by
        ``created_at DESC``) under ``FOR UPDATE`` row lock.

        ``vectors`` and ``new_ids`` MUST be aligned in snapshot order of
        ``get_latest_forget_journal`` (computed outside the transaction; raises ``ValueError``
        on length mismatch for an unrestored row). If journal already has ``restored_at`` set,
        returns ``(restored_ids, live_hits, False)`` with no new rows or history. If no journal
        exists, returns ``([], [], False)``. Otherwise re-inserts snapshot payloads with new
        ids, original category/origin/turn_key/source_message_id, ``superseded=False`` and ADD
        history, marks ``restored_at``/``restored_ids``, sets ``suppressed=false`` and
        ``rating=previous_rating``, returning ``(new_ids, live_hits, True)``."""
        ...

    def apply_supersessions_atomic(
        self,
        tenant_id: str,
        new_id: str,
        old_ids_with_text: dict[str, str],
        lineage_meta: dict[str, Any],
    ) -> int:
        """Atomically mark eligible prior auto rows ``superseded=True, superseded_by=new_id``
        with ``UPDATE`` history rows and merge ``supersedes`` + ``lineage_meta`` into ``new_id``
        (``superseded=False``). Re-checks inside the transaction that each target row belongs to
        ``tenant_id`` and new row's ``scope_user_id`` and still has ``origin='auto'``,
        ``category != 'explicit'`` and falsy ``edited_by_user``; skips protected/changed rows.
        ``old_ids_with_text`` maps candidate old id to text (fallback history text). Returns the
        number of rows superseded (0 when new row missing or nothing eligible)."""
        ...


@runtime_checkable
class LongTermMemoryService(Protocol):
    """User-scoped long-term memory domain service (implemented by the Mem0 engine adapter)."""

    def recall(
        self,
        tenant_id: str,
        user_id: str | None,
        query: str,
        *,
        limit: int = 5,
        min_score: float = 0.35,
    ) -> list[MemoryRecall]: ...

    def add_explicit(
        self,
        tenant_id: str,
        user_id: str | None,
        text: str,
        *,
        category: str = "explicit",
        thread_id: str | None = None,
    ) -> Memory: ...

    def learn_from_turn(
        self,
        tenant_id: str,
        user_id: str | None,
        question: str,
        answer: str,
        *,
        thread_id: str | None = None,
        source_message_id: str | None = None,
        turn_key: str | None = None,
        learning_origin: str | None = None,
        status_writer: Callable[[str], None] | None = None,
    ) -> list[Memory]: ...

    def list_memories(
        self,
        tenant_id: str,
        user_id: str | None,
        *,
        query: str | None = None,
        category: str | None = None,
        limit: int = 200,
    ) -> list[Memory]: ...

    def update_memory(
        self, tenant_id: str, user_id: str | None, memory_id: str, text: str
    ) -> Memory | None: ...

    def delete_memory(self, tenant_id: str, user_id: str | None, memory_id: str) -> bool: ...

    def forget_all(self, tenant_id: str, user_id: str | None) -> int: ...

    def memory_history(
        self, tenant_id: str, user_id: str | None, memory_id: str
    ) -> list[MemoryRevision] | None: ...


@runtime_checkable
class DocumentFavoriteRepository(Protocol):
    """Per-user document favorite flags (#1317), scoped by (tenant_id, principal user_id)."""

    def favorite_ids_for_documents(
        self, tenant_id: str, user_id: str, document_ids: Sequence[str]
    ) -> set[str]: ...

    def list_favorite_ids(self, tenant_id: str, user_id: str) -> list[str]:
        """All favorited document ids for the principal, most recently favorited first."""
        ...

    def set_favorites(
        self, tenant_id: str, user_id: str, document_ids: Sequence[str], favorite: bool
    ) -> int: ...
