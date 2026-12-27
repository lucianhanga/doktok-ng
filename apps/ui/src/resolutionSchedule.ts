import { fetchResolutionScheduleStatus, type ResolutionScheduleStatus } from "./api";

export interface ResolutionScheduleState {
  status: ResolutionScheduleStatus | null;
  serverOffsetMs: number;
}

export const EMPTY_SCHEDULE_STATE: ResolutionScheduleState = {
  status: null,
  serverOffsetMs: 0,
};

type UpdateFn = (state: ResolutionScheduleState) => void;

interface Listener {
  onUpdate: UpdateFn;
  onScheduledFinish?: () => void;
}

let sharedState: ResolutionScheduleState = { ...EMPTY_SCHEDULE_STATE };
let prevScheduledFinish: string | null | undefined;
const listeners = new Set<Listener>();
let timer: ReturnType<typeof setInterval> | null = null;
let inflight = false;

async function pollOnce(): Promise<void> {
  if (inflight) return;
  inflight = true;
  try {
    const data = await fetchResolutionScheduleStatus();
    if (!data || typeof data !== "object" || typeof data.running !== "boolean") return;
    const now = Date.now();
    const serverMs = Date.parse(data.server_time);
    sharedState = {
      status: data,
      serverOffsetMs: Number.isNaN(serverMs) ? 0 : serverMs - now,
    };

    const cur = data.last_scheduled_finished_at ?? null;
    const scheduledFinished =
      prevScheduledFinish !== undefined && cur !== null && cur !== prevScheduledFinish;
    prevScheduledFinish = cur;

    for (const l of [...listeners]) l.onUpdate(sharedState);
    if (scheduledFinished) {
      for (const l of [...listeners]) l.onScheduledFinish?.();
    }
  } catch {
    // Transient status errors keep last known state on the header hairline.
  } finally {
    inflight = false;
  }
}

/** Subscribe to one shared /resolution/status poller (2s) with instant cached first emission. */
export function subscribeResolutionSchedule(
  onUpdate: UpdateFn,
  onScheduledFinish?: () => void,
): () => void {
  const listener: Listener = { onUpdate, onScheduledFinish };
  listeners.add(listener);
  if (sharedState.status) onUpdate(sharedState);
  if (listeners.size === 1 && timer === null) {
    void pollOnce();
    timer = setInterval(() => {
      void pollOnce();
    }, 2000);
  }
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0 && timer !== null) {
      clearInterval(timer);
      timer = null;
    }
  };
}

export const DUPLICATES_BURNDOWN_COLOR = "color-mix(in srgb, var(--warning) 38%, transparent)";

/**
 * Duplicates-only countdown burndown (#1073): ONE dim amber line burning down from full (right
 * edge anchored, shrinking right-to-left) to empty as the next auto-merge call approaches.
 * No blue running phase, green flash, or dashed guard variants — numbers only in tooltip.
 */
export function buildDuplicatesProgressProps(
  state: ResolutionScheduleState,
  nowMs: number,
): { frac: number; color: string; tooltip: string; dashed?: boolean; breathe?: boolean } {
  const status = state.status;
  if (!status) {
    return { frac: 0, color: DUPLICATES_BURNDOWN_COLOR, tooltip: "Checking auto-merge schedule…" };
  }
  if (!status.enabled || !status.next_run_at) {
    return { frac: 0, color: DUPLICATES_BURNDOWN_COLOR, tooltip: "Automatic merge paused or disabled" };
  }
  const nextMs = Date.parse(status.next_run_at);
  if (Number.isNaN(nextMs)) {
    return { frac: 0, color: DUPLICATES_BURNDOWN_COLOR, tooltip: "Auto-merge schedule unavailable" };
  }

  const intervalMs = Math.max(5_000, (status.interval_seconds || 60) * 1000);
  const intervalLabel =
    intervalMs % 60_000 === 0 ? `${intervalMs / 60_000} min` : `${Math.round(intervalMs / 1000)} s`;
  const remainingMs = nextMs - (nowMs + state.serverOffsetMs);
  const remainS = Math.max(0, Math.ceil(remainingMs / 1000));
  const frac = remainingMs > 0 ? Math.min(1, remainingMs / intervalMs) : 0;

  const tooltip = status.running
    ? `Auto-merge running now · next countdown after finish${intervalLabel ? ` · interval ${intervalLabel}` : ""}`
    : remainS > 0
      ? `Next auto-merge in ${remainS}s · interval ${intervalLabel}`
      : "Auto-merge call starting…";

  return { frac, color: DUPLICATES_BURNDOWN_COLOR, tooltip };
}

export function _resetResolutionScheduleForTests(): void {
  if (timer !== null) {
    clearInterval(timer);
    timer = null;
  }
  listeners.clear();
  sharedState = { ...EMPTY_SCHEDULE_STATE };
  prevScheduledFinish = undefined;
  inflight = false;
}
