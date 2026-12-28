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

import logging
import shutil
from collections.abc import Callable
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
        artifacts = write_document_artifacts(
            self._files,
            layout,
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
        try:
            activated = self._documents.activate(
                tenant_id, document_id, storage_path=artifacts.storage_path, metadata=metadata
            )
        except DuplicateActiveDocumentError:
            # Another worker activated this content first: drop our uncommitted artifacts (the
            # staged source copy is still in in.process and the winner already holds its own bytes).
            shutil.rmtree(artifacts.storage_path, ignore_errors=True)
            if document.metadata.get("inplace_reextract") is True:
                self._documents.fail(
                    tenant_id,
                    document_id,
                    error_code="duplicate_active_sha",
                    error_message="Re-extracted content matches another active document",
                )
            else:
                self._documents.delete(tenant_id, document_id)
            _cleanup_staged_workdir(layout, Path(str(source)), keep_source=False)
            return
        if not activated:
            # Lost the activation race (e.g. status changed while extract ran). Remove uncommitted
            # docs.active artifacts ONLY because write_document_artifacts COPIED the source and the
            # staged original is still intact. Never delete staged source on this path (#978).
            logger.warning(
                "extract activation skipped for document %s (status no longer processing); "
                "preserving staged source %s",
                document_id,
                source,
            )
            shutil.rmtree(artifacts.storage_path, ignore_errors=True)
            return
        # Activated in DB: canonical original.pdf now lives in docs.active, so staged workdir can
        # be cleaned. On ANY failure path above we never reach here and staged source stays on disk.
        _cleanup_staged_workdir(layout, Path(str(source)), keep_source=False)


def _cleanup_staged_workdir(layout: FilesystemLayout, source: Path, *, keep_source: bool) -> None:
    """Remove an in.process job workdir safely (guarded to live inside this layout's in.process)."""
    if keep_source:
        return
    try:
        workdir = source.resolve().parent
        in_proc_root = layout.in_process.resolve()
        if workdir != in_proc_root and in_proc_root in workdir.parents and workdir.name != "":
            shutil.rmtree(workdir, ignore_errors=True)
    except OSError:
        pass
