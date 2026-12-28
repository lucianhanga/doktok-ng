"""In-memory document repository for tests and local/dev runs (tenant-scoped, ADR-0007)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from functools import cmp_to_key
from typing import Any

from doktok_contracts.errors import DuplicateActiveDocumentError
from doktok_contracts.ports import FeatureRepository
from doktok_contracts.schemas import (
    Document,
    DocumentEnumeration,
    DocumentNote,
    DocumentSort,
    DocumentStatus,
    EntityType,
    EnumerationItem,
    ListAnchor,
    SortDir,
    TokenMatch,
)

from doktok_core.features.inmemory import InMemoryFeatureRepository

# A sort value can be a datetime (acquired), date (created), int (entities/chunks), string, or None.
type _SortVal = datetime | date | int | str | None


def _cmp_scalar(x: Any, y: Any) -> int:
    """Three-way compare two same-typed, non-null sort values (always same type per sort key)."""
    return int((x > y) - (x < y))


class InMemoryDocumentRepository:
    def __init__(self, feature_repo: FeatureRepository | None = None) -> None:
        self._docs: dict[str, Document] = {}
        self.feature_repo = feature_repo
        # Test seams for the join-based filters the real repo derives in SQL: ids of documents with
        # a non-done feature, the active category names per document, and the (entity_type, value)
        # tokens per document (for token filtering).
        self.attention_ids: set[str] = set()
        self.categories_by_doc: dict[str, set[str]] = {}
        self.tokens_by_doc: dict[str, set[tuple[str, str]]] = {}
        # Test seam for the tag filter (#546): tag ids per document (mirrors document_tags).
        self.tag_links: dict[str, set[str]] = {}
        # Seams for the new count sort keys (entity/chunk counts per document id).
        self.entity_counts_by_doc: dict[str, int] = {}
        self.chunk_counts_by_doc: dict[str, int] = {}

    def add(self, document: Document) -> None:
        if document.id in self._docs:
            raise ValueError(f"document {document.id} already exists")
        if document.status is DocumentStatus.ACTIVE and self.find_active_by_sha256(
            document.tenant_id, document.sha256
        ):
            raise DuplicateActiveDocumentError(
                f"active document with sha {document.sha256[:8]} already exists"
            )
        self._docs[document.id] = document.model_copy(deep=True)

    def find_active_by_sha256(self, tenant_id: str, sha256: str) -> str | None:
        for d in self._docs.values():
            if (
                d.tenant_id == tenant_id
                and d.sha256 == sha256
                and d.status is DocumentStatus.ACTIVE
            ):
                return d.id
        return None

    def find_unfinished_by_sha256(self, tenant_id: str, sha256: str) -> str | None:
        for d in self._docs.values():
            if (
                d.tenant_id == tenant_id
                and d.sha256 == sha256
                and d.status in (DocumentStatus.ACTIVE, DocumentStatus.PROCESSING)
            ):
                return d.id
        return None

    def find_processing_by_staged_source(self, tenant_id: str, staged_source: str) -> str | None:
        for d in self._docs.values():
            if (
                d.tenant_id == tenant_id
                and d.status is DocumentStatus.PROCESSING
                and d.metadata.get("staged_source") == staged_source
            ):
                return d.id
        return None

    def get(self, tenant_id: str, document_id: str) -> Document | None:
        doc = self._docs.get(document_id)
        if doc is None or doc.tenant_id != tenant_id:
            return None
        return doc.model_copy(deep=True)

    def get_many(self, tenant_id: str, document_ids: list[str]) -> list[Document]:
        result: list[Document] = []
        for i in document_ids:
            doc = self._docs.get(i)
            if doc is not None and doc.tenant_id == tenant_id:
                result.append(doc.model_copy(deep=True))
        return result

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
        doc = self._docs.get(document_id)
        if doc is None or doc.tenant_id != tenant_id:
            return
        # Manual fields (#537 title, #1095 date/location) are never overwritten by the auto path;
        # the auto_* shadows always track the latest extraction.
        if title is not None and doc.title_source != "manual":
            doc.title = title
        if doc.document_date_source != "manual":
            doc.document_date = document_date
        if doc.location_source != "manual":
            doc.location = location
        doc.auto_document_date = document_date
        doc.auto_location = location
        doc.summary = summary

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
        doc = self._docs.get(document_id)
        if doc is None or doc.tenant_id != tenant_id:
            return None
        if reset_date:
            doc.document_date = (
                doc.auto_document_date if doc.auto_document_date is not None else doc.document_date
            )
            doc.document_date_source = "auto"
        elif update_date:
            doc.document_date = document_date
            doc.document_date_source = document_date_source
        if reset_location:
            doc.location = doc.auto_location if doc.auto_location is not None else doc.location
            doc.location_source = "auto"
        elif update_location:
            doc.location = location
            doc.location_source = location_source
        return doc.model_copy(deep=True)

    def set_title(self, tenant_id: str, document_id: str, title: str) -> None:
        doc = self._docs.get(document_id)
        if doc is not None and doc.tenant_id == tenant_id:
            doc.title = title
            doc.title_source = "manual"

    def clear_manual_title(self, tenant_id: str, document_id: str) -> None:
        doc = self._docs.get(document_id)
        if doc is not None and doc.tenant_id == tenant_id:
            doc.title_source = "auto"

    def set_unidentifiable(self, tenant_id: str, document_id: str, *, value: bool | None) -> None:
        doc = self._docs.get(document_id)
        if doc is not None and doc.tenant_id == tenant_id:
            doc.unidentifiable = value

    def activate(
        self,
        tenant_id: str,
        document_id: str,
        *,
        storage_path: str,
        metadata: dict[str, object],
    ) -> bool:
        doc = self._docs.get(document_id)
        if doc is None or doc.tenant_id != tenant_id or doc.status is not DocumentStatus.PROCESSING:
            return False
        if self.find_active_by_sha256(tenant_id, doc.sha256):
            raise DuplicateActiveDocumentError(
                f"active document with sha {doc.sha256[:8]} already exists"
            )
        now = datetime.now(UTC)
        doc.status = DocumentStatus.ACTIVE
        doc.storage_path = storage_path
        doc.metadata = dict(metadata)
        doc.activated_at = now
        doc.ingested_at = now
        return True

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
        doc = self._docs.get(document_id)
        if doc is None or doc.tenant_id != tenant_id:
            return False
        self._apply_reextract_fields(doc, sha256, detected_mime, staged_source, size_bytes)
        return True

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
        doc = self._docs.get(document_id)
        if doc is None or doc.tenant_id != tenant_id:
            return False
        self._apply_reextract_fields(doc, sha256, detected_mime, staged_source, size_bytes)
        ledger = feature_repo or self.feature_repo
        if isinstance(ledger, InMemoryFeatureRepository):
            ledger.reset_all_for_document(tenant_id, document_id, stages)
        elif ledger is not None:
            ledger.seed_for_document(tenant_id, document_id, list(stages))
            for row in ledger.list_for_document(tenant_id, document_id):
                ledger.reset(tenant_id, document_id, row.feature)
        return True

    def _apply_reextract_fields(
        self,
        doc: Document,
        sha256: str,
        detected_mime: str | None,
        staged_source: str,
        size_bytes: int,
    ) -> None:
        metadata = {
            k: v
            for k, v in doc.metadata.items()
            if k not in ("error_code", "error_message", "inplace_reextract", "staged_source")
        }
        metadata.update(
            {
                "staged_source": staged_source,
                "size_bytes": size_bytes,
                "inplace_reextract": True,
            }
        )
        doc.status = DocumentStatus.PROCESSING
        doc.sha256 = sha256
        if detected_mime is not None:
            doc.detected_mime = detected_mime
        doc.metadata = metadata

    def fail(
        self,
        tenant_id: str,
        document_id: str,
        *,
        error_code: str,
        error_message: str,
    ) -> bool:
        doc = self._docs.get(document_id)
        if doc is None or doc.tenant_id != tenant_id or doc.status is not DocumentStatus.PROCESSING:
            return False
        doc.status = DocumentStatus.FAILED
        doc.metadata = {**doc.metadata, "error_code": error_code, "error_message": error_message}
        ledger = self.feature_repo
        if ledger is not None and hasattr(ledger, "fail_open_rows_for_document"):
            ledger.fail_open_rows_for_document(
                tenant_id,
                document_id,
                f"document failed ({error_code}): {error_message}"[:2000],
            )
        return True

    def list_processing(self, tenant_id: str, *, older_than: datetime) -> list[Document]:
        return [
            d.model_copy(deep=True)
            for d in self._docs.values()
            if d.tenant_id == tenant_id
            and d.status is DocumentStatus.PROCESSING
            and d.created_at < older_than
        ]

    def _sort_value(self, d: Document, sort: DocumentSort) -> _SortVal:
        if sort is DocumentSort.ACQUIRED:
            return d.created_at
        if sort is DocumentSort.CREATED:
            return d.document_date
        if sort is DocumentSort.TITLE:
            return d.title.lower() if d.title else None
        if sort is DocumentSort.STATUS:
            return d.status.value
        if sort is DocumentSort.ENTITIES:
            return self.entity_counts_by_doc.get(d.id, 0)
        if sort is DocumentSort.CHUNKS:
            return self.chunk_counts_by_doc.get(d.id, 0)
        cats = self.categories_by_doc.get(d.id, set())
        return min(cats) if cats else None  # CATEGORY: alphabetically-first active category

    def _matches_tokens(
        self,
        d: Document,
        tokens: tuple[str, ...],
        token_type: EntityType | None,
        token_match: TokenMatch,
    ) -> bool:
        if not tokens:
            return True
        pairs = self.tokens_by_doc.get(d.id, set())
        values = {v for (t, v) in pairs if token_type is None or t == token_type.value}
        requested = set(tokens)
        if token_match is TokenMatch.ALL:
            return requested <= values
        return bool(requested & values)

    def _matches_tags(self, d: Document, tag_ids: tuple[str, ...], tag_match: TokenMatch) -> bool:
        if not tag_ids:
            return True
        linked = self.tag_links.get(d.id, set())
        requested = set(tag_ids)
        if tag_match is TokenMatch.ALL:
            return requested <= linked
        return bool(requested & linked)

    def _matches_query(self, d: Document, q: str | None) -> bool:
        terms = q.lower().split() if q else []
        values = [d.title or "", d.original_filename]
        values.extend(value for _, value in self.tokens_by_doc.get(d.id, set()))
        return all(any(term in value.lower() for value in values) for term in terms)

    def _filtered(
        self,
        tenant_id: str,
        *,
        q: str | None,
        status: DocumentStatus | tuple[DocumentStatus, ...] | None,
        category: str | tuple[str, ...] | None,
        needs_attention: bool,
        unidentifiable: bool | None,
        title: str | None,
        tokens: tuple[str, ...],
        token_type: EntityType | None,
        token_match: TokenMatch,
        tag_ids: tuple[str, ...],
        tag_match: TokenMatch,
    ) -> list[Document]:
        statuses = {status} if isinstance(status, DocumentStatus) else set(status or ())
        categories = {category} if isinstance(category, str) else set(category or ())
        title_clean = title.strip().lower() if title and title.strip() else None
        return [
            d
            for d in self._docs.values()
            if d.tenant_id == tenant_id
            and (not statuses or d.status in statuses)
            and (not needs_attention or d.id in self.attention_ids)
            and (not categories or categories & self.categories_by_doc.get(d.id, set()))
            and (title_clean is None or (d.title is not None and title_clean in d.title.lower()))
            # True = only flagged; False = exclude flagged (NULL 'unassessed' stays shown) - matches
            # the Postgres `IS NOT TRUE` semantics.
            and (
                unidentifiable is None
                or (d.unidentifiable is True if unidentifiable else d.unidentifiable is not True)
            )
            and self._matches_query(d, q)
            and self._matches_tokens(d, tokens, token_type, token_match)
            and self._matches_tags(d, tag_ids, tag_match)
        ]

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
        docs = self._filtered(
            tenant_id,
            q=q,
            status=status,
            category=category,
            needs_attention=needs_attention,
            unidentifiable=unidentifiable,
            title=title,
            tokens=tokens,
            token_type=token_type,
            token_match=token_match,
            tag_ids=tag_ids,
            tag_match=tag_match,
        )

        def cmp(a: tuple[_SortVal, str], b: tuple[_SortVal, str]) -> int:
            av, ai = a
            bv, bi = b
            if av is None and bv is None:
                base = _cmp_scalar(ai, bi)
            elif av is None:
                return 1  # nulls always sort last, regardless of direction
            elif bv is None:
                return -1
            else:
                base = _cmp_scalar(av, bv) or _cmp_scalar(ai, bi)
            return -base if direction is SortDir.DESC else base

        docs.sort(
            key=cmp_to_key(
                lambda x, y: cmp(
                    (self._sort_value(x, sort), x.id), (self._sort_value(y, sort), y.id)
                )
            )
        )
        total = len(docs)
        if cursor is not None:
            anchor = (cursor.value, cursor.doc_id)
            docs = [d for d in docs if cmp((self._sort_value(d, sort), d.id), anchor) > 0]
        page = docs[:limit]
        next_anchor = (
            ListAnchor(
                sort=sort,
                direction=direction,
                value=self._sort_value(page[-1], sort),
                doc_id=page[-1].id,
            )
            if len(docs) > limit and page
            else None
        )
        return [d.model_copy(deep=True) for d in page], total, next_anchor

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
        ids = sorted(
            d.id
            for d in self._filtered(
                tenant_id,
                q=q,
                status=status,
                category=category,
                needs_attention=needs_attention,
                unidentifiable=unidentifiable,
                title=title,
                tokens=tokens,
                token_type=token_type,
                token_match=token_match,
                tag_ids=tag_ids,
                tag_match=tag_match,
            )
        )
        return ids[:cap], len(ids), len(ids) > cap

    def delete(self, tenant_id: str, document_id: str) -> None:
        doc = self._docs.get(document_id)
        if doc is not None and doc.tenant_id == tenant_id:
            del self._docs[document_id]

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
        import re as _re
        from datetime import date as _date

        owner_ids = set(owner_doc_ids)
        matched: list[Document] = []
        for d in self._docs.values():
            if d.tenant_id != tenant_id or d.status is not DocumentStatus.ACTIVE:
                continue
            title = d.title or ""
            if title_regexes and not any(
                _re.search(rx, title, _re.IGNORECASE) for rx in title_regexes
            ):
                continue
            if any(_re.search(rx, title, _re.IGNORECASE) for rx in exclude_regexes):
                continue
            if (
                (owner_regexes or owner_ids)
                and d.id not in owner_ids
                and not any(_re.search(rx, title, _re.IGNORECASE) for rx in owner_regexes)
            ):
                continue
            matched.append(d)
        matched.sort(
            key=lambda d: (
                d.document_date is None,
                d.document_date or _date.min,
                (d.title or d.original_filename).lower(),
            )
        )
        items = [
            EnumerationItem(
                document_id=d.id,
                title=d.title,
                original_filename=d.original_filename,
                document_date=d.document_date,
                owner_names=sorted(
                    val
                    for et, val in self.tokens_by_doc.get(d.id, set())
                    if str(et).upper() in ("PERSON", "EntityType.PERSON") and val
                ),
            )
            for d in matched[:max_items]
        ]
        # Body-FTS related count is exercised by Postgres integration tests (no chunk store here).
        return DocumentEnumeration(strict_total=len(matched), related_only_total=0, items=items)


class InMemoryDocumentNoteRepository:
    """In-memory document notes store (#736, mirrors the Postgres contract)."""

    def __init__(self) -> None:
        self._notes: dict[str, DocumentNote] = {}
        self._note_embeddings: dict[str, list[float] | None] = {}

    def add_note(self, note: DocumentNote, *, embedding: Sequence[float] | None = None) -> None:
        self._notes[note.id] = note.model_copy(deep=True)
        self._note_embeddings[note.id] = list(embedding) if embedding is not None else None

    def list_for_document(
        self, tenant_id: str, document_id: str, *, limit: int = 100
    ) -> list[DocumentNote]:
        rows = [
            n.model_copy(deep=True)
            for n in self._notes.values()
            if n.tenant_id == tenant_id and n.document_id == document_id
        ]
        rows.sort(key=lambda n: (n.created_at, n.id), reverse=True)
        return rows[:limit]

    def get_note(self, tenant_id: str, note_id: str) -> DocumentNote | None:
        note = self._notes.get(note_id)
        if note is None or note.tenant_id != tenant_id:
            return None
        return note.model_copy(deep=True)

    def delete_note(self, tenant_id: str, note_id: str) -> None:
        note = self._notes.get(note_id)
        if note is not None and note.tenant_id == tenant_id:
            del self._notes[note_id]
