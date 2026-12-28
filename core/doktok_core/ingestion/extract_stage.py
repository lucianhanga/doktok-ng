"""The ``extract`` stage of the staged ingestion pipeline (ADR-0015).

Driven by the reconciler like any other stage: for a ``processing`` document it extracts the content
(born-digital text or OCR), writes the canonical artifacts, and flips the document to ``active`` via
``DocumentRepository.activate``. It does NOT index inline - ``chunk_embed``/``entities``/... run as
their own stages gated on ``extract`` being done. Failure is the reconciler's concern (retry/
backoff) - EXCEPT ``RenderLimitExceededError``, which is deterministic, so the stage fails the
document terminally itself; a content duplicate discovered at activation is dropped (the winner
already exists).
"""

from __future__ import annotations

import fcntl
import logging
import shutil
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from doktok_contracts.errors import DuplicateActiveDocumentError, RenderLimitExceededError
from doktok_contracts.ports import DocumentRepository, FileStorage
from doktok_contracts.schemas import DocumentStatus

from doktok_core.documents.artifacts import write_document_artifacts
from doktok_core.entities.language import detect_language
from doktok_core.extraction.service import ExtractionResult
from doktok_core.ingestion.layout import FilesystemLayout

# (ExtractionResult, normalized_searchable_pdf | None) for a given (mime, source_path).
ContentExtractor = Callable[[str, str, str], tuple[ExtractionResult, bytes | None]]

_DETECTOR = "libmagic"  # records which MIME detector produced detected_mime (mirrors the pipeline)
logger = logging.getLogger("doktok.extract")


class ExtractStage:
    """``extract`` stage: produce content + artifacts for a processing document and activate it."""

    name = "extract"
    version = 1
    dependencies: tuple[str, ...] = ()  # DAG root

    def __init__(
        self,
        document_repo: DocumentRepository,
        file_storage: FileStorage,
        files_root: str,
        extractor: ContentExtractor,
    ) -> None:
        self._documents = document_repo
        self._files = file_storage
        self._files_root = files_root  # the layout is tenant-scoped, so build it per call
        self._extract = extractor

    def _resolve_source(self, layout: FilesystemLayout, document_id: str, source: str) -> str:
        """Return the staged source path, raising ``FileNotFoundError`` if it is truly gone.

        Legacy crash window (pre-#978): an older attempt MOVED the source into ``docs.active``
        and died before activation, so staged path is gone while ``original.*`` survives there.
        Copy (never move) it back to staging and resume. Since #978 ``write_document_artifacts``
        copies the source and keeps staging until activation commits, so new runs hit the first
        branch and never need recovery.
        """
        if Path(source).is_file():
            return source
        active_dir = layout.active_dir(document_id)
        originals = sorted(active_dir.glob("original.*"))
        if not originals:
            raise FileNotFoundError(f"no such file: '{source}'")
        Path(source).parent.mkdir(parents=True, exist_ok=True)
        self._files.write_bytes(source, self._files.read_bytes(str(originals[0])))
        return source

    def process(self, tenant_id: str, document_id: str) -> None:
        document = self._documents.get(tenant_id, document_id)
        if document is None or document.status is not DocumentStatus.PROCESSING:
            return  # already activated, failed, or gone - nothing to do (idempotent)
        source = document.metadata.get("staged_source")
        if not source:
            raise ValueError(f"processing document {document_id} has no staged source path")

        layout = FilesystemLayout(self._files_root, tenant_id)
        try:
            source = self._resolve_source(layout, document_id, str(source))
            result, normalized_pdf = self._extract(
                tenant_id, document.detected_mime or "", str(source)
            )
        except RenderLimitExceededError as exc:
            # The renderer's memory bounds are deterministic - retrying can never succeed, so fail
            # the document terminally instead of letting the reconciler burn max_attempts on it
            # (audit v2 D-01). Other extraction errors still propagate for retry/backoff.
            self._documents.fail(
                tenant_id,
                document_id,
                error_code="render_limit_exceeded",
                error_message=str(exc),
            )
            return
        except FileNotFoundError as exc:
            # Raised by _resolve_source when the staged source is gone AND no artifacts from a
            # previous attempt survive to resume from. Retrying can never succeed - fail
            # terminally so the document does not sit 'processing' forever.
            self._documents.fail(
                tenant_id,
                document_id,
                error_code="source_missing",
                error_message=str(exc),
            )
            return
        language = detect_language(result.content_md)
        # Unique per-attempt build dir: two concurrent extract attempts (e.g. a slow attempt that
        # overran its lease and its reclaimer) never interleave non-atomic writes inside the live
        # docs.active/<id> directory. Publication happens via atomic rename under a per-doc lock.
        token = uuid.uuid4().hex
        layout.docs_active.mkdir(parents=True, exist_ok=True)
        build_dir = layout.docs_active / f".building-{document_id}-{token}"
        backup_dir = layout.docs_active / f".backup-{document_id}-{token}"
        final_dir = layout.active_dir(document_id)
        original_staged = str(source)
        attempt_layout = _AttemptLayout(self._files_root, tenant_id, build_dir)
        try:
            try:
                artifacts = write_document_artifacts(
                    self._files,
                    attempt_layout,
                    document_id,
                    tenant_id=tenant_id,
                    original_source_path=str(source),
                    original_filename=document.original_filename,
                    sha256=document.sha256,
                    detected_mime=document.detected_mime,
                    detector=_DETECTOR,
                    result=result,
                    normalized_pdf=normalized_pdf,
                    language=language,
                )
            except OSError:
                # A concurrent winner may have activated and removed the staged workdir while we
                # were extracting. If this attempt is no longer the live processing attempt, drop
                # only our build dir instead of failing/retrying over a legitimately gone source.
                current = self._documents.get(tenant_id, document_id)
                if (
                    current is None
                    or current.status is not DocumentStatus.PROCESSING
                    or current.metadata.get("staged_source") != original_staged
                ):
                    return
                raise
            metadata: dict[str, object] = {
                k: v
                for k, v in document.metadata.items()
                if k not in ("staged_source", "error_code", "error_message", "inplace_reextract")
            }
            metadata.update(
                {
                    "extraction_method": result.extraction_method,
                    "page_count": result.page_count,
                    "ocr_confidence": result.ocr_confidence,
                    "language": language,
                    "original": artifacts.original,
                    "system_document": artifacts.system_document,
                }
            )
            # The source mime when an office doc was converted to PDF (#313); absent otherwise.
            if result.normalized_from_mime:
                metadata["normalized_from"] = result.normalized_from_mime
            elif "normalized_from" in metadata:
                del metadata["normalized_from"]
            if isinstance(document.metadata.get("size_bytes"), int):
                metadata["size_bytes"] = document.metadata["size_bytes"]

            committed = False
            duplicate = False
            activated = False
            with _document_lock(layout, document_id):
                # Fencing check before touching live artifacts or staged files: a concurrent
                # attempt that already activated this doc, a failed/cancelled status, or a newer
                # rotate/re-ingest pointing at a different staged_source invalidates us. An
                # unfenced loser must never rmtree the winner's committed active_dir (#1135).
                fresh = self._documents.get(tenant_id, document_id)
                if (
                    fresh is None
                    or fresh.status is not DocumentStatus.PROCESSING
                    or fresh.metadata.get("staged_source") != original_staged
                ):
                    logger.warning(
                        "discarding fenced-out extract attempt for document %s "
                        "(status=%s); leaving committed artifacts untouched",
                        document_id,
                        fresh.status if fresh is not None else None,
                    )
                    return
                had_prior = final_dir.exists()
                if had_prior:
                    final_dir.rename(backup_dir)
                build_dir.rename(final_dir)
                try:
                    activated = self._documents.activate(
                        tenant_id,
                        document_id,
                        storage_path=str(final_dir),
                        metadata=metadata,
                    )
                except DuplicateActiveDocumentError:
                    duplicate = True
                    _rollback_swap(final_dir, backup_dir, build_dir, had_prior)
                except BaseException:
                    _rollback_swap(final_dir, backup_dir, build_dir, had_prior)
                    raise
                if activated:
                    committed = True
                    if backup_dir.exists():
                        shutil.rmtree(backup_dir, ignore_errors=True)
                elif not duplicate:
                    _rollback_swap(final_dir, backup_dir, build_dir, had_prior)

            if committed:
                # Activated in DB: canonical artifacts live in docs.active, so staged workdir can
                # be cleaned - but only if no other processing document still references it.
                _cleanup_staged_workdir(
                    layout,
                    Path(original_staged),
                    keep_source=False,
                    document_repo=self._documents,
                    tenant_id=tenant_id,
                )
                return
            if duplicate:
                # Another worker activated this content first: build rollback above already put
                # aside and will delete ONLY our own per-attempt build dir, never the winner's.
                if document.metadata.get("inplace_reextract") is True:
                    self._documents.fail(
                        tenant_id,
                        document_id,
                        error_code="duplicate_active_sha",
                        error_message="Re-extracted content matches another active document",
                    )
                else:
                    self._documents.delete(tenant_id, document_id)
                _cleanup_staged_workdir(
                    layout,
                    Path(original_staged),
                    keep_source=False,
                    document_repo=self._documents,
                    tenant_id=tenant_id,
                )
                return
            # Lost the activation race (status changed while extract ran, e.g. failed). Our
            # uncommitted swap was rolled back and staged original is still intact (#978).
            logger.warning(
                "extract activation skipped for document %s (status no longer processing); "
                "preserving staged source %s",
                document_id,
                original_staged,
            )
        finally:
            if build_dir.exists():
                shutil.rmtree(build_dir, ignore_errors=True)


class _AttemptLayout(FilesystemLayout):
    """Redirects ``active_dir`` to an isolated per-attempt build dir for atomic publication."""

    def __init__(self, root: str | Path, tenant_id: str, build_dir: Path) -> None:
        super().__init__(root, tenant_id)
        self._build_dir = build_dir

    def active_dir(self, document_id: str) -> Path:
        return self._build_dir


@contextmanager
def _document_lock(layout: FilesystemLayout, document_id: str) -> Iterator[None]:
    """Advisory cross-process lock serializing artifact swap + activation per document."""
    lock_dir = layout.in_process / ".extract-locks"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"{document_id}.lock"
    with lock_path.open("a+b") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _rollback_swap(final_dir: Path, backup_dir: Path, build_dir: Path, had_prior: bool) -> None:
    """Undo our uncommitted swap: move our build back to ``build_dir`` and restore prior dir."""
    if final_dir.exists():
        final_dir.rename(build_dir)
    if had_prior and backup_dir.exists():
        backup_dir.rename(final_dir)


def _cleanup_staged_workdir(
    layout: FilesystemLayout,
    source: Path,
    *,
    keep_source: bool,
    document_repo: DocumentRepository | None = None,
    tenant_id: str | None = None,
) -> None:
    """Remove an in.process workdir safely, never when a processing doc references its files."""
    if keep_source:
        return
    try:
        workdir = source.resolve().parent
        in_proc_root = layout.in_process.resolve()
        if not (workdir != in_proc_root and in_proc_root in workdir.parents and workdir.name != ""):
            return
        if document_repo is not None and tenant_id is not None:
            far_future = datetime.now(UTC) + timedelta(days=3650)
            try:
                processing = document_repo.list_processing(tenant_id, older_than=far_future)
            except TypeError:
                processing = document_repo.list_processing(
                    tenant_id, older_than=datetime.now() + timedelta(days=3650)
                )
            for doc in processing:
                staged = doc.metadata.get("staged_source")
                if isinstance(staged, str) and staged:
                    staged_path = Path(staged).resolve()
                    if staged_path == workdir or workdir in staged_path.parents:
                        logger.warning(
                            "preserving workdir %s: still referenced by processing doc %s",
                            workdir,
                            doc.id,
                        )
                        return
        shutil.rmtree(workdir, ignore_errors=True)
    except OSError:
        pass
