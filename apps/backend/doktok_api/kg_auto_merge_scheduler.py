"""In-process scheduled KG duplicate auto-merge with live progress state (#1064).

Runs inside the backend API process (which is a single uvicorn process in production) so the
status endpoint can report exact ``running`` / ``run_progress`` / ``next_run_at`` state and the
Duplicates UI can refresh groups only when a background pass actually finished.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

from doktok_contracts.ports import AuditLogRepository, KnowledgeGraphRepository
from doktok_core.knowledge_graph.resolver import (
    AUTO_UNITE_MIN_SURVIVOR_SHARE_EXCLUSIVE,
    AUTO_UNITE_MIN_TOTAL_DOCS_EXCLUSIVE,
    AutoUniteSummary,
    auto_fold_exact_orgs,
    is_resolution_running,
    run_auto_unite_pass,
)

logger = logging.getLogger("doktok.api.kg_auto_merge")

BASE_INTERVAL_SECONDS = 60.0
SLOW_THRESHOLD_SECONDS = 30.0
SLOW_INTERVAL_SECONDS = 180.0


@dataclass
class _TenantRunState:
    running: bool = False
    run_phase: str | None = None
    run_progress: float = 0.0
    run_started_at: float | None = None
    next_run_at: float | None = None
    interval_seconds: float = BASE_INTERVAL_SECONDS
    last_duration_ms: int | None = None
    last_finished_at: float | None = None
    last_scheduled_finished_at: float | None = None
    last_merged_groups: int = 0
    last_merged_aliases: int = 0
    last_trigger: str | None = None
    last_error: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


class KgAutoMergeScheduler:
    def __init__(
        self,
        tenant_ids: Sequence[str],
        kg_factory: Callable[[], KnowledgeGraphRepository],
        audit_factory: Callable[[], AuditLogRepository],
        *,
        enabled: bool = True,
        base_interval_seconds: float = BASE_INTERVAL_SECONDS,
        slow_threshold_seconds: float = SLOW_THRESHOLD_SECONDS,
        slow_interval_seconds: float = SLOW_INTERVAL_SECONDS,
    ) -> None:
        self._tenant_ids = list(dict.fromkeys(tenant_ids))
        self._kg_factory = kg_factory
        self._audit_factory = audit_factory
        self._enabled = enabled
        self._base_interval_seconds = base_interval_seconds
        self._slow_threshold_seconds = slow_threshold_seconds
        self._slow_interval_seconds = slow_interval_seconds
        self._states = {tid: _TenantRunState() for tid in self._tenant_ids}
        self._states_guard = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def _state_for(self, tenant_id: str) -> _TenantRunState:
        with self._states_guard:
            state = self._states.get(tenant_id)
            if state is None:
                state = _TenantRunState()
                self._states[tenant_id] = state
            return state

    def run_tracked(
        self,
        tenant_id: str,
        *,
        trigger: str,
        actor: str,
        actor_kind: str,
        min_docs_exclusive: int = AUTO_UNITE_MIN_TOTAL_DOCS_EXCLUSIVE,
        min_survivor_share_exclusive: float = AUTO_UNITE_MIN_SURVIVOR_SHARE_EXCLUSIVE,
        max_groups_per_run: int = 100,
        kg: KnowledgeGraphRepository | None = None,
        audit: AuditLogRepository | None = None,
    ) -> AutoUniteSummary:
        state = self._state_for(tenant_id)
        if not state.lock.acquire(blocking=False):
            raise RuntimeError("kg_resolution_busy")

        try:
            started_at = time.time()
            start_perf = time.perf_counter()
            with self._states_guard:
                state.running = True
                state.run_phase = "planning"
                state.run_progress = 0.05
                state.run_started_at = started_at
                state.last_trigger = trigger
                state.last_error = None

            def _on_progress(done: int, total: int) -> None:
                frac = 0.1 + 0.88 * (done / total) if total > 0 else 0.9
                with self._states_guard:
                    state.run_phase = "folding" if total > 0 else "planning"
                    state.run_progress = round(min(0.98, frac), 4)

            try:
                summary = run_auto_unite_pass(
                    kg if kg is not None else self._kg_factory(),
                    audit if audit is not None else self._audit_factory(),
                    tenant_id,
                    min_docs_exclusive=min_docs_exclusive,
                    min_survivor_share_exclusive=min_survivor_share_exclusive,
                    actor=actor,
                    actor_kind=actor_kind,
                    trigger=trigger,
                    max_groups_per_run=max_groups_per_run,
                    on_progress=_on_progress,
                )
                try:
                    org_folded = auto_fold_exact_orgs(
                        kg if kg is not None else self._kg_factory(),
                        tenant_id,
                        actor="kg-auto-merge-worker" if actor == "system" else actor,
                    )
                    if org_folded:
                        logger.info(
                            "kg auto-merge (%s): folded %d obvious ORG alias(es)",
                            trigger,
                            org_folded,
                        )
                except Exception as exc:  # noqa: BLE001 - never fail person auto-merge on ORG pass
                    logger.warning("obvious ORG auto-fold skipped: %s", exc)
            except RuntimeError as exc:
                duration_s = time.perf_counter() - start_perf
                self._finish_run(state, trigger, duration_s, busy="kg_resolution_busy" in str(exc))
                if "kg_resolution_busy" in str(exc):
                    logger.info("kg auto-merge skipped for tenant %s (resolution busy)", tenant_id)
                raise
            except Exception as exc:
                duration_s = time.perf_counter() - start_perf
                self._finish_run(state, trigger, duration_s, error=str(exc)[:300])
                raise

            duration_s = time.perf_counter() - start_perf
            with self._states_guard:
                self._apply_timing_locked(state, trigger, duration_s)
                state.last_merged_groups = summary.merged_groups
                state.last_merged_aliases = summary.merged_aliases
            if summary.merged_groups:
                logger.info(
                    "kg auto-merge (%s): folded %d alias(es) across %d group(s) for tenant %s",
                    trigger,
                    summary.merged_aliases,
                    summary.merged_groups,
                    tenant_id,
                )
            return summary
        finally:
            state.lock.release()

    def _finish_run(
        self,
        state: _TenantRunState,
        trigger: str,
        duration_s: float,
        *,
        error: str | None = None,
        busy: bool = False,
    ) -> None:
        with self._states_guard:
            if busy:
                # Retry soon once the competing resolution pass finishes; keep prior results.
                now = time.time()
                state.running = False
                state.run_phase = None
                state.run_progress = 0.0
                state.run_started_at = None
                state.next_run_at = now + 15.0
                state.last_error = None
                return
            self._apply_timing_locked(state, trigger, duration_s)
            state.last_error = error

    def _apply_timing_locked(self, state: _TenantRunState, trigger: str, duration_s: float) -> None:
        now = time.time()
        state.running = False
        state.run_phase = None
        state.run_progress = 0.0
        state.run_started_at = None
        state.last_duration_ms = max(0, int(round(duration_s * 1000)))
        state.last_finished_at = now
        state.interval_seconds = (
            self._slow_interval_seconds
            if duration_s > self._slow_threshold_seconds
            else self._base_interval_seconds
        )
        state.next_run_at = now + state.interval_seconds
        if trigger == "schedule":
            state.last_scheduled_finished_at = now

    def snapshot(self, tenant_id: str) -> dict[str, Any]:
        state = self._state_for(tenant_id)
        with self._states_guard:
            return {
                "running": state.running,
                "run_phase": state.run_phase,
                "run_progress": state.run_progress,
                "run_started_at": state.run_started_at,
                "next_run_at": state.next_run_at,
                "server_time": time.time(),
                "interval_seconds": state.interval_seconds,
                "guard_active": is_resolution_running(),
                "last_duration_ms": state.last_duration_ms,
                "last_finished_at": state.last_finished_at,
                "last_scheduled_finished_at": state.last_scheduled_finished_at,
                "last_merged_groups": state.last_merged_groups,
                "last_merged_aliases": state.last_merged_aliases,
                "last_trigger": state.last_trigger,
                "last_error": state.last_error,
                "enabled": self._enabled,
            }

    def start_background(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        now = time.time()
        for state in self._states.values():
            if state.next_run_at is None:
                state.next_run_at = now + min(10.0, self._base_interval_seconds)
        self._thread = threading.Thread(
            target=self._loop,
            name="kg-auto-merge-scheduler",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)

    def _loop(self) -> None:
        while not self._stop_event.is_set():
            now = time.time()
            if self._enabled:
                due = [
                    tid
                    for tid in self._tenant_ids
                    if (st := self._state_for(tid)).next_run_at is not None
                    and st.next_run_at <= now
                    and not st.running
                ]
                for tid in due:
                    if self._stop_event.is_set():
                        break
                    try:
                        self.run_tracked(
                            tid,
                            trigger="schedule",
                            actor="kg-auto-merge-worker",
                            actor_kind="worker",
                        )
                    except RuntimeError as exc:
                        if "kg_resolution_busy" not in str(exc):
                            logger.exception("scheduled kg auto-merge failed for tenant %s", tid)
                    except Exception:  # noqa: BLE001 - loop must survive per-tenant failures
                        logger.exception("scheduled kg auto-merge failed for tenant %s", tid)
            self._stop_event.wait(1.0)


def get_or_create_scheduler(app: Any) -> KgAutoMergeScheduler:
    existing = getattr(app.state, "kg_auto_merge_scheduler", None)
    if isinstance(existing, KgAutoMergeScheduler):
        return existing

    from doktok_storage_postgres import (
        Database,
        PostgresAuditLogRepository,
        PostgresKnowledgeGraphRepository,
    )

    from doktok_api.dependencies import _DB_LOCK, open_database

    settings = app.state.settings
    registry = app.state.registry

    def _database() -> Database:
        database = getattr(app.state, "database", None)
        if database is None:
            with _DB_LOCK:
                database = getattr(app.state, "database", None)
                if database is None:
                    database = open_database(settings)
                    app.state.database = database
        return database

    def _kg() -> KnowledgeGraphRepository:
        if registry.is_registered(KnowledgeGraphRepository):
            return cast(KnowledgeGraphRepository, registry.resolve(KnowledgeGraphRepository))
        repo = PostgresKnowledgeGraphRepository(_database())
        registry.register(KnowledgeGraphRepository, repo)
        return repo

    def _audit() -> AuditLogRepository:
        if registry.is_registered(AuditLogRepository):
            return cast(AuditLogRepository, registry.resolve(AuditLogRepository))
        repo = PostgresAuditLogRepository(_database())
        registry.register(AuditLogRepository, repo)
        return repo

    scheduler = KgAutoMergeScheduler(
        sorted(set(settings.tenant_tokens.values())),
        _kg,
        _audit,
        enabled=settings.kg_auto_merge,
        base_interval_seconds=settings.kg_auto_merge_interval_seconds,
    )
    app.state.kg_auto_merge_scheduler = scheduler
    return scheduler
