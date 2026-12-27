import { afterEach, expect, test, vi } from "vitest";
import {
  buildHeaderProgressProps,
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

test("header progress phases: running > overview refresh > done flash > amber countdown", () => {
  const base = { ...EMPTY_SCHEDULE_STATE, status: status() };
  const cd = buildHeaderProgressProps(base, false, Date.now());
  expect(cd.color).toBe("var(--warning)");
  expect(cd.tooltip).toMatch(/Next auto-merge in/);

  const busy = buildHeaderProgressProps(base, true, Date.now());
  expect(busy.color).toBe("var(--accent)");
  expect(busy.breathe).toBe(true);

  const running = buildHeaderProgressProps(
    { ...base, status: status({ running: true, run_phase: "folding", run_progress: 0.5 }) },
    true,
    Date.now(),
  );
  expect(running.color).toBe("var(--accent)");
  expect(running.frac).toBe(0.5);
  expect(running.tooltip).toContain("50%");

  const done = buildHeaderProgressProps(
    { ...base, doneClientAtMs: 10_000 },
    false,
    12_000,
  );
  expect(done.color).toBe("var(--success)");
  expect(done.frac).toBe(1);
});

test("guard_active renders dashed amber hairline", () => {
  const props = buildHeaderProgressProps(
    { ...EMPTY_SCHEDULE_STATE, status: status({ guard_active: true }) },
    false,
    Date.now(),
  );
  expect(props.dashed).toBe(true);
  expect(props.tooltip).toMatch(/guard active/);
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
