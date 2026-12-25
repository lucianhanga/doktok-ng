# Overview Bars and Pipeline (#920) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Align In-flight feature bars with Stage queues stage hues, switch Stage queues and Pipeline bars to bounded ≤32 adaptive ticks, and populate Pipeline from real document/feature counts (adding document failed/duplicate counts to `/stats`).

**Architecture:** Two SQL counts added to existing `PostgresStatsRepository.summary` and `StatsSummary`; frontend renders fixed 10-slot stage-colored feature bars, a `sampleQueueTicks` pure helper for ≤32 evenly sampled ticks, and a two-group Pipeline fed from `stats` fields. CSS appended at end of `styles.css` enforces `overflow: hidden` + flex-shrink tick geometry.

**Tech Stack:** Python (Pydantic schemas, psycopg repository, pytest) and React/TypeScript (Vitest, RTL, real-Chrome CDP layout script).

**Spec:** `docs/superpowers/specs/2026-12-25-overview-bars-pipeline-design.md`

## Global Constraints

- Work only in `/Users/lucian.hanga/private/lgit/doktok-ng/.kimi/worktrees/overview-bars-920` on `fix/overview-bars-pipeline-920` (off `origin/main` `8e41a33`).
- User's exact saved mockup selection: `color=stage | bar=ticks | pipelineRows=both | backendStats=yes`.
- Max ticks per Stage queue / Pipeline bar: **32**; `overflow: hidden` (no inner horizontal scrollbar); exact counts always shown in `<strong>` and `aria-label`.
- Per-document feature bar has **10 fixed slots** (`FEATURE_STAGE_ORDER`); no `stage-grad`, no `color-mix` inline styles, no `.seg-running` accent override on stage segments.
- `Stats` new fields are optional in TS (`documents_failed?: number`, `documents_duplicate?: number`) and default to `0` in UI.

## Review Focus

1. `total > 32` queues with mixed states (running/failed tiny counts among hundreds) -> ticks `<= 32` while `aria-label` and `<strong>` keep exact totals; sampling index math never out of bounds (`max <= 0` returns `[]`).
2. Missing ledger rows for some features in `doc.features` -> still renders 10 slots with missing ones as bare-track `pending`, ordered by `FEATURE_STAGE_ORDER` regardless of input order.
3. Older backend `/stats` response without `documents_failed`/`documents_duplicate` -> UI defaults to `0` without crashing or rendering NaN ticks.
4. Narrow phone width (360px) with 32 ticks -> `min-width: 0` + `overflow: hidden` keeps every tick inside its track rect; page `scrollWidth <= viewport`.
5. `StatusLegend` used only on Overview -> updating stage section does not break collapse behavior or other status rows.

---

### Task 1: `/stats` document failed and duplicate counts (backend + contracts + storage)

**Files:**
- Modify: `contracts/doktok_contracts/schemas.py` (`StatsSummary`)
- Modify: `storage/postgres/doktok_storage_postgres/repositories.py` (`summary`)
- Test: `apps/backend/tests/test_stats_api.py`, `storage/postgres/tests/test_stats_integration.py`

**Interfaces:**
- Produces: `StatsSummary.documents_failed: int = 0`, `StatsSummary.documents_duplicate: int = 0` serialized in `GET /api/v1/stats`.

- [ ] **Step 1: Write failing tests**
  - In `test_stats_api.py` give `FakeStatsRepository.summary` `documents_failed=2, documents_duplicate=4` and extend `test_returns_summary` expected body with `"documents_failed": 2, "documents_duplicate": 4`.
  - In `test_stats_integration.py` add `test_summary_counts_failed_and_duplicate_documents` seeding three `Document` rows with statuses `FAILED`, `DUPLICATE`, `ACTIVE` for `TEST_TENANT` and asserting `summary.documents_failed == 1` and `summary.documents_duplicate == 1` (note `summary.documents` counts all rows or active per existing behavior — assert only the new fields).
- [ ] **Step 2: Run tests, verify FAIL**
  Run with worktree `PYTHONPATH` and main checkout `.venv/bin/pytest` on `apps/backend/tests/test_stats_api.py`. Expected: `KeyError` / body mismatch on new fields.
- [ ] **Step 3: Implement schema fields and repository counts**
  Add fields to `StatsSummary`, compute `documents_failed` and `documents_duplicate` via `_scalar` in `summary()` and pass to constructor.
- [ ] **Step 4: Run tests, verify PASS** (`test_stats_api.py` all pass; run integration file — passes if local Postgres reachable else auto-skips). Run `ruff check`, `ruff format --check`, and `mypy` on touched `.py` files. Commit.

---

### Task 2: Stage-hue 10-slot feature bars and legend

**Files:**
- Modify: `apps/ui/src/OverviewPanel.tsx` (`FeatureStageBar`, departed rows in `InFlightList`, remove `CSSProperties` import)
- Modify: `apps/ui/src/StatusLegend.tsx`
- Test: `apps/ui/src/OverviewPanel.test.tsx`, `apps/ui/src/StatusLegend.test.tsx`

**Interfaces:**
- Produces: 10-slot `.stage-seg` bar per doc; classes per spec (`seg-f-<feature>` done, `seg-f-<feature> stage-running-pulse` running, `seg-failed` failed, bare `stage-seg` pending). CSS rules added in Task 3 or here — all bar CSS appended in Task 2 CSS block; Task 3 appends `.queue-bar` tick CSS at end after it.

- [ ] **Step 1: Update/write failing tests**
  - `OverviewPanel.test.tsx`: update `processing documents show per-stage colored segments...` and `a failed stage segment turns red...` to assert 10 `.stage-seg`, exact `seg-f-*` classes on done/running, `stage-running-pulse` on running and no `seg-running` class on it, `seg-failed` on failed, bare track on pending, and zero `.stage-grad`. Assert departed `done` row uses `seg-f-extract`.
  - `StatusLegend.test.tsx`: second test asserts no `blue → green`, labels `Done / running`, `Not reached yet`, `Failed stage` present, and 10 `.status-legend-stage-chip` chips rendered.
- [ ] **Step 2: Run tests, verify FAIL** (`./node_modules/.bin/vitest run src/OverviewPanel.test.tsx src/StatusLegend.test.tsx`).
- [ ] **Step 3: Implement `FeatureStageBar`, departed bar, `StatusLegend`, and feature-bar CSS at end of `styles.css`** per spec (exact selectors and values from spec §1 and §2 CSS block). Remove `CSSProperties` import.
- [ ] **Step 4: Run tests, verify PASS** and `tsc --noEmit` + eslint on touched files. Commit.

---

### Task 3: Adaptive ≤32 ticks bars and two-group Pipeline from real counts

**Files:**
- Modify: `apps/ui/src/api.ts` (`Stats` optional fields)
- Modify: `apps/ui/src/OverviewPanel.tsx` (`sampleQueueTicks`, Stage queues tick rendering, Pipeline groups, KPI `Failed` tile)
- Modify: `apps/ui/src/styles.css` (append `.flow-bar.queue-bar`, `.queue-bar > .queue-seg`, `.pipeline-subhead` rules at very end)
- Modify: `apps/ui/scripts/check-documents-layout.mjs` (mock `/api/v1/stats` + `/api/v1/audit` cleanly; add Overview Advanced large-count containment checks)
- Test: `apps/ui/src/OverviewPanel.test.tsx`

**Interfaces:**
- Produces: `export function sampleQueueTicks<T>(items: readonly T[], max = 32): T[]`; `Stats.documents_failed?: number`, `Stats.documents_duplicate?: number`.

- [ ] **Step 1: Update/write failing tests**
  - Add unit test for `sampleQueueTicks` (`[]` for empty or `max=0`; identity for `<= max`; length 32 and first item included for 715 items).
  - Update advanced Overview test (around lines 140–180): fixture with `documents_processing_features: 12`, `pending_ingest: 9`, `documents_pending_features: 3`, `documents_failed: 2`, `documents_duplicate: 4`, `stage_queues` with sums for Feature tasks. Assert subheads `Documents & files` and `Feature tasks` present; rows `Processing` (12 ticks `seg-processing`), `Files waiting intake` (9 ticks), `Needs attention` (3), `Failed (docs)` (2 `seg-failed`), `Duplicates (docs)` (4); Feature tasks rows `Running tasks`, `Queued now`, `Blocked upstream`, `Failed tasks` with exact sums and accessible labels `${label}: ${count}`. Update `Waiting`/`Failed` assertions elsewhere in file accordingly (KPI tile `Failed` now uses `documents_failed`).
  - Update `refresh updates Pipeline values...` to `Files waiting intake` and `pending_ingest` tick counts.
  - Add large-count test: `Processing` count 1200 -> `.queue-seg` length 32 and `aria-label` `"Processing: 1200"`; Stage queue total 715 -> `.queue-seg` length 32 while `strong` text `715` and summary label has exact counts; older stats without `documents_failed`/`documents_duplicate` renders `0` without crashing.
- [ ] **Step 2: Run tests, verify FAIL** (`./node_modules/.bin/vitest run src/OverviewPanel.test.tsx`).
- [ ] **Step 3: Implement `sampleQueueTicks`, bars, Pipeline groups, KPI Failed, and CSS** per spec.
- [ ] **Step 4: Run unit suites, build, and extend real-Chrome checks**
  - Full `./node_modules/.bin/vitest run`, `./node_modules/.bin/tsc -b`, `./node_modules/.bin/eslint .`, `./node_modules/.bin/vite build` from `apps/ui`.
  - In `check-documents-layout.mjs` add mock `apiResponse` entries for `/api/v1/stats` (large queue totals, `documents_processing_features: 73`, `documents_failed: 4`, `documents_duplicate: 18`) and `/api/v1/audit` (`[]`) so Overview renders cleanly; append Overview Advanced checks at desktop 1280 and phone 360 (Advanced mode, `#/overview`, `waitFor` `.pipeline-total-row` count `>= 19`): every child rect inside every `.queue-bar` and `.stage-bar` rect, `<= 32` ticks per `.queue-bar`, `Processing` Pipeline row has `73`, `Failed (docs)` has `4`, `Duplicates (docs)` has `18`, page `scrollWidth` fits viewport. `capture` screenshots and review with `ReadMediaFile`. Run script until green (`Documents layout and real-App checks passed.`).
- [ ] **Step 5: Commit.**

## Execution note

User already approved the interactive browser design and chose native inline TDD flow in this session; whole-branch review subagent runs before opening PR. Do NOT merge without user instruction (#916 PR #919 is also open unmerged).
