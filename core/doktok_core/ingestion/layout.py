"""Per-tenant document lifecycle filesystem layout (ADR-0004, ADR-0007, brief section 10).

Each tenant gets its own lifecycle tree rooted at ``{files_root}/{tenant_id}/`` so a dropped file's
owner is unambiguous. Pure path computation (stdlib ``pathlib`` only) so it can live in core; the
actual filesystem IO is performed by adapters in storage/filesystem.
"""

from __future__ import annotations

from pathlib import Path

from doktok_core.tenants.ids import validate_tenant_id


class FilesystemLayout:
    """Resolves a tenant's lifecycle folders (ingest, in.process, docs.active/failed, etc.)."""

    def __init__(self, root: str | Path, tenant_id: str, ingest_dir: str = "ingest") -> None:
        validate_tenant_id(tenant_id)
        self.root = Path(root)
        self.tenant_id = tenant_id
        self.base = self.root / tenant_id
        root_resolved = self.root.resolve()
        base_resolved = self.base.resolve()
        if base_resolved.parent != root_resolved or base_resolved == root_resolved:
            raise ValueError(
                f"tenant layout base {base_resolved} escapes storage root {root_resolved}"
            )
        # The intake folder this layout watches. A second layout with ingest_dir="ingest.enhanced"
        # routes a document to the Enhanced re-OCR services, sharing every other lifecycle path.
        self._ingest_dir = ingest_dir

    @property
    def ingest(self) -> Path:
        return self.base / self._ingest_dir

    @property
    def in_process(self) -> Path:
        return self.base / "in.process"

    @property
    def docs_active(self) -> Path:
        return self.base / "docs.active"

    @property
    def docs_failed(self) -> Path:
        return self.base / "docs.failed"

    @property
    def quarantine(self) -> Path:
        return self.base / "quarantine"

    @property
    def duplicates(self) -> Path:
        return self.base / "duplicates"

    def ensure(self) -> None:
        for path in (
            self.ingest,
            self.in_process,
            self.docs_active,
            self.docs_failed,
            self.quarantine,
            self.duplicates,
        ):
            path.mkdir(parents=True, exist_ok=True)

    def job_workdir(self, job_id: str) -> Path:
        return self.in_process / job_id

    def job_source(self, job_id: str, suffix: str = "") -> Path:
        # ``suffix`` (the dropped file's extension) keeps the in-process file openable.
        return self.job_workdir(job_id) / f"source{suffix}"

    def failed_dir(self, job_id: str) -> Path:
        return self.docs_failed / job_id

    def quarantine_dir(self, job_id: str) -> Path:
        return self.quarantine / job_id

    def duplicates_dir(self, job_id: str) -> Path:
        return self.duplicates / job_id

    def active_dir(self, document_id: str) -> Path:
        return self.docs_active / document_id

    def pending_ingest_count(self) -> int:
        """How many files sit in ingest/ awaiting a job (same filter the worker uses to claim)."""
        if not self.ingest.exists():
            return 0
        return sum(1 for p in self.ingest.iterdir() if p.is_file() and not p.name.startswith("."))
