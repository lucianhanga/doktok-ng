"""Ingestion job endpoints (brief section 22). Tenant-scoped (ADR-0007/0008)."""

from __future__ import annotations

import os
import shutil
import threading
import time
import unicodedata
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Annotated

from doktok_contracts.ports import IngestionJobRepository
from doktok_contracts.schemas import (
    AuditEventType,
    DocumentStatus,
    IngestionJob,
    IngestUploadResult,
    JobStatus,
)
from doktok_core.audit.logger import actor_identity, record_activity
from doktok_core.ingestion.layout import FilesystemLayout
from doktok_core.ingestion.pipeline import reap_stale_upload_parts
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile

from doktok_api.dependencies import (
    Tenant,
    get_audit_repository,
    get_document_repository,
    get_feature_repository,
    get_job_repository,
)

router = APIRouter(prefix="/api/v1/ingestion", tags=["ingestion"])

Repo = Annotated[IngestionJobRepository, Depends(get_job_repository)]

# Bounded chunk size for the streaming upload write (F-12); mirrors the restore preview's pattern.
_UPLOAD_CHUNK = 1024 * 1024  # 1 MiB
# Bound concurrent multipart writes into ingest/ so parallel uploads cannot exhaust fds or disk.
_MAX_CONCURRENT_UPLOADS = 4
# Periodic leftover sweep on upload requests (first request = startup sweep), throttled.
_UPLOAD_PART_REAPER_INTERVAL_SECONDS = 300.0


@contextmanager
def _upload_slot(request: Request) -> Iterator[None]:
    sem: threading.BoundedSemaphore | None = getattr(request.app.state, "upload_semaphore", None)
    if sem is None:
        sem = threading.BoundedSemaphore(_MAX_CONCURRENT_UPLOADS)
        request.app.state.upload_semaphore = sem
    if not sem.acquire(blocking=False):
        raise HTTPException(
            status_code=429,
            detail="too many concurrent uploads; please retry shortly",
            headers={"Retry-After": "5"},
        )
    try:
        yield
    finally:
        sem.release()


def _maybe_reap_upload_parts(ingest_dir: Path, request: Request) -> None:
    """Startup + periodic ``.upload-*.part`` reaper (throttled, age-guarded inside the reaper)."""
    state = request.app.state
    now = time.monotonic()
    last = getattr(state, "upload_part_reaper_at", None)
    if last is not None and now - last < _UPLOAD_PART_REAPER_INTERVAL_SECONDS:
        return
    state.upload_part_reaper_at = now
    with suppress(OSError):
        reap_stale_upload_parts(ingest_dir)


def _safe_filename(name: str | None) -> str | None:
    """Reduce an uploaded name to a safe basename, or None if it is unusable / path-traversal.

    Leading-dot names (hidden files and reserved ``.upload-*.part`` temps the worker skips or the
    reaper deletes), ``.part`` suffixes and Office ``~$`` lockfiles are rejected (#1222)."""
    base = unicodedata.normalize("NFC", Path(name or "").name).strip()
    if (
        not base
        or base in (".", "..")
        or "/" in base
        or "\\" in base
        or base.startswith((".", "~$"))
        or base.lower().endswith(".part")
    ):
        return None
    return base


def _unique_target(ingest: Path, name: str) -> Path:
    """A non-colliding path in the ingest folder (suffixes the name if it already exists)."""
    target = ingest / name
    if not target.exists():
        return target
    p = Path(name)
    return ingest / f"{p.stem}-{uuid.uuid4().hex[:8]}{p.suffix}"


def _publish_unique(ingest: Path, name: str, tmp: Path) -> Path:
    """Publish ``tmp`` under a collision-free name via atomic hard link without overwriting (#1222).

    ``os.link`` fails with FileExistsError when a concurrent uploader already published ``target``,
    so the link never clobbers an existing file; on collision retry a fresh ``stem-<uuid8>`` suffix.
    """
    p = Path(name)
    for attempt in range(10):
        target = (
            ingest / name if attempt == 0 else ingest / f"{p.stem}-{uuid.uuid4().hex[:8]}{p.suffix}"
        )
        try:
            os.link(tmp, target)
        except FileExistsError:
            continue
        return target
    raise HTTPException(status_code=500, detail="could not allocate a unique filename for upload")


@router.post("/upload", response_model=IngestUploadResult)
async def upload_documents(
    tenant: Tenant,
    request: Request,
    files: Annotated[list[UploadFile], File()],
) -> IngestUploadResult:
    """Accept dropped documents and write them into the tenant's ingest folder for the worker (M14
    #370). Each file is written to a hidden temp name then published with a non-clobbering hard link
    (#1222) - the worker ignores dotfiles, so it never claims a partial upload. Accepts any type
    except dotfiles, ``.part`` suffixes and ``~$`` lockfiles; the pipeline sorts out the rest.

    The copy is STREAMED in bounded chunks (F-12, mirroring the restore preview): a read-then-check
    approach made the whole file RAM-resident before the size cap fired, so the cap is now enforced
    while writing - abort + cleanup as soon as it is crossed."""
    settings = request.app.state.settings
    # Too many files is a batch-level error: refuse the WHOLE drop (you can't pick which to keep),
    # unlike an individual oversized file below, which is rejected on its own so the rest still go.
    if len(files) > settings.max_upload_files:
        raise HTTPException(
            status_code=400,
            detail=(
                f"at most {settings.max_upload_files} files per upload; you sent {len(files)}. "
                "Please split into smaller batches."
            ),
        )
    layout = FilesystemLayout(settings.files_root, tenant.tenant_id)
    layout.ensure()
    _maybe_reap_upload_parts(layout.ingest, request)
    limit = settings.max_request_mb * 1024 * 1024
    accepted: list[str] = []
    rejected: list[str] = []
    with _upload_slot(request):
        for upload in files:
            tmp: Path | None = None
            published = False
            try:
                safe = _safe_filename(upload.filename)
                if safe is None:
                    rejected.append(f"{upload.filename!r}: invalid filename")
                    continue
                tmp = layout.ingest / f".upload-{uuid.uuid4().hex}.part"
                written = 0
                oversized = False
                with tmp.open("wb") as out:
                    while chunk := await upload.read(_UPLOAD_CHUNK):
                        written += len(chunk)
                        if written > limit:
                            oversized = True
                            break
                        out.write(chunk)
                    if not oversized and written > 0:
                        out.flush()
                        os.fsync(out.fileno())
                if oversized:
                    rejected.append(f"{safe}: exceeds {settings.max_request_mb} MB")
                    continue
                if written == 0:
                    rejected.append(f"{safe}: empty file")
                    continue
                target = _publish_unique(layout.ingest, safe, tmp)
                published = True
                tmp.unlink(missing_ok=True)
                accepted.append(target.name)
                # F-21 (#635): record the HUMAN uploader - the worker's pipeline events carry
                # actor="worker", so without this row "who uploaded this file?" is unanswerable.
                record_activity(
                    get_audit_repository(request),
                    tenant.tenant_id,
                    AuditEventType.DOCUMENT_UPLOADED,
                    actor=actor_identity(tenant),
                    actor_kind="user",
                    doc_filename=target.name,
                )
            finally:
                # Client abort (ClientDisconnect / CancelledError) or a disk/DB error used to leak
                # the .upload-*.part file and leave UploadFile's spooled temp unclosed.
                await upload.close()
                if not published and tmp is not None:
                    with suppress(OSError):
                        tmp.unlink(missing_ok=True)
    return IngestUploadResult(accepted=accepted, rejected=rejected)


@router.get("/jobs", response_model=list[IngestionJob])
def list_jobs(
    tenant: Tenant,
    repo: Repo,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[IngestionJob]:
    return repo.list_jobs(tenant.tenant_id, limit=limit, offset=offset)


@router.get("/jobs/{job_id}", response_model=IngestionJob)
def get_job(job_id: str, tenant: Tenant, repo: Repo) -> IngestionJob:
    job = repo.get(tenant.tenant_id, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return job


@router.post("/jobs/{job_id}/retry", response_model=IngestionJob)
def retry_job(job_id: str, tenant: Tenant, request: Request, repo: Repo) -> IngestionJob:
    """Manually requeue a failed/quarantined job (#848).

    Jobs linked to a failed/quarantined document row re-extract that document in place through
    the exact same staged path as the document Re-ingest button (#1219), preserving its id and
    never moving files out from under a tombstone. Jobs without a document row fall back to the
    legacy re-queue (moving the stranded file back into the tenant ingest folder)."""
    job = repo.get(tenant.tenant_id, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    if job.status not in (JobStatus.FAILED, JobStatus.QUARANTINED):
        raise HTTPException(
            status_code=409,
            detail=f"only failed/quarantined jobs can be retried (status: {job.status})",
        )
    src = Path(job.source_path)
    if job.document_id:
        from doktok_api.routers.documents import (
            _resolve_original_file,
            queue_document_reextract,
        )

        doc_repo = get_document_repository(request)
        document = doc_repo.get(tenant.tenant_id, job.document_id)
        if (
            request.app.state.settings.staged_ingestion
            and document is not None
            and document.status
            in (
                DocumentStatus.FAILED,
                DocumentStatus.QUARANTINED,
            )
        ):
            try:
                _resolve_original_file(document, Path(request.app.state.settings.files_root))
            except HTTPException:
                pass
            else:
                audit = get_audit_repository(request)
                queue_document_reextract(
                    request,
                    tenant,
                    document,
                    doc_repo,
                    get_feature_repository(request),
                    audit,
                    description=f"Re-ingested from job retry ({job.error_code or job.status})",
                )
                return job
    if not src.is_file():
        raise HTTPException(
            status_code=409,
            detail="the source file no longer exists on the server - re-upload it",
        )
    settings = request.app.state.settings
    layout = FilesystemLayout(settings.files_root, tenant.tenant_id)
    layout.ensure()
    original = Path(str(job.metadata.get("original_ingest_path") or src.name)).name
    safe = _safe_filename(original) or f"retry-{job.id[:8]}{src.suffix}"
    target = _unique_target(layout.ingest, safe)
    shutil.move(str(src), target)  # same volume: atomic rename, no partial copies
    record_activity(
        get_audit_repository(request),
        tenant.tenant_id,
        AuditEventType.DOCUMENT_UPLOADED,
        actor=actor_identity(tenant),
        actor_kind="user",
        doc_filename=target.name,
        description=f"retried after {job.error_code or job.status}",
    )
    return job


@router.delete("/jobs/{job_id}", status_code=204)
def dismiss_job(job_id: str, tenant: Tenant, repo: Repo) -> Response:
    """Delete a TERMINAL job row (tombstone cleanup, #848): failed/quarantined tombstones whose
    source file is long gone would otherwise pin the Overview's in-flight list forever. In-flight
    jobs are refused - deleting one would orphan the running pipeline."""
    job = repo.get(tenant.tenant_id, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    terminal = {JobStatus.ACTIVE, JobStatus.FAILED, JobStatus.QUARANTINED, JobStatus.DUPLICATE}
    if job.status not in terminal:
        raise HTTPException(
            status_code=409,
            detail=f"only finished jobs can be dismissed (status: {job.status})",
        )
    repo.delete(tenant.tenant_id, job_id)
    return Response(status_code=204)
