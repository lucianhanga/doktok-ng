"""Feature reconciler: drive every active document to have every feature done (ADR-0009).

A stateless control loop. All state lives in the ``FeatureRepository`` ledger, and work is claimed
with SKIP-LOCKED semantics, so any number of worker instances can run this concurrently without
double-processing. Crashes are recovered via lease reclamation; failures retry with backoff.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

from doktok_contracts.media import LlmUsage
from doktok_contracts.ports import (
    AuditLogRepository,
    DocumentRepository,
    FeatureProcessor,
    FeatureRepository,
)
from doktok_contracts.schemas import (
    AuditEventType,
    DocumentFeature,
    DocumentStatus,
    FeatureMetrics,
)

from doktok_core.audit.logger import record_activity

logger = logging.getLogger("doktok.features")


def _utcnow() -> datetime:
    return datetime.now(UTC)


class FeatureReconciler:
    def __init__(
        self,
        feature_repo: FeatureRepository,
        processors: Sequence[FeatureProcessor],
        tenant_ids: Sequence[str],
        *,
        backoff_base_seconds: float = 30.0,
        # Above the worst-case feature runtime (an LLM extractor can do a primary + repair call,
        # each up to the ~600s Ollama timeout), so a slow-but-alive processor is not reclaimed and
        # double-run before it finishes.
        lease_seconds: float = 1800.0,
        max_per_pass: int = 1000,
        concurrency: int = 1,
        # Per-stage WIP lanes (#848): each feature is its own queue. lane_limits caps concurrent
        # runs per feature; lane_groups/lane_group_limits add a SHARED budget across features
        # (e.g. every LLM-backed feature in the 'llm' group totals <= N external calls).
        lane_limits: Mapping[str, int] | None = None,
        lane_groups: Mapping[str, str] | None = None,
        lane_group_limits: Mapping[str, int] | None = None,
        poll_interval_seconds: float = 1.0,
        heartbeat_interval_seconds: float = 60.0,
        clock: Callable[[], datetime] = _utcnow,
        audit_log: AuditLogRepository | None = None,
        document_repo: DocumentRepository | None = None,
    ) -> None:
        self._repo = feature_repo
        self._audit_log = audit_log
        self._documents = document_repo
        self._processors = {p.name: p for p in processors}
        self._registered = [(p.name, p.version) for p in processors]
        # (feature, prerequisite) edges: a stage is only claimed once each prerequisite is done.
        self._dependencies: tuple[tuple[str, str], ...] = tuple(
            (p.name, prereq) for p in processors for prereq in getattr(p, "dependencies", ())
        )
        self._tenant_ids = list(tenant_ids)
        self._backoff_base = backoff_base_seconds
        self._lease_seconds = lease_seconds
        self._max_per_pass = max_per_pass
        self._concurrency = max(1, int(concurrency))
        self._lane_limits = lane_limits or {}
        self._lane_groups = lane_groups or {}
        self._lane_group_limits = lane_group_limits or {}
        self._clock = clock
        self._poll_interval_seconds = poll_interval_seconds
        self._heartbeat_interval = heartbeat_interval_seconds
        self._active_lock = threading.Lock()
        self._active_count = 0

    def set_processors(self, processors: Sequence[FeatureProcessor]) -> None:
        """Swap the processor set atomically (live AI-settings reload, M13 #371). Plain reference
        reassignment is safe: in-flight lane threads keep the processor they already resolved.
        Feature names/versions are unchanged across a reload - only AI clients differ."""
        self._processors = {p.name: p for p in processors}
        self._registered = [(p.name, p.version) for p in processors]
        self._dependencies = tuple(
            (p.name, prereq) for p in processors for prereq in getattr(p, "dependencies", ())
        )

    def reconcile(self) -> int:
        """One pass over all tenants. Returns how many feature runs completed this pass."""
        processed = 0
        for tenant_id in self._tenant_ids:
            self._repo.ensure_for_active(tenant_id, self._registered)
            processed += self._drain(tenant_id)
        return processed

    def recover_running(self) -> int:
        """Requeue only lease-expired ``running`` feature rows (returns the count).

        Safe with overlapping rolling restarts or multiple workers sharing the DB (#1220): rows
        holding a fresh lease belong to live workers and are left untouched, and rows that already
        exhausted ``max_attempts`` are never resurrected. Recovery beyond startup is handled by
        lease-expiry reclaim in ``claim_next``.
        """
        reclaim_before = self._clock() - timedelta(seconds=self._lease_seconds)
        return sum(
            self._repo.requeue_running(tenant_id, reclaim_before=reclaim_before)
            for tenant_id in self._tenant_ids
        )

    @contextmanager
    def _lease_heartbeat(self, row: DocumentFeature) -> Iterator[threading.Event]:
        """Renew ``row``'s lease in a daemon thread while ``process`` runs (#1220).

        Yields an Event set when a heartbeat observes the claim is no longer ours (reset or
        reclaimed after lease loss), so the caller can discard its stale result."""
        lost = threading.Event()
        stop = threading.Event()
        beat_fn = getattr(self._repo, "heartbeat", None)
        if self._heartbeat_interval <= 0 or not callable(beat_fn):
            yield lost
            return

        def beat() -> None:
            while not stop.wait(self._heartbeat_interval):
                try:
                    ok = beat_fn(row.id, expected_attempts=row.attempts, at=self._clock())
                except Exception:  # noqa: BLE001 - transient heartbeat failure: retry next tick
                    logger.warning("lease heartbeat error for feature row %s", row.id)
                    continue
                if not ok:
                    lost.set()
                    return

        thread = threading.Thread(
            target=beat,
            name=f"lease-hb-{row.feature}-{row.id[:8]}",
            daemon=True,
        )
        thread.start()
        try:
            yield lost
        finally:
            stop.set()
            thread.join(timeout=5.0)

    def _claim(
        self, tenant_id: str, only_features: Sequence[str] | None = None
    ) -> DocumentFeature | None:
        now = self._clock()
        reclaim_before = now - timedelta(seconds=self._lease_seconds)
        return self._repo.claim_next(
            tenant_id,
            now=now,
            reclaim_before=reclaim_before,
            dependencies=self._dependencies,
            lane_limits=self._lane_limits,
            lane_groups=self._lane_groups,
            lane_group_limits=self._lane_group_limits,
            only_features=only_features,
        )

    def _doc_open(self, tenant_id: str, document_id: str) -> bool:
        if self._documents is None:
            return True
        doc = self._documents.get(tenant_id, document_id)
        return doc is not None and doc.status in (DocumentStatus.PROCESSING, DocumentStatus.ACTIVE)

    def _process(self, tenant_id: str, row: DocumentFeature) -> bool:
        processor = self._processors.get(row.feature)
        if processor is None:
            return self._fail_no_processor(tenant_id, row)
        try:
            t0 = time.monotonic()
            with self._lease_heartbeat(row) as lease_lost:
                processor.process(tenant_id, row.document_id)
            if lease_lost.is_set():
                logger.warning(
                    "feature %s lease lost during run for document %s; discarding result",
                    row.feature,
                    row.document_id,
                )
                return False
            # Stage failed the document itself and returned normally (e.g. ExtractStage terminal
            # failure): don't mark the feature done or emit FEATURE_COMPLETED (#911 review).
            if not self._doc_open(tenant_id, row.document_id):
                return False
            duration_ms = round((time.monotonic() - t0) * 1000)
            metrics = self._metrics(processor, duration_ms)
            applied = self._repo.mark_done(
                row.id,
                feature_version=processor.version,
                metrics=metrics,
                expected_attempts=row.attempts,
            )
            if applied is False:
                logger.warning(
                    "ignoring stale mark_done for feature %s (row %s, attempt %d): superseded",
                    row.feature,
                    row.id,
                    row.attempts,
                )
                return False
            details: dict[str, object] = {
                "feature": row.feature,
                "version": processor.version,
                "duration_ms": metrics.duration_ms,
            }
            if metrics.total_tokens:
                details["prompt_tokens"] = metrics.prompt_tokens
                details["answer_tokens"] = metrics.answer_tokens
                details["total_tokens"] = metrics.total_tokens
                if metrics.model:
                    details["model"] = metrics.model
            self._record(
                tenant_id,
                AuditEventType.FEATURE_COMPLETED,
                row,
                severity="info",
                description=f"{row.feature} completed",
                details=details,
            )
            return True
        except Exception as exc:  # noqa: BLE001 - a feature failure retries, never crashes
            if not self._doc_open(tenant_id, row.document_id):
                return False
            backoff = self._backoff_base * (2 ** max(0, row.attempts - 1))
            applied = self._repo.mark_failed(
                row.id,
                error=str(exc),
                next_attempt_at=self._clock() + timedelta(seconds=backoff),
                expected_attempts=row.attempts,
                dependencies=self._dependencies,
            )
            if applied is False:
                logger.warning(
                    "ignoring stale mark_failed for feature %s (row %s, attempt %d): superseded",
                    row.feature,
                    row.id,
                    row.attempts,
                )
                return False
            logger.warning(
                "feature %s failed for document %s (attempt %d): %s",
                row.feature,
                row.document_id,
                row.attempts,
                exc,
            )
            self._record(
                tenant_id,
                AuditEventType.FEATURE_FAILED,
                row,
                severity="error",
                description=f"{row.feature} failed: {exc}"[:240],
                details={"feature": row.feature, "error": str(exc), "attempt": row.attempts},
            )
            return True

    def _fail_no_processor(self, tenant_id: str, row: DocumentFeature) -> bool:
        """Handle a ledger row whose feature has no registered processor (#1219).

        Never mark it done: on re-extract ``extract`` would go green without extracting, downstream
        features would run on stale content, and the document would stay ``processing`` forever.
        Fail the row terminally; when it is ``extract``, also fail the document visibly.
        """
        message = f"no processor registered for feature {row.feature}"
        applied = self._repo.mark_failed(
            row.id,
            error=f"no_processor: {message}",
            next_attempt_at=self._clock(),
            terminal=True,
            expected_attempts=row.attempts,
            dependencies=self._dependencies,
        )
        if applied is False:
            logger.warning(
                "ignoring stale no-processor failure for superseded row %s (feature %s)",
                row.id,
                row.feature,
            )
            return False
        if row.feature == "extract" and self._documents is not None:
            self._documents.fail(
                tenant_id,
                row.document_id,
                error_code="no_processor",
                error_message=message,
            )
        logger.error(
            "feature %s has no registered processor for document %s", row.feature, row.document_id
        )
        self._record(
            tenant_id,
            AuditEventType.FEATURE_FAILED,
            row,
            severity="error",
            description=f"{row.feature} failed: {message}"[:240],
            details={"feature": row.feature, "error": f"no_processor: {message}"},
        )
        return True

    def _metrics(self, processor: FeatureProcessor, duration_ms: int) -> FeatureMetrics:
        """Build the per-run metrics: wall-clock duration always, plus token usage when the
        processor exposes ``get_last_usage()`` (enrichment/embedding features). Best-effort - any
        error reading usage is swallowed so telemetry never breaks reconciliation."""
        usage: LlmUsage | None = None
        getter = getattr(processor, "get_last_usage", None)
        if callable(getter):
            try:
                result = getter()
            except Exception:  # noqa: BLE001 - telemetry must not break the loop
                result = None
            if isinstance(result, LlmUsage):
                usage = result
        if usage is None:
            return FeatureMetrics(duration_ms=duration_ms)
        return FeatureMetrics(
            duration_ms=duration_ms,
            prompt_tokens=usage.prompt_tokens,
            answer_tokens=usage.answer_tokens,
            total_tokens=usage.total_tokens,
            model=getattr(processor, "model", "") or "",
            estimated=usage.estimated,
        )

    def _record(
        self,
        tenant_id: str,
        event_type: AuditEventType,
        row: DocumentFeature,
        *,
        severity: str,
        description: str,
        details: dict[str, object],
    ) -> None:
        """Emit one activity row for a feature run (non-fatal: never breaks reconciliation)."""
        if self._audit_log is None:
            return
        record_activity(
            self._audit_log,
            tenant_id,
            event_type,
            actor="reconciler",
            actor_kind="worker",
            document_id=row.document_id,
            severity=severity,
            phase="enrich",
            description=description,
            record_kind="feature",
            record_id=row.feature,
            details=details,
        )

    def _drain(self, tenant_id: str) -> int:
        if self._concurrency == 1:
            processed = 0
            for _ in range(self._max_per_pass):
                row = self._claim(tenant_id)
                if row is None:
                    break
                if self._process(tenant_id, row):
                    processed += 1
            return processed
        return self._drain_concurrent(tenant_id)

    def _drain_concurrent(self, tenant_id: str) -> int:
        # Several workers each claim a distinct row (FOR UPDATE SKIP LOCKED) and process it; the
        # processors operate on different documents and use thread-safe repos, so this is safe.
        # Each worker stops on its OWN empty claim - never via a shared flag that would abort
        # siblings that could still claim rows in other lanes (#940).
        lock = threading.Lock()
        budget = self._max_per_pass
        processed = 0

        def worker() -> None:
            nonlocal budget, processed
            while True:
                with lock:
                    if budget <= 0:
                        return
                    budget -= 1
                row = self._claim(tenant_id)
                if row is None:
                    return
                counted = self._process(tenant_id, row)
                if counted:
                    with lock:
                        processed += 1

        with ThreadPoolExecutor(max_workers=self._concurrency) as pool:
            for _ in range(self._concurrency):
                pool.submit(worker)
        return processed

    def lane_pools(self) -> list[tuple[str, tuple[str, ...], int]]:
        """Independent worker pools per non-grouped lane and per shared lane group (#940).

        Group pools get ``lane_group_limits[group]`` threads so the shared external-call budget
        is matched by thread count without oversubscription.
        """
        if not self._lane_limits:
            return []
        pools: list[tuple[str, tuple[str, ...], int]] = []
        group_members: dict[str, list[str]] = {}
        for feature, limit in self._lane_limits.items():
            grp = self._lane_groups.get(feature)
            if grp is not None:
                group_members.setdefault(grp, []).append(feature)
            else:
                pools.append((feature, (feature,), max(1, limit)))
        for grp, members in sorted(group_members.items()):
            cap = max(1, self._lane_group_limits.get(grp, 1))
            pools.append((f"group:{grp}", tuple(sorted(members)), cap))
        return pools

    def drain_next(self, features: Sequence[str]) -> int:
        """Claim and process a small bounded batch of rows for ``features`` only (one per tenant
        per round so tenants share fairly; never touches rows of other lanes)."""
        limit = max(1, len(self._tenant_ids)) * 2
        claimed = 0
        for _ in range(limit):
            progressed = False
            for tenant_id in self._tenant_ids:
                row = self._claim(tenant_id, only_features=features)
                if row is None:
                    continue
                claimed += 1
                progressed = True
                with self._active_lock:
                    self._active_count += 1
                try:
                    self._process(tenant_id, row)
                finally:
                    with self._active_lock:
                        self._active_count -= 1
            if not progressed or claimed >= limit:
                break
        return claimed

    def active_count(self) -> int:
        with self._active_lock:
            return self._active_count

    def ensure_seeded(self) -> None:
        """Idempotently seed feature rows for active/processing documents across tenants."""
        for tenant_id in self._tenant_ids:
            try:
                self._repo.ensure_for_active(tenant_id, self._registered)
            except Exception:  # noqa: BLE001 - seeding is retried on next housekeeping tick
                logger.warning("feature seeding failed for tenant %s", tenant_id, exc_info=True)

    def run_lane_loop(
        self, features: Sequence[str], stop: threading.Event
    ) -> None:  # pragma: no cover - long-running loop helper
        while not stop.is_set():
            try:
                processed = self.drain_next(features)
            except Exception:  # noqa: BLE001 - keep the lane worker alive
                logger.exception("lane drain failed for %s", features)
                processed = 0
            stop.wait(0.05 if processed else self._poll_interval_seconds)

    def start_lane_threads(self, stop: threading.Event) -> list[threading.Thread]:
        """Start independent daemon threads per lane pool (used directly by tests)."""
        threads: list[threading.Thread] = []
        for name, features, count in self.lane_pools():
            for i in range(count):
                th = threading.Thread(
                    target=self.run_lane_loop,
                    args=(features, stop),
                    name=f"reconcile-{name}-{i + 1}",
                    daemon=True,
                )
                th.start()
                threads.append(th)
        return threads
