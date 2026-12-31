"""Ingestion pipeline orchestration (M1 + M2).

Coordinates the full lifecycle of a dropped file using ports only (ADR-0001, ADR-0004, ADR-0007):

    move to in.process/{job_id}/source -> hash -> detect MIME -> dedup -> security decision
      -> extract -> write canonical artifacts -> create active document

Outcomes:
- born-digital text/markdown/PDF -> ``active`` document under docs.active/{document_id}/
- needs OCR (images, scanned PDF) -> job ``failed`` (``needs_ocr``), pending M3
- duplicate (same sha256, per tenant) -> job ``failed`` (``duplicate_hash``)
- disallowed/too large -> job ``failed`` (``unsupported_type`` / ``too_large``)
- dangerous type -> job ``quarantined``

Jobs are tagged with the tenant from ``IngestionServices`` (ADR-0007).
"""

from __future__ import annotations

import logging
import os
import shutil
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from doktok_contracts.errors import DuplicateActiveDocumentError, RenderLimitExceededError
from doktok_contracts.ports import (
    AuditLogRepository,
    ChatModelProvider,
    Chunker,
    ChunkRepository,
    DocumentNormalizer,
    DocumentRepository,
    EmbeddingProvider,
    EntityExtractor,
    EntityRepository,
    FeatureRepository,
    FileStorage,
    HashService,
    IngestionJobRepository,
    LexicalTermExtractor,
    MimeDetector,
    OcrExtractor,
    PdfClassifier,
    PdfRenderer,
    PdfTextExtractor,
    QuarantineService,
    SearchablePdfBuilder,
    SecurityPolicy,
    TextExtractor,
)
from doktok_contracts.schemas import (
    AuditEventType,
    Document,
    DocumentChunk,
    DocumentEntity,
    DocumentStatus,
    EntityType,
    FeatureStatus,
    IngestionJob,
    JobStatus,
    SecurityDecision,
)

from doktok_core.audit.logger import record_activity
from doktok_core.documents.artifacts import write_document_artifacts
from doktok_core.entities.language import detect_language, pg_config_for
from doktok_core.entities.lexical import meaningful_terms
from doktok_core.extraction.service import (
    ExtractionResult,
    NeedsOcrError,
    TooManyPagesError,
    extract_document,
)
from doktok_core.features.processors import ChunkEmbedFeature, EntitiesFeature
from doktok_core.ingestion.layout import FilesystemLayout

logger = logging.getLogger("doktok.ingestion")

DETECTOR_NAME = "libmagic"

# A file whose job keeps dying mid-pipeline is presumed to crash the worker (e.g. OOM during
# rasterization, audit v2 D-01). Re-queue at most this many times, then quarantine instead.
MAX_STALE_RECOVERIES = 2

# .upload-*.part files younger than this may still belong to an in-flight multipart write.
PART_RETENTION_SECONDS = 3600.0

_ACTIVATION_SUMMARY = {
    "text": "Parsed plain text",
    "markdown": "Parsed Markdown",
    "pdf_text": "Extracted embedded PDF text",
    "ocr": "OCR'd page images; searchable PDF created",
    "pdf_mixed": "Mixed PDF: embedded text kept, scanned pages OCR'd",
}


def _activation_summary(method: str, page_count: int) -> str:
    base = _ACTIVATION_SUMMARY.get(method, f"Extracted ({method})")
    return f"{base} ({page_count} page(s))"


@dataclass
class IngestionServices:
    """Ports + layout the pipeline depends on (wired per tenant at the composition root)."""

    tenant_id: str
    job_repo: IngestionJobRepository
    document_repo: DocumentRepository
    file_storage: FileStorage
    hash_service: HashService
    mime_detector: MimeDetector
    security_policy: SecurityPolicy
    quarantine_service: QuarantineService
    text_extractor: TextExtractor
    pdf_extractor: PdfTextExtractor
    layout: FilesystemLayout
    # Office-document -> PDF normalizer (#313). When absent, office files fail with ``needs_ocr``.
    document_normalizer: DocumentNormalizer | None = None
    # OCR services (M3). When absent, files needing OCR fail with ``needs_ocr``.
    ocr_extractor: OcrExtractor | None = None
    pdf_renderer: PdfRenderer | None = None
    searchable_pdf_builder: SearchablePdfBuilder | None = None
    pdf_classifier: PdfClassifier | None = None
    # Page image-coverage at/above which a PDF page is treated as a scan candidate.
    ocr_image_coverage: float = 1.0
    # On a scan-candidate page, keep embedded text if its quality >= this (0 = always judge).
    ocr_min_text_quality: float = 0.0
    # Reject PDFs with more pages than this before the expensive render/OCR loop (0 = no limit).
    max_pages: int = 0
    # How many pages OCR concurrently within one PDF (PaddleOCR is CPU-bound; >1 uses more cores).
    ocr_concurrency: int = 1
    # DPI the PDF pages are rasterized at for OCR + the searchable-PDF image layer.
    ocr_dpi: int = 200
    # LLM judge that decides embedded-vs-OCR text for ambiguous pages (M5.x).
    chat_model: ChatModelProvider | None = None
    # Activity/audit trail (M3.6). When absent, no audit events are recorded.
    audit_log: AuditLogRepository | None = None
    # Indexing (M4). When all present, documents are chunked + embedded before activation.
    chunker: Chunker | None = None
    embedding_provider: EmbeddingProvider | None = None
    chunk_repo: ChunkRepository | None = None
    # Entity indexing (M5). When the repo is present, entities are stored before activation.
    entity_extractor: EntityExtractor | None = None
    entity_repo: EntityRepository | None = None
    # Lexical term indexing (M5.7). Lexemes stored as CUSTOM_TOKEN entities (language-aware).
    lexical_term_extractor: LexicalTermExtractor | None = None
    lexical_terms_limit: int = 200
    # Feature ledger (M5.10/ADR-0009). When present, features run inline are recorded as done so the
    # reconciler can backfill anything missing (e.g. a feature added after this doc was ingested).
    feature_repo: FeatureRepository | None = None
    # Staged ingestion (ADR-0015): when on, intake creates a `processing` document + seeds the
    # `stage_ledger` (the extract stage + every feature) and the reconciler drives extraction +
    # activation, instead of the inline `_activate` path.
    staged_ingestion: bool = False
    stage_ledger: list[tuple[str, int]] = field(default_factory=list)


def _structured_entities(
    services: IngestionServices, document_id: str, text: str
) -> list[DocumentEntity]:
    extractor = services.entity_extractor
    if extractor is None:
        return []
    aggregated: dict[tuple[str, str], DocumentEntity] = {}
    for occurrence in extractor.extract(text):
        key = (occurrence.entity_type.value, occurrence.normalized_value)
        existing = aggregated.get(key)
        if existing is None:
            aggregated[key] = DocumentEntity(
                id=_new_id(),
                tenant_id=services.tenant_id,
                document_id=document_id,
                version_id="",
                entity_text=occurrence.entity_text,
                entity_type=occurrence.entity_type,
                normalized_value=occurrence.normalized_value,
                frequency=1,
            )
        else:
            existing.frequency += 1
    return list(aggregated.values())


def _lexical_terms(
    services: IngestionServices, document_id: str, text: str, language: str
) -> list[DocumentEntity]:
    extractor = services.lexical_term_extractor
    if extractor is None:
        return []
    config = pg_config_for(language)
    limit = services.lexical_terms_limit
    # Over-fetch candidates, then keep only plausible words (drops OCR/markup/script noise).
    candidates = extractor.extract_terms(text, config=config, limit=limit * 4)
    terms = meaningful_terms(candidates, language=language, limit=limit)
    return [
        DocumentEntity(
            id=_new_id(),
            tenant_id=services.tenant_id,
            document_id=document_id,
            version_id="",
            entity_text=term.term,
            entity_type=EntityType.CUSTOM_TOKEN,
            normalized_value=term.term,
            frequency=term.frequency,
            metadata={"language": language},
        )
        for term in terms
    ]


def _index_entities(
    services: IngestionServices, document_id: str, result: ExtractionResult, language: str
) -> int:
    """Store structured entities + multilingual lexical terms. Returns the count stored."""
    repo = services.entity_repo
    if repo is None:
        return 0
    entities = _structured_entities(services, document_id, result.content_md)
    entities.extend(_lexical_terms(services, document_id, result.content_md, language))
    if entities:
        repo.add_entities(entities)
    return len(entities)


def _index_document(services: IngestionServices, document_id: str, result: ExtractionResult) -> int:
    """Chunk + embed + store the document's content. Returns the number of chunks indexed."""
    chunker = services.chunker
    embedder = services.embedding_provider
    repo = services.chunk_repo
    if chunker is None or embedder is None or repo is None:
        return 0

    chunks: list[DocumentChunk] = []
    for page_number, page_text in enumerate(result.pages, start=1):
        for piece in chunker.chunk(page_text):
            chunks.append(
                DocumentChunk(
                    id=_new_id(),
                    tenant_id=services.tenant_id,
                    document_id=document_id,
                    version_id="",
                    page_start=page_number,
                    page_end=page_number,
                    heading_path=[],
                    text=piece.text,
                    token_count=piece.token_count,
                    metadata={"start_offset": piece.start_offset, "end_offset": piece.end_offset},
                )
            )
    if not chunks:
        return 0
    embeddings = embedder.embed([chunk.text for chunk in chunks])
    repo.add_chunks(chunks, embeddings)
    return len(chunks)


def _audit(
    services: IngestionServices,
    event_type: AuditEventType,
    job: IngestionJob,
    *,
    document_id: str | None = None,
    **details: object,
) -> None:
    if services.audit_log is not None:
        record_activity(
            services.audit_log,
            services.tenant_id,
            event_type,
            document_id=document_id,
            job_id=job.id,
            details=details,
        )


def _new_id() -> str:
    return uuid.uuid4().hex


# Inline non-staged indexing embeds body-only before doc_metadata runs. Record the pre-contextual
# version (v3 = contextual title/summary vectors) so the reconciler backfills contextual embeddings.
_INLINE_BODY_ONLY_CHUNK_EMBED_VERSION = ChunkEmbedFeature.version - 1


def _record_features_done(services: IngestionServices, document_id: str) -> None:
    """Record the features that ran inline at activation so the reconciler can backfill the rest."""
    repo = services.feature_repo
    if repo is None:
        return
    repo.record_done(services.tenant_id, document_id, "extract", 1)
    if services.chunk_repo is not None:
        repo.record_done(
            services.tenant_id,
            document_id,
            ChunkEmbedFeature.name,
            _INLINE_BODY_ONLY_CHUNK_EMBED_VERSION,
        )
    if services.entity_repo is not None:
        repo.record_done(
            services.tenant_id, document_id, EntitiesFeature.name, EntitiesFeature.version
        )


def recover_stale_jobs(services: IngestionServices, *, older_than: datetime) -> list[IngestionJob]:
    """Re-queue ingestion jobs abandoned mid-pipeline (e.g. the worker was killed during OCR).

    Such a job sits forever in a non-terminal state with its source file stranded in the in.process
    workdir, and it never becomes a document - so it is invisible and unrecoverable from the UI. For
    each one, move the stranded file back to the ingest folder and keep the stale job row as a
    FAILED tombstone, so the normal scan reprocesses it cleanly. A file whose tombstones pile up
    past MAX_STALE_RECOVERIES is quarantined instead (crash tripwire). Returns the recovered jobs.
    """
    recovered: list[IngestionJob] = []
    for job in services.job_repo.list_in_flight(services.tenant_id, before=older_than):
        if _requeue_stale_job(services, job, older_than=older_than):
            recovered.append(job)
    # Bounded retention sweep on the same housekeeping tick: stale .upload-*.part leftovers and
    # orphaned in.process workdirs (never touching active jobs or referenced staged_source files).
    try:
        reap_stale_upload_parts(services.layout.ingest)
        sweep_orphaned_workdirs(services, older_than=older_than)
    except Exception:  # noqa: BLE001 - housekeeping leftovers never block job recovery
        logger.exception(
            "failed to sweep upload/ingestion leftovers (tenant=%s)", services.tenant_id
        )
    return recovered


def reap_stale_upload_parts(
    ingest_dir: Path,
    *,
    older_than_seconds: float = PART_RETENTION_SECONDS,
    now: float | None = None,
) -> int:
    """Unlink abandoned ``.upload-*.part`` files older than the retention window.

    Files younger than the window are left alone so an upload currently streaming never loses its
    temp file. Returns how many files were removed.
    """
    if not ingest_dir.is_dir():
        return 0
    cutoff = (time.time() if now is None else now) - older_than_seconds
    removed = 0
    for part in ingest_dir.glob(".upload-*.part"):
        try:
            if part.is_file() and part.stat().st_mtime < cutoff:
                part.unlink(missing_ok=True)
                removed += 1
        except OSError:
            continue
    return removed


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _job_lease_fresh(job: IngestionJob, older_than: datetime) -> bool:
    """True when the job started or renewed a heartbeat at/after the staleness cutoff."""
    cutoff = _as_utc(older_than)
    if job.started_at is not None and _as_utc(job.started_at) >= cutoff:
        return True
    for key in ("heartbeat_at", "lease_renewed_at"):
        raw = job.metadata.get(key)
        ts: datetime | None = None
        if isinstance(raw, datetime):
            ts = raw
        elif isinstance(raw, str):
            with suppress(ValueError):
                ts = datetime.fromisoformat(raw)
        if ts is not None and _as_utc(ts) >= cutoff:
            return True
    return False


def _processing_staged_paths(services: IngestionServices) -> set[Path]:
    """Resolved ``staged_source`` paths of every ``processing`` document for this tenant."""
    protected: set[Path] = set()
    far_future = datetime.now(UTC) + timedelta(days=3650)
    try:
        docs = services.document_repo.list_processing(services.tenant_id, older_than=far_future)
    except TypeError:
        docs = services.document_repo.list_processing(
            services.tenant_id, older_than=datetime.now() + timedelta(days=3650)
        )
    for doc in docs:
        staged = doc.metadata.get("staged_source")
        if isinstance(staged, str) and staged:
            protected.add(Path(staged).resolve())
    return protected


def _path_in_workdir(path: Path, workdir: Path) -> bool:
    return path == workdir or workdir in path.parents


def _safe_rmtree_workdir(
    services: IngestionServices, workdir: Path, *, protected: set[Path] | None = None
) -> bool:
    """Remove a workdir ONLY when it is directly under ``in.process`` and no processing document's
    ``staged_source`` points at it or anything inside it. Returns True if removed."""
    in_proc_root = services.layout.in_process.resolve()
    resolved_workdir = workdir.resolve()
    if resolved_workdir.parent != in_proc_root or resolved_workdir == in_proc_root:
        return False
    if not resolved_workdir.exists():
        return False
    refs = _processing_staged_paths(services) if protected is None else protected
    if any(_path_in_workdir(p, resolved_workdir) for p in refs):
        logger.warning(
            "refusing to remove workdir %s: referenced by a processing staged_source",
            resolved_workdir,
        )
        return False
    shutil.rmtree(resolved_workdir, ignore_errors=True)
    return not resolved_workdir.exists()


def _requeue_stale_job(
    services: IngestionServices, job: IngestionJob, *, older_than: datetime | None = None
) -> bool:
    """Move a stale job's stranded source file back to ingest and tombstone the job. Best-effort.

    The stale job row is kept as a FAILED tombstone (``worker_crash_recovered``) keyed by content
    hash, so a file that keeps killing the worker accumulates strikes; past MAX_STALE_RECOVERIES
    it is quarantined instead of re-queued (audit v2 D-01 crash tripwire).
    """
    terminal = {JobStatus.ACTIVE, JobStatus.FAILED, JobStatus.QUARANTINED, JobStatus.DUPLICATE}
    try:
        # Re-read the job row: list_in_flight is only a candidate snapshot. Another worker may have
        # finished or refreshed it, or bumped started_at / a lease heartbeat since the scan.
        current = services.job_repo.get(services.tenant_id, job.id)
        if current is None or current.status in terminal or current.status != job.status:
            return False
        if older_than is not None and _job_lease_fresh(current, older_than):
            logger.warning(
                "skipping stale-job reclaim for job %s: lease/start refreshed after cutoff", job.id
            )
            return False
        job = current
        original_name = Path(job.metadata.get("original_ingest_path", job.source_path)).name
        src = Path(job.source_path)
        workdir = services.layout.job_workdir(job.id)
        # Crash inside the staged-intake handoff (document + ledger created, job row never
        # updated to ACTIVE): the job looks abandoned but a processing document already owns
        # its source file. Re-queuing would strand that document on a deleted path - complete
        # the handoff instead and leave the workdir untouched.
        handed_off_to = services.document_repo.find_processing_by_staged_source(
            services.tenant_id, job.source_path
        )
        if handed_off_to is not None:
            job.document_id = handed_off_to
            job.status = JobStatus.ACTIVE
            job.finished_at = datetime.now(UTC)
            services.job_repo.update(job)
            logger.warning(
                "stale job %s (tenant=%s) had already handed off to document %s; "
                "completing the intake handoff instead of re-queuing",
                job.id,
                services.tenant_id,
                handed_off_to,
            )
            return True
        protected = _processing_staged_paths(services)
        resolved_workdir = workdir.resolve()
        # Never move or delete anything inside a workdir that holds a staged_source a processing
        # document still needs (even when the path string differs from job.source_path).
        if any(_path_in_workdir(p, resolved_workdir) for p in protected):
            logger.warning(
                "skipping stale-job reclaim for job %s: workdir holds a processing staged_source",
                job.id,
            )
            return False
        prior_status = job.status.value
        strikes = _crash_strikes(services, job, src)
        if strikes >= MAX_STALE_RECOVERIES:
            return _quarantine_crash_loop(
                services, job, src, original_name, strikes, protected=protected
            )
        if src.is_file():
            ingest = services.layout.ingest
            ingest.mkdir(parents=True, exist_ok=True)
            dest = ingest / original_name
            if dest.exists():  # avoid clobbering an unrelated file already queued under that name
                dest = ingest / f"{job.id[:8]}_{original_name}"
            services.file_storage.move(str(src), str(dest))
        job.status = JobStatus.FAILED
        job.error_code = "worker_crash_recovered"
        job.error_message = "abandoned mid-pipeline (worker died); file re-queued for a fresh job"
        job.finished_at = datetime.now(UTC)
        services.job_repo.update(job)
        if workdir.exists():
            # Re-check references right before deletion (a new processing row may have appeared).
            _safe_rmtree_workdir(services, workdir)
        logger.warning(
            "recovered stale job %s (was %s, tenant=%s) -> re-queued %s (strike %d/%d)",
            job.id,
            prior_status,
            services.tenant_id,
            original_name,
            strikes + 1,
            MAX_STALE_RECOVERIES,
        )
        return True
    except Exception:  # noqa: BLE001 - one bad job must not block recovering the rest
        logger.exception("could not recover stale job %s", job.id)
        return False


def _crash_strikes(services: IngestionServices, job: IngestionJob, src: Path) -> int:
    """How many recovery tombstones this content already has (0 when no hash is available)."""
    sha256 = job.sha256
    if not sha256 and src.is_file() and services.hash_service is not None:
        try:
            sha256 = services.hash_service.sha256(str(src))
        except Exception:  # noqa: BLE001 - unreadable file: no strike history available
            return 0
    if not sha256:
        return 0
    prior = services.job_repo.find_by_sha256(services.tenant_id, sha256)
    return sum(1 for j in prior if j.id != job.id and j.error_code == "worker_crash_recovered")


def _quarantine_crash_loop(
    services: IngestionServices,
    job: IngestionJob,
    src: Path,
    original_name: str,
    strikes: int,
    *,
    protected: set[Path] | None = None,
) -> bool:
    """Terminal quarantine for a file that has crashed the worker once too often."""
    job.status = JobStatus.QUARANTINED
    job.error_code = "crash_loop"
    job.error_message = (
        f"abandoned mid-pipeline {strikes + 1} times (worker crash suspected); quarantined"
    )
    job.finished_at = datetime.now(UTC)
    dest_dir = services.layout.quarantine_dir(job.id)
    if src.is_file():
        dest_dir.mkdir(parents=True, exist_ok=True)
        services.file_storage.move(str(src), str(dest_dir / original_name))
    # Terminal document row too (audit 2026-10 F2): crash-quarantined files show in Documents.
    job.document_id = _record_terminal_document(
        services, job, status=DocumentStatus.QUARANTINED, storage_path=str(dest_dir)
    )
    services.job_repo.update(job)
    workdir = services.layout.job_workdir(job.id)
    if workdir.exists():
        _safe_rmtree_workdir(services, workdir, protected=protected)
    _audit(
        services,
        AuditEventType.DOCUMENT_QUARANTINED,
        job,
        filename=original_name,
        reason=job.error_message,
    )
    logger.error(
        "quarantined crash-loop file %s (job %s, tenant=%s) after %d recoveries",
        original_name,
        job.id,
        services.tenant_id,
        strikes + 1,
    )
    return True


def sweep_orphaned_workdirs(services: IngestionServices, *, older_than: datetime) -> int:
    """Remove abandoned ``in.process`` workdirs with bounded retention and lease/status fencing.

    A workdir is removed only when ALL hold:
    - it is a direct child of ``in.process`` (not the root itself), non-hidden, and both the
      directory and its direct entries are older than ``older_than`` (mtime);
    - no non-terminal ingestion job row owns it (active/in-flight lease protection);
    - no ``processing`` document's ``metadata.staged_source`` points inside it;
    - no document referenced by a terminal job's ``document_id`` still has ``staged_source`` in it
      (failed docs re-ingest from their surviving staged source).
    Returns how many workdirs were removed.
    """
    in_proc = services.layout.in_process
    if not in_proc.is_dir():
        return 0
    cutoff_ts = _as_utc(older_than).timestamp()
    terminal = {JobStatus.ACTIVE, JobStatus.FAILED, JobStatus.QUARANTINED, JobStatus.DUPLICATE}
    protected = _processing_staged_paths(services)
    try:
        failed_docs, _total, _cursor = services.document_repo.list_documents(
            services.tenant_id, status=DocumentStatus.FAILED, limit=10_000
        )
        for doc in failed_docs:
            staged = doc.metadata.get("staged_source")
            if isinstance(staged, str) and staged:
                protected.add(Path(staged).resolve())
    except Exception:  # noqa: BLE001 - best-effort protection on top of the per-job checks
        logger.debug("could not list failed staged_source paths (tenant=%s)", services.tenant_id)
    removed = 0
    for workdir in in_proc.iterdir():
        try:
            if not workdir.is_dir() or workdir.is_symlink() or workdir.name.startswith("."):
                continue
            resolved = workdir.resolve()
            if resolved.parent != in_proc.resolve():
                continue
            entries = list(workdir.iterdir())
            mtimes = [workdir.stat().st_mtime] + [p.stat().st_mtime for p in entries]
            if max(mtimes) >= cutoff_ts:
                continue  # recent filesystem activity -> still live
            job = services.job_repo.get(services.tenant_id, workdir.name)
            if job is not None:
                if job.status not in terminal:
                    continue  # non-terminal job still owns this workdir
                if job.document_id:
                    owner_doc = services.document_repo.get(services.tenant_id, job.document_id)
                    staged = (
                        owner_doc.metadata.get("staged_source") if owner_doc is not None else None
                    )
                    if isinstance(staged, str) and staged:
                        protected.add(Path(staged).resolve())
            if any(_path_in_workdir(p, resolved) for p in protected):
                continue
            shutil.rmtree(workdir)
            removed += 1
        except OSError:
            continue
    # Loose .tmp files directly in in.process left by interrupted staging writes.
    for tmp in in_proc.glob("*.tmp"):
        try:
            if tmp.is_file() and not tmp.is_symlink() and tmp.stat().st_mtime < cutoff_ts:
                tmp.unlink(missing_ok=True)
        except OSError:
            pass
    return removed


def process_file(services: IngestionServices, source_path: str) -> IngestionJob:
    """Run the full ingestion for a single stable file. Returns the resulting job."""
    job_id = _new_id()
    now = datetime.now(UTC)
    original_path = str(source_path)
    job = IngestionJob(
        id=job_id,
        tenant_id=services.tenant_id,
        source_path=original_path,
        status=JobStatus.QUEUED,
        started_at=now,
        metadata={"original_ingest_path": original_path},
    )
    services.job_repo.add(job)
    _audit(
        services,
        AuditEventType.DOCUMENT_RECEIVED,
        job,
        filename=Path(original_path).name,
        source=original_path,
    )

    workdir = services.layout.job_workdir(job_id)
    try:
        dest = services.layout.job_source(job_id, Path(original_path).suffix)
        job.status = JobStatus.DETECTING
        services.file_storage.move(original_path, str(dest))
        job.source_path = str(dest)

        job.status = JobStatus.HASHING
        job.sha256 = services.hash_service.sha256(str(dest))
        job.detected_mime = services.mime_detector.detect(str(dest))
        services.job_repo.update(job)
        _audit(
            services,
            AuditEventType.DOCUMENT_IDENTIFIED,
            job,
            mime=job.detected_mime,
            sha256=job.sha256,
        )

        original_document_id = _find_original_document_id(services, job)
        if original_document_id is not None:
            return _handle_duplicate(services, job, original_document_id)

        size_bytes = os.path.getsize(dest)
        job.metadata["size_bytes"] = size_bytes
        services.job_repo.update(job)
        decision = services.security_policy.decide(job.detected_mime, size_bytes)
        if decision is SecurityDecision.QUARANTINE:
            return _quarantine(services, job, workdir)
        if decision is SecurityDecision.REJECT:
            max_bytes = getattr(services.security_policy, "max_file_bytes", None)
            too_large = max_bytes is not None and size_bytes > max_bytes
            return _fail(
                services,
                job,
                code="too_large" if too_large else "unsupported_type",
                message=f"rejected mime={job.detected_mime} size={size_bytes}",
            )

        if services.staged_ingestion and services.feature_repo is not None:
            return _create_processing_document(services, job)
        return _activate(services, job, workdir)
    except Exception as exc:  # noqa: BLE001 - record any failure on the job, do not crash the worker
        return _fail(services, job, code="internal_error", message=str(exc))


def _create_processing_document(services: IngestionServices, job: IngestionJob) -> IngestionJob:
    """Staged ingestion (ADR-0015): create a ``processing`` document + seed the stage ledger, then
    hand off. The reconciler's ``extract`` stage does the extraction + activation; intake ends here.
    """
    document_id = _new_id()
    original_filename = Path(job.metadata.get("original_ingest_path", job.source_path)).name
    now = datetime.now(UTC)
    document = Document(
        id=document_id,
        tenant_id=services.tenant_id,
        sha256=job.sha256 or "",
        original_filename=original_filename,
        detected_mime=job.detected_mime,
        title=Path(original_filename).stem or original_filename,
        status=DocumentStatus.PROCESSING,
        created_at=now,
        metadata={
            "staged_source": job.source_path,  # workdir original; the extract stage reads it
            **(
                {"size_bytes": job.metadata["size_bytes"]}
                if job.metadata.get("size_bytes") is not None
                else {}
            ),
        },
    )
    services.document_repo.add(document)
    assert services.feature_repo is not None  # guarded by the caller
    services.feature_repo.seed_for_document(services.tenant_id, document_id, services.stage_ledger)

    job.document_id = document_id
    job.status = JobStatus.ACTIVE  # intake complete; the stage ledger drives extract -> activation
    job.finished_at = now
    services.job_repo.update(job)
    return job


def _activate(services: IngestionServices, job: IngestionJob, workdir: Path) -> IngestionJob:
    """Extract content, write canonical artifacts, and create an active document (M2)."""
    job.status = JobStatus.EXTRACTING
    services.job_repo.update(job)
    try:
        result, normalized_pdf = extract_document(
            job.detected_mime or "",
            job.source_path,
            text_extractor=services.text_extractor,
            pdf_extractor=services.pdf_extractor,
            ocr=services.ocr_extractor,
            renderer=services.pdf_renderer,
            builder=services.searchable_pdf_builder,
            classifier=services.pdf_classifier,
            ocr_image_coverage=services.ocr_image_coverage,
            ocr_min_text_quality=services.ocr_min_text_quality,
            chat_model=services.chat_model,
            max_pages=services.max_pages,
            ocr_concurrency=services.ocr_concurrency,
            ocr_dpi=services.ocr_dpi,
            normalizer=services.document_normalizer,
        )
    except NeedsOcrError as exc:
        return _fail(services, job, code="needs_ocr", message=str(exc))
    except TooManyPagesError as exc:
        return _fail(services, job, code="too_many_pages", message=str(exc))
    except RenderLimitExceededError as exc:
        return _fail(services, job, code="render_limit_exceeded", message=str(exc))

    document_id = _new_id()
    original_filename = Path(job.metadata.get("original_ingest_path", job.source_path)).name
    language = detect_language(result.content_md)

    # Persist canonical artifacts and create the document row BEFORE indexing: document_chunks and
    # document_entities carry an ON DELETE CASCADE FK to documents (migration 0013), so the parent
    # row must exist first. The document is not exposed as active until indexing succeeds below.
    job.status = JobStatus.ACTIVATING
    services.job_repo.update(job)
    artifacts = write_document_artifacts(
        services.file_storage,
        services.layout,
        document_id,
        tenant_id=services.tenant_id,
        original_source_path=job.source_path,
        original_filename=original_filename,
        sha256=job.sha256 or "",
        detected_mime=job.detected_mime,
        detector=DETECTOR_NAME,
        result=result,
        normalized_pdf=normalized_pdf,
        language=language,
    )

    now = datetime.now(UTC)
    document = Document(
        id=document_id,
        tenant_id=services.tenant_id,
        sha256=job.sha256 or "",
        original_filename=original_filename,
        detected_mime=job.detected_mime,
        title=Path(original_filename).stem or original_filename,
        status=DocumentStatus.ACTIVE,
        storage_path=artifacts.storage_path,
        created_at=now,
        activated_at=now,
        ingested_at=now,
        metadata={
            "extraction_method": result.extraction_method,
            "page_count": result.page_count,
            "ocr_confidence": result.ocr_confidence,
            # The source mime when an office doc was converted to PDF (#313); absent otherwise.
            **(
                {"normalized_from": result.normalized_from_mime}
                if result.normalized_from_mime
                else {}
            ),
            "language": language,
            "original": artifacts.original,
            "system_document": artifacts.system_document,
            **(
                {"size_bytes": job.metadata["size_bytes"]}
                if job.metadata.get("size_bytes") is not None
                else {}
            ),
        },
    )
    try:
        services.document_repo.add(document)
    except DuplicateActiveDocumentError:
        # Lost a concurrent race: another worker activated this content first. Drop the artifacts
        # just written and record this copy as a duplicate of the winner (not a failure).
        if artifacts.storage_path:
            shutil.rmtree(artifacts.storage_path, ignore_errors=True)
        original = services.document_repo.find_active_by_sha256(services.tenant_id, document.sha256)
        return _handle_duplicate(services, job, original or "")

    # Index (chunk + embed + store) now that the parent row exists. On failure, delete the document
    # again: the FK cascade clears any partial chunks/entities, then fail the job (not the worker).
    job.status = JobStatus.INDEXING
    services.job_repo.update(job)
    try:
        chunk_count = _index_document(services, document_id, result)
        entity_count = _index_entities(services, document_id, result, language)
    except Exception as exc:  # noqa: BLE001 - indexing failure fails the job, not the worker
        # write_document_artifacts already moved the original into docs.active/<id>/; point the job
        # at it so _fail relocates it into docs.failed (keeping the failed document reingestable -
        # otherwise the original is orphaned and reingest 404s), then drop the leftover artifacts.
        job.source_path = str(Path(artifacts.storage_path) / artifacts.original)
        services.document_repo.delete(services.tenant_id, document_id)
        failed_job = _fail(services, job, code="indexing_error", message=str(exc))
        shutil.rmtree(artifacts.storage_path, ignore_errors=True)
        return failed_job

    _record_features_done(services, document_id)

    job.document_id = document_id
    job.status = JobStatus.ACTIVE
    job.finished_at = now
    # The source file has been moved into docs.active/; drop the now-empty working dir.
    if workdir.exists():
        shutil.rmtree(workdir, ignore_errors=True)
    services.job_repo.update(job)
    _audit(
        services,
        AuditEventType.DOCUMENT_ACTIVATED,
        job,
        document_id=document_id,
        filename=original_filename,
        extraction_method=result.extraction_method,
        page_count=result.page_count,
        ocr_confidence=result.ocr_confidence,
        chunk_count=chunk_count,
        entity_count=entity_count,
        language=language,
        system_document=artifacts.system_document,
        summary=_activation_summary(result.extraction_method, result.page_count),
    )
    return job


def _find_original_document_id(services: IngestionServices, job: IngestionJob) -> str | None:
    """Return the id of an active OR in-flight document with the same content, if any (per tenant).

    Queries the documents table - the authoritative dedup source that matches the active-sha unique
    constraint - rather than the job ledger (a job can be deleted while its document stays active,
    which previously let a duplicate slip through to a hard unique-constraint failure). In-flight
    (``processing``) documents count too: re-dropping a file while its first copy is still in the
    pipeline must not create twin processing documents (2026-10-25 duplicate in-flight rows).
    """
    if not job.sha256:
        return None
    return services.document_repo.find_unfinished_by_sha256(services.tenant_id, job.sha256)


def _original_filename(job: IngestionJob) -> str:
    return Path(job.metadata.get("original_ingest_path", job.source_path)).name


def _relocate_source(services: IngestionServices, job: IngestionJob, dest_dir: Path) -> str:
    """Move the source into ``dest_dir`` under its original name; drop the work dir."""
    target = dest_dir / _original_filename(job)
    if Path(job.source_path).exists():
        services.file_storage.move(job.source_path, str(target))
    job.source_path = str(target)
    workdir = services.layout.job_workdir(job.id)
    if workdir.exists():
        shutil.rmtree(workdir, ignore_errors=True)
    return str(dest_dir)


def _record_terminal_document(
    services: IngestionServices,
    job: IngestionJob,
    *,
    status: DocumentStatus,
    storage_path: str,
    duplicate_of: str | None = None,
    extra_metadata: dict[str, object] | None = None,
) -> str:
    """Create a documents row for a non-active outcome (failed/duplicate). Returns its id."""
    document_id = _new_id()
    original_filename = _original_filename(job)
    metadata: dict[str, object] = {
        "error_code": job.error_code,
        "error_message": job.error_message,
    }
    if extra_metadata:
        metadata.update(extra_metadata)
    if job.metadata.get("size_bytes") is not None:
        metadata["size_bytes"] = job.metadata["size_bytes"]
    elif storage_path and os.path.isfile(storage_path):
        with suppress(OSError):
            metadata["size_bytes"] = int(os.path.getsize(storage_path))
    services.document_repo.add(
        Document(
            id=document_id,
            tenant_id=services.tenant_id,
            sha256=job.sha256 or "",
            original_filename=original_filename,
            detected_mime=job.detected_mime,
            title=Path(original_filename).stem or original_filename,
            status=status,
            storage_path=storage_path,
            created_at=datetime.now(UTC),
            duplicate_of=duplicate_of,
            metadata=metadata,
        )
    )
    return document_id


def _handle_duplicate(
    services: IngestionServices, job: IngestionJob, original_document_id: str
) -> IngestionJob:
    """Park a re-ingested copy in duplicates/ and record it as a duplicate of the original."""
    job.status = JobStatus.DUPLICATE
    job.error_code = "duplicate_hash"
    job.error_message = f"already ingested as document {original_document_id}"
    job.finished_at = datetime.now(UTC)
    storage = _relocate_source(services, job, services.layout.duplicates_dir(job.id))
    job.document_id = _record_terminal_document(
        services,
        job,
        status=DocumentStatus.DUPLICATE,
        storage_path=storage,
        duplicate_of=original_document_id,
        extra_metadata={"duplicate_of": original_document_id},
    )
    services.job_repo.update(job)
    _audit(
        services,
        AuditEventType.DOCUMENT_DUPLICATE,
        job,
        document_id=job.document_id,
        duplicate_of=original_document_id,
        sha256=job.sha256,
        filename=_original_filename(job),
    )
    return job


def _fail(
    services: IngestionServices,
    job: IngestionJob,
    *,
    code: str,
    message: str,
) -> IngestionJob:
    job.status = JobStatus.FAILED
    job.error_code = code
    job.error_message = message
    job.finished_at = datetime.now(UTC)
    storage = _relocate_source(services, job, services.layout.failed_dir(job.id))
    job.document_id = _record_terminal_document(
        services, job, status=DocumentStatus.FAILED, storage_path=storage
    )
    services.job_repo.update(job)
    _audit(
        services,
        AuditEventType.DOCUMENT_FAILED,
        job,
        document_id=job.document_id,
        error_code=code,
        error_message=message,
        mime=job.detected_mime,
    )
    return job


def _quarantine(services: IngestionServices, job: IngestionJob, workdir: Path) -> IngestionJob:
    job.status = JobStatus.QUARANTINED
    job.error_code = "quarantined"
    job.error_message = f"disallowed content type {job.detected_mime}"
    job.finished_at = datetime.now(UTC)
    if workdir.exists():
        src = Path(job.source_path)
        services.quarantine_service.quarantine(str(workdir), reason=job.error_message)
        rel = src.relative_to(workdir) if src.is_relative_to(workdir) else Path(src.name)
        job.source_path = str(services.layout.quarantine_dir(job.id) / rel)
    # The processing invariant: every accepted file ends with a terminal DOCUMENT row (audit
    # 2026-10 F1) - a quarantined file must be visible in Documents, not only as a job row.
    job.document_id = _record_terminal_document(
        services,
        job,
        status=DocumentStatus.QUARANTINED,
        storage_path=str(services.layout.quarantine / job.id),
    )
    services.job_repo.update(job)
    _audit(
        services,
        AuditEventType.DOCUMENT_QUARANTINED,
        job,
        document_id=job.document_id,
        mime=job.detected_mime,
        reason=job.error_message,
    )
    return job


def fail_interrupted_processing(services: IngestionServices, *, older_than: datetime) -> int:
    """Fail ``processing`` documents whose extract stage can no longer complete (audit 2026-10
    F3-F5): the worker died after the staged handoff, so no error handler ever ran.

    - extract feature row terminally failed (attempts exhausted, #850) -> fail the document;
    - no extract row at all past the cutoff -> intake crashed mid-handoff -> fail the document;
    - the staged source file is gone (e.g. moved away by an older stale-job recovery) -> the
      extract stage can never succeed -> fail the document, regardless of attempt count (a
      manual feature retry resets attempts, which would otherwise mask this forever);
    - a running extract row is NEVER reaped (#978, checked before staged-source check); a pending
      extract row with an intact staged source is still queued work -> never reap.
    """
    if services.feature_repo is None:
        return 0
    failed = 0
    for doc in services.document_repo.list_processing(services.tenant_id, older_than=older_than):
        rows = services.feature_repo.list_for_document(services.tenant_id, doc.id)
        extract = next((r for r in rows if r.feature == "extract"), None)
        # Never reap a document whose extract is currently RUNNING (#978): extract legitimately
        # moves/writes canonical artifacts mid-attempt (so staged_source may briefly be absent)
        # and doc.created_at reflects queue wait time, not when this extract attempt started.
        # Lease-expired attempts belong to the reconciler's reclaim path, not this sweep.
        if extract is not None and extract.status == FeatureStatus.RUNNING:
            continue
        staged = doc.metadata.get("staged_source")
        if staged and not Path(str(staged)).exists():
            code = "source_missing"
            message = f"staged source file is gone: {staged}"
        elif extract is None:
            code = "intake_interrupted"
            message = "stage ledger was never seeded (worker died during the intake handoff)"
        elif extract.status == FeatureStatus.FAILED and extract.attempts >= extract.max_attempts:
            code = "extract_interrupted"
            message = extract.last_error or "extract failed terminally"
        else:
            continue  # still queued or running - legitimate work in flight
        if services.document_repo.fail(
            services.tenant_id, doc.id, error_code=code, error_message=message
        ):
            failed += 1
            logger.warning("failed interrupted processing document %s (%s)", doc.id, code)
    return failed
