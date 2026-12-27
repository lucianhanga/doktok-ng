import { fetchResolutionScheduleStatus, type ResolutionScheduleStatus } from "./api";

export interface ResolutionScheduleState {
  status: ResolutionScheduleStatus | null;
  serverOffsetMs: number;
  doneClientAtMs: number | null;
}

export const EMPTY_SCHEDULE_STATE: ResolutionScheduleState = {
  status: null,
  serverOffsetMs: 0,
  doneClientAtMs: null,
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
    const prevFinishAt = sharedState.doneClientAtMs;
    const lastFinishRaw = data.last_finished_at ?? null;
    const prevFinishRaw = sharedState.status?.last_finished_at ?? null;
    const doneClientAtMs =
      lastFinishRaw === null
        ? null
        : lastFinishRaw !== prevFinishRaw
          ? now
          : prevFinishAt;

    sharedState = {
      status: data,
      serverOffsetMs: Number.isNaN(serverMs) ? 0 : serverMs - now,
      doneClientAtMs,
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

/** Pure hairline props for the global header bottom-border progress line (#1067). */
export function buildHeaderProgressProps(
  state: ResolutionScheduleState,
  overviewBusy: boolean,
  nowMs: number,
): { frac: number; color: string; tooltip: string; dashed?: boolean; breathe?: boolean } {
  const status = state.status;
  const lastMsText =
    status?.last_duration_ms != null
      ? ` · last run ${(status.last_duration_ms / 1000).toFixed(1)}s`
      : "";

  if (status?.running) {
    const frac = Math.max(0.03, Math.min(1, status.run_progress || 0.05));
    const pct = Math.round(frac * 100);
    return {
      frac,
      color: "var(--accent)",
      tooltip: `Auto-merge running (${status.run_phase ?? "planning"}) · ${pct}%`,
    };
  }

  if (overviewBusy) {
    return {
      frac: 0.65,
      color: "var(--accent)",
      breathe: true,
      tooltip: "Updating Overview stats in background…",
    };
  }

  if (state.doneClientAtMs !== null && nowMs - state.doneClientAtMs < 4000) {
    return {
      frac: 1,
      color: "var(--success)",
      tooltip: `Last auto-merge finished · ${status?.last_merged_groups ?? 0} group(s), ${status?.last_merged_aliases ?? 0} variant(s) united${lastMsText}`,
    };
  }

  const intervalMs = Math.max(5_000, (status?.interval_seconds || 60) * 1000);
  const intervalLabel =
    intervalMs % 60_000 === 0
      ? `${intervalMs / 60_000} min`
      : `${Math.round(intervalMs / 1000)} s`;
  const nextMs = status?.next_run_at ? Date.parse(status.next_run_at) : null;
  if (!status || !status.enabled || nextMs === null || Number.isNaN(nextMs)) {
    return {
      frac: 0,
      color: "var(--muted)",
      tooltip: status ? "Automatic merge paused or disabled" : "Checking auto-merge schedule…",
    };
  }

  const remainingMs = nextMs - (nowMs + state.serverOffsetMs);
  const remainS = Math.max(0, Math.ceil(remainingMs / 1000));
  const frac = Math.max(0.01, Math.min(1, 1 - remainingMs / intervalMs));
  return {
    frac,
    color: "var(--warning)",
    dashed: status.guard_active,
    tooltip: status.guard_active
      ? `Auto-merge waiting (resolution guard active) · interval ${intervalLabel}${lastMsText}`
      : `Next auto-merge in ${remainS}s · interval ${intervalLabel}${lastMsText}`,
  };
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
