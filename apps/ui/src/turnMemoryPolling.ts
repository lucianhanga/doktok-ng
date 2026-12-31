import { createContext, useContext, useEffect, useState } from "react";
import { fetchTurnStatus, normalizeTurnStatusItems, type TurnStatus } from "./api";

export type TurnStatusListener = (status: TurnStatus | null) => void;

/** Cumulative offsets from turn subscription start: immediate (#1) then 2, 6, 12, 20, 30, 40, 50s. */
export const TURN_POLL_OFFSETS_MS = [0, 2_000, 6_000, 12_000, 20_000, 30_000, 40_000, 50_000] as const;
export const TURN_POLL_MAX_CHECKS = 8;
export const TURN_POLL_HARD_CUTOFF_MS = 60_000;

const TERMINAL_LEARNING_STATUSES = new Set(["completed", "skipped", "disabled", "suppressed"]);

interface PollEntry {
  messageId: string;
  attempts: number;
  firstAt: number;
  dueAt: number;
  terminal: boolean;
  controller: AbortController | null;
  learningEnabled: boolean;
}

export interface TurnMemoryPollerOptions {
  fetchStatus?: (body: { message_id: string }, signal?: AbortSignal) => Promise<TurnStatus>;
  learningEnabled?: boolean;
}

function isTerminalStatus(status: TurnStatus): boolean {
  return (
    status.suppressed === true ||
    status.rating === "bad" ||
    (status.learning_status !== null &&
      status.learning_status !== undefined &&
      TERMINAL_LEARNING_STATUSES.has(status.learning_status))
  );
}

function coerceStatus(messageId: string, raw: TurnStatus): TurnStatus {
  const obj = (raw && typeof raw === "object" ? raw : {}) as Partial<TurnStatus>;
  return {
    message_id: typeof obj.message_id === "string" && obj.message_id ? obj.message_id : messageId,
    items: normalizeTurnStatusItems(obj.items),
    rating: obj.rating === "good" || obj.rating === "bad" ? obj.rating : null,
    suppressed: Boolean(obj.suppressed),
    learning_status: typeof obj.learning_status === "string" ? obj.learning_status : null,
    ...(obj.answer_origin !== undefined ? { answer_origin: obj.answer_origin } : {}),
    ...(obj.grounded !== undefined ? { grounded: obj.grounded } : {}),
  };
}

/**
 * One shared, bounded late-memory poller per active chat thread.
 * - Single timer loop across all tracked messageIds; sequential checks per due tick.
 * - At most 8 checks per message at cumulative 0/2/6/12/20/30/40/50s and a hard 60s wall cutoff.
 * - Pauses while document.hidden (never resetting firstAt) and stops on terminal status,
 *   suppression, bad rating, learning disabled, last unsubscribe, or dispose().
 */
export class TurnMemoryPollerRegistry {
  private subscribers = new Map<string, Set<TurnStatusListener>>();
  private entries = new Map<string, PollEntry>();
  private statusCache = new Map<string, TurnStatus>();
  private inflight = new Map<string, Promise<void>>();
  private timer: ReturnType<typeof setTimeout> | null = null;
  private disposed = false;
  private tickRunning = false;
  private learningEnabled: boolean;
  private fetchStatus: (body: { message_id: string }, signal?: AbortSignal) => Promise<TurnStatus>;

  constructor(opts?: TurnMemoryPollerOptions) {
    this.fetchStatus = opts?.fetchStatus ?? fetchTurnStatus;
    this.learningEnabled = opts?.learningEnabled ?? true;
    if (typeof document !== "undefined") {
      document.addEventListener("visibilitychange", this.onVisibilityChange);
    }
  }

  subscribe(
    messageId: string,
    cb: TurnStatusListener,
    opts?: { learningEnabled?: boolean },
  ): () => void {
    if (this.disposed || !messageId) return () => undefined;
    let subs = this.subscribers.get(messageId);
    if (!subs) {
      subs = new Set<TurnStatusListener>();
      this.subscribers.set(messageId, subs);
    }
    subs.add(cb);

    let entry = this.entries.get(messageId);
    if (!entry) {
      entry = {
        messageId,
        attempts: 0,
        firstAt: Date.now(),
        dueAt: Date.now(),
        terminal: false,
        controller: null,
        learningEnabled: opts?.learningEnabled ?? true,
      };
      this.entries.set(messageId, entry);
    } else if (opts?.learningEnabled !== undefined) {
      entry.learningEnabled = opts.learningEnabled;
    }

    const cached = this.statusCache.get(messageId);
    if (cached) cb(cached);

    this.scheduleNext();
    return () => this.unsubscribe(messageId, cb);
  }

  private unsubscribe(messageId: string, cb: TurnStatusListener): void {
    const subs = this.subscribers.get(messageId);
    if (!subs) return;
    subs.delete(cb);
    if (subs.size === 0) {
      this.subscribers.delete(messageId);
      const entry = this.entries.get(messageId);
      this.entries.delete(messageId);
      if (entry?.controller) entry.controller.abort();
    }
    this.scheduleNext();
  }

  /** Cached status from latest check or publishLocalStatus. */
  getCachedStatus(messageId: string): TurnStatus | undefined {
    return this.statusCache.get(messageId);
  }

  /** Push a locally obtained fresh status (e.g. after turn-rating POST) to all subscribers. */
  publishLocalStatus(status: TurnStatus): void {
    if (this.disposed || !status?.message_id) return;
    const normalized = coerceStatus(status.message_id, status);
    this.statusCache.set(normalized.message_id, normalized);
    const subs = this.subscribers.get(normalized.message_id);
    if (subs) {
      for (const cb of Array.from(subs)) cb(normalized);
    }
  }

  setLearningEnabled(enabled: boolean): void {
    this.learningEnabled = enabled;
    this.scheduleNext();
  }

  setMessageLearningEnabled(messageId: string, enabled: boolean): void {
    const entry = this.entries.get(messageId);
    if (!entry) return;
    entry.learningEnabled = enabled;
    this.scheduleNext();
  }

  refresh(messageId: string): void {
    if (this.disposed) return;
    const entry = this.entries.get(messageId);
    if (!entry || entry.terminal) return;
    entry.dueAt = Date.now();
    this.scheduleNext();
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
    for (const entry of this.entries.values()) {
      entry.controller?.abort();
    }
    this.entries.clear();
    this.subscribers.clear();
    this.statusCache.clear();
    this.inflight.clear();
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", this.onVisibilityChange);
    }
  }

  private onVisibilityChange = (): void => {
    if (this.disposed) return;
    if (typeof document !== "undefined" && document.hidden) {
      if (this.timer !== null) {
        clearTimeout(this.timer);
        this.timer = null;
      }
      return;
    }
    const now = Date.now();
    for (const entry of this.entries.values()) {
      if (entry.terminal) continue;
      if (now - entry.firstAt >= TURN_POLL_HARD_CUTOFF_MS || entry.attempts >= TURN_POLL_MAX_CHECKS) {
        entry.terminal = true;
      }
    }
    this.scheduleNext();
  };

  private hasPendingWork(entry: PollEntry): boolean {
    const subs = this.subscribers.get(entry.messageId);
    if (!subs || subs.size === 0 || entry.terminal) return false;
    if (entry.attempts >= TURN_POLL_MAX_CHECKS) return false;
    if (entry.attempts > 0 && (!this.learningEnabled || !entry.learningEnabled)) return false;
    return true;
  }

  private scheduleNext(): void {
    if (this.disposed) return;
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
    if (typeof document !== "undefined" && document.hidden) return;
    const now = Date.now();
    let nextWake = Infinity;
    for (const entry of this.entries.values()) {
      const subs = this.subscribers.get(entry.messageId);
      if (!subs || subs.size === 0 || entry.terminal) continue;
      const hardCutoff = entry.firstAt + TURN_POLL_HARD_CUTOFF_MS;
      if (this.hasPendingWork(entry)) {
        nextWake = Math.min(nextWake, entry.dueAt, hardCutoff);
      } else if (entry.attempts < TURN_POLL_MAX_CHECKS) {
        // Hard wall cutoff still fires to close out any non-terminal entry by 60s.
        nextWake = Math.min(nextWake, hardCutoff);
      }
    }
    if (!Number.isFinite(nextWake)) return;
    const delay = Math.max(0, Math.min(nextWake, now + TURN_POLL_HARD_CUTOFF_MS) - now);
    this.timer = setTimeout(() => {
      this.timer = null;
      void this.tick();
    }, delay);
  }

  private async tick(): Promise<void> {
    if (this.disposed || this.tickRunning) return;
    if (typeof document !== "undefined" && document.hidden) return;
    this.tickRunning = true;
    try {
      const now = Date.now();
      for (const entry of Array.from(this.entries.values())) {
        if (entry.terminal) continue;
        const subs = this.subscribers.get(entry.messageId);
        if (!subs || subs.size === 0) continue;
        if (now - entry.firstAt >= TURN_POLL_HARD_CUTOFF_MS) {
          entry.terminal = true;
          entry.controller?.abort();
        }
      }

      for (const entry of Array.from(this.entries.values())) {
        if (this.disposed) break;
        if (typeof document !== "undefined" && document.hidden) break;
        if (!this.hasPendingWork(entry)) continue;
        const t = Date.now();
        if (t - entry.firstAt >= TURN_POLL_HARD_CUTOFF_MS) continue;
        if (entry.dueAt <= t) {
          await this.checkOne(entry);
        }
      }
    } finally {
      this.tickRunning = false;
      this.scheduleNext();
    }
  }

  private checkOne(entry: PollEntry): Promise<void> {
    const existing = this.inflight.get(entry.messageId);
    if (existing) return existing;

    entry.attempts += 1;
    const controller = new AbortController();
    entry.controller = controller;
    const messageId = entry.messageId;

    const run = (async () => {
      try {
        const raw = await this.fetchStatus({ message_id: messageId }, controller.signal);
        if (this.disposed || controller.signal.aborted) return;
        if (this.entries.get(messageId) !== entry) return;
        const status = coerceStatus(messageId, raw);
        this.statusCache.set(messageId, status);
        const subs = this.subscribers.get(messageId);
        if (subs) {
          for (const cb of Array.from(subs)) cb(status);
        }
        if (
          isTerminalStatus(status) ||
          !entry.learningEnabled ||
          !this.learningEnabled ||
          entry.attempts >= TURN_POLL_MAX_CHECKS
        ) {
          entry.terminal = true;
        } else {
          const nextOffset =
            TURN_POLL_OFFSETS_MS[entry.attempts] ?? TURN_POLL_OFFSETS_MS[TURN_POLL_OFFSETS_MS.length - 1];
          entry.dueAt = Math.max(entry.firstAt + nextOffset, Date.now());
        }
      } catch (err: unknown) {
        if (this.disposed || controller.signal.aborted) return;
        if (this.entries.get(messageId) !== entry) return;
        const statusCode = (err as { status?: number } | null | undefined)?.status;
        if (statusCode === 404) {
          entry.terminal = true;
          this.statusCache.delete(messageId);
          const subs = this.subscribers.get(messageId);
          if (subs) {
            for (const cb of Array.from(subs)) cb(null);
          }
        } else if (
          entry.attempts >= TURN_POLL_MAX_CHECKS ||
          !entry.learningEnabled ||
          !this.learningEnabled
        ) {
          entry.terminal = true;
        } else {
          const nextOffset =
            TURN_POLL_OFFSETS_MS[entry.attempts] ?? TURN_POLL_OFFSETS_MS[TURN_POLL_OFFSETS_MS.length - 1];
          entry.dueAt = Math.max(entry.firstAt + nextOffset, Date.now());
        }
      } finally {
        if (entry.controller === controller) entry.controller = null;
      }
    })();

    this.inflight.set(messageId, run);
    void run.finally(() => {
      if (this.inflight.get(messageId) === run) this.inflight.delete(messageId);
    });
    return run;
  }
}

export function createTurnMemoryPollerRegistry(opts?: TurnMemoryPollerOptions): TurnMemoryPollerRegistry {
  return new TurnMemoryPollerRegistry(opts);
}

export const TurnMemoryPollingContext = createContext<TurnMemoryPollerRegistry | null>(null);

export interface UseThreadTurnStatusResult {
  status: TurnStatus | null;
  notFound: boolean;
  seq: number;
}

/**
 * Subscribe to one message's turn status via the shared thread registry when available;
 * falls back to a single read-only fetchTurnStatus request (no polling) without a provider.
 */
export function useThreadTurnStatus(
  messageId: string | undefined,
  enabled: boolean,
  opts?: { learningEnabled?: boolean },
): UseThreadTurnStatusResult {
  const registry = useContext(TurnMemoryPollingContext);
  const learningEnabled = opts?.learningEnabled ?? true;
  const [state, setState] = useState<UseThreadTurnStatusResult>({ status: null, notFound: false, seq: 0 });

  useEffect(() => {
    setState((prev) => ({ status: null, notFound: false, seq: prev.seq + 1 }));
    if (!messageId || !enabled) return;
    if (registry) {
      return registry.subscribe(
        messageId,
        (status) => {
          if (status === null) {
            setState((prev) => ({ status: null, notFound: true, seq: prev.seq + 1 }));
          } else {
            setState((prev) => ({ status, notFound: false, seq: prev.seq + 1 }));
          }
        },
        { learningEnabled },
      );
    }
    const controller = new AbortController();
    fetchTurnStatus({ message_id: messageId }, controller.signal)
      .then((status) => {
        if (!controller.signal.aborted) {
          setState((prev) => ({ status, notFound: false, seq: prev.seq + 1 }));
        }
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        if ((err as { status?: number } | null)?.status === 404) {
          setState((prev) => ({ status: null, notFound: true, seq: prev.seq + 1 }));
        }
      });
    return () => controller.abort();
  }, [registry, messageId, enabled]);

  useEffect(() => {
    if (registry && messageId) registry.setMessageLearningEnabled(messageId, learningEnabled);
  }, [registry, messageId, learningEnabled]);

  return state;
}
