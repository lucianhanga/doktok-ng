"""Contracts-first data schemas for DokTok NG.

These Pydantic models are the canonical shapes for documents, ingestion jobs, chunks, entities,
artifacts, and audit events. They are defined in the contracts package so that core logic and all
adapters depend on the same shapes. See docs/architecture and brief sections 14-16.

Every tenant-owned entity carries a ``tenant_id`` (ADR-0007). Tenant identity always comes from the
authenticated token, never from request input (ADR-0008).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, StrictBool, field_validator, model_validator


class JobStatus(StrEnum):
    """Ingestion job state machine (ADR-0004)."""

    QUEUED = "queued"
    DETECTING = "detecting"
    HASHING = "hashing"
    NORMALIZING = "normalizing"
    EXTRACTING = "extracting"
    CHUNKING = "chunking"
    EMBEDDING = "embedding"
    INDEXING = "indexing"
    ACTIVATING = "activating"
    ACTIVE = "active"
    FAILED = "failed"
    QUARANTINED = "quarantined"
    DUPLICATE = "duplicate"


class DocumentStatus(StrEnum):
    PROCESSING = "processing"
    ACTIVE = "active"
    FAILED = "failed"
    QUARANTINED = "quarantined"
    DUPLICATE = "duplicate"


class SecurityDecision(StrEnum):
    """Outcome of evaluating an ingested file against the security policy."""

    ALLOW = "allow"
    QUARANTINE = "quarantine"
    REJECT = "reject"


class AuditEventType(StrEnum):
    """Controlled vocabulary for the immutable activity/audit trail (ADR-0006)."""

    DOCUMENT_RECEIVED = "document.received"
    DOCUMENT_IDENTIFIED = "document.identified"
    DOCUMENT_ACTIVATED = "document.activated"
    DOCUMENT_QUARANTINED = "document.quarantined"
    DOCUMENT_FAILED = "document.failed"
    DOCUMENT_DUPLICATE = "document.duplicate"
    # Enrichment features driven by the reconciler (classify/NER/records/chunk_embed/...).
    FEATURE_COMPLETED = "feature.completed"
    FEATURE_FAILED = "feature.failed"
    # User-initiated lifecycle actions.
    FEATURE_RETRIED = "feature.retried"
    DOCUMENT_ROTATED = "document.rotated"
    DOCUMENT_REINGESTED = "document.reingested"
    # A user renamed the document title (#537); details carry the old/new title, never a secret.
    DOCUMENT_RENAMED = "document.renamed"
    # A user edited or reset Location / Document Date (#1095); details carry field changes only.
    DOCUMENT_METADATA_UPDATED = "document.metadata_updated"
    # User-authored notes (#736): addition + deletion (with a body snapshot) are both in the trail.
    DOCUMENT_NOTE_ADDED = "document.note_added"
    DOCUMENT_NOTE_DELETED = "document.note_deleted"
    # Document tags (epic #543): every tag mutation is in the trail; a forced in-use delete is a
    # warning (it changes every user's view).
    TAG_CREATED = "tag.created"
    TAG_UPDATED = "tag.updated"
    TAG_DELETED = "tag.deleted"
    # A tag merged into a survivor (#550): details carry loser/survivor + method='manual'.
    TAG_MERGED = "tag.merged"
    # Tag assignment on documents (#546): single per-doc events; a bulk assign/unassign writes one
    # summary row per call.
    DOCUMENT_TAGGED = "document.tagged"
    DOCUMENT_UNTAGGED = "document.untagged"
    DOCUMENT_DELETED = "document.deleted"
    DOCUMENT_VIEWED = "document.viewed"
    DOCUMENT_DOWNLOADED = "document.downloaded"
    # The human upload itself (#635, F-21): the worker later logs pipeline events as "worker", so
    # without this row the uploader's identity is lost for incident response.
    DOCUMENT_UPLOADED = "document.uploaded"
    # System-level (non-document) events (M15 #373): configuration + service lifecycle.
    SETTINGS_CHANGED = "settings.changed"
    SERVICE_STARTED = "service.started"
    # Egress posture (no-egress gate). ENABLED = a settings change turned on remote egress (document
    # content will now leave the host - the auditable opt-in). BLOCKED = a runtime sink refused a
    # saved egress config because DOKTOK_NO_EGRESS is on (defense-in-depth, surfaced not silent).
    EGRESS_ENABLED = "egress.enabled"
    EGRESS_BLOCKED = "egress.blocked"
    # Backup / disaster-recovery events mirrored into the activity log from the host-written,
    # outside-Postgres append-only history (M12 DRP hardening). The authoritative source is the
    # history.jsonl file; these rows are a non-authoritative, idempotent mirror of a read window.
    BACKUP_COMPLETED = "backup.completed"
    BACKUP_FAILED = "backup.failed"
    DRILL_COMPLETED = "drill.completed"
    # Portable restore lifecycle (M12 portable restore Phase 2). Restoring the whole system from an
    # uploaded archive is the most destructive operation in the app, so every step is audited.
    RESTORE_PREVIEWED = "restore.previewed"
    RESTORE_REQUESTED = "restore.requested"
    RESTORE_COMPLETED = "restore.completed"
    RESTORE_FAILED = "restore.failed"
    # Knowledge-graph entity resolution actions (user-initiated merge/split, #508).
    ENTITY_MERGED = "entity.merged"
    ENTITY_AUTO_MERGED = (
        "entity.auto_merged"  # #1056: rule-based auto-unite of high-confidence duplicate groups
    )
    ENTITY_SPLIT = "entity.split"
    ENTITY_MERGE_REJECTED = "entity.merge_rejected"  # #530: user rejected a suggested merge
    ENTITY_RENAMED = "entity.renamed"  # display-name override
    ENTITY_RELATED = "entity.related"  # #532: user confirmed a manual RELATED_TO edge
    ENTITY_FAMILY_DISMISSED = "entity.family_dismissed"  # #609: dismissed a shared-surname pair
    ENTITY_FAMILY_FOCUS_ADDED = "entity.family_focus_added"  # #1148: added a focus person
    ENTITY_FAMILY_FOCUS_REMOVED = "entity.family_focus_removed"  # #1148: removed a focus person
    ENTITY_KG_LINK_ADDED = "entity.kg_link_added"
    ENTITY_KG_LINK_REMOVED = "entity.kg_link_removed"
    # Tenant / user administration (#559). Security-sensitive: creating members, changing roles,
    # resetting passwords, and issuing/revoking API tokens are all audited with the admin as actor.
    TENANT_CREATED = "tenant.created"
    USER_CREATED = "user.created"
    USER_ROLE_CHANGED = "user.role_changed"
    USER_PASSWORD_RESET = "user.password_reset"  # pragma: allowlist secret
    USER_SESSIONS_REVOKED = "user.sessions_revoked"
    USER_PASSWORD_CHANGED = "user.password_changed"  # pragma: allowlist secret
    API_TOKEN_ISSUED = "api_token.issued"
    API_TOKEN_REVOKED = "api_token.revoked"
    # Membership lifecycle (#557): invitations + user activation/deactivation.
    USER_INVITED = "user.invited"
    USER_DEACTIVATED = "user.deactivated"
    USER_REACTIVATED = "user.reactivated"
    USER_INVITE_ACCEPTED = "user.invite_accepted"
    # Login attempts (auth hardening): observability for credential-stuffing / brute force. Never
    # carries the password; records the attempted email + tenant + source IP.
    AUTH_LOGIN_SUCCEEDED = "auth.login_succeeded"
    AUTH_LOGIN_FAILED = "auth.login_failed"
    # Chat + memory destruction (#635, F-21): deleting/truncating a conversation and forgetting a
    # memory erase user data, so the actor is recorded for each.
    CHAT_THREAD_DELETED = "chat.thread_deleted"
    CHAT_THREAD_TRUNCATED = "chat.thread_truncated"
    CHAT_MEMORY_DELETED = "chat.memory_deleted"
    # Read-only MCP tool invocations (#1141): records the tool name, caller scope and outcome,
    # never returned document content.
    MCP_TOOL_CALLED = "mcp.tool_called"
    # Admin clearing/purging a target user's search history (#1203): audit details carry actor,
    # target user_id and deleted count ONLY - never the search query text.
    USER_HISTORY_CLEARED = "user.history_cleared"


class EntityType(StrEnum):
    PERSON = "PERSON"
    ORG = "ORG"
    GPE = "GPE"
    LOCATION = "LOCATION"
    VEHICLE = "VEHICLE"
    EMAIL = "EMAIL"
    URL = "URL"
    CUSTOM_TOKEN = "CUSTOM_TOKEN"
    # Validated structured identifiers (#518 Phase 1). Each is emitted only after a real
    # validator/parser accepts it (mod-97 checksum, libphonenumber, libpostal, required context
    # cue), never on a bare regex hit, so precision stays near 100%. FAX numbers are typed PHONE
    # (kept simple on purpose).
    PHONE = "PHONE"
    ADDRESS = "ADDRESS"
    POSTAL_CODE = "POSTAL_CODE"
    IBAN = "IBAN"
    VAT_ID = "VAT_ID"
    TAX_NUMBER = "TAX_NUMBER"
    REGISTRATION_NUMBER = "REGISTRATION_NUMBER"
    # Model-based semantic type (#518 Phase 2): professional job titles / roles / positions
    # ("Geschäftsführerin", "Senior Software Engineer"). Open-class, so it is produced by the NER
    # model path (GLiNER open-vocabulary labels or the LLM NER fallback), never by a regex; the
    # GLiNER adapter applies a stricter per-label confidence threshold to keep precision high.
    JOB_TITLE = "JOB_TITLE"
    # No longer extracted (M8.x, #312): the regex matches were mostly noise on real documents.
    # Kept in the vocabulary so historical rows + the cleanup migration still resolve.
    DATE = "DATE"
    MONEY = "MONEY"
    DOCUMENT_ID = "DOCUMENT_ID"
    INVOICE_ID = "INVOICE_ID"
    CONTRACT_ID = "CONTRACT_ID"


class TenantContext(BaseModel):
    """The authenticated caller's tenant (ADR-0008).

    ``user_id`` is populated when the request authenticated via a user-scoped DB token (#554);
    it is ``None`` for the static env-map fallback and for tenant-scoped tokens without a user.
    ``platform_admin`` is True ONLY for host-provisioned static tokens (#700): the platform tier
    is a host credential used by console scripts, never a user identity. ``token_role`` carries
    the api_token row's role (#645, F-33) for user-less machine tokens; ``None`` for static
    tokens and user-bound creds. ``token_id`` is the ``api_tokens`` row id for DB API-token
    callers (``None`` for session JWTs and static tokens); ``via`` is the credential tier
    (``db`` | ``jwt`` | ``static``).
    """

    tenant_id: str
    user_id: str | None = None
    platform_admin: bool = False
    token_role: str | None = None
    token_id: str | None = None
    via: str | None = None


class Tenant(BaseModel):
    """A tenant - the unit of data isolation (ADR-0007). Registry row (#554)."""

    id: str
    name: str
    status: str = "active"  # active | suspended
    created_at: datetime | None = None


class User(BaseModel):
    """A user within a tenant (#554 registry; credentials/sessions #555).

    ``password_hash`` is a self-describing scrypt digest (never the plaintext) and is populated only
    by the registry's credential lookup (``get_user_by_email``); it is ``None`` on the read paths
    (``get_user``) that must not surface it. API responses must never serialize this field - the
    auth router returns a dedicated public shape instead.
    """

    id: str
    tenant_id: str
    email: str
    display_name: str = ""
    status: str = "active"  # active | deactivated
    role: str = "viewer"  # viewer | editor | admin (RBAC, #556)
    password_hash: str | None = None
    created_at: datetime | None = None


class ApiToken(BaseModel):
    """A hashed, revocable bearer token resolving to a tenant (+ optional user), ADR-0008 (#554).

    The plaintext token is never persisted; ``token_sha256`` is the lookup key and ``token_prefix``
    is a short display fragment only. A token is valid when ``revoked_at`` is ``None``.
    """

    id: str
    tenant_id: str
    user_id: str | None = None
    token_sha256: str
    token_prefix: str = ""
    name: str = ""
    # Least-privilege scope for USER-LESS (machine) tokens (#645, F-33): viewer|editor|admin.
    # Ignored for user-bound tokens - those resolve through the user's own registry role.
    role: str = "admin"
    created_at: datetime | None = None
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None


class TokenResolution(BaseModel):
    """The tenant (and optional user) a presented bearer token resolves to (#554).

    ``via`` records WHICH credential tier resolved the token (#613, ADR-0025): ``"db"`` (registry
    api_tokens), ``"static"`` (the host-provisioned env map - platform admin), or ``"jwt"`` (a login
    session token). The API uses it to compute platform-admin status without re-deriving the tier.
    """

    tenant_id: str
    user_id: str | None = None
    via: str = "db"  # db | static | jwt
    # The api_token row's role (#645, F-33) - set for DB-resolved user-less machine tokens; None
    # for static tokens (platform tier) and JWTs (the user's registry role governs).
    role: str | None = None
    # Session token version carried by a login JWT (None for opaque DB/static tokens). Compared
    # against the user's current token version on every request so password resets revoke JWTs.
    token_version: int | None = None
    # The ``api_tokens`` row id for DB-resolved API tokens (None for JWTs and static tokens).
    token_id: str | None = None


class Invitation(BaseModel):
    """A pending invitation to join a tenant (#557). Created alongside an ``invited``-status user;
    the invitee accepts with the one-time token (only its ``token_sha256`` is stored) to set a
    password and activate. ``accepted_at`` is set on acceptance; ``expires_at`` bounds validity."""

    id: str
    tenant_id: str
    user_id: str
    email: str
    role: str = "viewer"
    token_sha256: str
    expires_at: datetime
    created_at: datetime | None = None
    accepted_at: datetime | None = None


class Document(BaseModel):
    id: str
    tenant_id: str
    current_version_id: str | None = None
    sha256: str
    original_filename: str
    detected_mime: str | None = None
    title: str | None = None
    # Who owns the title (#537): 'auto' = the doc_metadata LLM feature may re-derive it on every
    # reprocess; 'manual' = a user renamed it and the auto path must never overwrite it (mirrors
    # the chat-thread title/title_source pattern).
    title_source: str = "auto"
    status: DocumentStatus = DocumentStatus.PROCESSING
    storage_path: str | None = None
    created_at: datetime
    activated_at: datetime | None = None
    ingested_at: datetime | None = None
    # Enrichment (M6.2): document_date/location are None when undeterminable (UI shows "n/a").
    document_date: date | None = None
    location: str | None = None
    # Who owns date/location (#1095): 'auto' = doc_metadata re-derives them; 'manual' = user edit
    # that survives reprocessing. auto_* hold the latest extracted values for reset-to-auto.
    document_date_source: str = "auto"
    location_source: str = "auto"
    auto_document_date: date | None = None
    auto_location: str | None = None
    summary: str | None = None
    # Enrichment abstain marker (M7.3, ADR-0017): True = the document is unidentifiable (extraction
    # succeeded but the content is not meaningful), False = identifiable, None = not yet assessed.
    unidentifiable: bool | None = None
    # For DocumentStatus.DUPLICATE: the id of the already-ingested document this duplicates.
    duplicate_of: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class DocumentListStats(BaseModel):
    """Per-document entity/chunk counts and primary category for the Documents table.

    Sidecar map so the shared ``Document`` shape stays unchanged. Populated only on the list
    response; counts come from batched GROUP BY queries over the page's ids (no N+1).
    """

    entity_count: int = 0
    chunk_count: int = 0
    category: str | None = None


class DocumentListPage(BaseModel):
    """A keyset-paginated page of documents, ordered (created_at DESC, id DESC).

    ``next_cursor`` is an opaque token for the next (older) page; ``None`` means this is the last
    page. ``total`` is the count for the active filters (exact at this scale; may become approximate
    for very large corpora). Keyset paging is correct under the live 4s poll: unlike offset, inserts
    and deletes elsewhere cannot make a page skip or duplicate rows.
    """

    items: list[Document] = Field(default_factory=list)
    total: int = 0
    next_cursor: str | None = None
    # Per-document processing summaries for the list tooltip, keyed by document id (sidecar map so
    # the shared ``Document`` shape stays unchanged for search). Populated only on the list
    # response; done/failed counts come from one batched GROUP BY over this page's ids (no per-row).
    processing: dict[str, ProcessingSummary] = Field(default_factory=dict)
    # Per-document entity/chunk counts and primary category for the Documents table columns.
    stats: dict[str, DocumentListStats] = Field(default_factory=dict)
    # Per-document tags for the list/cards tag chips (#549), keyed by document id (one batched
    # query over the page's ids, no N+1). Only populated on the list response.
    tags: dict[str, list[Tag]] = Field(default_factory=dict)
    # Document ids favorited by the current caller principal (#1317), page ids subset (sidecar).
    favorites: list[str] = Field(default_factory=list)


class DocumentSort(StrEnum):
    """Sort key for the document list. ``acquired`` = when it entered the system (created_at);
    ``created`` = the document's own date (document_date)."""

    ACQUIRED = "acquired"
    CREATED = "created"
    TITLE = "title"
    CATEGORY = "category"
    STATUS = "status"
    ENTITIES = "entities"
    CHUNKS = "chunks"


class SortDir(StrEnum):
    ASC = "asc"
    DESC = "desc"


class TokenMatch(StrEnum):
    """How multiple token filters combine: ANY = OR, ALL = AND (the document must carry all)."""

    ANY = "any"
    ALL = "all"


@dataclass(frozen=True)
class ListAnchor:
    """Keyset cursor anchor for the document list: the sort value + unique id of the last row seen.

    It carries the ``sort``/``direction`` it was produced for so a cursor is self-describing and
    can be rejected if replayed against a different ordering. ``value`` is the row's value for the
    chosen sort column (a datetime for ``acquired``, a date for ``created``, a string for
    ``title``/``category``, or ``None`` when that column is null - null rows always sort last).
    """

    sort: DocumentSort
    direction: SortDir
    value: datetime | date | int | str | None
    doc_id: str


class DocumentIdSelection(BaseModel):
    """All document ids matching a filter, for 'select all matching' bulk actions.

    Capped: when more than the cap match, ``ids`` holds the first ``cap`` and ``truncated`` is
    true, signalling the client to act on the filter server-side rather than shipping an id list.
    """

    ids: list[str] = Field(default_factory=list)
    total: int = 0
    truncated: bool = False


class FavoriteIdsResponse(BaseModel):
    """All favorited document ids for the current principal, most recently favorited first."""

    document_ids: list[str] = Field(default_factory=list)


class FavoriteDocumentsPage(BaseModel):
    """Page of favorited documents for the current principal in favorites order."""

    items: list[Document] = Field(default_factory=list)
    total: int = 0


class DocumentVersion(BaseModel):
    id: str
    tenant_id: str
    document_id: str
    version_number: int
    sha256: str
    created_at: datetime
    extraction_method: str | None = None
    manifest: dict[str, Any] = Field(default_factory=dict)


class IngestionJob(BaseModel):
    id: str
    tenant_id: str
    document_id: str | None = None
    source_path: str
    status: JobStatus = JobStatus.QUEUED
    detected_mime: str | None = None
    sha256: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class DocumentPage(BaseModel):
    id: str
    tenant_id: str
    document_id: str
    version_id: str
    page_number: int
    text: str
    layout: dict[str, Any] = Field(default_factory=dict)
    extraction_method: str | None = None
    ocr_confidence: float | None = None


class ChunkMetadata(BaseModel):
    document_id: str
    version_id: str
    chunk_id: str
    page_start: int | None = None
    page_end: int | None = None
    heading_path: list[str] = Field(default_factory=list)
    source_offsets: dict[str, Any] | None = None
    extraction_method: str | None = None
    ocr_confidence: float | None = None
    token_count: int | None = None


class DocumentChunk(BaseModel):
    id: str
    tenant_id: str
    document_id: str
    version_id: str
    page_start: int | None = None
    page_end: int | None = None
    heading_path: list[str] = Field(default_factory=list)
    text: str
    token_count: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class SimilarDocument(BaseModel):
    """A semantic neighbor of a document (#730): another document whose chunks are close in
    embedding space. ``score`` is the mean of the candidate's per-chunk best cosine similarity
    (0..1, higher = more similar)."""

    document_id: str
    title: str | None = None
    original_filename: str
    score: float


class DocumentRelationEntity(BaseModel):
    """One entity mention of a document resolved to its canonical knowledge-graph node (#731)."""

    mention_value: str
    entity_type: str
    node_id: str
    node_label: str


class DocumentNote(BaseModel):
    """A user-authored note on a document (#736): immutable and timestamped. The author identity
    is snapshotted (``author_email``) so the note stays readable after user changes; deletions
    are audit-logged (the audit row carries a body snapshot)."""

    id: str
    tenant_id: str
    document_id: str
    author_id: str
    author_email: str
    body: str
    created_at: datetime


class Tag(BaseModel):
    """A manual, tenant-level document tag (epic #543). ``normalized`` is the case-insensitive
    dedup key (NFKC + casefold + trimmed + collapsed whitespace, emoji stripped); ``color`` is a
    palette TOKEN (never freeform hex) so light+dark themes keep WCAG contrast. ``scope`` and
    ``owner_user_id`` are the forward seam for future personal tags (v1 ships tenant scope)."""

    id: str
    tenant_id: str
    name: str
    normalized: str
    description: str = ""
    color: str = "slate"
    status: str = "active"  # active | merged | deprecated
    merged_into: str | None = None
    scope: str = "tenant"  # tenant | user (future)
    owner_user_id: str | None = None
    created_at: datetime
    updated_at: datetime | None = None


class DocumentTag(BaseModel):
    """A document-to-tag assignment (epic #543)."""

    tenant_id: str
    document_id: str
    tag_id: str
    created_at: datetime | None = None


class TagCreate(BaseModel):
    """Create-tag request (#545). ``allow_similar`` overrides the near-miss warning."""

    name: str = Field(min_length=1, max_length=50)
    color: str = "slate"
    description: str = Field(default="", max_length=200)
    allow_similar: bool = False


class TagUpdate(BaseModel):
    """Patch-tag request (#545): any subset; a rename re-checks normalized uniqueness."""

    name: str | None = Field(default=None, min_length=1, max_length=50)
    color: str | None = None
    description: str | None = Field(default=None, max_length=200)


class TagOut(Tag):
    """A tag as returned to the UI (#545): the tag plus its document count."""

    document_count: int = 0


class DocumentRelationTriple(BaseModel):
    """A knowledge-graph relation edge touching at least one of the document's entity nodes
    (#731), with both endpoints shown by their canonical node label."""

    subject: str
    predicate: str
    object: str
    evidence_count: int = 0


class DocumentRelations(BaseModel):
    """The document's footprint in the knowledge graph (#731): its entity mentions resolved to
    canonical nodes, and the relation edges touching those nodes."""

    entities: list[DocumentRelationEntity] = Field(default_factory=list)
    relations: list[DocumentRelationTriple] = Field(default_factory=list)


class DocumentEntity(BaseModel):
    id: str
    tenant_id: str
    document_id: str
    version_id: str
    chunk_id: str | None = None
    entity_text: str
    entity_type: EntityType
    normalized_value: str | None = None
    frequency: int = 1
    metadata: dict[str, Any] = Field(default_factory=dict)


class DocumentArtifact(BaseModel):
    id: str
    tenant_id: str
    document_id: str
    version_id: str
    artifact_type: str
    storage_path: str
    mime_type: str | None = None
    sha256: str | None = None
    created_at: datetime
    metadata: dict[str, Any] = Field(default_factory=dict)


class AuditEvent(BaseModel):
    id: str
    tenant_id: str
    event_type: str
    actor: str
    document_id: str | None = None
    job_id: str | None = None
    timestamp: datetime
    metadata: dict[str, Any] = Field(default_factory=dict)
    # Enhanced activity log (full lifecycle). Defaults keep older call sites valid.
    severity: str = "info"  # info | warning | error
    phase: str = ""  # lifecycle phase: intake/extract/enrich/index/reconcile/user/delete
    description: str = ""  # human-readable one-line summary for the activity table
    actor_kind: str = "worker"  # worker | user | system
    record_kind: str | None = None  # which related record changed (metadata/category/entity/...)
    record_id: str | None = None
    # Document identity snapshot (captured at write time) so a row stays readable after the
    # document is deleted - the activity row has no FK and survives the document's cascade delete.
    doc_filename: str | None = None
    doc_title: str | None = None


class DocumentActivityItem(BaseModel):
    """One entry in the unified document activity timeline (#1096)."""

    id: str
    category: str  # processing | access | edits | chat
    event_type: str
    severity: str = "info"  # info | warning | error
    actor: str
    actor_kind: str  # user | worker | system
    timestamp: datetime
    summary: str
    phase: str = ""
    details: dict[str, Any] = Field(default_factory=dict)
    thread_id: str | None = None
    thread_title: str | None = None
    agent_mode: str | None = None
    page_start: int | None = None


class DocumentActivityPage(BaseModel):
    """Paginated document activity for the current filter plus stable per-category counts."""

    items: list[DocumentActivityItem]
    total: int
    counts: dict[str, int]
    limit: int
    offset: int


class EntitySummary(BaseModel):
    """A distinct entity for a tenant, with how widely it appears (brief section 17/19)."""

    entity_type: EntityType
    normalized_value: str
    document_count: int
    occurrences: int


class KgEntity(BaseModel):
    """A canonical cross-document entity node in the knowledge graph (KAG Phase 1).

    One node per distinct ``(tenant_id, entity_type, normalized_value)``. The ``id`` is a
    deterministic uuid5 of the triple with the value reduced to its token-sort key (see
    ``knowledge_graph.resolve``), so the same normalized entity - in any token order or
    punctuation - resolves to the same node with no clustering.

    ``canonical_id`` is the entity-resolution pointer (#508): a node is CANONICAL when it is
    ``None`` (or equal to ``id``); an ALIAS node points at the canonical it was merged into.
    Merged nodes are kept (not deleted) so a merge is reversible via ``split_entity``.
    """

    id: str
    tenant_id: str
    entity_type: EntityType
    normalized_value: str
    # Optional display-name override (rename): shown instead of ``normalized_value`` when set; the
    # id/edges/mentions are unaffected. NULL = show the normalized value.
    display_name: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    canonical_id: str | None = None


class KgEntityMention(BaseModel):
    """Links one ``document_entities`` mention to its canonical ``KgEntity`` node, with provenance.

    ``mention_id`` is the ``document_entities`` row id (the mention's identity, also the PK in
    storage), so resolution is idempotent: re-running a document replaces its mention rows in place.
    """

    mention_id: str
    tenant_id: str
    canonical_entity_id: str
    document_id: str
    chunk_id: str | None = None
    entity_type: EntityType
    normalized_value: str


class KgEdge(BaseModel):
    """A canonical directed relation triple between two entity nodes (KAG Phase 2).

    One row per distinct ``(tenant_id, src_entity_id, predicate, dst_entity_id)``. The ``id`` is a
    deterministic uuid5 of that quad (see ``knowledge_graph.predicates.canonical_edge_id``).
    ``evidence_count`` is a denormalized count of ``KgEdgeProvenance`` rows for this edge.
    """

    id: str  # canonical_edge_id(tenant, src, predicate, dst)
    tenant_id: str
    src_entity_id: str
    predicate: str
    dst_entity_id: str
    evidence_count: int = 0
    metadata: dict[str, Any] = Field(default_factory=dict)


class KgEdgeProvenance(BaseModel):
    """Per-extraction evidence for one edge: document/chunk + verbatim span."""

    id: str
    tenant_id: str
    edge_id: str
    document_id: str
    chunk_id: str | None = None
    evidence: str


class AliasFold(BaseModel):
    """A decision to fold one node (the alias) into another (the canonical), KAG alias tier.

    Produced by ``knowledge_graph.alias.compute_alias_folds`` (pure domain logic) and applied
    transactionally by ``KnowledgeGraphRepository.resolve_aliases``: the alias node's mentions and
    edges are re-pointed to ``canonical_id``, an alias row records the mapping so the merge survives
    re-ingestion, and the alias node is deleted.
    """

    alias_id: str  # the canonical_entity_id of the node being folded away
    alias_type: str  # entity_type (folds never cross types)
    alias_normalized: str  # the folded node's normalized_value (the alias-table key)
    canonical_id: str  # the surviving canonical node's id


class KgEntityMatch(BaseModel):
    """One fuzzy-match hit from ``KnowledgeGraphRepository.find_similar_entities`` (#508).

    ``score`` is the trigram similarity in ``[0, 1]`` between the probe value and the matched
    node's ``normalized_value`` (pg_trgm ``similarity()`` on Postgres; the compatible pure-Python
    implementation in ``knowledge_graph.entity_resolution`` on the in-memory repo).
    """

    entity: KgEntity
    score: float


class KgMergeSuggestion(BaseModel):
    """A proposed (not applied) merge of two same-type canonical nodes (#508).

    Produced by the deterministic matching cascade: ``method`` names the stage that fired
    (``token_set`` = identical token-sort keys, score 1.0; ``token_subset`` = proper token-subset
    name, score 0.85; ``token_typo`` = one single-character-typo token pair, score 0.75;
    ``fuzzy_trgm`` = trigram similarity at or above the suggestion threshold). Direction is
    chosen by canonical preference (more tokens, then longer value, then smaller id), matching
    the alias tier's fold-into-longest philosophy. Applying is a separate, logged step:
    ``KnowledgeGraphRepository.merge_entities``.

    LLM adjudication (#510): every non-``token_set`` suggestion may be enriched by the pipeline
    model. The ``llm_*`` fields are ``None`` when the adjudicator was unavailable or skipped
    (token_set).
    """

    tenant_id: str
    entity_type: EntityType
    canonical_id: str
    canonical_value: str
    alias_id: str
    alias_value: str
    method: str
    score: float
    # LLM adjudication fields (optional, back-compatible; None = not adjudicated).
    llm_same: bool | None = None
    llm_confidence: float | None = None
    llm_reason: str | None = None
    llm_canonical: str | None = None


class EntityProfile(BaseModel):
    """Context profile assembled for one entity candidate in LLM merge adjudication (#510).

    Carries the entity's identity (name + type) plus a compact list of its direct KG neighbors
    (``predicate neighbor_name (TYPE)``), which the adjudicator uses as disambiguation context.
    """

    entity_id: str
    entity_type: str
    normalized_value: str
    neighbors: list[str] = Field(default_factory=list)


class MergeVerdict(BaseModel):
    """LLM adjudicator verdict for a candidate entity pair (#510).

    ``same`` is the primary decision; ``canonical`` is the LLM's preferred display name (may
    differ from either input when the model suggests a correction); ``confidence`` is 0-1;
    ``reason`` is a one-sentence explanation surfaced in the UI for human review.
    """

    same: bool
    canonical: str
    confidence: float
    reason: str


class KgAdjudicationVerdict(BaseModel):
    """A cached LLM adjudication verdict for a normalized entity pair (#535).

    Persisted by ``KnowledgeGraphRepository.put_cached_verdict`` and read back by
    ``get_cached_verdicts`` so a repeat ``GET /merge-suggestions`` over unchanged candidates makes
    ZERO LLM calls. Keyed (outside this model) on the order-independent normalized ``pair_key``
    plus ``method`` and a rounded ``score_bucket``, so the verdict survives a KG rebuild that
    re-mints the suggestion rows with fresh node ids. ``same``/``canonical``/``confidence``/
    ``reason`` mirror the fields the pipeline ``MergeVerdict`` produced.
    """

    same: bool
    canonical: str | None
    confidence: float
    reason: str


class KgStats(BaseModel):
    """Graph-level statistics for a tenant's knowledge graph (KAG traversal API).

    ``by_type`` is the per-entity-type canonical node count (references ``EntityTypeCount``,
    defined later in this module - forward reference resolved by ``from __future__ import
    annotations``).
    """

    entity_count: int
    edge_count: int
    by_type: list[EntityTypeCount]


class KgNeighborhood(BaseModel):
    """A bounded subgraph around a focus entity node (KAG traversal API, Phase 1).

    ``focus`` is the requested root node. ``nodes`` is every canonical node in the returned
    subgraph including the focus. ``edges`` are the relation edges of the connected subgraph.
    Provenance is omitted to keep the Phase-1 payload lean.
    """

    focus: KgEntity
    nodes: list[KgEntity]
    edges: list[KgEdge]


class KgSurnameGroup(BaseModel):
    """A set of canonical PERSON nodes that share a parsed ``family_name`` (#532).

    A WEAK hint, never a fact: a shared surname is not a family (common surnames create false links;
    real families often differ). The UI must render it as distinct from evidence-backed edges, and
    only a user confirming a pair asserts a ``manual`` ``RELATED_TO`` edge. ``family_name`` is the
    display form; grouping itself is case-insensitive.
    """

    family_name: str
    members: list[KgEntity]
    # Member pairs already resolved - either already linked by a RELATED_TO edge (#608) or dismissed
    # as "not family" (#609). Each is a sorted [id_a, id_b]; the UI hides these so the panel only
    # shows undecided pairs and converges to empty. A group is omitted entirely when every pair is
    # resolved.
    hidden_pairs: list[list[str]] = Field(default_factory=list)
    # When a focus list is active (#1148), the undecided pairs that cross-reference the focus list
    # (via at least one matching member). None means no focus filter is active. Never stored.
    focus_pairs: list[list[str]] | None = None


class FamilyFocusPerson(BaseModel):
    """A user-curated person on the family-hints focus list (#1148).

    ``entity_id`` is optional: set when added from a KG PERSON node (matched by canonical identity
    across merges), or None for a free-text name/partial name (matched by folded tokens, initials
    and small edit-distance spelling variants).
    """

    id: str
    label: str
    entity_id: str | None = None


class SearchHit(BaseModel):
    """A hybrid-search result (brief section 17)."""

    document_id: str
    chunk_id: str
    original_filename: str | None = None
    title: str | None = None
    summary: str | None = None
    page_start: int | None = None
    page_end: int | None = None
    snippet: str
    text: str = ""  # full chunk text (used as RAG context; the UI shows the snippet)
    score: float
    vector_score: float | None = None
    text_score: float | None = None
    document_date: str | None = None
    # Reranker's calibrated yes-probability [0,1] for this chunk (set by the cross-encoder reranker
    # after scoring; None when no reranker ran or scoring failed). Do NOT overwrite ``score``, which
    # is the retrieval (RRF) score kept by _build_ranking as retrieval_score.
    rerank_score: float | None = None
    source_kind: str | None = None


class Citation(BaseModel):
    """A source citation for a RAG answer (brief section 18)."""

    index: int
    document_id: str
    chunk_id: str
    original_filename: str | None = None
    title: str | None = None
    page_start: int | None = None
    page_end: int | None = None
    snippet: str
    # Importance of this source (M6.4): 0..1, 1.0 = most relevant, from the reranker's final order
    # (normalized rank). None = unscored. The UI shows it as a bar/percent per source.
    relevance: float | None = None
    # How this source reached the model (ADR-0022): "passage" (hybrid retrieval), "graph" (KAG
    # relationship), "document" (a counted/matched document), "transaction" (a financial record).
    # None for legacy/plain RAG citations. The UI shows it as a small per-source badge.
    source_kind: str | None = None
    # True when the answer explicitly cited this passage with [n]; False = also retrieved (#961).
    cited: bool = True
    # External URL for web sources (source_kind='web'); None for internal document sources (#963).
    url: str | None = None


class Memory(BaseModel):
    """A long-term semantic memory: a salient fact recalled across conversations (ADR-0022).

    ``source`` carries provenance (e.g. the thread/message it came from); ``superseded`` retires a
    memory a correction has replaced without deleting it. The embedding is stored, not surfaced."""

    id: str
    kind: str = "conversation"
    text: str
    confidence: float = 1.0
    superseded: bool = False
    source: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None
    category: str = "general"
    score: float | None = None
    updated_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class MemoryRecall(BaseModel):
    """A recalled memory with its hybrid relevance score."""

    id: str
    text: str
    score: float = 0.0
    category: str = "general"


class MemoryRevision(BaseModel):
    """One revision event in a memory's version history."""

    id: str
    memory_id: str
    old_text: str | None = None
    new_text: str | None = None
    event: str
    created_at: datetime | None = None
    updated_at: datetime | None = None
    is_deleted: bool = False


class MemorySource(BaseModel):
    """A saved memory shown to the user as personal context used for an answer (ADR-0027)."""

    id: str
    text: str
    score: float | None = None


class VectorHit(BaseModel):
    """A vector-store result record with id, similarity score and JSON payload."""

    id: str
    score: float | None = None
    payload: dict[str, Any] = Field(default_factory=dict)


class RetrieveResponse(BaseModel):
    """Retrieve-only result (ADR-0022 Retrieval Explorer): the evidence the agent would ground on
    for ``query``, without generating an answer - one fused, source-kind-labelled citation list."""

    query: str
    citations: list[Citation] = Field(default_factory=list)


class GraphTriple(BaseModel):
    """One grounded relationship surfaced by graph retrieval (KAG Phase 3).

    Display labels are the canonical nodes' normalized values; ``document_id``/``chunk_id`` tie the
    relationship to the source evidence so it can be cited with the same [n] as its excerpt.
    """

    subject: str
    predicate: str
    object: str
    document_id: str = ""
    chunk_id: str | None = None
    evidence: str = ""


class GraphRetrieval(BaseModel):
    """Result of a ``GraphRetriever`` (KAG Phase 3): chunk-grounded ``hits`` that fuse into the
    hybrid candidate pool (reranked + cited like any retrieval result) plus the compact relationship
    ``triples`` injected into the grounded prompt as a scaffold. Both empty = no graph signal for
    this question (gate missed, nothing linked, or no edges) - the caller behaves exactly as today.
    """

    hits: list[SearchHit] = Field(default_factory=list)
    triples: list[GraphTriple] = Field(default_factory=list)


class RankedChunk(BaseModel):
    """One candidate chunk in a turn's retrieval/ranking trace (M8 #4/#7). The reranker returns an
    order, not a score, so ``relevance`` is the normalized rank (best=1.0) and ``retrieval_score``
    is the only true numeric (the hybrid retriever's RRF score)."""

    chunk_id: str
    document_id: str
    original_filename: str | None = None
    page_start: int | None = None
    retrieval_score: float  # hybrid (RRF) score from the retriever
    relevance: float | None = None  # normalized final rank (selected chunks only)
    selected: bool = False  # made the final top-k packed into the prompt
    cited: bool = False  # the answer actually referenced it with [n]


class ContextSegment(BaseModel):
    """One slice of the assembled context for a turn (ADR-0022): how much each part contributed
    (instructions / conversation / each tool result). ``tokens`` is a chars/4 estimate."""

    label: str
    chars: int
    tokens: int


class TurnMetrics(BaseModel):
    """Per-assistant-turn LLM token/timing metrics (M8 #2/#3/#11). ``reasoning_tokens`` powers the
    collapsed Reasoning & Steps badge; ``overhead_tokens`` is the query-rewrite/filter call. Totals
    sum across all turns for the per-chat figure. Tokens may be estimated (``estimated``)."""

    prompt_tokens: int = 0  # the answer call's input tokens
    answer_tokens: int = 0  # the answer call's visible output tokens
    reasoning_tokens: int = 0  # the answer call's thinking tokens
    overhead_tokens: int = 0  # the understanding (rewrite + filters) call, total tokens
    reasoning_ms: int = 0  # wall time until the first answer token (reasoning phase)
    answer_ms: int = 0  # wall time streaming the answer
    total_ms: int = 0  # whole turn
    reused_previous_results: bool = False  # the follow-up was rewritten using the conversation
    rewritten_query: str | None = None
    estimated: bool = False
    # Context transparency (ADR-0022): how the prompt was composed this turn + the configured chat
    # context budget (0 = unknown). Populated by the agent loop; empty for the classic path.
    context: list[ContextSegment] = Field(default_factory=list)
    context_limit: int = 0

    @property
    def total_tokens(self) -> int:
        return (
            self.prompt_tokens + self.answer_tokens + self.reasoning_tokens + self.overhead_tokens
        )


class FeatureMetrics(BaseModel):
    """Per-feature-run telemetry persisted on the document_features ledger row's ``metrics`` jsonb
    (per-document processing telemetry). ``duration_ms`` is the reconciler's wall-clock around the
    processor; the token counts come from the enrichment/embedding model when it reports them (0
    when the feature does not call an LLM, e.g. thumbnail/extract). ``estimated`` marks a char-ratio
    estimate rather than a provider-reported count. Stored via ``model_dump()`` (migration 0029
    chat-metrics precedent); old rows default to an empty object -> all zeros."""

    duration_ms: int = 0
    prompt_tokens: int = 0
    answer_tokens: int = 0
    total_tokens: int = 0
    model: str = ""
    estimated: bool = False

    @model_validator(mode="after")
    def _fill_total(self) -> FeatureMetrics:
        # Mirror LlmUsage/TurnMetrics: derive the total from the parts when not given explicitly.
        if self.total_tokens == 0:
            self.total_tokens = self.prompt_tokens + self.answer_tokens
        return self


class FeatureStatus(StrEnum):
    """State of a single processing feature for one document (ADR-0009)."""

    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class DocumentFeature(BaseModel):
    """Ledger row: how one processing feature has been applied to one document (ADR-0009)."""

    id: str
    tenant_id: str
    document_id: str
    feature: str
    feature_version: int = 1
    status: FeatureStatus = FeatureStatus.PENDING
    attempts: int = 0
    max_attempts: int = 3
    last_error: str | None = None
    last_attempt_at: datetime | None = None
    # Batch stamp for when this row was seeded/reset for the current run (#920); claim leaves it.
    run_started_at: datetime | None = None
    completed_at: datetime | None = None
    next_attempt_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    # Per-run telemetry (duration + enrichment tokens). Empty default for rows written before the
    # metrics column / by features that do not measure (backward compatible).
    metrics: FeatureMetrics = Field(default_factory=FeatureMetrics)


class TokenSuggestion(BaseModel):
    """An autocomplete suggestion for the faceted token search."""

    value: str
    document_count: int


class ExtractedRecord(BaseModel):
    """A structured line item extracted from a document for deterministic aggregation (M6.3)."""

    id: str
    tenant_id: str
    document_id: str
    record_type: str = "card_transaction"
    source_page: int | None = None
    raw_text: str
    occurred_on: date | None = None
    amount_minor: int | None = None  # integer minor units (cents)
    currency: str | None = None
    direction: str | None = None  # 'debit' | 'credit'
    merchant_raw: str | None = None
    merchant_normalized: str | None = None
    description: str | None = None
    account_label: str | None = None
    # Extraction confidence (0..1) or None = UNSCORED. The extractor does not emit a score today, so
    # new rows stay None until a model genuinely scores them (a 1.0 default would dishonestly read
    # as "100% confident" for never-scored rows). Migration 0032 backfilled legacy 1.0 rows to NULL.
    confidence: float | None = None


class AggregationIntent(BaseModel):
    """A typed aggregation over extracted_records (M6.3) - the deterministic answer to questions
    like "how much did I spend at Block House" that top-k RAG cannot answer."""

    operation: str = "sum"  # 'sum' (of amount_minor) | 'count'
    record_type: str | None = None  # e.g. 'card_transaction'
    merchant: str | None = None  # fuzzy substring-matched against merchant_normalized
    direction: str | None = None  # 'debit' (spend) | 'credit' (refund/payment)
    currency: str | None = None  # ISO 4217, exact
    date_from: date | None = None
    date_to: date | None = None
    sample_limit: int = Field(default=10, ge=0, le=100)  # provenance rows to return
    # None = unscoped by document; explicit [] = match nothing.
    document_ids: list[str] | None = None
    # OR substring match (diacritic-folded) over description + raw_text.
    text_terms: list[str] | None = None
    # Rows matching ANY of these terms (folded) are excluded.
    exclude_terms: list[str] | None = None
    # "payment_date" filters r.occurred_on; "document_date" filters d.document_date.
    time_basis: str = "payment_date"
    # 0 = legacy SQL SUM + sample_limit samples; >0 also materializes rows (active docs only).
    materialize_limit: int = Field(default=0, ge=0, le=2000)


class AggregationBucket(BaseModel):
    """A per-currency rollup (money is never summed across currencies)."""

    currency: str | None = None
    total_minor: int = 0
    count: int = 0


class AggregationResult(BaseModel):
    """The result of an AggregationIntent: per-currency totals + sample rows for provenance."""

    operation: str
    count: int = 0
    by_currency: list[AggregationBucket] = Field(default_factory=list)
    samples: list[ExtractedRecord] = Field(default_factory=list)
    materialized_rows: list[ExtractedRecord] = Field(default_factory=list)
    rows_truncated: bool = False


class Category(BaseModel):
    """A controlled-vocabulary category for a tenant (M6.2, bounded to 20 active per tenant)."""

    id: str
    tenant_id: str
    name: str
    normalized: str
    status: str = "active"
    created_at: datetime | None = None


class CategorySummary(BaseModel):
    """A category with how many documents carry it (for the vocabulary list / filter)."""

    name: str
    document_count: int


class CategoryCoOccurrence(BaseModel):
    """An unordered pair of active categories that co-occur on at least one document (M6.2)."""

    a_id: str
    a_name: str
    b_id: str
    b_name: str
    count: int


class ChatTurn(BaseModel):
    """One prior message in a chat conversation (ADR-0018). Used to rewrite follow-ups."""

    role: str  # "user" | "assistant"
    content: str = Field(max_length=8000)


class ChatRequest(BaseModel):
    # Bound the free-text question: a non-empty, sanely-sized prompt (a multi-MB body would be a
    # cheap resource-exhaustion vector and can overflow the model context).
    question: str = Field(min_length=1, max_length=4000)
    # Prior conversation turns (multi-turn, ADR-0018); empty = single-turn (current behaviour).
    # Bounded so the rewrite prompt can't be flooded; the answerer keeps only the most recent turns.
    history: list[ChatTurn] = Field(default_factory=list, max_length=40)
    # Server-side thread (M6.4 #248): when set, history is loaded from the DB and this turn is
    # persisted to the thread; `history` above is ignored. None = stateless (client-held history).
    thread_id: str | None = None
    limit: int = Field(default=8, ge=1, le=20)
    # Per-request reasoning override (streaming only). None = follow the configured `rag.reasoning`
    # (Settings > AI > Document interrogation); True/False explicitly overrides it for this turn.
    # Enabling reasoning makes the answer noticeably slower (the model thinks before answering).
    reasoning: bool | None = None
    # Chat mode (#942): "quick" (L1 fast multilingual), "deep" (L2 RAG+KAG+reranker+CRAG-lite),
    # "agentic" (L3 tools+judge; aliases "agent"/"multi", default). "classic" maps to "deep".
    # The agentic path falls back to deep when the model lacks tool-calling.
    agent_mode: str = "agent"
    # Long-term memory (ADR-0022): when true, recall relevant facts from past conversations into the
    # context and store a memory after this turn. Default false = private ("incognito") - no recall,
    # no write. Each direction costs one embedding call, so it is opt-in.
    remember: bool = False
    # Fine-grained memory controls (#997): None falls back to `remember` for older clients.
    # Explicit False disables that direction; Incognito sends both False and remember=False.
    memory_read: bool | None = None
    memory_write: bool | None = None
    # Explicit incognito (#997): no memory recall/write regardless of other flags.
    incognito: bool = False
    # Internet search is opt-in per chat turn (#1136); incognito never searches the web.
    web_search: bool = False
    force_agentic: bool = False
    # Re-run the answer to an existing user message in place as a new answer version (#1151).
    target_user_message_id: str | None = None
    # Optional explicit language hint for the answer ("de"/"en"/"ro" or BCP-47 tag like "de-DE"),
    # used by voice input so the answer matches the language spoken (#1003).
    query_language: str | None = None
    # Chrome SpeechRecognition alternative hypotheses for voice turns (#1269): hints only at the
    # Understand stage, never replacing the user's raw question text pre-LLM.
    asr_alternatives: list[str] | None = None

    @field_validator("asr_alternatives")
    @classmethod
    def _clean_asr_alternatives(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        out: list[str] = []
        for item in value:
            if not isinstance(item, str):
                continue
            s = " ".join(re.sub(r"[\x00-\x1f\x7f-\x9f]+", " ", item).split())[:300].strip()
            if s and s not in out:
                out.append(s)
            if len(out) >= 6:
                break
        return out or None


def _coerce_legacy_steps(value: object) -> object:
    if isinstance(value, list):
        return [{"kind": "step", "label": v} if isinstance(v, str) else v for v in value]
    return value


class ChatAnswerVersion(BaseModel):
    """Snapshot of a prior assistant answer superseded by an in-place retry (#1151)."""

    content: str
    reasoning: str = ""
    citations: list[Citation] = Field(default_factory=list)
    ranking: list[RankedChunk] = Field(default_factory=list)
    metrics: TurnMetrics | None = None
    steps: list[TraceStep] = Field(default_factory=list)
    memories: list[MemorySource] = Field(default_factory=list)
    agent_mode: str | None = None
    grounded: bool | None = None
    created_at: datetime | None = None

    @field_validator("steps", mode="before")
    @classmethod
    def _coerce_steps(cls, value: object) -> object:
        return _coerce_legacy_steps(value)


class MessageLearningState(BaseModel):
    """Learning/grounding provenance for one persisted chat message (#1390)."""

    learning_status: str | None = None
    answer_origin: str | None = None
    grounded: bool | None = None
    thread_id: str = ""


class ChatMessage(BaseModel):
    """One persisted message in a chat thread (M6.4 #248)."""

    id: str
    role: str  # "user" | "assistant"
    content: str
    created_at: datetime
    # Persisted so a resumed/reloaded thread can re-show the model's reasoning and the source cards
    # (assistant turns only; empty for user turns).
    reasoning: str = ""
    citations: list[Citation] = Field(default_factory=list)
    # Per-turn ranking trace + token/timing metrics (M8); assistant turns only, defaults keep old
    # rows + user turns valid.
    ranking: list[RankedChunk] = Field(default_factory=list)
    metrics: TurnMetrics | None = None
    # The per-turn chronological activity trace so a resumed thread re-shows the composition bar
    # (ADR-0022); assistant turns only, empty for user turns.
    steps: list[TraceStep] = Field(default_factory=list)
    # Saved memories recalled into this answer (personal context, not document citations; ADR-0027).
    memories: list[MemorySource] = Field(default_factory=list)
    agent_mode: str | None = None
    previous_answers: list[ChatAnswerVersion] = Field(default_factory=list)
    grounded: bool | None = None
    learning_status: str | None = None
    answer_origin: str | None = None

    @field_validator("steps", mode="before")
    @classmethod
    def _coerce_steps(cls, value: object) -> object:
        return _coerce_legacy_steps(value)

    @field_validator("previous_answers", mode="before")
    @classmethod
    def _default_previous_answers(cls, value: object) -> object:
        return [] if value is None else value


class ChatThread(BaseModel):
    """A persisted conversation (M6.4 #248). ``title`` is derived from the first user message until
    the user renames it, after which ``title_source='manual'`` and auto-seeding stops."""

    id: str
    title: str = ""
    created_at: datetime
    updated_at: datetime
    # Owning user for named-user callers; None for legacy rows and token-only threads (#1139).
    user_id: str | None = None
    message_count: int = 0
    title_source: str = "auto"  # 'auto' | 'manual'
    # Per-chat aggregates across all assistant turns (M8 #11), computed on read.
    total_tokens: int = 0
    total_inference_ms: int = 0
    # First user question (truncated) for conversation-list previews (#1118); computed on read.
    preview: str | None = None


class ChatThreadUpdate(BaseModel):
    """Body for renaming a chat thread (M8 chat overhaul). Trimmed + bounded server-side."""

    title: str = Field(min_length=1, max_length=200)


class QueryFilters(BaseModel):
    """Retrieval filters inferred from a chat question (M6.4 Phase 2, ADR-0018).

    Scope the hybrid retriever to a document category and/or document-date range, e.g. "what did the
    2023 invoices say about late fees" -> category="invoice", date range across 2023.
    """

    category: str | None = None
    date_from: date | None = None
    date_to: date | None = None

    def is_empty(self) -> bool:
        return self.category is None and self.date_from is None and self.date_to is None


class RagAnswer(BaseModel):
    """A grounded answer with citations (brief section 18)."""

    answer: str
    citations: list[Citation] = Field(default_factory=list)
    grounded: bool
    # Standalone query a follow-up was rewritten to (multi-turn, ADR-0018); None = not rewritten.
    rewritten_query: str | None = None
    # Filters inferred from the question + applied to retrieval (M6.4 Phase 2); None = none applied.
    filters: QueryFilters | None = None
    # Per-turn ranking trace + metrics (M8), so the one-shot path persists the same as streaming.
    ranking: list[RankedChunk] = Field(default_factory=list)
    metrics: TurnMetrics | None = None
    memories: list[MemorySource] = Field(default_factory=list)
    saved_memories: list[MemorySource] = Field(default_factory=list)
    message_id: str | None = None
    answer_origin: str | None = None
    learning_status: str | None = None


class TraceStep(BaseModel):
    """One step in a turn's chronological activity trace (ADR-0022). A reusable, typed unit emitted
    by both the single-agent loop and the multi-agent graph so the UI renders one consistent trace.

    ``kind`` drives the per-step icon/colour.

    Single-agent loop kinds: understand | corpus_check | recall | retrieve | graph | count |
    aggregate | stats | categories | tool | compose.

    Multi-agent graph kinds:
      stage       - transient node-entry heartbeat (label: "Planning", "Gathering evidence", etc.)
      plan        - planner's source selection summary (role="planner")
      retrieval   - gather node's hit-count + source names (no role)
      draft       - researcher's per-attempt draft (role="researcher", attempt=N)
      critique    - critic's textual feedback (role="critic")
      verification - critic's pass/fail/revise verdict (role="verifier", verdict=pass|fail|revise)
      finalize    - final cleanup marker

    Shared fallback: step.

    ``label`` is the human-readable line; ``detail`` is an optional one-liner.

    New multi-agent enrichment fields (all Optional/None - backward-compatible with legacy steps):
      ``role``    - which agent produced this step: planner | researcher | critic | verifier
      ``verdict`` - verification outcome: pass | fail | revise  (set on ``verification`` steps)
      ``attempt`` - draft attempt number 1, 2, ...            (set on ``draft`` steps)
    """

    kind: str = "step"
    label: str
    detail: str = ""
    # ISO-8601 UTC timestamp of when the step was emitted (personalAI parity). None on legacy rows
    # that predate the field; the UI shows a per-step time only when present.
    at: str | None = None
    # Multi-agent enrichment (Phase 1 #495). All Optional so old single-agent steps stay valid.
    role: str | None = None  # planner | researcher | critic | verifier
    verdict: str | None = None  # pass | fail | revise  (verification steps)
    attempt: int | None = None  # 1, 2, ...             (draft steps)
    # Live lifecycle + per-step telemetry (#922): optional so legacy persisted steps stay valid
    # (legacy rows default to status="done" with no duration/token badges).
    id: str = ""  # correlates step_start running rows with their type="step" completion
    status: str = "done"  # running | done | failed
    duration_ms: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = (
        None  # visible output + reasoning output tokens for the step's LLM call(s)
    )
    tokens_estimated: bool = False  # True when provider estimated token counts (UI marks "~")
    hit_count: int | None = None  # retrieved citation/hit count for non-LLM retrieval steps
    input_summary: str = ""  # bounded (~600 chars) query / tool args / evidence context
    output_summary: str = ""  # bounded (~600 chars) result / verdict summary


class ChatEvent(BaseModel):
    """One event in a streamed chat turn (M6.4, ADR-0018 Phase 3). ``type`` is one of meta / step /
    reasoning / token / sources / ranking / metrics / done / error; relevant field(s) set per type.
    A ``step`` event carries ``delta`` (the label, legacy) and ``trace_step`` (the typed step) for
    the chronological activity trace."""

    type: str
    delta: str = ""  # reasoning / token / step (the step label)
    trace_step: TraceStep | None = None  # step (the typed activity-trace step, ADR-0022)
    rewritten_query: str | None = None  # meta
    filters: QueryFilters | None = None  # meta (inferred retrieval filters, M6.4 Phase 2)
    citations: list[Citation] = Field(default_factory=list)  # sources
    grounded: bool = False  # done
    message: str = ""  # error
    ranking: list[RankedChunk] = Field(default_factory=list)  # ranking (M8 #4/#7)
    metrics: TurnMetrics | None = None  # metrics (M8 #2/#3/#11)
    step_id: str = ""  # step_progress: target TraceStep.id (#922)
    # memory events: recalled saved memories and/or newly saved this turn (ADR-0027).
    memories: list[MemorySource] = Field(default_factory=list)
    saved_memories: list[MemorySource] = Field(default_factory=list)
    agent_mode: str | None = None  # done/meta: effective pipeline mode (#1151)
    message_id: str | None = None  # done: persisted assistant message identity (#1390)
    learning_status: str | None = None  # done
    answer_origin: str | None = None  # done


class DocumentContent(BaseModel):
    """The canonical extracted text of a document (content.md)."""

    document_id: str
    content: str


class LayoutLine(BaseModel):
    """One OCR line + its bbox in the page image's pixels (x0,y0 top-left; x1,y1 bottom-right)."""

    text: str
    x0: float
    y0: float
    x1: float
    y1: float


class LayoutPage(BaseModel):
    """A page's OCR geometry: image pixel size + render DPI + the recognized line boxes."""

    page_number: int
    width_px: int
    height_px: int
    dpi: int | None = None
    lines: list[LayoutLine] = Field(default_factory=list)


class DocumentLayout(BaseModel):
    """Per-page OCR boxes for overlaying on the page image (empty until a doc is OCR'd)."""

    document_id: str
    pages: list[LayoutPage] = Field(default_factory=list)


class StageQueue(BaseModel):
    """Per-stage queue depth for the overview's stage-queues section (#848)."""

    feature: str
    queued: int = 0  # pending AND claimable now (prerequisites done)
    running: int = 0
    failed: int = 0
    blocked: int = 0  # pending but waiting on an upstream stage - not in this queue yet


class StatsSummary(BaseModel):
    """At-a-glance tenant counts for the overview dashboard."""

    documents: int
    jobs: dict[str, int] = Field(default_factory=dict)
    entities: int
    pending_ingest: int = 0  # files waiting in the ingest folder (no job yet)
    documents_pending_features: int = (
        0  # documents needing attention: >=1 FAILED feature (not merely in-progress) - M7.3
    )
    documents_processing_features: int = (
        0  # documents with >=1 feature still queued/running (in-progress (re)processing)
    )
    documents_failed: int = 0  # documents with documents.status = 'failed' (#920)
    documents_duplicate: int = 0  # documents with documents.status = 'duplicate' (#920)
    stage_queues: list[StageQueue] = Field(default_factory=list)  # per-stage queue depths (#848)


class HealthStatus(BaseModel):
    """Backend health/status payload returned by GET /health."""

    status: str
    service: str
    version: str
    environment: str


class EntityTypeCount(BaseModel):
    """How many entities of a given type a document has (for the detail card's entity rollup)."""

    entity_type: str
    count: int


class DocumentEntitySummary(BaseModel):
    """A compact entity rollup for the document card; the full list is fetched on demand."""

    total: int = 0
    by_type: list[EntityTypeCount] = Field(default_factory=list)
    top: list[DocumentEntity] = Field(default_factory=list)


class DocumentContentMeta(BaseModel):
    """Extracted-text metadata: total length + a short excerpt (full text fetched on demand)."""

    length: int = 0
    excerpt: str = ""


class ProcessingStep(BaseModel):
    """One processing step in the per-document telemetry view: a feature run with its outcome,
    timing and (for LLM steps) token spend. Derived from a ``DocumentFeature`` ledger row + the
    catalog label; ``duration_ms``/tokens/``model`` come from the row's ``metrics`` (None/0 for rows
    processed before metrics existed or for non-LLM features)."""

    feature: str
    label: str
    status: str
    started_at: datetime | None = None
    completed_at: datetime | None = None
    duration_ms: int | None = None
    prompt_tokens: int | None = None
    answer_tokens: int | None = None
    total_tokens: int | None = None
    model: str | None = None
    estimated: bool = False
    attempts: int = 0
    last_error: str | None = None


class ProcessingTelemetry(BaseModel):
    """Per-document processing telemetry for the detail view: timestamps, extraction outcome, and a
    per-step breakdown with durations and enrichment token counts. Built from the document row's
    metadata + the already-loaded feature ledger rows (no extra query). Backward compatible:
    documents with empty metrics / no normalization yield nulls and zeros (today's look)."""

    received_at: datetime | None = None
    activated_at: datetime | None = None
    extraction_method: str = ""
    page_count: int | None = None
    ocr_outcome: str = "not_needed"  # "done" | "not_needed" | "failed"
    ocr_confidence: float | None = None
    normalized_from_mime: str = ""
    language: str = ""
    steps: list[ProcessingStep] = Field(default_factory=list)
    total_duration_ms: int = 0
    total_tokens: int = 0


class ProcessingSummary(BaseModel):
    """Compact per-document processing summary for the Documents list tooltip (set ONLY on list
    response items via the ``DocumentListPage.processing`` sidecar map - never on the shared
    ``Document`` shape used by search). The metadata-derived fields are free from the row; the
    done/failed counts come from one batched GROUP BY over the page's document ids (no N+1)."""

    extraction_method: str = ""
    ocr_outcome: str = "not_needed"  # "done" | "not_needed" | "failed"
    page_count: int | None = None
    normalized_from_mime: str = ""
    status: str = ""
    features_done: int = 0
    features_failed: int = 0


# Confidence-bucket thresholds for ConfidenceBuckets (shared by every record-summary backend so the
# in-memory and Postgres repositories agree). high >= HIGH; MEDIUM <= medium < HIGH; low < MEDIUM;
# a None confidence is UNSCORED (counted separately, never bucketed). Starting constants - the NLP
# review may retune them once the extractor actually emits scores.
CONFIDENCE_HIGH = 0.8
CONFIDENCE_MEDIUM = 0.5


class RecordCurrencyRollup(BaseModel):
    """A per-currency money rollup for one document's structured records. Money is NEVER summed
    across currencies (mirrors AggregationBucket). Records with a NULL direction count toward
    ``count`` but neither debit nor credit total."""

    currency: str | None = None
    debit_minor: int = 0  # SUM(amount_minor) WHERE direction='debit' (spend)
    credit_minor: int = 0  # SUM(amount_minor) WHERE direction='credit' (refund/payment)
    count: int = 0


class MerchantRollup(BaseModel):
    """A top merchant for one document, ranked by occurrence count (as specced). ``total_minor`` is
    a per-currency hint (the same merchant under two currencies appears as two rollups)."""

    merchant: str  # merchant_normalized (display)
    count: int = 0
    total_minor: int = 0
    currency: str | None = None


class RecordTypeCount(BaseModel):
    """How many records of a given record_type the document carries (record_type may diversify
    beyond 'card_transaction')."""

    record_type: str
    count: int = 0


class ConfidenceBuckets(BaseModel):
    """Extraction-confidence distribution for a document's records. Only rows with a non-NULL
    confidence are bucketed; NULL (never scored) rows are counted as ``unscored``. Today nothing
    scores, so summaries are honestly almost entirely ``unscored`` (see ExtractedRecord.confidence).
    """

    high: int = 0  # confidence >= CONFIDENCE_HIGH
    medium: int = 0  # CONFIDENCE_MEDIUM <= confidence < CONFIDENCE_HIGH
    low: int = 0  # confidence < CONFIDENCE_MEDIUM
    unscored: int = 0  # confidence IS NULL (never scored by a model)


class DocumentRecordSummary(BaseModel):
    """Compact structured-records rollup for the document detail card; the full row list is fetched
    on demand via GET /documents/{id}/records. Mirrors DocumentEntitySummary (summary eager, full
    list lazy). All rollups are per-currency - money is never summed across currencies."""

    total: int = 0
    by_currency: list[RecordCurrencyRollup] = Field(default_factory=list)
    by_type: list[RecordTypeCount] = Field(default_factory=list)
    date_from: date | None = None  # MIN(occurred_on)
    date_to: date | None = None  # MAX(occurred_on)
    top_merchants: list[MerchantRollup] = Field(default_factory=list)  # top ~5 by count
    confidence: ConfidenceBuckets = Field(default_factory=ConfidenceBuckets)
    # == confidence.low; surfaced flat for the trust strip (rows scored below CONFIDENCE_MEDIUM).
    low_confidence_count: int = 0


class DocumentRecordPage(BaseModel):
    """A page of a document's structured records (the lazy Transactions tab). Offset-paginated,
    ordered (occurred_on NULLS LAST, id). ``next_offset`` is None on the last page."""

    items: list[ExtractedRecord] = Field(default_factory=list)
    total: int = 0
    next_offset: int | None = None


class DocumentExtraction(BaseModel):
    """How the document's text was extracted (#732): the method (``pdf_text`` | ``ocr`` | ...)
    and the OCR confidence when the path produced one (None e.g. for ``pdf_text``)."""

    method: str = ""
    ocr_confidence: float | None = None


class DocumentDetail(BaseModel):
    """One-round-trip aggregate for the document detail view's eager fold (review follow-up).

    Bundles everything shown immediately (identity, summary, processing, categories, an entity
    summary, a content excerpt, recent activity, and a structured-records rollup) so the card needs
    one request. The unbounded payloads - the full extracted text, the full entity list, and the
    full records list - stay behind their lazy endpoints and are only fetched when a tab is opened.
    """

    document: Document
    processing: ProcessingTelemetry = Field(default_factory=ProcessingTelemetry)
    features: list[DocumentFeature] = Field(default_factory=list)
    categories: list[Category] = Field(default_factory=list)
    entities: DocumentEntitySummary = Field(default_factory=DocumentEntitySummary)
    content: DocumentContentMeta = Field(default_factory=DocumentContentMeta)
    recent_activity: list[AuditEvent] = Field(default_factory=list)
    # Structured-records rollup (additive; default-empty for record-less documents - today's look).
    records: DocumentRecordSummary = Field(default_factory=DocumentRecordSummary)
    # Index + extraction facts (#732): how much of the document is indexed, and how its text was
    # obtained (method + OCR confidence when any).
    chunk_count: int = 0
    extraction: DocumentExtraction = Field(default_factory=DocumentExtraction)
    # The document's manual tags (#546); empty when untagged.
    tags: list[Tag] = Field(default_factory=list)


class AiPurposeSettings(BaseModel):
    """Model choice for one AI purpose (the data pipeline, or document interrogation)."""

    provider: str = "ollama"  # 'ollama' | 'openai'
    model: str
    num_ctx: int
    reasoning: str = "off"  # 'off' | 'low' | 'medium' | 'high' (ignored by non-reasoning models)
    # Per-purpose Ollama server URL override (M13 #369). None = inherit DOKTOK_OLLAMA_BASE_URL.
    # Only used when provider == "ollama"; lets a purpose target a different Ollama host.
    ollama_base_url: str | None = None


class AiEmbeddingSettings(BaseModel):
    """Embedding configuration (M13 #369). The model is fixed (changing it needs a re-index), but
    the Ollama server URL can be overridden so embeddings run on a different host. None = inherit
    DOKTOK_OLLAMA_BASE_URL."""

    ollama_base_url: str | None = None


def _default_pipeline() -> AiPurposeSettings:
    return AiPurposeSettings(provider="ollama", model="qwen3.6:27b", num_ctx=8192)


def _default_rag() -> AiPurposeSettings:
    return AiPurposeSettings(provider="ollama", model="qwen3.6:27b", num_ctx=32768)


def _default_quick() -> AiPurposeSettings:
    return _default_rag()


def _default_ner() -> AiPurposeSettings:
    # Entity NER (M7.4). Default to Luna; local GLiNER remains the on-host alternative.
    return AiPurposeSettings(provider="openai", model="gpt-6-luna", num_ctx=128000)


def _default_keg() -> AiPurposeSettings:
    # KAG relation extraction (ADR-0023): local GLiNER-Relex is the benchmark winner (best F1,
    # faster, no egress). The worker falls back to the LLM if the local model isn't installed.
    return AiPurposeSettings(
        provider="gliner-relex", model="knowledgator/gliner-relex-large-v1.0", num_ctx=8192
    )


def _default_rerank() -> AiPurposeSettings:
    # RAG reranker (#466): a dedicated on-host scoring reranker (Qwen3-Reranker). The small 0.6B
    # model is the system default. Runs locally (no egress); the RAG path falls back to the LLM
    # listwise reranker when the local model isn't installed.
    return AiPurposeSettings(
        provider="qwen-reranker", model="Qwen/Qwen3-Reranker-0.6B", num_ctx=32768
    )


class AiSettings(BaseModel):
    """The configurable AI model selection (Settings tab > AI section). Applied on restart."""

    pipeline: AiPurposeSettings = Field(default_factory=_default_pipeline)
    # Entity NER and KAG relation extraction are split from the general pipeline so each can use a
    # local span model (GLiNER / GLiNER-Relex) or an LLM independently (ADR-0023). Absent keys on an
    # existing stored row fill from these defaults - no migration needed (generic JSONB + pydantic).
    ner: AiPurposeSettings = Field(default_factory=_default_ner)
    keg: AiPurposeSettings = Field(default_factory=_default_keg)
    # RAG reranker (#466): a dedicated scoring reranker, split so it can use a local Qwen3-Reranker
    # independently of the chat model.
    rerank: AiPurposeSettings = Field(default_factory=_default_rerank)
    rag: AiPurposeSettings = Field(default_factory=_default_rag)
    # Chat understand / quick model, decoupled from KG relations.
    # Inherits effective rag in effective_ai_settings when never explicitly stored.
    quick: AiPurposeSettings = Field(default_factory=_default_quick)
    embedding: AiEmbeddingSettings = Field(default_factory=AiEmbeddingSettings)


class TenantAiSettings(BaseModel):
    """A tenant's PARTIAL model-stack override (epic #708): any purpose set here wins over the
    global saved settings, which win over the env defaults; unset purposes fall through to the
    layers below. ``no_egress`` is tri-state (None = inherit). Embedding and OCR are not
    tenant-overridable (index dimension / host worker pool)."""

    pipeline: AiPurposeSettings | None = None
    ner: AiPurposeSettings | None = None
    keg: AiPurposeSettings | None = None
    rerank: AiPurposeSettings | None = None
    rag: AiPurposeSettings | None = None
    quick: AiPurposeSettings | None = None
    no_egress: bool | None = None


class TenantAiSettingsUpdate(TenantAiSettings):
    """Write body for the tenant override (#719). Adds the tenant's OpenAI API key, which is
    WRITE-ONLY: ``None`` leaves the stored key unchanged, ``""`` clears it (back to the
    console/env layers), a value sets it. The key is stored separately (encrypted, APP-8) and
    never returned - this contract is accepted but never serialized back."""

    openai_api_key: str | None = None


class OcrSettings(BaseModel):
    """OCR processing settings (Settings tab > OCR, M7.6 / M17 #375).

    ``ocr_concurrency`` is the number of OCR pages processed in parallel and sizes the OCR
    worker-process pool. The worker live-reloads it (no restart) between ingest scans.
    ``engine`` selects the OCR engine ("paddleocr" | "rapidocr" | "glm-ocr"); empty inherits the
    DOKTOK_OCR_ENGINE default. An engine change applies on the next worker restart (M17).
    """

    ocr_concurrency: int = Field(default=4, ge=1, le=32)
    engine: str = ""


class OcrSettingsResponse(OcrSettings):
    """OCR settings as returned to the UI (#696): the saved values plus the read-only system
    defaults (env DOKTOK_OCR_ENGINE + env DOKTOK_OCR_CONCURRENCY) for the defaults card."""

    defaults: OcrSettings = Field(default_factory=OcrSettings)


# Selectable OCR engines surfaced in the Settings UI (M17 #375).
OCR_ENGINES: tuple[str, ...] = ("paddleocr", "rapidocr", "glm-ocr")


class EgressBlockReason(StrEnum):
    """Why an AI purpose can't run as configured. Policy blocks (egress refused) are distinct from
    the usability gap (OpenAI selected but no key) - different cause, different remediation."""

    OPENAI_SELECTED = "openai_selected"  # provider=openai while DOKTOK_NO_EGRESS is on
    REMOTE_OLLAMA_URL = "remote_ollama_url"  # non-loopback Ollama URL while DOKTOK_NO_EGRESS is on
    OPENAI_KEY_MISSING = (
        "openai_key_missing"  # not a policy block: valid config, needs a key to run
    )


class PurposeEgressStatus(BaseModel):
    """Per-purpose (pipeline/rag/embedding) runtime status for the AI settings UI."""

    requires_egress: bool = False  # would this purpose move document content off-host?
    usable: bool = True  # can it actually run as configured right now?
    blocked_reason: EgressBlockReason | None = None  # machine-readable; None when usable


class AiSettingsResponse(AiSettings):
    """AI settings as returned to the UI - never the OpenAI key, only whether one is set."""

    openai_api_key_set: bool = False
    # Whether the CALLER'S TENANT has its own OpenAI key (#719); the key itself is never returned.
    tenant_openai_api_key_set: bool = False
    # Read-only: the embedding model + its context, shown so the user can see what indexes their
    # corpus. Not user-selectable - changing it would need a vector-dimension migration + re-index.
    embedding_model: str = ""
    embedding_num_ctx: int = 0
    # The effective default Ollama URL (DOKTOK_OLLAMA_BASE_URL) so the UI can show it as the
    # placeholder and "reset to default" target for each per-purpose override (M13 #369).
    ollama_base_url_default: str = ""
    # The active (effective) no-egress posture - the in-app toggle, or the env default, or forced on
    # by a host lock. The UI reflects it to gate/badge purposes that would leave the host.
    no_egress: bool = True
    # True when an operator hard-locked no-egress on the host (DOKTOK_NO_EGRESS_LOCK): it is forced
    # on and the in-app toggle is disabled.
    no_egress_locked: bool = False
    # Per-purpose runtime egress status, keyed "pipeline"|"rag"|"embedding": lets the UI show, per
    # row, "blocked by no-egress" vs "needs an API key" vs "running off-host", without redoing
    # loopback detection in the client.
    purpose_status: dict[str, PurposeEgressStatus] = Field(default_factory=dict)
    # Read-only (#696): the "original system values" - what a fresh install with this environment
    # would start from (schema defaults + env-requested providers). The Model stack defaults card
    # shows these; they never change with saved settings.
    defaults: AiSettings = Field(default_factory=AiSettings)
    # The tenant's DEFAULT layer (#721): console-global saved settings over the env defaults -
    # what applies to this tenant when no purpose is overridden; the per-purpose "Use default"
    # target. Distinct from ``defaults`` (the env "original system values").
    tenant_defaults: AiSettings = Field(default_factory=AiSettings)
    # The caller's own tenant override (epic #708): the partial layer the tenant admin edits.
    # None when the tenant has not overridden anything (effective = global/env layers).
    override: TenantAiSettings | None = None
    # True when any purpose actually moves content off-host right now (requires egress AND usable).
    # Drives a non-dismissable privacy indicator in the UI (APP-11). Covers OpenAI AND a remote
    # (non-loopback) Ollama URL, not just OpenAI.
    egress_active: bool = False


class AiSettingsUpdate(AiSettings):
    """AI settings update from the UI. ``openai_api_key`` is write-only: None leaves it unchanged,
    "" clears it, a value sets it. ``no_egress`` is the in-app toggle: None leaves it unchanged; a
    bool sets the posture (rejected when the host has hard-locked it)."""

    openai_api_key: str | None = None
    no_egress: bool | None = None


class OllamaTestRequest(BaseModel):
    """Probe an Ollama server before saving (M13 #369). ``url`` None/"" tests the default.
    ``model`` (optional) is also checked for being installed on that server (no model load)."""

    url: str | None = None
    model: str = ""


class OllamaTestResult(BaseModel):
    """Result of an Ollama reachability probe: whether it answered + a short human detail. When a
    ``model`` was supplied, ``model_present`` says whether it is installed (None = not checked)."""

    ok: bool
    detail: str
    url: str  # the effective URL that was probed (the override, or the default when blank)
    model: str = ""  # the model name that was checked, if any
    model_present: bool | None = (
        None  # installed? None when no model was checked / server unreachable
    )


class OllamaWarmupRequest(BaseModel):
    """Preload a model into an Ollama server (M13 #369 follow-up). Unlike Test (a fast reachability
    check), this triggers an actual model load so the first real request is not cold."""

    url: str | None = None
    model: str


class OllamaWarmupResult(BaseModel):
    """Result of a warm-up: whether the model loaded + a short human detail (no content)."""

    ok: bool
    detail: str
    url: str
    model: str


class OpenAiTestRequest(BaseModel):
    """Validate an OpenAI API key before saving (M13). ``api_key`` None/"" tests the stored key."""

    api_key: str | None = None


class OpenAiTestResult(BaseModel):
    """Result of an OpenAI key validation: whether it works + a short detail (no key echoed)."""

    ok: bool
    detail: str


class OllamaStatus(BaseModel):
    """Whether the in-stack Ollama container is needed (M16 #374). A host timer stops/starts the
    container to match, reclaiming its memory when every Ollama consumer is offloaded."""

    local_ollama_needed: bool
    embedding_url: str  # the effective embedding endpoint (per-purpose override or the default)


class OcrRecommendation(BaseModel):
    """Device-aware OCR suggestion (M17 #375): the engine + parallelism that best fit the detected
    host, with a short rationale shown as a hint in Settings."""

    engine: str  # paddleocr | rapidocr | glm-ocr
    concurrency: int
    reason: str


class IngestUploadResult(BaseModel):
    """Result of a UI document upload (M14 #370): files written into the tenant's ingest folder for
    the worker to pick up. ``rejected`` entries are "name: reason" strings."""

    accepted: list[str] = []
    rejected: list[str] = []


class BackupLegStatus(BaseModel):
    """Freshness of one backup leg, derived from the host-written sentinel (DRP, M12 #368).
    ``state`` is 'unknown' when the sentinel is missing/never-run - the UI shows that neutrally."""

    state: str = "unknown"  # ok | stale | failed | unknown
    last_run_at: datetime | None = None
    age_seconds: int | None = None
    detail: str = ""  # short human note (backup type, snapshot id) - never a secret
    # Backup metrics captured into the sentinel (M12 #380); all optional/best-effort.
    size: str = ""  # human-readable backup/snapshot size, e.g. "662 MiB"
    file_count: int | None = None
    backup_id: str = ""  # restic snapshot id / pgBackRest backup label


class DrpStatus(BaseModel):
    """Live freshness of each backup leg + the last restore drill (read from the sentinel files)."""

    files: BackupLegStatus = Field(default_factory=BackupLegStatus)
    pg: BackupLegStatus = Field(default_factory=BackupLegStatus)
    offsite: BackupLegStatus = Field(default_factory=BackupLegStatus)
    drill: BackupLegStatus = Field(default_factory=BackupLegStatus)
    wal_lag_seconds: int | None = None
    # Last successful pg base backup tracked separately from WAL archiving (#1140 M3).
    pg_base_backup_at: datetime | None = None
    pg_base_backup_age_seconds: int | None = None
    pg_base_backup_ok: bool | None = None
    status_source_available: bool = False
    offsite_files: BackupLegStatus = Field(default_factory=BackupLegStatus)
    offsite_db: BackupLegStatus = Field(default_factory=BackupLegStatus)
    next_local_at: datetime | None = None
    next_azure_at: datetime | None = None
    maintenance: bool = False
    active_backup: str | None = None  # local | azure | None
    recovery_kit_ok: bool | None = None


class DrpConfig(BaseModel):
    """Static DR config (host/account owned; read-only in the UI). Secrets are presence-only."""

    # Matches the scheduled local 4-hourly restic snapshots and daily Azure backup cadence
    # (_leg_status treats age > 3x RPO as stale: 12h files/pg, 72h offsite).
    rpo_files_seconds: int = 14400
    rpo_pg_seconds: int = 14400
    rpo_offsite_seconds: int = 86400
    rto_seconds: int = 14400
    deploy_mode: str = "host"  # host | compose - the topology backups run in (M12 #377)
    repo_location: str = ""
    azure_container: str = ""
    immutability_enabled: bool = False
    # restic + archive encryption keys present (bools only)
    encryption_keys_configured: bool = False
    azure_credentials_configured: bool = False
    local_schedule_label: str = "Every 4 hours"
    azure_schedule_label: str = "Daily 03:30"
    versioning_enabled: bool = True


class DrpStatusResponse(BaseModel):
    """The DRP (Disaster Recovery Plan) Settings panel payload: live freshness + static config.
    Entirely read-only - nothing here is editable via the API (#368)."""

    status: DrpStatus = Field(default_factory=DrpStatus)
    config: DrpConfig = Field(default_factory=DrpConfig)
    read_only: bool = True


class BackupEvent(BaseModel):
    """One entry from the append-only backup history (M12 DRP hardening).

    The authoritative record lives OUTSIDE Postgres in a host-written ``history.jsonl`` (so a DB
    restore can't roll backup history back). This is the on-the-wire projection of one line; the
    tamper-evidence fields (``prev_sha256``/``schema``) are deliberately NOT exposed - only ``seq``
    is surfaced so a consumer can see ordering. Never carries a secret, filename, or doc content.
    """

    ts: datetime
    leg: str  # files | pg | offsite | drill | prune
    event: str  # start | success | failure | prune | drill_pass | drill_fail
    ok: bool = False
    size: str = ""  # human-readable size, e.g. "662 MiB"
    item_count: int | None = None  # files snapshotted / rows verified in a drill
    backup_id: str = ""  # restic snapshot id / pgBackRest label
    duration_ms: int | None = None
    detail: str = ""  # short human note (truncated host-side); never a secret
    seq: int | None = None  # monotonic sequence number from the history chain


class DrpHistoryResponse(BaseModel):
    """A read-only window over the append-only backup history (M12 DRP hardening), newest-first.

    ``integrity_ok`` is False when the ``prev_sha256`` hash chain is broken across the read window,
    which surfaces tampering or truncation of the authoritative history file to the operator.
    """

    events: list[BackupEvent] = Field(default_factory=list)
    source_available: bool = False
    total_returned: int = 0
    truncated: bool = False
    integrity_ok: bool = True


class DrillTriggerResponse(BaseModel):
    """Result of requesting an on-demand restore drill (M12 DRP hardening). The backend only drops a
    request file the host watches; it never executes the drill itself."""

    accepted: bool
    detail: str = ""
    last_drill_at: datetime | None = None


class DrillRequestBody(BaseModel):
    """Optional body for POST /drp/drill: which restore legs the host drill should verify."""

    scope: Literal["local", "azure", "all"] = "all"


class DrpSimpleResponse(BaseModel):
    """Acknowledgement for a queued DRP host request that has no dedicated result payload."""

    accepted: bool
    detail: str = ""


class DrpBackupRequest(BaseModel):
    """Body of POST /drp/backup: queue an on-demand local or Azure backup on the host."""

    leg: Literal["local", "azure"]


class DrpBackupTriggerResponse(BaseModel):
    """Result of POST /drp/backup (the host consumes backup.request asynchronously)."""

    accepted: bool
    leg: str
    detail: str = ""
    request_id: str = ""


class LocalRestorePoint(BaseModel):
    """One local restic database snapshot offered as a recovery point (no secret material)."""

    id: str
    short_id: str = ""
    files_snapshot_id: str | None = None
    created_at: datetime | None = None
    age_seconds: int | None = None
    size_bytes: int | None = None
    migration_head: str = ""
    secrets_key_match: bool = True


class AzureRestorePoint(BaseModel):
    """One Azure daily database archive offered as a recovery point."""

    id: str
    created_at: datetime | None = None
    age_seconds: int | None = None
    manifest_blob: str = ""
    archive_blob: str = ""
    archive_bytes: int = 0
    archive_sha256: str = ""
    migration_head: str = ""
    secrets_key_match: bool = True


class RestorePointsResponse(BaseModel):
    """GET /drp/restore-points payload sourced from the host-written restore-points.json index."""

    source_available: bool = False
    updated_at: datetime | None = None
    local: list[LocalRestorePoint] = Field(default_factory=list)
    azure: list[AzureRestorePoint] = Field(default_factory=list)


class RecoveryPreviewRequest(BaseModel):
    """Body of POST /drp/recovery/preview: non-destructively describe a point-in-time restore."""

    source: Literal["local", "azure"]
    point_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9._:-]+$")
    scope: Literal["database", "files", "both"] = "both"


class RecoveryPreviewResponse(BaseModel):
    """Non-destructive recovery preview + HMAC-bound token required by recovery/apply."""

    ok: bool
    preview_token: str = ""
    source: str
    point_id: str
    scope: str
    point_label: str = ""
    secrets_key_match: bool = True
    free_disk_bytes: int | None = None
    estimated_bytes: int | None = None
    warnings: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    confirmation: str = ""


class RecoveryApplyRequest(BaseModel):
    """Body of POST /drp/recovery/apply. ``confirm`` is StrictBool so the string "true" is a 422."""

    source: Literal["local", "azure"]
    point_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9._:-]+$")
    scope: Literal["database", "files", "both"] = "both"
    preview_token: str = Field(min_length=16, max_length=128)
    confirm: StrictBool = False
    confirmation: str = ""


class BackupManifestMember(BaseModel):
    """One member of a portable backup archive, with its size + checksum (M12 portable backup,
    Phase 1). ``name`` is the in-archive path (``db.dump`` or a ``files/...`` entry summary)."""

    name: str
    size: int  # bytes
    sha256: str  # hex digest of the member's bytes


class BackupManifest(BaseModel):
    """The ``manifest.json`` embedded in a portable backup archive (M12 portable backup, Phase 1).

    Internal/at-rest model (not returned verbatim on the wire). Carries the per-member checksums, a
    manifest-level integrity tag over those checksums (verified by a later restore), and a
    NON-REVERSIBLE fingerprint of DOKTOK_SECRETS_KEY so a restore can warn on a key mismatch WITHOUT
    ever storing the key. The archive is DATA-ONLY: it never contains the secrets key, tenant
    tokens, the database URL, or .env. The OpenAI key inside app_settings stays as its existing
    Fernet ciphertext (only decryptable on a host configured with the same DOKTOK_SECRETS_KEY).
    """

    schema_version: int = 1
    created_at: datetime
    app_version: str
    pg_version: str
    # The DB schema/migration generation the archive was produced at (the latest applied migration
    # number, M12 portable restore Phase 2). A restore refuses an archive NEWER than the running
    # code (restoring a newer dump into older code is unsafe); older-or-equal is migrated forward.
    # 0 means "unknown" (a Phase-1 archive predating this field) -> treated as compatible.
    app_schema_version: int = 0
    members: list[BackupManifestMember] = Field(default_factory=list)
    # HMAC-SHA256 (hex, derived from DOKTOK_SECRETS_KEY) over sorted "name:sha256" lines; required.
    manifest_hmac: str = ""
    # Non-reversible fingerprint of DOKTOK_SECRETS_KEY (HMAC of a fixed label). A restore compares
    # this for diagnostics; a key mismatch also fails the keyed manifest HMAC (refused by default).
    secrets_key_fingerprint: str = ""


class BackupExportInfo(BaseModel):
    """Status of a portable backup export build (M12 portable backup, Phase 1).

    The build runs ASYNCHRONOUSLY: POST /export returns this with status='building'; the client
    polls GET /export/status until status='ready' (then it may download) or 'failed'. The wire model
    never carries the staged file path, the passphrase, or any secret - only a summary."""

    export_id: str
    status: str  # building | ready | failed
    created_at: datetime | None = None
    size_bytes: int | None = None  # size of the PLAINTEXT staged archive (pre-encryption)
    app_version: str = ""
    pg_version: str = ""
    member_count: int = 0
    error: str = ""  # short, non-secret failure summary when status='failed'


class RestorePreview(BaseModel):
    """Result of POST /backup/restore/preview (M12 portable restore Phase 2): the NON-destructive
    validation verdict for an uploaded encrypted archive.

    The preview streams the upload to disk, decrypts it (passphrase on stdin only), safely extracts
    it to a staging dir, recomputes every member checksum + the manifest HMAC, and checks version
    compatibility. ``ok`` is True only when the archive is intact AND compatible; only then may the
    apply step proceed against this ``staged_id`` (retained briefly under a TTL). NO secret, no
    passphrase, no DSN, and no host path is ever returned."""

    staged_id: str  # opaque id of the validated staging dir; passed to /apply
    ok: bool  # True only when there are no hard errors (intact + compatible)
    compatible: bool  # version-compatibility verdict (pg major + app schema generation)
    app_version: str = ""  # the app version stamped in the archive's manifest
    pg_version: str = ""  # the Postgres server version stamped in the archive's manifest
    created_at: datetime | None = None  # when the archive was produced
    member_count: int = 0  # number of archive members (db.dump + each files/ entry)
    total_bytes: int = 0  # total uncompressed size across members
    secrets_key_match: bool = False  # archive's secrets_key_fingerprint == this box's
    warnings: list[str] = Field(default_factory=list)  # non-fatal (e.g. secrets-key mismatch)
    errors: list[str] = Field(default_factory=list)  # hard failures; apply is refused when present


class RestoreApplyRequest(BaseModel):
    """Body of POST /backup/restore/{staged_id}/apply. ``confirm`` MUST be true - a destructive,
    whole-system restore is never triggered implicitly (422 otherwise; confirm-to-destroy)."""

    confirm: bool = False


class RestoreResult(BaseModel):
    """Result of POST /backup/restore/{staged_id}/apply. The apply runs ASYNCHRONOUSLY out-of-band
    (a root host helper does the destruction; the backend only drops a request file), so this just
    acknowledges acceptance. The client then polls GET /backup/restore/status."""

    accepted: bool  # True once the restore request has been queued for the host helper
    restore_id: str = ""  # opaque id correlating the request, status, and history events
    detail: str = ""  # short, non-secret human message


class RestoreStepStatus(BaseModel):
    """One labelled phase of an in-flight restore for step-by-step progress rendering."""

    key: str = ""
    label: str = ""
    state: str = "pending"  # pending | running | done | failed


class RestoreStatus(BaseModel):
    """Result of GET /backup/restore/status (M12 portable restore Phase 2): the current restore
    state, sourced from a sentinel OUTSIDE Postgres (the DB is rewritten mid-restore, so a DB-backed
    status would be unreadable/rolled-back). Never carries a secret/path/DSN."""

    state: str = "idle"  # idle | validating | applying | done | failed
    step: str = ""  # short label of the current/last phase (e.g. "snapshot", "db", "files")
    started_at: datetime | None = None
    finished_at: datetime | None = None
    detail: str = ""  # short, non-secret human message (e.g. a failure summary)
    restore_id: str = ""  # opaque id correlating the request and history events
    kind: str = ""  # portable | point | ""
    progress: float | None = None  # 0..1
    steps: list[RestoreStepStatus] = Field(default_factory=list)


class ModelOption(BaseModel):
    """A selectable model for a purpose, with its allowed context sizes."""

    provider: str
    model: str
    label: str
    contexts: list[int]
    supports_reasoning: bool = False
    # True for any provider that sends content off-host (OpenAI). The UI disables/badges these when
    # no-egress is on. A local Ollama option is False; a remote Ollama *URL* is gated separately
    # (per-purpose, via PurposeEgressStatus) since the option itself is provider-agnostic.
    requires_egress: bool = False


class ModelCatalog(BaseModel):
    """The models the Settings UI offers per purpose + the reasoning-density levels."""

    pipeline: list[ModelOption] = Field(default_factory=list)
    ner: list[ModelOption] = Field(default_factory=list)
    keg: list[ModelOption] = Field(default_factory=list)
    rerank: list[ModelOption] = Field(default_factory=list)
    rag: list[ModelOption] = Field(default_factory=list)
    quick: list[ModelOption] = Field(default_factory=list)
    reasoning_levels: list[str] = Field(default_factory=list)
    # The active no-egress policy, so the catalog alone tells the UI which options to disable/badge.
    no_egress: bool = True


class VizLegendEntry(BaseModel):
    """One category and its assigned color in the embedding-map legend (ADR-0016, M7.1)."""

    category: str
    color: str


class VizPoint(BaseModel):
    """A chunk rendered on the embedding map: coordinates + its color category + a text snippet."""

    chunk_id: str
    document_id: str
    x: float
    y: float
    z: float | None = None
    category: str
    cluster: int | None = None
    snippet: str


class ProjectionMeta(BaseModel):
    """Metadata describing the cached projection a map was built from (ADR-0016, M7.1)."""

    dim: int
    algorithm: str
    version: int
    computed_at: datetime
    n_points: int
    truncated: bool
    stale: bool


class EmbeddingMap(BaseModel):
    """The full embedding-map payload for one dimension: points + legend + projection metadata.

    ``computed`` is False when no projection has been built yet; ``recompute_pending`` is True while
    a recompute is queued or running, so the UI can show a busy state.
    """

    dim: int
    computed: bool
    recompute_pending: bool = False
    points: list[VizPoint] = Field(default_factory=list)
    legend: list[VizLegendEntry] = Field(default_factory=list)
    meta: ProjectionMeta | None = None


class ProjectionDimStatus(BaseModel):
    """Cache state of one dimension's projection (for the status endpoint)."""

    dim: int
    computed: bool
    stale: bool
    n_points: int = 0
    computed_at: datetime | None = None


class ProjectionStatus(BaseModel):
    """Whether a recompute is in flight and the per-dimension cache state (ADR-0016, M7.1)."""

    recompute_pending: bool
    dims: list[ProjectionDimStatus] = Field(default_factory=list)


class ProjectionRequest(BaseModel):
    """A pending request to recompute a tenant's embedding projections (ADR-0016, M7.1).

    The API enqueues one; the worker claims it, fits the 2D and 3D projections, writes the cache,
    and clears it. There is no message broker, so this DB row is the queue.
    """

    id: str
    tenant_id: str
    requested_at: datetime
    status: str = "pending"


class ProjectionPoint(BaseModel):
    """One chunk placed in the reduced (2D/3D) embedding space (ADR-0016, M7.1).

    Geometry only; the point's color category and text snippet are resolved at read time from the
    live category links and chunk text, so re-classification does not require re-projection.
    """

    chunk_id: str
    document_id: str
    x: float
    y: float
    z: float | None = None
    cluster: int | None = None


class EmbeddingProjection(BaseModel):
    """A cached 2D/3D projection of a tenant's chunk embeddings for the Insights tab (ADR-0016).

    One cached projection per (tenant_id, dim); recompute replaces it. ``input_fingerprint``
    captures the inputs (chunk count + freshness + algorithm + version) so the UI can detect
    staleness without refitting. ``points`` is empty in header-only reads (status checks).
    """

    tenant_id: str
    dim: int
    algorithm: str
    version: int = 1
    input_fingerprint: str
    n_points: int
    truncated: bool = False
    computed_at: datetime
    points: list[ProjectionPoint] = Field(default_factory=list)


class EnumerationItem(BaseModel):
    """One document matching a deterministic enumeration query."""

    document_id: str
    title: str | None = None
    original_filename: str
    document_date: date | None = None
    owner_names: list[str] = Field(default_factory=list)


class DocumentEnumeration(BaseModel):
    """Exact SQL enumeration result (strict count + related body-FTS count + sample items)."""

    strict_total: int = 0
    related_only_total: int = 0
    items: list[EnumerationItem] = Field(default_factory=list)
