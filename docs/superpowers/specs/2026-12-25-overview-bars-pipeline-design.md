# Overview bars and Pipeline rework design (#920, ticket-approved browser mockup)

## Context
On Overview (Advanced mode) three defects were confirmed in code and on production:
1. `FeatureStageBar` still uses a blue→green `color-mix` gradient for done stages and accent blue `seg-running` for running, while `Stage queues` uses per-stage hues (`seg-f-*`). `StatusLegend` also describes the old blue→green gradient.
2. `Pipeline` reads `stats.jobs` (`ingestion_jobs` status counts, all `active` after intake): `Processing`, `Failed`, and `Duplicates` show 0 on production even with 73 docs processing features and 113 claimable queued feature tasks. `/stats` lacks document-status `failed` and `duplicate` counts.
3. `Pipeline` and `Stage queues` bars render one fixed `flex: 0 0 10px` segment per item inside `overflow-x: auto`, producing inner scrollbars and overflowing segments on large queues.

## Approaches considered (presented in browser mockup; user picked and adjusted)
- Preset A (stage hues + proportional slices), Preset B (semantic status colors + solid bars), Preset C (stage-tint pending map + adaptive ticks) were presented interactively with live `.81` `/stats` numbers and a stress-test toggle. User adjusted and explicitly saved the custom combination below.

## User-approved design (saved verbatim from mockup)
`color=stage | bar=ticks | pipelineRows=both | backendStats=yes` (no extra notes).

### 1. Color model: `stage` (stage hues matching Stage queues)
- Per-document feature bar renders **10 fixed equal slots** ordered by `FEATURE_STAGE_ORDER` (features missing from ledger = `pending`), inside `.stage-bar` (`overflow: hidden`, `flex: 1 1 0; min-width: 0` so slots never overflow):
  - `done`: `stage-seg seg-f-<feature>` (exact stage hue class used by Stage queues).
  - `running`: `stage-seg seg-f-<feature> stage-running-pulse` (stage hue background + `stage-pulse` animation only — does NOT use `.seg-running` which forces accent blue).
  - `failed`: `stage-seg seg-failed` (explicit `.stage-bar .stage-seg.seg-failed` red override).
  - `pending`: `stage-seg` (bare track grey).
  - `title` on each segment stays `<Stage label>: <status>`. No inline `style` colors and no `.stage-grad`.
- Departed ("done") rows in `InFlightList` reuse the same 10-slot stage-hue bar (features present marked `done`), not uniform green.
- `StatusLegend` keeps the top 5 general status rows and replaces the blue→green `stage-grad-demo` / "Stage progress" row with: a 10-chip stage-hue swatch list (`seg-f-*` + stage labels), a `Done / running` state swatch (full stage hue, hint pulsing = running), `Not reached yet` (dark track), and keeps `Failed stage` (red). No `blue → green` text remains.

### 2. Bar style: `ticks` (adaptive discrete ticks, max 32, no scroll)
- Exported pure helper `sampleQueueTicks<T>(items: readonly T[], max = 32): T[]` in `OverviewPanel.tsx`: returns items unchanged when `<= max`, else `max` items at indices `Math.floor((i * items.length) / cap)` for `i` in `0..cap-1` (empty for `max <= 0`).
- `Stage queues`: build item descriptors in order running (`seg-f-<feature>` + `seg-running` pulse class), queued (`seg-f-<feature> seg-queued`), failed (`seg-failed`), blocked (`seg-blocked`); render `sampleQueueTicks(items, 32)` inside `.queue-bar`. Counts (`<strong>` total, `aria-label`, tooltips) always show exact unclipped numbers. Small queues (`total <= 32`) keep exact 1-tick-per-item rendering.
- `Pipeline` single-count rows: render `min(count, 32)` `.queue-seg` ticks with the row's color class; accessible name `<row label>: <count>` and `<strong>{count}</strong>` always show the exact count.
- CSS appended at end of `styles.css`:
  - `.flow-bar.queue-bar { box-sizing: border-box; height: 14px; padding: 0; gap: 2px; align-items: center; background: transparent; overflow: hidden; }` (overrides `overflow-x: auto` and `content-box`).
  - `.queue-bar > .queue-seg { flex: 1 1 0; min-width: 0; max-width: 10px; height: 10px; }` (beats `.flow-bar > i` height).
  - `.stage-bar { overflow: hidden; }`, `.stage-bar .stage-seg { flex: 1 1 0; min-width: 0; }`, `.stage-bar .stage-seg.seg-failed { background: var(--danger); }`, `.stage-bar .stage-seg.stage-running-pulse { animation: stage-pulse 1.6s ease-in-out infinite; }` plus `prefers-reduced-motion` override, and `.pipeline-subhead` styling.

### 3. Pipeline rows: `both` (two compact groups)
Inside `.panel-box.pipeline-totals`, subheads `.pipeline-subhead muted` (`Documents & files`, `Feature tasks`) with rows (`label`, source, tick class):
- `Documents & files`:
  - `Processing` = `stats.documents_processing_features` (`seg-processing`)
  - `Files waiting intake` = `stats.pending_ingest` (`seg-waiting`)
  - `Needs attention` = `stats.documents_pending_features` (`seg-attention`)
  - `Failed (docs)` = `stats.documents_failed ?? 0` (`seg-failed`)
  - `Duplicates (docs)` = `stats.documents_duplicate ?? 0` (`seg-waiting`)
- `Feature tasks` (sums across `stats.stage_queues`):
  - `Running tasks` (`seg-processing`), `Queued now` (`seg-waiting`), `Blocked upstream` (`seg-blocked`), `Failed tasks` (`seg-failed`)
- Keep row wrapper `.pipeline-total-row`, `.pipeline-total-name`, `.queue-bar` `role="region"` `tabIndex={0}` `aria-label="${label}: ${count}"`, and `<strong>{count}</strong>`.
- Advanced KPI `Failed` tile also uses `stats?.documents_failed ?? 0` so tile and Pipeline `Failed (docs)` agree; obsolete `allJobs` non-terminal / duplicate pipeline derivations removed.

### 4. `/stats` backend addition (`backendStats=yes`)
- `StatsSummary` gains `documents_failed: int = 0` and `documents_duplicate: int = 0`.
- `PostgresStatsRepository.summary` counts `documents.status = 'failed'` and `'duplicate'` via `_scalar` (same pattern as neighboring counts).
- `api.ts` `Stats` gains optional `documents_failed?: number` and `documents_duplicate?: number` (default `0` in UI when absent, keeping partial fixtures compatible).

## Non-goals
- No change to intake stage bars (`STAGE_FLOW` jobs with no document) or Pipeline idle/empty-state copy.
- No live `ingest_concurrency` changes; no new colors outside existing tokens and `seg-f-*` palette.

## Verification
- TDD unit tests: backend API serialization + SQL integration test (auto-skips without DB locally); UI stage hues, legend, tick cap 32 with exact labels/tooltips, both Pipeline groups using new fields, KPI Failed consistency, refresh updates.
- Full UI suites (`vitest`, `tsc -b`, `eslint`, `vite build`) and real-Chrome `check-documents-layout.mjs` extended with large-count Overview Advanced containment checks (zero child rect outside bar bounds, ≤32 ticks per bar, desktop + phone no page overflow) and screenshots.
- Targeted pytest for touched backend packages, ruff check/format, mypy on touched Python files.

## Additional user-requested fix during implementation: individual In-flight timers
User report: "for the 'in flight' list the time counter is the same for all the entries. it should be individual and started when the document starts to be processed, not when was put in the queue."

Root cause: doc rows passed `doc.created_at` (document row creation / queue time) to `elapsed()`, so batch-queued/reprocessed documents shared near-identical start timestamps and counted queue wait instead of processing time. `/features/inflight` exposed no feature timestamps.

Decision:
- Migration `0061` adds `document_features.run_started_at timestamptz DEFAULT now()` (surfaced on `DocumentFeature.run_started_at`, preserved on `claim_next`). `reset()` (Postgres + in-memory) and feature-version bumps set `last_attempt_at=NULL, completed_at=NULL` and stamp a fresh `run_started_at` so pending rows never carry prior-run attempt times.
- `/features/inflight` `InflightDocument` gains `processing_started_at: datetime | None = None`, computed by `_processing_started_at(rows)`: rows belonging to the latest `run_started_at` batch (5s window covers one multi-feature reset loop) exclude untouched prior-run DONE stages; `min(last_attempt_at)` over claimed rows in that batch gives the exact current-run start. `None` while no feature in the batch has been claimed yet (never falls back to `created_at`), and monotonic across stage transitions within the run.
- UI `InflightDocument.processing_started_at?: string | null` and doc rows render `<ElapsedLabel start={doc.processing_started_at ?? null} />`; `ElapsedLabel` renders existing `<span className="inflight-elapsed muted">` and ticks locally every 1s via `useInterval` (null start shows `—` via existing `elapsed()`). Pre-intake job rows use their existing `job.started_at` (set at pipeline start) through the same `ElapsedLabel`.
