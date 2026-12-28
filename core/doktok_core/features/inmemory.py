"""In-memory feature ledger for tests and local/dev runs (ADR-0009)."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, cast

from doktok_contracts.ports import DocumentRepository
from doktok_contracts.schemas import DocumentFeature, DocumentStatus, FeatureMetrics, FeatureStatus


class InMemoryFeatureRepository:
    def __init__(
        self,
        active: dict[str, list[str]] | None = None,
        *,
        document_repo: DocumentRepository | None = None,
    ) -> None:
        self.rows: list[DocumentFeature] = []
        # tenant_id -> active document ids, used by ensure_for_active (DB version joins documents).
        self.active = active or {}
        self.document_repo = document_repo
        # Test seam for doc status when no document_repo is wired (defaults to open/active).
        self.doc_statuses: dict[str, str] = {}
        if document_repo is not None and getattr(document_repo, "feature_repo", None) is None:
            cast(Any, document_repo).feature_repo = self

    def fail_open_rows_for_document(self, tenant_id: str, document_id: str, reason: str) -> None:
        """Mirror PostgresDocumentRepository.fail closing the document's feature rows."""
        for row in self.rows:
            if (
                row.tenant_id == tenant_id
                and row.document_id == document_id
                and row.status in (FeatureStatus.PENDING, FeatureStatus.RUNNING, FeatureStatus.DONE)
            ):
                row.status = FeatureStatus.FAILED
                row.attempts = row.max_attempts
                row.next_attempt_at = None
                row.last_error = reason
                row.updated_at = datetime.now()

    def _find(self, tenant_id: str, document_id: str, feature: str) -> DocumentFeature | None:
        for row in self.rows:
            if (
                row.tenant_id == tenant_id
                and row.document_id == document_id
                and row.feature == feature
            ):
                return row
        return None

    def record_done(
        self, tenant_id: str, document_id: str, feature: str, feature_version: int
    ) -> None:
        now = datetime.now()
        row = self._find(tenant_id, document_id, feature)
        if row is None:
            self.rows.append(
                DocumentFeature(
                    id=uuid.uuid4().hex,
                    tenant_id=tenant_id,
                    document_id=document_id,
                    feature=feature,
                    feature_version=feature_version,
                    status=FeatureStatus.DONE,
                    completed_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )
        else:
            row.status = FeatureStatus.DONE
            row.feature_version = feature_version
            row.attempts = 0
            row.last_error = None
            row.completed_at = now

    def ensure_for_active(self, tenant_id: str, features: list[tuple[str, int]]) -> int:
        affected = 0
        now = datetime.now()
        for document_id in self.active.get(tenant_id, []):
            for name, version in features:
                row = self._find(tenant_id, document_id, name)
                if row is None:
                    self.rows.append(
                        DocumentFeature(
                            id=uuid.uuid4().hex,
                            tenant_id=tenant_id,
                            document_id=document_id,
                            feature=name,
                            feature_version=version,
                            created_at=now,
                            updated_at=now,
                        )
                    )
                    affected += 1
                elif row.status is FeatureStatus.DONE and row.feature_version < version:
                    row.status = FeatureStatus.PENDING
                    row.feature_version = version
                    row.attempts = 0
                    row.last_attempt_at = None
                    row.completed_at = None
                    row.run_started_at = now
                    row.updated_at = now
                    affected += 1
            # 'extract' is the inline activation marker (the 'text' badge), not a reconciler
            # processor, so the loop never seeds it. An active document IS extracted, so ensure a
            # done extract row exists for any active doc missing it - the badge self-heals.
            if self._find(tenant_id, document_id, "extract") is None:
                self.rows.append(
                    DocumentFeature(
                        id=uuid.uuid4().hex,
                        tenant_id=tenant_id,
                        document_id=document_id,
                        feature="extract",
                        feature_version=1,
                        status=FeatureStatus.DONE,
                        completed_at=now,
                        created_at=now,
                        updated_at=now,
                        run_started_at=now,
                    )
                )
                affected += 1
        return affected

    def seed_for_document(
        self, tenant_id: str, document_id: str, stages: list[tuple[str, int]]
    ) -> int:
        now = datetime.now()
        affected = 0
        for name, version in stages:
            if self._find(tenant_id, document_id, name) is None:
                self.rows.append(
                    DocumentFeature(
                        id=uuid.uuid4().hex,
                        tenant_id=tenant_id,
                        document_id=document_id,
                        feature=name,
                        feature_version=version,
                        created_at=now,
                        updated_at=now,
                        run_started_at=now,
                    )
                )
                affected += 1
        return affected

    def claim_next(
        self,
        tenant_id: str,
        *,
        now: datetime,
        reclaim_before: datetime,
        dependencies: Sequence[tuple[str, str]] = (),
        lane_limits: Mapping[str, int] | None = None,
        lane_groups: Mapping[str, str] | None = None,
        lane_group_limits: Mapping[str, int] | None = None,
        only_features: Sequence[str] | None = None,
    ) -> DocumentFeature | None:
        wanted = set(only_features or ())
        lane_limits = lane_limits or {}
        lane_groups = lane_groups or {}
        lane_group_limits = lane_group_limits or {}
        prereqs: dict[str, set[str]] = {}
        for feature, prereq in dependencies:
            prereqs.setdefault(feature, set()).add(prereq)
        # Features that ARE prerequisites of others (e.g. extract) unblock the most downstream work.
        prereq_features = {prereq for _, prereq in dependencies}

        # Parity with the Postgres adapter: crash-bound the reclaim loop - a stale running row that
        # exhausted its attempts is failed, never reclaimed (#850).
        for row in self.rows:
            if (
                row.tenant_id == tenant_id
                and row.status is FeatureStatus.RUNNING
                and row.attempts >= row.max_attempts
                and row.last_attempt_at is not None
                and row.last_attempt_at < reclaim_before
            ):
                row.status = FeatureStatus.FAILED
                row.last_error = "attempts exhausted: never ran to completion (likely crashed/OOM)"
                row.next_attempt_at = None
                self._mark_upstream_dependents_failed(
                    row.tenant_id, row.document_id, row.feature, dependencies
                )

        def running_count(feature: str) -> int:
            return sum(
                1
                for r in self.rows
                if r.tenant_id == tenant_id
                and r.feature == feature
                and r.status is FeatureStatus.RUNNING
            )

        def group_running(group: str) -> int:
            members = {f for f, g in lane_groups.items() if g == group}
            return sum(
                1
                for r in self.rows
                if r.tenant_id == tenant_id
                and r.feature in members
                and r.status is FeatureStatus.RUNNING
            )

        def lane_open(row: DocumentFeature) -> bool:
            limit = lane_limits.get(row.feature)
            if limit is not None and running_count(row.feature) >= limit:
                return False
            group = lane_groups.get(row.feature)
            if group is not None:
                cap = lane_group_limits.get(group)
                if cap is not None and group_running(group) >= cap:
                    return False
            return True

        def ready(row: DocumentFeature) -> bool:
            # Every prerequisite of this feature must have a 'done' row on the same document.
            for prereq in prereqs.get(row.feature, set()):
                if not any(
                    r.tenant_id == tenant_id
                    and r.document_id == row.document_id
                    and r.feature == prereq
                    and r.status is FeatureStatus.DONE
                    for r in self.rows
                ):
                    return False
            return True

        # Prerequisite stages first (they unblock downstream rows), then FIFO by creation.
        ordered = sorted(
            (r for r in self.rows if r.tenant_id == tenant_id),
            key=lambda r: (r.feature not in prereq_features, r.created_at),
        )
        for row in ordered:
            if wanted and row.feature not in wanted:
                continue
            due = (
                (row.status is FeatureStatus.PENDING and row.attempts < row.max_attempts)
                or (
                    row.status is FeatureStatus.FAILED
                    and row.attempts < row.max_attempts
                    and (row.next_attempt_at is None or row.next_attempt_at <= now)
                )
                or (
                    row.status is FeatureStatus.RUNNING
                    and row.attempts < row.max_attempts
                    and row.last_attempt_at is not None
                    and row.last_attempt_at < reclaim_before
                )
            )
            if due and ready(row) and lane_open(row):
                row.status = FeatureStatus.RUNNING
                row.attempts += 1
                row.last_attempt_at = now
                return row.model_copy(deep=True)
        return None

    def mark_done(
        self,
        feature_id: str,
        *,
        feature_version: int,
        metrics: FeatureMetrics | None = None,
        expected_attempts: int | None = None,
    ) -> bool:
        for row in self.rows:
            if row.id == feature_id:
                if expected_attempts is not None and not (
                    row.status is FeatureStatus.RUNNING and row.attempts == expected_attempts
                ):
                    return False
                row.status = FeatureStatus.DONE
                row.feature_version = feature_version
                row.last_error = None
                row.completed_at = datetime.now()
                if metrics is not None:
                    row.metrics = metrics
                return True
        return False

    def feature_counts_for_documents(
        self, tenant_id: str, document_ids: list[str]
    ) -> dict[str, tuple[int, int]]:
        wanted = set(document_ids)
        counts: dict[str, tuple[int, int]] = {}
        for row in self.rows:
            if row.tenant_id != tenant_id or row.document_id not in wanted:
                continue
            done, failed = counts.get(row.document_id, (0, 0))
            if row.status is FeatureStatus.DONE:
                done += 1
            elif row.status is FeatureStatus.FAILED:
                failed += 1
            counts[row.document_id] = (done, failed)
        return counts

    def mark_failed(
        self,
        feature_id: str,
        *,
        error: str,
        next_attempt_at: datetime,
        terminal: bool = False,
        expected_attempts: int | None = None,
        dependencies: Sequence[tuple[str, str]] = (),
    ) -> bool:
        for row in self.rows:
            if row.id == feature_id:
                if expected_attempts is not None and not (
                    row.status is FeatureStatus.RUNNING and row.attempts == expected_attempts
                ):
                    return False
                row.status = FeatureStatus.FAILED
                row.last_error = error
                if terminal:
                    row.attempts = row.max_attempts
                    row.next_attempt_at = None
                elif row.attempts >= row.max_attempts:
                    row.next_attempt_at = None
                else:
                    row.next_attempt_at = next_attempt_at
                row.updated_at = datetime.now()
                if row.attempts >= row.max_attempts and dependencies:
                    self._mark_upstream_dependents_failed(
                        row.tenant_id, row.document_id, row.feature, dependencies
                    )
                return True
        return False

    def heartbeat(
        self, feature_id: str, *, expected_attempts: int, at: datetime | None = None
    ) -> bool:
        for row in self.rows:
            if row.id == feature_id:
                if not (row.status is FeatureStatus.RUNNING and row.attempts == expected_attempts):
                    return False
                stamp = at if at is not None else datetime.now()
                row.last_attempt_at = stamp
                row.updated_at = stamp
                return True
        return False

    def _mark_upstream_dependents_failed(
        self,
        tenant_id: str,
        document_id: str,
        root_feature: str,
        dependencies: Sequence[tuple[str, str]],
    ) -> None:
        if not dependencies:
            return
        descendants = {root_feature}
        frontier = [root_feature]
        while frontier:
            current = frontier.pop()
            for feat, prereq in dependencies:
                if prereq == current and feat not in descendants:
                    descendants.add(feat)
                    frontier.append(feat)
        descendants.discard(root_feature)
        reason = f"upstream_failed:{root_feature}: prerequisite {root_feature} failed terminally"
        for row in self.rows:
            if (
                row.tenant_id == tenant_id
                and row.document_id == document_id
                and row.feature in descendants
                and row.status in (FeatureStatus.PENDING, FeatureStatus.RUNNING)
            ):
                row.status = FeatureStatus.FAILED
                row.attempts = row.max_attempts
                row.next_attempt_at = None
                row.last_error = reason
                row.updated_at = datetime.now()

    def list_for_document(self, tenant_id: str, document_id: str) -> list[DocumentFeature]:
        return [
            row.model_copy(deep=True)
            for row in self.rows
            if row.tenant_id == tenant_id and row.document_id == document_id
        ]

    def list_for_tenant(self, tenant_id: str, *, limit: int = 2000) -> list[DocumentFeature]:
        rows = [r.model_copy(deep=True) for r in self.rows if r.tenant_id == tenant_id]
        rows.sort(key=lambda r: (r.document_id, r.feature))
        return rows[:limit]

    def documents_with_open_features(self, tenant_id: str) -> set[str]:
        return {
            r.document_id
            for r in self.rows
            if r.tenant_id == tenant_id
            and r.status in (FeatureStatus.PENDING, FeatureStatus.RUNNING)
        }

    def list_for_documents(self, tenant_id: str, document_ids: list[str]) -> list[DocumentFeature]:
        wanted = set(document_ids)
        rows = [
            r.model_copy(deep=True)
            for r in self.rows
            if r.tenant_id == tenant_id and r.document_id in wanted
        ]
        rows.sort(key=lambda r: (r.document_id, r.feature))
        return rows

    def reset(self, tenant_id: str, document_id: str, feature: str) -> bool:
        row = self._find(tenant_id, document_id, feature)
        if row is None or row.status is FeatureStatus.RUNNING:
            return False  # never reset a running row: the attempt would double-run on stale data
        if not self._doc_allows_reset(tenant_id, document_id):
            return False
        self._apply_pending_reset(row)
        return True

    def reset_all_for_document(
        self, tenant_id: str, document_id: str, stages: Sequence[tuple[str, int]]
    ) -> int:
        """Seed missing ``stages`` and bulk-reset all document rows to ``pending`` (#1219)."""
        self.seed_for_document(tenant_id, document_id, list(stages))
        affected = 0
        for row in self.rows:
            if row.tenant_id == tenant_id and row.document_id == document_id:
                self._apply_pending_reset(row)
                affected += 1
        return affected

    def _apply_pending_reset(self, row: DocumentFeature) -> None:
        now = datetime.now()
        row.status = FeatureStatus.PENDING
        row.attempts = 0
        row.last_error = None
        row.next_attempt_at = None
        row.last_attempt_at = None
        row.completed_at = None
        row.run_started_at = now
        row.updated_at = now

    def _doc_allows_reset(self, tenant_id: str, document_id: str) -> bool:
        if self.document_repo is not None:
            doc = self.document_repo.get(tenant_id, document_id)
            return doc is not None and doc.status in (
                DocumentStatus.PROCESSING,
                DocumentStatus.ACTIVE,
            )
        status = self.doc_statuses.get(document_id)
        if status is not None:
            return status in (DocumentStatus.PROCESSING.value, DocumentStatus.ACTIVE.value)
        return True

    def requeue_running(self, tenant_id: str, *, reclaim_before: datetime) -> int:
        n = 0
        for row in self.rows:
            if (
                row.tenant_id == tenant_id
                and row.status is FeatureStatus.RUNNING
                and row.attempts < row.max_attempts
                and (row.last_attempt_at is None or row.last_attempt_at < reclaim_before)
            ):
                row.status = FeatureStatus.PENDING
                row.last_attempt_at = None
                n += 1
        return n
