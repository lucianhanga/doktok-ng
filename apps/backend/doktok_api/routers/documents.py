"""Document endpoints (brief section 22). Tenant-scoped (ADR-0007/0008)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import shutil
import threading
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote, unquote

from doktok_contracts.ports import (
    AuditLogRepository,
    CategoryRepository,
    ChunkRepository,
    DocumentNoteRepository,
    DocumentRepository,
    EntityRepository,
    FeatureRepository,
    IngestionJobRepository,
    KnowledgeGraphRepository,
    RecordRepository,
    TagRepository,
)
from doktok_contracts.schemas import (
    AuditEventType,
    Category,
    Document,
    DocumentActivityPage,
    DocumentContent,
    DocumentContentMeta,
    DocumentDetail,
    DocumentEntity,
    DocumentEntitySummary,
    DocumentExtraction,
    DocumentFeature,
    DocumentIdSelection,
    DocumentKgLink,
    DocumentLayout,
    DocumentListPage,
    DocumentListStats,
    DocumentNote,
    DocumentRecordPage,
    DocumentRelations,
    DocumentSort,
    DocumentStatus,
    EntityType,
    EntityTypeCount,
    FeatureStatus,
    LayoutLine,
    LayoutPage,
    ListAnchor,
    SimilarDocument,
    SortDir,
    Tag,
    TenantContext,
    TokenMatch,
)
from doktok_core.audit.logger import actor_identity, record_activity
from doktok_core.documents.artifacts import (
    NORMALIZED_PDF_REL,
    PAGE_THUMBNAILS_MAX,
    THUMBNAIL_REL,
    page_thumbnail_rel,
)
from doktok_core.features.catalog import (
    FEATURE_CATALOG,
    FEATURE_DEPENDENCIES,
    FEATURE_GROUPS_BY_ID,
)
from doktok_core.features.telemetry import build_processing_summary, build_processing_telemetry
from doktok_core.knowledge_graph.manual_links import MANUAL_DOC_PREDICATES
from doktok_core.security.roles import Role, role_at_least
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from doktok_api.dependencies import (
    Tenant,
    get_audit_repository,
    get_category_repository,
    get_chunk_repository,
    get_document_note_repository,
    get_document_repository,
    get_embedding_provider,
    get_entity_repository,
    get_feature_repository,
    get_job_repository,
    get_knowledge_graph_repository,
    get_record_repository,
    get_tag_repository,
    get_tenant_registry,
    resolve_caller_role,
)
from doktok_api.document_activity import (
    ChatCitationSource,
    build_document_activity_page,
    get_chat_citation_source,
)
from doktok_api.ratelimit import RateLimiter

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/documents", tags=["documents"])

Repo = Annotated[DocumentRepository, Depends(get_document_repository)]
Notes = Annotated[DocumentNoteRepository, Depends(get_document_note_repository)]
TagRepo = Annotated[TagRepository, Depends(get_tag_repository)]
Entities = Annotated[EntityRepository, Depends(get_entity_repository)]
Chunks = Annotated[ChunkRepository, Depends(get_chunk_repository)]
Features = Annotated[FeatureRepository, Depends(get_feature_repository)]
Categories = Annotated[CategoryRepository, Depends(get_category_repository)]
Jobs = Annotated[IngestionJobRepository, Depends(get_job_repository)]
Audit = Annotated[AuditLogRepository, Depends(get_audit_repository)]
ChatCitations = Annotated[ChatCitationSource, Depends(get_chat_citation_source)]
Records = Annotated[RecordRepository, Depends(get_record_repository)]
Kg = Annotated[KnowledgeGraphRepository, Depends(get_knowledge_graph_repository)]

# Known reprocessable feature names (validated against incoming requests).
_CATALOG_FEATURE_NAMES: frozenset[str] = frozenset(spec.name for spec in FEATURE_CATALOG)

# Bytes of extracted text returned inline on the detail card; the full text is fetched lazily.
_EXCERPT_CHARS = 4000
# Highest-frequency entities surfaced on the card; the full list is fetched lazily.
_TOP_ENTITIES = 12
# Repeated opens of a document within this window collapse to a single document.viewed row.
_VIEW_DEDUP_SECONDS = 5


def _size_bytes_for_list(doc: Document) -> int | None:
    """Return stored size_bytes or measure an existing source file on disk (never raises)."""
    meta = doc.metadata or {}
    existing = meta.get("size_bytes")
    if isinstance(existing, (int, float)) and not isinstance(existing, bool) and existing >= 0:
        return int(existing)
    try:
        candidates: list[Path] = []
        sp = doc.storage_path
        if sp:
            base = Path(sp)
            if base.is_file():
                candidates.append(base)
            elif base.is_dir():
                orig = meta.get("original")
                if isinstance(orig, str) and orig and (base / orig).is_file():
                    candidates.append(base / orig)
                else:
                    candidates.extend(p for p in sorted(base.iterdir()) if p.is_file())
        staged = meta.get("staged_source")
        if isinstance(staged, str) and staged:
            candidates.append(Path(staged))
        for path in candidates:
            if path.is_file():
                return int(path.stat().st_size)
    except OSError:
        return None
    return None


_MAX_TOKENS = 20  # cap on token filters per request

# Expected cursor value tags per sort key (#1141): `s` (str) on `acquired` otherwise reaches
# Postgres as 'not-a-date'::timestamptz -> unhandled 500. `n` (NULL) is allowed only for sorts
# whose keyset SQL uses the nullable three-branch form.
_CURSOR_TAGS_BY_SORT: dict[DocumentSort, frozenset[str]] = {
    DocumentSort.ACQUIRED: frozenset({"t"}),
    DocumentSort.CREATED: frozenset({"d", "n"}),
    DocumentSort.TITLE: frozenset({"s", "n"}),
    DocumentSort.CATEGORY: frozenset({"s", "n"}),
    DocumentSort.STATUS: frozenset({"s"}),
    DocumentSort.ENTITIES: frozenset({"i", "n"}),
    DocumentSort.CHUNKS: frozenset({"i", "n"}),
}


def _encode_cursor(anchor: ListAnchor | None) -> str | None:
    if anchor is None:
        return None
    value = anchor.value
    if value is None:
        payload = "n:"
    elif isinstance(value, datetime):
        payload = "t:" + value.isoformat()
    elif isinstance(value, date):
        payload = "d:" + value.isoformat()
    elif isinstance(value, int):
        payload = "i:" + str(value)
    else:
        payload = "s:" + quote(str(value), safe="")  # percent-encode so '|' can't break the split
    raw = f"v2|{anchor.sort.value}|{anchor.direction.value}|{payload}|{anchor.doc_id}".encode()
    return base64.urlsafe_b64encode(raw).decode()


def _decode_cursor(token: str | None, sort: DocumentSort, direction: SortDir) -> ListAnchor | None:
    """Decode an opaque cursor and verify it was produced for the requested sort/direction; a
    malformed, stale (v1), or mismatched cursor is client input -> 400, never a 500."""
    if not token:
        return None
    try:
        ver, csort, cdir, payload, doc_id = base64.urlsafe_b64decode(token).decode().split("|")
        if ver != "v2":
            raise ValueError("stale cursor")
        if csort != sort.value or cdir != direction.value:
            raise ValueError("cursor does not match the requested ordering")
        tag, _, body = payload.partition(":")
        if tag not in _CURSOR_TAGS_BY_SORT[sort]:
            raise ValueError("cursor value type does not match sort")
        if not doc_id:
            raise ValueError("cursor missing document id")
        value: datetime | date | int | str | None
        if tag == "n":
            value = None
        elif tag == "t":
            value = datetime.fromisoformat(body)
        elif tag == "d":
            value = date.fromisoformat(body)
        elif tag == "i":
            value = int(body)
            # F-26 (#638): Python ints are unbounded but the value is cast ::bigint in Postgres;
            # an out-of-int64 cursor must hit the documented 400 contract, never a 500.
            if not -(2**63) <= value <= 2**63 - 1:
                raise ValueError("cursor value out of range")
        elif tag == "s":
            value = unquote(body)
        else:
            raise ValueError("bad cursor value")
        return ListAnchor(sort=sort, direction=direction, value=value, doc_id=doc_id)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail="invalid cursor") from exc


@router.get("", response_model=DocumentListPage)
def list_documents(
    tenant: Tenant,
    repo: Repo,
    features: Features,
    entities: Entities,
    chunks: Chunks,
    categories: Categories,
    tag_repo: TagRepo,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    q: Annotated[str | None, Query(max_length=500)] = None,
    category: Annotated[list[str] | None, Query()] = None,
    status: Annotated[list[DocumentStatus] | None, Query()] = None,
    needs_attention: Annotated[bool, Query()] = False,
    unidentifiable: Annotated[bool | None, Query()] = None,
    sort: Annotated[DocumentSort, Query()] = DocumentSort.ACQUIRED,
    direction: Annotated[SortDir, Query(alias="dir")] = SortDir.DESC,
    title: Annotated[str | None, Query(max_length=500)] = None,
    token: Annotated[list[str] | None, Query()] = None,
    token_type: Annotated[EntityType | None, Query()] = None,
    token_match: Annotated[TokenMatch, Query()] = TokenMatch.ALL,
    tag: Annotated[list[str] | None, Query()] = None,
    tag_match: Annotated[TokenMatch, Query()] = TokenMatch.ALL,
) -> DocumentListPage:
    tokens = _validated_tokens(token)
    items, total, next_anchor = repo.list_documents(
        tenant.tenant_id,
        limit=limit,
        cursor=_decode_cursor(cursor, sort, direction),
        q=q,
        status=tuple(status or ()),
        category=_validated_categories(category),
        needs_attention=needs_attention,
        unidentifiable=unidentifiable,
        sort=sort,
        direction=direction,
        title=title,
        tokens=tokens,
        token_type=token_type,
        token_match=token_match,
        tag_ids=tuple(tag or ()),
        tag_match=tag_match,
    )
    enriched_items: list[Document] = []
    for d in items:
        sz = _size_bytes_for_list(d)
        if sz is not None and (d.metadata or {}).get("size_bytes") != sz:
            enriched_items.append(
                d.model_copy(update={"metadata": {**(d.metadata or {}), "size_bytes": sz}})
            )
        else:
            enriched_items.append(d)
    items = enriched_items
    doc_ids = [d.id for d in items]
    # Per-document processing summary for the list tooltip. The metadata-derived fields are free
    # from each row; the done/failed feature counts come from ONE batched GROUP BY over this page's
    # ids (no N+1), kept off the shared Document shape via the response envelope's sidecar map.
    feat_counts = features.feature_counts_for_documents(tenant.tenant_id, doc_ids)
    summaries = {
        d.id: build_processing_summary(
            d,
            features_done=feat_counts.get(d.id, (0, 0))[0],
            features_failed=feat_counts.get(d.id, (0, 0))[1],
        )
        for d in items
    }
    # Per-document entity/chunk counts + primary category for the Documents table columns.
    entity_counts = entities.entity_counts_for_documents(tenant.tenant_id, doc_ids)
    chunk_counts = chunks.chunk_counts_for_documents(tenant.tenant_id, doc_ids)
    primary_cats = categories.primary_categories(tenant.tenant_id, doc_ids)
    doc_stats = {
        d.id: DocumentListStats(
            entity_count=entity_counts.get(d.id, 0),
            chunk_count=chunk_counts.get(d.id, 0),
            category=primary_cats.get(d.id),
        )
        for d in items
    }
    return DocumentListPage(
        items=items,
        total=total,
        next_cursor=_encode_cursor(next_anchor),
        processing=summaries,
        stats=doc_stats,
        # Per-document tags for the list/cards chips (#549): one batched query over the page.
        tags=tag_repo.tags_for_documents(tenant.tenant_id, doc_ids),
    )


def _validated_tokens(token: list[str] | None) -> tuple[str, ...]:
    tokens = tuple(t for t in (token or []) if t.strip())
    if len(tokens) > _MAX_TOKENS:
        raise HTTPException(status_code=400, detail=f"at most {_MAX_TOKENS} tokens")
    return tokens


def _validated_categories(category: list[str] | None) -> tuple[str, ...]:
    categories = tuple(category or ())
    if any(len(value) > 500 for value in categories):
        raise HTTPException(status_code=422, detail="category must be at most 500 characters")
    return categories


@router.get("/ids", response_model=DocumentIdSelection)
def list_document_ids(
    tenant: Tenant,
    repo: Repo,
    q: Annotated[str | None, Query(max_length=500)] = None,
    category: Annotated[list[str] | None, Query()] = None,
    status: Annotated[list[DocumentStatus] | None, Query()] = None,
    needs_attention: Annotated[bool, Query()] = False,
    unidentifiable: Annotated[bool | None, Query()] = None,
    title: Annotated[str | None, Query(max_length=500)] = None,
    token: Annotated[list[str] | None, Query()] = None,
    token_type: Annotated[EntityType | None, Query()] = None,
    token_match: Annotated[TokenMatch, Query()] = TokenMatch.ALL,
    tag: Annotated[list[str] | None, Query()] = None,
    tag_match: Annotated[TokenMatch, Query()] = TokenMatch.ALL,
) -> DocumentIdSelection:
    """All document ids matching the filters (for 'select all matching' bulk actions)."""
    ids, total, truncated = repo.list_document_ids(
        tenant.tenant_id,
        q=q,
        status=tuple(status or ()),
        category=_validated_categories(category),
        needs_attention=needs_attention,
        unidentifiable=unidentifiable,
        title=title,
        tokens=_validated_tokens(token),
        token_type=token_type,
        token_match=token_match,
        tag_ids=tuple(tag or ()),
        tag_match=tag_match,
    )
    return DocumentIdSelection(ids=ids, total=total, truncated=truncated)


@router.get("/{document_id}", response_model=Document)
def get_document(document_id: str, tenant: Tenant, repo: Repo) -> Document:
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    return document


@router.get("/{document_id}/detail", response_model=DocumentDetail)
def get_document_detail(
    document_id: str,
    tenant: Tenant,
    repo: Repo,
    features: Features,
    categories: Categories,
    entities: Entities,
    audit: Audit,
    records: Records,
    chunks: Chunks,
    tag_repo: TagRepo,
) -> DocumentDetail:
    """One aggregate for the detail card: document, processing, categories, an entity summary, a
    content excerpt, a structured-records rollup, and recent activity. The unbounded payloads - the
    full text, full entity list, and full records list - are fetched lazily via /content, /entities
    and /records when their tab is opened."""
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")

    # Log the view (every open of the detail card). A deterministic id bucketed to a short window
    # collapses duplicate opens - notably React StrictMode firing the detail GET twice on mount -
    # into a single row via the repository's insert-if-absent semantics.
    bucket = int(datetime.now(UTC).timestamp()) // _VIEW_DEDUP_SECONDS
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.DOCUMENT_VIEWED,
        actor=actor_identity(tenant),
        actor_kind="user",
        document_id=document_id,
        event_id=f"view-{tenant.tenant_id}-{document_id}-{bucket}",
    )

    all_entities = entities.list_for_document(tenant.tenant_id, document_id)
    by_type = Counter(e.entity_type.value for e in all_entities)
    entity_summary = DocumentEntitySummary(
        total=len(all_entities),
        by_type=[EntityTypeCount(entity_type=t, count=n) for t, n in by_type.most_common()],
        top=sorted(all_entities, key=lambda e: e.frequency, reverse=True)[:_TOP_ENTITIES],
    )

    text = ""
    if document.storage_path:
        path = Path(document.storage_path) / "content.md"
        if path.exists():
            text = path.read_text(encoding="utf-8")
    content = DocumentContentMeta(length=len(text), excerpt=text[:_EXCERPT_CHARS])

    feature_rows = features.list_for_document(tenant.tenant_id, document_id)
    # Index + extraction facts (#732): the chunk count from the chunk store, and the extraction
    # method/OCR confidence read from the document's content.json (defaults when missing).
    chunk_count = chunks.chunk_counts_for_documents(tenant.tenant_id, [document_id]).get(
        document_id, 0
    )
    extraction = DocumentExtraction()
    if document.storage_path:
        meta_path = Path(document.storage_path) / "content.json"
        if meta_path.exists():
            try:
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                extraction = DocumentExtraction(
                    method=str(meta.get("extraction_method") or ""),
                    ocr_confidence=meta.get("ocr_confidence"),
                )
            except (OSError, ValueError):
                pass  # a corrupt artifact never breaks the detail card
    return DocumentDetail(
        document=document,
        # Built from the document metadata + the already-loaded feature rows (no extra query).
        processing=build_processing_telemetry(document, feature_rows),
        features=feature_rows,
        categories=categories.list_for_document(tenant.tenant_id, document_id),
        entities=entity_summary,
        content=content,
        recent_activity=audit.list_events(tenant.tenant_id, document_id=document_id, limit=10),
        records=records.record_summary(tenant.tenant_id, document_id),
        chunk_count=chunk_count,
        extraction=extraction,
        tags=tag_repo.list_for_document(tenant.tenant_id, document_id),
    )


@router.get("/{document_id}/activity", response_model=DocumentActivityPage)
def get_document_activity(
    document_id: str,
    request: Request,
    tenant: Tenant,
    repo: Repo,
    audit: Audit,
    chat_citations: ChatCitations,
    category: Annotated[Literal["all", "processing", "access", "edits", "chat"], Query()] = "all",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DocumentActivityPage:
    """Merged audit + chat-citation timeline for one document (#1096)."""
    if repo.get(tenant.tenant_id, document_id) is None:
        raise HTTPException(status_code=404, detail="document not found")

    user_id = tenant.user_id if tenant.user_id else None
    is_admin = user_id is not None and role_at_least(
        resolve_caller_role(request, tenant), Role.ADMIN
    )
    events = audit.list_events(tenant.tenant_id, document_id=document_id, limit=1000, offset=0)
    chat_items = chat_citations.list_for_document(
        tenant.tenant_id, document_id, user_id=user_id, is_admin=is_admin, limit=1000
    )
    return build_document_activity_page(
        events, chat_items, category=category, limit=limit, offset=offset
    )


@router.get("/{document_id}/content", response_model=DocumentContent)
def get_document_content(document_id: str, tenant: Tenant, repo: Repo) -> DocumentContent:
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    content = ""
    if document.storage_path:
        path = Path(document.storage_path) / "content.md"
        if path.exists():
            content = path.read_text(encoding="utf-8")
    return DocumentContent(document_id=document_id, content=content)


@router.get("/{document_id}/relations", response_model=DocumentRelations)
def get_document_relations(
    document_id: str, tenant: Tenant, repo: Repo, kg: Kg
) -> DocumentRelations:
    """The document's knowledge-graph footprint (#731): its entity mentions resolved to their
    canonical nodes (label + type), and the relation edges touching at least one of those nodes."""
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    return kg.relations_for_document(tenant.tenant_id, document_id)


@router.get("/{document_id}/similar", response_model=list[SimilarDocument])
def get_similar_documents(
    document_id: str,
    tenant: Tenant,
    repo: Repo,
    chunks: Chunks,
    limit: Annotated[int, Query(ge=1, le=20)] = 6,
) -> list[SimilarDocument]:
    """A document's semantic neighbors (#730): other active documents ranked by chunk-embedding
    closeness (mean of per-chunk best cosine matches). Empty when there are no neighbors."""
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    similar = chunks.similar_documents(tenant.tenant_id, document_id, limit=limit)
    # The chunk store ranks by (document_id, score); identity fields are enriched from the
    # document repo (the InMemory store does not join documents).
    enriched: list[SimilarDocument] = []
    for s in similar:
        d = repo.get(tenant.tenant_id, s.document_id)
        enriched.append(
            SimilarDocument(
                document_id=s.document_id,
                title=d.title if d is not None else s.title,
                original_filename=d.original_filename if d is not None else s.original_filename,
                score=s.score,
            )
        )
    return enriched


@router.get("/{document_id}/layout", response_model=DocumentLayout)
def get_document_layout(document_id: str, tenant: Tenant, repo: Repo) -> DocumentLayout:
    """Per-page OCR line boxes (from content.json) for overlaying on the page image. Empty for
    documents OCR'd before box persistence (#285) or never OCR'd."""
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    pages: list[LayoutPage] = []
    if document.storage_path:
        path = Path(document.storage_path) / "content.json"
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            for page in data.get("pages", []):
                lines = page.get("lines")
                if not lines:
                    continue  # only pages with OCR geometry
                pages.append(
                    LayoutPage(
                        page_number=page["page_number"],
                        width_px=page.get("width_px", 0),
                        height_px=page.get("height_px", 0),
                        dpi=page.get("render_dpi"),
                        lines=[
                            LayoutLine(text=ln["text"], x0=b[0], y0=b[1], x1=b[2], y1=b[3])
                            for ln in lines
                            if (b := ln.get("bbox")) and len(b) == 4
                        ],
                    )
                )
    return DocumentLayout(document_id=document_id, pages=pages)


@router.get("/{document_id}/page/{page_number}/image")
def get_document_page_image(
    document_id: str,
    page_number: int,
    tenant: Tenant,
    repo: Repo,
    dpi: Annotated[int, Query(ge=72, le=300)] = 150,
) -> Response:
    """Render one page (1-based) of the normalized/searchable PDF to PNG, for the box-overlay
    viewer. The page is sized to the OCR image, so the layout boxes overlay it by proportion."""
    import fitz

    document = repo.get(tenant.tenant_id, document_id)
    if document is None or not document.storage_path:
        raise HTTPException(status_code=404, detail="document not found")
    pdf_path = (Path(document.storage_path) / NORMALIZED_PDF_REL).resolve()
    base = Path(document.storage_path).resolve()
    if base not in pdf_path.parents or not pdf_path.is_file():
        raise HTTPException(status_code=404, detail="page image not available")
    with fitz.open(pdf_path) as doc:
        if page_number < 1 or page_number > doc.page_count:
            raise HTTPException(status_code=404, detail="page out of range")
        pix = doc[page_number - 1].get_pixmap(matrix=fitz.Matrix(dpi / 72.0, dpi / 72.0))
        png = bytes(pix.tobytes("png"))
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=300"},
    )


@router.get("/{document_id}/entities", response_model=list[DocumentEntity])
def get_document_entities(
    document_id: str, tenant: Tenant, entities: Entities
) -> list[DocumentEntity]:
    return entities.list_for_document(tenant.tenant_id, document_id)


@router.get("/{document_id}/records", response_model=DocumentRecordPage)
def get_document_records(
    document_id: str,
    tenant: Tenant,
    repo: Repo,
    records: Records,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DocumentRecordPage:
    """Lazy, offset-paginated full list of a document's structured records (the Transactions tab).
    The eager rollup lives on /detail; this is the unbounded row list, fetched on demand. 404s when
    the document is missing or owned by another tenant (so 'no records' differs from 'no doc')."""
    if repo.get(tenant.tenant_id, document_id) is None:
        raise HTTPException(status_code=404, detail="document not found")
    items, total = records.list_for_document_page(
        tenant.tenant_id, document_id, limit=limit, offset=offset
    )
    served = offset + len(items)
    return DocumentRecordPage(
        items=items, total=total, next_offset=served if served < total else None
    )


@router.get("/{document_id}/features", response_model=list[DocumentFeature])
def get_document_features(
    document_id: str, tenant: Tenant, features: Features
) -> list[DocumentFeature]:
    return features.list_for_document(tenant.tenant_id, document_id)


@router.get("/{document_id}/categories", response_model=list[Category])
def get_document_categories(
    document_id: str, tenant: Tenant, categories: Categories
) -> list[Category]:
    return categories.list_for_document(tenant.tenant_id, document_id)


@router.post("/{document_id}/features/{feature}/retry")
def retry_document_feature(
    document_id: str,
    feature: str,
    request: Request,
    tenant: Tenant,
    repo: Repo,
    features: Features,
    audit: Audit,
) -> dict[str, str]:
    doc = repo.get(tenant.tenant_id, document_id)
    row = next(
        (
            r
            for r in features.list_for_document(tenant.tenant_id, document_id)
            if r.feature == feature
        ),
        None,
    )
    if doc is None or row is None:
        raise HTTPException(status_code=404, detail="feature not found for this document")
    if doc.status is DocumentStatus.FAILED:
        if feature == "extract":
            queue_document_reextract(
                request,
                tenant,
                doc,
                repo,
                features,
                audit,
                description="Feature retry on extract re-queued as document re-ingest",
            )
            return {"status": "queued"}
        raise HTTPException(
            status_code=409,
            detail="document is failed; retry extract or re-ingest the document first",
        )
    if row.status is FeatureStatus.RUNNING:
        raise HTTPException(
            status_code=409,
            detail="feature is currently running; retry once the current attempt finishes",
        )
    if doc.status not in (DocumentStatus.ACTIVE, DocumentStatus.PROCESSING):
        raise HTTPException(
            status_code=409,
            detail=f"document status {doc.status} does not allow feature retry",
        )
    if not features.reset(tenant.tenant_id, document_id, feature):
        raise HTTPException(
            status_code=409,
            detail="feature could not be re-queued in its current state",
        )
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.FEATURE_RETRIED,
        actor=actor_identity(tenant),
        actor_kind="user",
        document_id=document_id,
        description=f"{feature} re-queued by user",
        record_kind="feature",
        record_id=feature,
        details={"feature": feature},
    )
    return {"status": "queued"}


@router.post("/features/{feature}/reprocess-all")
def reprocess_all_documents_feature(
    feature: str, request: Request, tenant: Tenant, repo: Repo, features: Features, audit: Audit
) -> dict[str, str | int]:
    """Re-queue one catalog feature for every document in the tenant's corpus.

    Validates that ``feature`` is a known reprocessable name, then calls
    ``features.reset`` for each document id in the tenant.  Only successful
    resets are counted.  A single audit row is written for the bulk action.
    """
    if feature not in _CATALOG_FEATURE_NAMES:
        raise HTTPException(status_code=404, detail="unknown feature")
    with _heavy_action_guard(request, tenant.tenant_id, "reprocess", use_semaphore=False):
        ids, _total, _truncated = repo.list_document_ids(
            tenant.tenant_id, status=(DocumentStatus.ACTIVE, DocumentStatus.PROCESSING)
        )
        count = sum(1 for doc_id in ids if features.reset(tenant.tenant_id, doc_id, feature))
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.FEATURE_RETRIED,
        actor=actor_identity(tenant),
        actor_kind="user",
        description=f"{feature} re-queued for {count} documents",
        record_kind="feature",
        record_id=feature,
        details={"feature": feature, "count": count},
    )
    return {"status": "queued", "count": count}


class GroupReprocessResponse(BaseModel):
    """Response for a successful group reprocess request."""

    status: str
    count: int
    features: list[str]
    blocked: int = 0


@router.post(
    "/features/group/{group}/reprocess-all",
    response_model=GroupReprocessResponse,
)
def reprocess_all_documents_group(
    group: str, request: Request, tenant: Tenant, repo: Repo, features: Features, audit: Audit
) -> GroupReprocessResponse:
    """Re-queue all features in a named group for every document in the tenant's corpus.

    ``group`` must be a known group id (else 404). Every feature in the group's reprocess_set is
    reset for each tenant document; failed upstream prerequisites outside reprocess_set (e.g.
    ``ner``/``entities`` for the knowledge_graph group, #1220) are reset FIRST so dependents are
    genuinely claimable instead of waiting forever on a failed upstream. Healthy ``done`` upstreams
    are left untouched. ``count`` is the number of documents with at least one group feature reset;
    ``blocked`` counts documents whose upstream prerequisites outside the reset set (such as an
    unextracted ``extract`` row) are still not done.
    """
    feature_group = FEATURE_GROUPS_BY_ID.get(group)
    if feature_group is None:
        raise HTTPException(status_code=404, detail="unknown feature group")
    group_features = set(feature_group.reprocess_set)
    outside_prereqs: set[str] = set()
    frontier = list(group_features)
    while frontier:
        current = frontier.pop()
        for feat, prereq in FEATURE_DEPENDENCIES:
            if feat == current and prereq not in outside_prereqs and prereq not in group_features:
                outside_prereqs.add(prereq)
                frontier.append(prereq)
    resettable_upstreams = outside_prereqs - {"extract"}

    with _heavy_action_guard(request, tenant.tenant_id, "reprocess", use_semaphore=False):
        ids, _total, _truncated = repo.list_document_ids(
            tenant.tenant_id, status=(DocumentStatus.ACTIVE, DocumentStatus.PROCESSING)
        )
        count = 0
        blocked = 0
        for doc_id in ids:
            before = {r.feature: r for r in features.list_for_document(tenant.tenant_id, doc_id)}
            reset_ok: dict[str, bool] = {}
            for up in sorted(resettable_upstreams):
                row = before.get(up)
                if row is not None and row.status is FeatureStatus.FAILED:
                    reset_ok[up] = features.reset(tenant.tenant_id, doc_id, up)
            # Reset ALL features in the set for this document (no short-circuit) so the reconciler
            # sees every feature as pending with a fresh attempt budget. Count the document if
            # any group feature reset succeeded.
            results = [
                features.reset(tenant.tenant_id, doc_id, feat)
                for feat in feature_group.reprocess_set
            ]
            for feat, ok in zip(feature_group.reprocess_set, results, strict=True):
                reset_ok[feat] = ok
            if any(results):
                count += 1

            unblocked = all(
                reset_ok.get(req, False)
                or ((r := before.get(req)) is not None and r.status is FeatureStatus.DONE)
                for req in outside_prereqs
            )
            if not unblocked:
                blocked += 1
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.FEATURE_RETRIED,
        actor=actor_identity(tenant),
        actor_kind="user",
        description=f"reprocess group {feature_group.label} ({count} docs)",
        record_kind="feature",
        record_id=group,
        details={
            "group": group,
            "features": list(feature_group.reprocess_set),
            "count": count,
            "blocked": blocked,
        },
    )
    return GroupReprocessResponse(
        status="queued",
        count=count,
        features=list(feature_group.reprocess_set),
        blocked=blocked,
    )


def _document_dir(document: Document, files_root: Path) -> Path | None:
    """The document's on-disk folder, guarded against escaping the tenant files root."""
    if not document.storage_path:
        return None
    base = Path(document.storage_path).resolve()
    root = files_root.resolve()
    return base if (root == base or root in base.parents) else None


def _staged_source_path(document: Document, files_root: Path) -> Path | None:
    """Staged file in this tenant's in.process tree (never outside it), or None."""
    raw = (document.metadata or {}).get("staged_source")
    if not isinstance(raw, str) or not raw.strip():
        return None
    in_process = (files_root.resolve() / document.tenant_id / "in.process").resolve()
    p = Path(raw).resolve()
    return p if in_process in p.parents else None


def _resolve_original_file(document: Document, files_root: Path) -> Path:
    """Resolve a document's original file path on disk (canonical original, staged, or artifact).

    Never loads file bytes into memory - callers can stream-copy from the returned path.
    """
    base = _document_dir(document, files_root)
    if base is not None:
        rel = document.metadata.get("original") or document.original_filename
        source = (base / str(rel)).resolve()
        if (source == base or base in source.parents) and source.is_file():
            return source
    staged = _staged_source_path(document, files_root)
    if staged is not None and staged.is_file():
        return staged
    # Last-ditch fallback (#978): an attempt that died after writing docs.active artifacts may
    # still have original.* there even though storage_path/activation never committed.
    from doktok_core.ingestion.layout import FilesystemLayout

    active_dir = (
        FilesystemLayout(str(files_root), document.tenant_id).active_dir(document.id).resolve()
    )
    tenant_base = (Path(files_root).resolve() / document.tenant_id).resolve()
    if (active_dir == tenant_base or tenant_base in active_dir.parents) and active_dir.is_dir():
        for candidate in sorted(active_dir.glob("original.*")):
            if candidate.is_file():
                return candidate
    raise HTTPException(
        status_code=404,
        detail=(
            "original file not found on server (no stored or staged source); "
            "please re-upload the file"
        ),
    )


def _read_original(document: Document, files_root: Path) -> bytes:
    """Read a document's original bytes (kept for callers that need bytes in memory).

    Rotate/re-ingest endpoints stream from ``_resolve_original_file`` or enforce size bounds before
    reading so multi-MB scans are never duplicated in API-process memory.
    """
    return _resolve_original_file(document, files_root).read_bytes()


def _ensure_staged_reextract(request: Request) -> None:
    if not request.app.state.settings.staged_ingestion:
        raise HTTPException(
            status_code=409,
            detail=(
                "re-ingest/rotate require staged ingestion (staged_ingestion=True) so a worker "
                "extract processor is registered"
            ),
        )


def _ensure_no_running_features(
    features: FeatureRepository, tenant_id: str, document_id: str
) -> None:
    if any(
        row.status is FeatureStatus.RUNNING
        for row in features.list_for_document(tenant_id, document_id)
    ):
        raise HTTPException(
            status_code=409, detail="document processing is in progress; retry shortly"
        )


# Rotate/reprocess OOM guards (#1135): the API container is capped at 768 MB, while rotate_source
# holds PyMuPDF / Pillow decode+encode buffers alongside input and output byte strings. Strict
# per-request bounds + a global concurrency semaphore + a per-tenant token-bucket rate limit keep
# simultaneous rotations from OOM-killing the API process.
_ROTATE_MAX_SOURCE_BYTES = 64 * 1024 * 1024  # 64 MiB compressed source before reading into RAM
_ROTATE_MAX_PDF_PAGES = 2000
_ROTATE_MAX_IMAGE_PIXELS = 16_000_000  # ~64 MB RGBA decode (and bounded rotate buffer copies)
_HEAVY_ACTION_RATE_PER_MINUTE = 20
_HEAVY_ACTION_CONCURRENCY = 2
_STAGE_COPY_CHUNK = 1024 * 1024  # 1 MiB


@contextmanager
def _heavy_action_guard(
    request: Request, tenant_id: str, action: str, *, use_semaphore: bool = True
) -> Iterator[None]:
    limiter: RateLimiter | None = getattr(request.app.state, "heavy_action_limiter", None)
    if limiter is None:
        limiter = RateLimiter(_HEAVY_ACTION_RATE_PER_MINUTE)
        request.app.state.heavy_action_limiter = limiter
    allowed, retry_after = limiter.allow(f"{tenant_id}:{action}")
    if not allowed:
        raise HTTPException(
            status_code=429,
            detail="too many requests; please retry shortly",
            headers={"Retry-After": str(retry_after)},
        )
    if not use_semaphore:
        yield
        return
    sem: threading.BoundedSemaphore | None = getattr(request.app.state, "rotate_semaphore", None)
    if sem is None:
        sem = threading.BoundedSemaphore(_HEAVY_ACTION_CONCURRENCY)
        request.app.state.rotate_semaphore = sem
    if not sem.acquire(blocking=False):
        raise HTTPException(
            status_code=429,
            detail="another rotate/re-ingest is running; please retry shortly",
            headers={"Retry-After": "2"},
        )
    try:
        yield
    finally:
        sem.release()


def _check_rotate_source_bounds(data: bytes, mime: str | None) -> None:
    """Pre-decode page/pixel bounds so rotate_source never allocates oversized raster buffers."""
    if mime == "application/pdf":
        import fitz

        with fitz.open(stream=data, filetype="pdf") as pdf:
            pages = len(pdf)
        if pages > _ROTATE_MAX_PDF_PAGES:
            raise HTTPException(
                status_code=422,
                detail=f"PDF has too many pages to rotate safely (max {_ROTATE_MAX_PDF_PAGES})",
            )
    elif mime and mime.startswith("image/"):
        from PIL import Image

        try:
            with Image.open(io.BytesIO(data)) as image:
                width, height = image.size  # header-only read; pixels are NOT decoded here
        except Image.DecompressionBombError as exc:
            raise HTTPException(
                status_code=422, detail="image dimensions exceed safe limits"
            ) from exc
        if width <= 0 or height <= 0 or width * height > _ROTATE_MAX_IMAGE_PIXELS:
            raise HTTPException(
                status_code=422,
                detail=f"image exceeds maximum rotation size ({_ROTATE_MAX_IMAGE_PIXELS} pixels)",
            )


def _stage_inplace_reextract(
    document: Document,
    data: bytes | Path,
    files_root: Path,
    repo: DocumentRepository,
    features: FeatureRepository,
) -> None:
    """Stage source bytes (or stream-copy a Path) for an IN-PLACE re-extract (#1157).

    A ``Path`` input is copied in bounded chunks with incremental SHA-256 so re-ingest never
    materializes a second multi-MB in-memory copy of the original (#1135). Preserves document.id.
    """
    tenant_id = document.tenant_id
    workdir = files_root / tenant_id / "in.process" / uuid.uuid4().hex
    workdir.mkdir(parents=True, exist_ok=False)
    safe_name = Path(document.original_filename).name or "document"
    target = workdir / safe_name
    tmp = workdir / f".{safe_name}.{uuid.uuid4().hex}.tmp"
    try:
        if isinstance(data, Path):
            digest = hashlib.sha256()
            size_bytes = 0
            with data.open("rb") as src, tmp.open("wb") as out:
                while chunk := src.read(_STAGE_COPY_CHUNK):
                    digest.update(chunk)
                    out.write(chunk)
                    size_bytes += len(chunk)
            sha256 = digest.hexdigest()
        else:
            sha256 = hashlib.sha256(data).hexdigest()
            size_bytes = len(data)
            with tmp.open("wb") as out:
                view = memoryview(data)
                for offset in range(0, size_bytes, _STAGE_COPY_CHUNK):
                    out.write(view[offset : offset + _STAGE_COPY_CHUNK])
        tmp.replace(target)
        prepared = repo.prepare_reextract_with_features(
            tenant_id,
            document.id,
            sha256=sha256,
            detected_mime=document.detected_mime,
            staged_source=str(target.resolve()),
            size_bytes=size_bytes,
            stages=_REEXTRACT_STAGES,
            feature_repo=features,
        )
    except Exception:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    finally:
        tmp.unlink(missing_ok=True)
    if not prepared:
        shutil.rmtree(workdir, ignore_errors=True)
        raise HTTPException(status_code=404, detail="document not found")


_REEXTRACT_STAGES: list[tuple[str, int]] = [
    ("extract", 1),
    *[(spec.name, spec.version) for spec in FEATURE_CATALOG],
]


def queue_document_reextract(
    request: Request,
    tenant: TenantContext,
    document: Document,
    repo: DocumentRepository,
    features: FeatureRepository,
    audit: AuditLogRepository,
    *,
    profile: str = "standard",
    description: str | None = None,
) -> None:
    """Shared document-level in-place re-ingest path for re-ingest, job retry and extract retry."""
    _ensure_staged_reextract(request)
    _ensure_no_running_features(features, tenant.tenant_id, document.id)
    files_root = Path(request.app.state.settings.files_root)
    source_path = _resolve_original_file(document, files_root)
    with _heavy_action_guard(request, tenant.tenant_id, "reingest"):
        _stage_inplace_reextract(document, source_path, files_root, repo, features)
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.DOCUMENT_REINGESTED,
        actor=actor_identity(tenant),
        actor_kind="user",
        document_id=document.id,
        doc_filename=document.original_filename,
        description=description or f"Re-ingested by user ({profile} profile)",
        details={"profile": profile},
    )


@router.post("/{document_id}/reingest")
def reingest_document(
    document_id: str,
    request: Request,
    tenant: Tenant,
    repo: Repo,
    features: Features,
    audit: Audit,
    profile: Annotated[Literal["standard", "enhanced"], Query()] = "standard",
) -> dict[str, str]:
    """Re-ingest (re-extract) a document in place (#1157).

    Preserves ``document.id``, notes, tags, and links, stages the original into ``in.process``
    and resets the feature ledger for ExtractStage."""
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    queue_document_reextract(request, tenant, document, repo, features, audit, profile=profile)
    return {
        "status": "queued",
        "filename": document.original_filename,
        "profile": profile,
        "document_id": document.id,
    }


@router.post("/{document_id}/rotate")
def rotate_document(
    document_id: str,
    request: Request,
    tenant: Tenant,
    repo: Repo,
    features: Features,
    audit: Audit,
    degrees: Annotated[int, Query()] = 90,
) -> dict[str, str]:
    """Rotate clockwise (90/180/270) in place (#1157), keeping ``document.id`` for ExtractStage."""
    from doktok_modalities_files import rotate_source

    if degrees not in (90, 180, 270):
        raise HTTPException(status_code=422, detail="degrees must be 90, 180 or 270")
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    _ensure_no_running_features(features, tenant.tenant_id, document_id)
    _ensure_staged_reextract(request)
    files_root = Path(request.app.state.settings.files_root)
    source_path = _resolve_original_file(document, files_root)
    try:
        source_size = source_path.stat().st_size
    except OSError as exc:
        raise HTTPException(status_code=404, detail="original file not found on server") from exc
    if source_size > _ROTATE_MAX_SOURCE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=(
                f"source is {source_size // (1024 * 1024)} MB; rotating files larger than "
                f"{_ROTATE_MAX_SOURCE_BYTES // (1024 * 1024)} MB is not supported in the API"
            ),
        )
    with _heavy_action_guard(request, tenant.tenant_id, "rotate"):
        data = source_path.read_bytes()  # bounded by _ROTATE_MAX_SOURCE_BYTES above
        try:
            _check_rotate_source_bounds(data, document.detected_mime)
            rotated = rotate_source(data, document.detected_mime, degrees)
        except HTTPException:
            raise
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        del data  # release input bytes before staging the rotated output
        _stage_inplace_reextract(document, rotated, files_root, repo, features)
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.DOCUMENT_ROTATED,
        actor=actor_identity(tenant),
        actor_kind="user",
        document_id=document.id,
        doc_filename=document.original_filename,
        description=f"Rotated {degrees} clockwise and re-ingested",
        details={"degrees": degrees},
    )
    return {
        "status": "queued",
        "filename": document.original_filename,
        "degrees": str(degrees),
        "document_id": document.id,
    }


class TitleUpdate(BaseModel):
    """Rename request (#537): a title, trimmed, bounded."""

    title: str = Field(min_length=1, max_length=200)


@router.patch("/{document_id}/title", response_model=Document)
def rename_document(
    document_id: str, update: TitleUpdate, tenant: Tenant, repo: Repo, audit: Audit
) -> Document:
    """Rename a document (#537): the title is marked ``title_source='manual'`` so the
    doc_metadata feature never overwrites it on reprocessing. Audited (old/new title)."""
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    title = update.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="title must not be empty or whitespace")
    repo.set_title(tenant.tenant_id, document_id, title)
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.DOCUMENT_RENAMED,
        actor=actor_identity(tenant),
        actor_kind="user",
        document_id=document_id,
        description=f"Renamed to '{title}'",
        details={"old_title": document.title or document.original_filename, "new_title": title},
    )
    updated = repo.get(tenant.tenant_id, document_id)
    assert updated is not None  # the row existed a statement ago, same transaction scope
    return updated


@router.delete("/{document_id}/title", response_model=Document)
def reset_document_title(document_id: str, tenant: Tenant, repo: Repo, audit: Audit) -> Document:
    """Hand a renamed title back to the auto path (#537): ``title_source='auto'``; the current
    title stays until the next doc_metadata run re-derives it."""
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    repo.clear_manual_title(tenant.tenant_id, document_id)
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.DOCUMENT_RENAMED,
        actor=actor_identity(tenant),
        actor_kind="user",
        document_id=document_id,
        description="Title reset to automatic",
        details={"old_title": document.title or document.original_filename, "new_title": None},
    )
    updated = repo.get(tenant.tenant_id, document_id)
    assert updated is not None
    return updated


class MetadataUpdate(BaseModel):
    """Edit or reset Location / Document Date (#1095).

    Omitted fields are left untouched; ``"location": null`` explicitly sets a manual None.
    A blank location string is trimmed and stored as a manual None. Combining ``reset_*`` with
    an explicitly supplied value for the same field is rejected with 422.
    """

    location: str | None = Field(default=None, max_length=200)
    document_date: date | None = None
    reset_location: bool = False
    reset_document_date: bool = False


@router.patch("/{document_id}/metadata", response_model=Document)
def update_document_metadata(
    document_id: str, update: MetadataUpdate, tenant: Tenant, repo: Repo, audit: Audit
) -> Document:
    """Set or reset Location and Document Date (#1095).

    Manual values get ``*_source='manual'`` so reprocessing (``set_metadata``) never overwrites
    them. Reset hands the field back to ``'auto'`` and restores the latest extracted ``auto_*``
    value (falling back to the current value when no shadow value is available). Audited.
    """
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")

    fields = update.model_fields_set
    if update.reset_location and "location" in fields:
        raise HTTPException(
            status_code=422, detail="location cannot be combined with reset_location"
        )
    if update.reset_document_date and "document_date" in fields:
        raise HTTPException(
            status_code=422, detail="document_date cannot be combined with reset_document_date"
        )

    new_date = document.document_date
    new_location = document.location
    date_source = document.document_date_source
    location_source = document.location_source
    touched: list[str] = []
    reset: list[str] = []
    changes: dict[str, dict[str, object]] = {}

    if update.reset_document_date or "document_date" in fields:
        touched.append("document_date")
        if update.reset_document_date:
            reset.append("document_date")
            date_source = "auto"
            if document.auto_document_date is not None:
                new_date = document.auto_document_date
        else:
            date_source = "manual"
            new_date = update.document_date
        if new_date != document.document_date or date_source != document.document_date_source:
            changes["document_date"] = {
                "old": document.document_date.isoformat() if document.document_date else None,
                "new": new_date.isoformat() if new_date else None,
            }

    if update.reset_location or "location" in fields:
        touched.append("location")
        if update.reset_location:
            reset.append("location")
            location_source = "auto"
            if document.auto_location is not None:
                new_location = document.auto_location
        else:
            location_source = "manual"
            new_location = (update.location or "").strip() or None
        if new_location != document.location or location_source != document.location_source:
            changes["location"] = {"old": document.location, "new": new_location}

    if not touched:
        return document

    repo.set_metadata_overrides(
        tenant.tenant_id,
        document_id,
        document_date=new_date,
        location=new_location,
        document_date_source=date_source,
        location_source=location_source,
    )
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.DOCUMENT_METADATA_UPDATED,
        actor=actor_identity(tenant),
        actor_kind="user",
        document_id=document_id,
        description=f"Metadata updated: {', '.join(touched)}",
        details={"fields": touched, "changes": changes, "reset": reset},
    )
    updated = repo.get(tenant.tenant_id, document_id)
    assert updated is not None
    return updated


# --- Document notes (#736): immutable, timestamped entries; deletions are audit-logged. ---


class NoteCreate(BaseModel):
    """Add-note request (#736): free text, trimmed, bounded."""

    body: str = Field(min_length=1, max_length=2000)


@router.get("/{document_id}/notes", response_model=list[DocumentNote])
def list_document_notes(
    document_id: str, tenant: Tenant, repo: Repo, notes: Notes
) -> list[DocumentNote]:
    """The document's notes, newest first (#736). Any authenticated reader of the tenant."""
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    return notes.list_for_document(tenant.tenant_id, document_id)


@router.post("/{document_id}/notes", response_model=DocumentNote, status_code=201)
def add_document_note(
    document_id: str,
    payload: NoteCreate,
    request: Request,
    tenant: Tenant,
    repo: Repo,
    notes: Notes,
    audit: Audit,
) -> DocumentNote:
    """Add a note (#736, editor role via the router write guard). The author is the session user
    (the static host token records the console identity); the addition is audited."""
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    body = payload.body.strip()
    if not body:
        raise HTTPException(status_code=422, detail="note body must not be empty or whitespace")
    user = (
        get_tenant_registry(request).get_user(tenant.tenant_id, tenant.user_id)
        if tenant.user_id
        else None
    )
    vec: list[float] | None = None
    try:
        vec = list(get_embedding_provider(request).embed([body])[0])
    except Exception:  # noqa: BLE001 - notes must still save when embeddings are unavailable
        logger.warning(
            "note embedding unavailable; indexing note with FTS/trigram only", exc_info=True
        )
    note = DocumentNote(
        id=uuid.uuid4().hex,
        tenant_id=tenant.tenant_id,
        document_id=document_id,
        author_id=tenant.user_id or tenant.tenant_id,
        author_email=user.email if user else actor_identity(tenant),
        body=body,
        created_at=datetime.now(UTC),
    )
    notes.add_note(note, embedding=vec)
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.DOCUMENT_NOTE_ADDED,
        actor=actor_identity(tenant),
        actor_kind="user",
        document_id=document_id,
        description=f"Note added by {note.author_email}",
        details={"note_id": note.id},
    )
    return note


@router.delete("/{document_id}/notes/{note_id}", status_code=204)
def delete_document_note(
    document_id: str,
    note_id: str,
    request: Request,
    tenant: Tenant,
    notes: Notes,
    audit: Audit,
) -> Response:
    """Delete a note (#736): only its author or an admin. The deletion is audited WITH a body
    snapshot, so the trail outlives the note."""
    note = notes.get_note(tenant.tenant_id, note_id)
    if note is None or note.document_id != document_id:
        raise HTTPException(status_code=404, detail="note not found")
    role = resolve_caller_role(request, tenant)
    if note.author_id != tenant.user_id and role is not Role.ADMIN:
        raise HTTPException(status_code=403, detail="only the author or an admin can delete a note")
    notes.delete_note(tenant.tenant_id, note_id)
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.DOCUMENT_NOTE_DELETED,
        actor=actor_identity(tenant),
        actor_kind="user",
        document_id=document_id,
        description=f"Note by {note.author_email} deleted by {actor_identity(tenant)}",
        details={"note_id": note_id, "note_author": note.author_email, "body": note.body},
    )
    return Response(status_code=204)


# --- Manual vehicle-to-person KG links (#1156): curated OWNS/USES on PERSON -> VEHICLE. ---


class KgLinkCreate(BaseModel):
    person_id: str | None = None
    person_label: str | None = None
    vehicle_id: str | None = None
    plate: str | None = None
    vehicle_label: str | None = None
    vin: str | None = None
    predicate: str = "OWNS"


@router.get("/{document_id}/kg-links", response_model=list[DocumentKgLink])
def list_document_kg_links(
    document_id: str, tenant: Tenant, repo: Repo, kg: Kg
) -> list[DocumentKgLink]:
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    return kg.list_manual_doc_links(tenant.tenant_id, document_id)


@router.post("/{document_id}/kg-links", response_model=DocumentKgLink, status_code=201)
def create_document_kg_link(
    document_id: str,
    payload: KgLinkCreate,
    tenant: Tenant,
    repo: Repo,
    kg: Kg,
    audit: Audit,
) -> DocumentKgLink:
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")

    pred = (payload.predicate or "").strip().upper()
    if pred not in MANUAL_DOC_PREDICATES:
        raise HTTPException(status_code=400, detail="predicate must be OWNS or USES")

    plate = (payload.plate or "").strip()
    if plate and not (2 <= len(plate) <= 20):
        raise HTTPException(status_code=400, detail="plate must be 2-20 characters")
    vin = (payload.vin or "").strip()
    if len(vin) > 32:
        raise HTTPException(status_code=400, detail="vin must be at most 32 characters")
    vehicle_label = (payload.vehicle_label or "").strip() or None
    person_label = (payload.person_label or "").strip() or None

    person_id = (payload.person_id or "").strip() or None
    if person_id is not None:
        pnode = kg.get_entity(tenant.tenant_id, person_id)
        if pnode is None:
            raise HTTPException(status_code=404, detail="person entity not found")
        if pnode.entity_type is not EntityType.PERSON:
            raise HTTPException(status_code=400, detail="person_id must reference a PERSON entity")
        person_id = pnode.id
    elif not person_label:
        raise HTTPException(status_code=400, detail="either person_id or person_label is required")

    vehicle_id = (payload.vehicle_id or "").strip() or None
    if vehicle_id is not None:
        vnode = kg.get_entity(tenant.tenant_id, vehicle_id)
        if vnode is None:
            raise HTTPException(status_code=404, detail="vehicle entity not found")
        if vnode.entity_type is not EntityType.VEHICLE:
            raise HTTPException(
                status_code=400, detail="vehicle_id must reference a VEHICLE entity"
            )
        vehicle_id = vnode.id
    elif not plate:
        raise HTTPException(status_code=400, detail="plate is required when vehicle_id is omitted")

    try:
        link = kg.create_manual_doc_link(
            tenant.tenant_id,
            document_id,
            person_id=person_id,
            person_label=person_label if person_id is None else None,
            vehicle_id=vehicle_id,
            plate=plate or None,
            vehicle_label=vehicle_label,
            vin=vin or None,
            predicate=pred,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.ENTITY_KG_LINK_ADDED,
        actor=actor_identity(tenant),
        actor_kind="user",
        record_kind="entity",
        record_id=link.id,
        document_id=document_id,
        doc_filename=document.original_filename,
        description=f"Manual link: {link.person_label} {link.predicate_label} {link.vehicle_label}",
        details={
            "link_id": link.id,
            "person_id": link.person_id,
            "vehicle_id": link.vehicle_id,
            "predicate": link.predicate,
        },
    )
    return link


@router.delete("/{document_id}/kg-links/{link_id}", status_code=204)
def delete_document_kg_link(
    document_id: str,
    link_id: str,
    tenant: Tenant,
    repo: Repo,
    kg: Kg,
    audit: Audit,
) -> Response:
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    if not kg.delete_manual_doc_link(tenant.tenant_id, document_id, link_id):
        raise HTTPException(status_code=404, detail="manual kg link not found")
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.ENTITY_KG_LINK_REMOVED,
        actor=actor_identity(tenant),
        actor_kind="user",
        record_kind="entity",
        record_id=link_id,
        document_id=document_id,
        doc_filename=document.original_filename,
        description=f"Manual KG link removed ({link_id})",
        details={"link_id": link_id},
    )
    return Response(status_code=204)


# --- Document tag assignment (#546): single idempotent assign/unassign + bounded bulk. ---


@router.get("/{document_id}/tags", response_model=list[Tag])
def list_document_tags(
    document_id: str, tenant: Tenant, repo: Repo, tag_repo: TagRepo
) -> list[Tag]:
    """The document's tags (#546). Any authenticated reader of the tenant."""
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    return tag_repo.list_for_document(tenant.tenant_id, document_id)


@router.put("/{document_id}/tags/{tag_id}", status_code=204)
def assign_document_tag(
    document_id: str, tag_id: str, tenant: Tenant, repo: Repo, tag_repo: TagRepo, audit: Audit
) -> Response:
    """Assign a tag to a document (#546, editor via the router write guard). Idempotent; audited
    per document."""
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    tag = tag_repo.get_tag(tenant.tenant_id, tag_id)
    if tag is None or tag.status != "active":
        raise HTTPException(status_code=404, detail="tag not found")
    already = any(t.id == tag_id for t in tag_repo.list_for_document(tenant.tenant_id, document_id))
    if already:
        return Response(status_code=204)  # idempotent no-op: no audit row for a non-change
    tag_repo.link(tenant.tenant_id, document_id, tag_id)
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.DOCUMENT_TAGGED,
        actor=actor_identity(tenant),
        actor_kind="user",
        document_id=document_id,
        description=f"Tagged with '{tag.name}'",
        details={"tag_id": tag_id, "tag_name": tag.name},
    )
    return Response(status_code=204)


@router.delete("/{document_id}/tags/{tag_id}", status_code=204)
def unassign_document_tag(
    document_id: str, tag_id: str, tenant: Tenant, repo: Repo, tag_repo: TagRepo, audit: Audit
) -> Response:
    """Remove a tag from a document (#546). Idempotent; audited per document."""
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="document not found")
    tag = tag_repo.get_tag(tenant.tenant_id, tag_id)
    if tag is None:
        raise HTTPException(status_code=404, detail="tag not found")
    already = any(t.id == tag_id for t in tag_repo.list_for_document(tenant.tenant_id, document_id))
    if not already:
        return Response(status_code=204)  # idempotent no-op: nothing to remove
    tag_repo.unlink(tenant.tenant_id, document_id, tag_id)
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.DOCUMENT_UNTAGGED,
        actor=actor_identity(tenant),
        actor_kind="user",
        document_id=document_id,
        description=f"Tag '{tag.name}' removed",
        details={"tag_id": tag_id, "tag_name": tag.name},
    )
    return Response(status_code=204)


class BulkTagUpdate(BaseModel):
    """Bulk assign/unassign (#546): add and remove tag sets over a bounded document-id set."""

    document_ids: list[str] = Field(min_length=1, max_length=500)
    add: list[str] = Field(default_factory=list)
    remove: list[str] = Field(default_factory=list)


@router.post("/tags:bulk")
def bulk_update_document_tags(
    payload: BulkTagUpdate, tenant: Tenant, repo: Repo, tag_repo: TagRepo, audit: Audit
) -> dict[str, int]:
    """Assign/unassign tags across up to 500 documents (#546): set semantics (add is idempotent,
    remove of an unlinked tag is a no-op), ONE summary audit row per direction."""
    for tag_id in {*payload.add, *payload.remove}:
        if tag_repo.get_tag(tenant.tenant_id, tag_id) is None:
            raise HTTPException(status_code=404, detail=f"tag not found: {tag_id}")
    docs = repo.get_many(tenant.tenant_id, payload.document_ids)
    by_id = {d.id for d in docs}
    # Unknown ids are skipped silently (the set may be a stale UI snapshot); the rest is updated.
    for document_id in payload.document_ids:
        if document_id not in by_id:
            continue
        for tag_id in payload.add:
            tag_repo.link(tenant.tenant_id, document_id, tag_id)
        for tag_id in payload.remove:
            tag_repo.unlink(tenant.tenant_id, document_id, tag_id)
    if payload.add:
        record_activity(
            audit,
            tenant.tenant_id,
            AuditEventType.DOCUMENT_TAGGED,
            actor=actor_identity(tenant),
            actor_kind="user",
            description=f"Tagged {len(by_id)} document(s) with {len(payload.add)} tag(s)",
            details={
                "document_ids": sorted(by_id),
                "tag_ids": payload.add,
                "document_count": len(by_id),
            },
        )
    if payload.remove:
        record_activity(
            audit,
            tenant.tenant_id,
            AuditEventType.DOCUMENT_UNTAGGED,
            actor=actor_identity(tenant),
            actor_kind="user",
            description=f"Removed {len(payload.remove)} tag(s) from {len(by_id)} document(s)",
            details={
                "document_ids": sorted(by_id),
                "tag_ids": payload.remove,
                "document_count": len(by_id),
            },
        )
    return {"updated": len(by_id)}


@router.delete("/{document_id}")
def delete_document(
    document_id: str,
    request: Request,
    tenant: Tenant,
    repo: Repo,
    jobs: Jobs,
    audit: Audit,
    kg: Kg,
) -> dict[str, str]:
    """Delete a document, its files, and all its derived rows (chunks/entities/features/links/
    records via FK cascade)."""
    document = repo.get(tenant.tenant_id, document_id)
    if document is None:
        # Idempotent: a retried DELETE of an already-removed document is a success, not a 404.
        return {"status": "deleted"}

    base = _document_dir(document, Path(request.app.state.settings.files_root))
    jobs.delete_for_document(tenant.tenant_id, document_id)
    repo.delete(tenant.tenant_id, document_id)  # FK-cascades derived rows
    # The cascade removes the document's kg_entity_mentions, but a canonical KG node is the FK
    # parent of that link, so a node whose mentions all came from this document is left orphaned.
    # Purge the KG footprint: prune orphaned nodes (edges cascade) + clear its edge provenance.
    kg.purge_document(tenant.tenant_id, document_id)
    # Record after the delete (so it only logs actual removals) with the identity passed explicitly:
    # the document row is gone, so the activity row carries the snapshot and survives on its own.
    record_activity(
        audit,
        tenant.tenant_id,
        AuditEventType.DOCUMENT_DELETED,
        actor=actor_identity(tenant),
        actor_kind="user",
        document_id=document_id,
        description="Deleted by user",
        doc_filename=document.original_filename,
        doc_title=document.title,
    )
    # Remove files last: with DB rows already gone, a failed rmtree leaves only orphan files (which
    # a retry clears), never a dangling DB row pointing at missing files.
    if base is not None:
        shutil.rmtree(base, ignore_errors=True)
    return {"status": "deleted"}


def _resolve_file(document: Document, variant: str) -> tuple[Path, str]:
    """Resolve a document's on-disk file + media type for the variant (with a traversal guard).

    ``variant="normalized"`` serves the canonical searchable PDF and falls back to the original
    bytes only when that artifact is absent, rather than 404ing (#1160).
    """
    base = Path(document.storage_path or "")
    base_resolved = base.resolve()

    def _safe_existing(rel: str) -> Path | None:
        path = (base / str(rel)).resolve()
        if path != base_resolved and base_resolved not in path.parents:
            raise HTTPException(status_code=404, detail="file not found")
        return path if path.is_file() else None

    orig_rel = str(document.metadata.get("original") or document.original_filename)
    if variant == "normalized":
        norm_rel = document.metadata.get("system_document")
        if norm_rel:
            norm_path = _safe_existing(str(norm_rel))
            if norm_path is not None:
                media_type = (
                    "application/pdf"
                    if norm_path.suffix.lower() == ".pdf"
                    else (document.detected_mime or "")
                )
                return norm_path, media_type or "application/octet-stream"

    orig_path = _safe_existing(orig_rel)
    if orig_path is None:
        raise HTTPException(status_code=404, detail="file not found")
    orig_media = (
        "application/pdf" if orig_path.suffix.lower() == ".pdf" else (document.detected_mime or "")
    )
    return orig_path, orig_media or "application/octet-stream"


_UNSAFE_INLINE_MIMES = frozenset(
    {
        "text/html",
        "application/xhtml+xml",
        "image/svg+xml",
        "text/javascript",
        "application/javascript",
        "application/x-javascript",
        "application/xml",
        "text/xml",
    }
)
_UNSAFE_INLINE_SUFFIXES = frozenset({".html", ".htm", ".svg", ".js", ".mjs", ".xhtml"})


@router.get("/{document_id}/file")
def get_document_file(
    document_id: str,
    tenant: Tenant,
    repo: Repo,
    audit: Audit,
    variant: Annotated[Literal["original", "normalized"], Query()] = "original",
    disposition: Annotated[Literal["inline", "attachment"], Query()] = "inline",
) -> FileResponse:
    """Serve the raw document bytes (for in-browser preview / open-in-new-tab / download).

    Untrusted active content (HTML/SVG/JS or quarantined docs) is NEVER rendered inline on the UI
    origin: forced to attachment + application/octet-stream with CSP sandbox and nosniff (#1135).
    """
    requested_attachment = disposition == "attachment"
    document = repo.get(tenant.tenant_id, document_id)
    if document is None or not document.storage_path:
        raise HTTPException(status_code=404, detail="document not found")
    path, media_type = _resolve_file(document, variant)
    download_name = document.original_filename
    if path.suffix.lower() == ".pdf" and not download_name.lower().endswith(".pdf"):
        download_name = f"{Path(download_name).stem}.pdf"
    base_mime = (media_type or "").split(";", 1)[0].strip().lower()
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=300"}
    if (
        document.status is DocumentStatus.QUARANTINED
        or base_mime in _UNSAFE_INLINE_MIMES
        or path.suffix.lower() in _UNSAFE_INLINE_SUFFIXES
    ):
        media_type = "application/octet-stream"
        disposition = "attachment"
        headers["Content-Security-Policy"] = "sandbox"
    if requested_attachment:
        bucket = int(datetime.now(UTC).timestamp()) // _VIEW_DEDUP_SECONDS
        record_activity(
            audit,
            tenant.tenant_id,
            AuditEventType.DOCUMENT_DOWNLOADED,
            actor=actor_identity(tenant),
            actor_kind="user",
            document_id=document_id,
            details={"filename": document.original_filename, "variant": variant},
            event_id=f"dl-{tenant.tenant_id}-{document_id}-{bucket}",
        )
    return FileResponse(
        path,
        media_type=media_type,
        filename=download_name,
        content_disposition_type=disposition,
        headers=headers,
    )


@router.get("/{document_id}/page/{page_number}/thumbnail")
def get_page_thumbnail(
    document_id: str,
    page_number: int,
    tenant: Tenant,
    repo: Repo,
) -> FileResponse:
    """Serve the small per-page thumbnail (WebP, ~320px) produced at ingestion (#793).

    Returns 404 until the ``thumbnail`` feature (v2) has produced page thumbnails for this
    document - the UI falls back to the on-demand full-size page render or a placeholder.
    """
    if page_number < 1 or page_number > PAGE_THUMBNAILS_MAX:
        raise HTTPException(status_code=404, detail="page thumbnail not available")
    document = repo.get(tenant.tenant_id, document_id)
    if document is None or not document.storage_path:
        raise HTTPException(status_code=404, detail="document not found")
    base = Path(document.storage_path)
    path = (base / page_thumbnail_rel(page_number)).resolve()
    if base.resolve() not in path.parents or not path.is_file():
        raise HTTPException(status_code=404, detail="page thumbnail not available")
    return FileResponse(
        path,
        media_type="image/webp",
        headers={
            "X-Content-Type-Options": "nosniff",
            # Bytes are fixed for a document version; allow a day of private caching.
            "Cache-Control": "private, max-age=86400",
        },
    )


@router.get("/{document_id}/thumbnail")
def get_document_thumbnail(
    document_id: str,
    tenant: Tenant,
    repo: Repo,
) -> FileResponse:
    """Serve the document's first-page preview (WebP) for the card and grid/list views.

    Returns 404 until the ``thumbnail`` feature has produced it (or for documents that cannot be
    rendered), so the UI falls back to a placeholder.
    """
    document = repo.get(tenant.tenant_id, document_id)
    if document is None or not document.storage_path:
        raise HTTPException(status_code=404, detail="document not found")
    base = Path(document.storage_path)
    path = (base / THUMBNAIL_REL).resolve()
    if base.resolve() not in path.parents or not path.is_file():
        raise HTTPException(status_code=404, detail="thumbnail not available")
    return FileResponse(
        path,
        media_type="image/webp",
        headers={
            "X-Content-Type-Options": "nosniff",
            # Bytes are fixed for a document version; allow a day of private caching.
            "Cache-Control": "private, max-age=86400",
        },
    )
