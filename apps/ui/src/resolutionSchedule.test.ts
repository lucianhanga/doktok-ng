import { afterEach, expect, test, vi } from "vitest";
import {
  buildDuplicatesProgressProps,
  DUPLICATES_BURNDOWN_COLOR,
  EMPTY_SCHEDULE_STATE,
  _resetResolutionScheduleForTests,
  subscribeResolutionSchedule,
} from "./resolutionSchedule";
import type { ResolutionScheduleStatus } from "./api";

function status(overrides: Partial<ResolutionScheduleStatus> = {}): ResolutionScheduleStatus {
  return {
    running: false,
    run_phase: null,
    run_progress: 0,
    run_started_at: null,
    next_run_at: new Date(Date.now() + 30_000).toISOString(),
    server_time: new Date().toISOString(),
    interval_seconds: 60,
    guard_active: false,
    last_duration_ms: null,
    last_finished_at: null,
    last_scheduled_finished_at: null,
    last_merged_groups: 0,
    last_merged_aliases: 0,
    last_trigger: "schedule",
    last_error: null,
    enabled: true,
    ...overrides,
  };
}

afterEach(() => {
  _resetResolutionScheduleForTests();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("duplicates burndown is one dim amber line from full to empty (right-to-left)", () => {
  const now = Date.now();
  const halfLeft = buildDuplicatesProgressProps(
    {
      ...EMPTY_SCHEDULE_STATE,
      serverOffsetMs: 0,
      status: status({ next_run_at: new Date(now + 30_000).toISOString(), interval_seconds: 60 }),
    },
    now,
  );
  expect(halfLeft.frac).toBeCloseTo(0.5, 2);
  expect(halfLeft.color).toBe(DUPLICATES_BURNDOWN_COLOR);
  expect(halfLeft.color).toContain("color-mix");
  expect(halfLeft.tooltip).toMatch(/Next auto-merge in 30s/);

  // Burns down further as remaining time shrinks (never increases except when next_run_at resets).
  const tenLeft = buildDuplicatesProgressProps(
    {
      ...EMPTY_SCHEDULE_STATE,
      serverOffsetMs: 0,
      status: status({ next_run_at: new Date(now + 10_000).toISOString(), interval_seconds: 60 }),
    },
    now,
  );
  expect(tenLeft.frac).toBeLessThan(halfLeft.frac);
  expect(tenLeft.frac).toBeCloseTo(1 / 6, 3);

  // During an active call it stays dim (no blue run bar) and rests at empty until next_run_at resets.
  const running = buildDuplicatesProgressProps(
    {
      ...EMPTY_SCHEDULE_STATE,
      serverOffsetMs: 0,
      status: status({ running: true, run_progress: 0.6, next_run_at: new Date(now - 1000).toISOString() }),
    },
    now,
  );
  expect(running.frac).toBe(0);
  expect(running.color).toBe(DUPLICATES_BURNDOWN_COLOR);
  expect(running.dashed).toBeUndefined();
  expect(running.breathe).toBeUndefined();
});

test("duplicates burndown never switches to dashed guard or green done state", () => {
  const now = Date.now();
  const props = buildDuplicatesProgressProps(
    {
      ...EMPTY_SCHEDULE_STATE,
      status: status({
        guard_active: true,
        last_finished_at: new Date(now).toISOString(),
        next_run_at: new Date(now + 45_000).toISOString(),
      }),
    },
    now,
  );
  expect(props.dashed).toBeUndefined();
  expect(props.breathe).toBeUndefined();
  expect(props.color).toBe(DUPLICATES_BURNDOWN_COLOR);
  expect(props.frac).toBeCloseTo(0.75, 2);
});

test("shared poller notifies scheduled-finish listeners once and stops when unsubscribed", async () => {
  vi.useFakeTimers();
  let finish = "2026-12-27T10:00:00Z";
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(status({ last_scheduled_finished_at: finish })), { status: 200 })),
  );
  const updates = vi.fn();
  const onFinish = vi.fn();
  const unsub = subscribeResolutionSchedule(updates, onFinish);
  await vi.advanceTimersByTimeAsync(0);
  expect(onFinish).not.toHaveBeenCalled(); // first snapshot never triggers refresh

  finish = "2026-12-27T10:01:00Z";
  await vi.advanceTimersByTimeAsync(2100);
  expect(onFinish).toHaveBeenCalledTimes(1);
  expect(updates.mock.calls.length).toBeGreaterThanOrEqual(2);

  unsub();
  await vi.advanceTimersByTimeAsync(5000);
  expect(onFinish).toHaveBeenCalledTimes(1);
});
