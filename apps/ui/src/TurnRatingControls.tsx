import { useEffect, useRef, useState, type ReactNode } from "react";
import { ActionToast } from "./ActionToast";
import {
  deleteMemory,
  forgetTurnMemories,
  restoreTurnMemories,
  setTurnRating,
  type MemorySource,
} from "./api";
import { getMessageRating, setMessageRating } from "./chatBucketPrefs";
import { useThreadTurnStatus } from "./turnMemoryPolling";

const IC_THUMB = (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M7 10v11H3V10h4zm0 0l4-7a2.4 2.4 0 0 1 2.3 2.4V9h4.7a2 2 0 0 1 1.9 2.6l-1.8 7A2 2 0 0 1 16.4 21H7" />
  </svg>
);
const IC_THUMB_DOWN = (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M17 14V2" />
    <path d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z" />
  </svg>
);

export interface TurnRatingControlsProps {
  messageId: string;
  question: string;
  answer: string;
  savedMemories?: MemorySource[];
  recalledMemories?: MemorySource[];
  answerOrigin?: string | null;
  citationsCount?: number;
  layout?: "bucket" | "row" | "advanced";
  learningEnabled?: boolean;
  threadId?: string | null;
  bucketHint?: ReactNode;
  onItemsChanged?: (items: MemorySource[]) => void;
}

interface RatingToast {
  id: number;
  message: string;
  detail?: string | null;
  actionLabel?: string;
  undo?: () => Promise<void> | void;
}

function cleanMemorySources(raw: MemorySource[] | undefined): MemorySource[] {
  if (!Array.isArray(raw)) return [];
  const out: MemorySource[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    if (!item || typeof item.id !== "string" || !item.id || seen.has(item.id)) continue;
    const text = typeof item.text === "string" ? item.text : "";
    if (!text) continue;
    seen.add(item.id);
    out.push({ id: item.id, text, ...(typeof item.score === "number" ? { score: item.score } : {}) });
  }
  return out;
}

export function TurnRatingControls({
  messageId,
  question,
  answer,
  savedMemories = [],
  recalledMemories = [],
  answerOrigin = null,
  citationsCount,
  layout = "row",
  learningEnabled = true,
  threadId = null,
  bucketHint = null,
  onItemsChanged,
}: TurnRatingControlsProps) {
  const initialLocalRating = useRef(getMessageRating(messageId)).current;
  const [rating, setRatingState] = useState<"good" | "bad" | null>(initialLocalRating);
  const [suppressed, setSuppressed] = useState<boolean>(initialLocalRating === "bad");
  const [items, setItemsState] = useState<MemorySource[]>(() => cleanMemorySources(savedMemories));
  const [memListOpen, setMemListOpen] = useState(false);
  const [toast, setToast] = useState<RatingToast | null>(null);

  const [reviewItems, setReviewItems] = useState<MemorySource[]>(() => cleanMemorySources(recalledMemories));
  const [selectedReviewIds, setSelectedReviewIds] = useState<Set<string>>(() => new Set());
  const [confirmingReview, setConfirmingReview] = useState(false);
  const [reviewDismissed, setReviewDismissed] = useState(false);
  const [reviewNote, setReviewNote] = useState<string | null>(null);

  const ratingRef = useRef(rating);
  ratingRef.current = rating;
  const notGood = suppressed || rating === "bad";
  const notGoodRef = useRef(notGood);
  notGoodRef.current = notGood;
  const itemsRef = useRef(items);
  itemsRef.current = items;

  const seqRef = useRef(0);
  const minSeqRef = useRef(0);
  const pendingMutRef = useRef(0);
  const appliedStatusOnceRef = useRef(false);
  const knownItemIdsRef = useRef<Set<string>>(new Set());
  const prevRatingRef = useRef<"good" | null>(initialLocalRating === "good" ? "good" : null);
  const toastSeqRef = useRef(0);
  const confirmBusyRef = useRef(false);

  const { status, notFound, seq } = useThreadTurnStatus(messageId, Boolean(messageId), { learningEnabled });
  seqRef.current = seq;

  function applyRating(next: "good" | "bad" | null) {
    ratingRef.current = next;
    setRatingState(next);
  }

  function updateItems(next: MemorySource[]) {
    itemsRef.current = next;
    setItemsState(next);
  }

  function nextToastId(): number {
    toastSeqRef.current += 1;
    return toastSeqRef.current;
  }

  function resetReviewPrompt() {
    setReviewDismissed(false);
    setSelectedReviewIds(new Set());
    setConfirmingReview(false);
    setReviewNote(null);
  }

  useEffect(() => {
    setRatingState(initialLocalRating);
    setSuppressed(initialLocalRating === "bad");
    prevRatingRef.current = initialLocalRating === "good" ? "good" : null;
    updateItems(cleanMemorySources(savedMemories));
    appliedStatusOnceRef.current = false;
    knownItemIdsRef.current = new Set();
    resetReviewPrompt();
    // Only re-key local state when message identity changes.
  }, [messageId]);

  useEffect(() => {
    onItemsChanged?.(items);
  }, [items, onItemsChanged]);

  useEffect(() => {
    if (!notGood) setReviewItems(cleanMemorySources(recalledMemories));
  }, [recalledMemories, notGood]);

  useEffect(() => {
    if (pendingMutRef.current > 0 || seq < minSeqRef.current) return;
    if (notFound) {
      applyRating(null);
      setSuppressed(false);
      return;
    }
    if (!status) return;

    const serverItems = cleanMemorySources(status.items);
    const isFirst = !appliedStatusOnceRef.current;
    const fresh = isFirst
      ? []
      : serverItems.filter((it) => !knownItemIdsRef.current.has(it.id));
    appliedStatusOnceRef.current = true;
    for (const it of serverItems) knownItemIdsRef.current.add(it.id);
    if (isFirst) {
      for (const it of cleanMemorySources(savedMemories)) knownItemIdsRef.current.add(it.id);
    }

    applyRating(status.rating === "good" || status.rating === "bad" ? status.rating : null);
    setSuppressed(Boolean(status.suppressed));
    updateItems(serverItems);

    if (!isFirst && fresh.length > 0 && status.rating !== "bad" && !status.suppressed) {
      setToast({
        id: nextToastId(),
        message: `Saved to memory (${fresh.length} ${fresh.length === 1 ? "item" : "items"})`,
        detail: fresh[0].text.slice(0, 140),
        actionLabel: "Undo",
        undo: () => runNotGood(),
      });
    }
  }, [status, notFound, seq]);

  async function runNotGood(): Promise<void> {
    if (notGoodRef.current) {
      await undoNotGood();
      return;
    }
    const prev: "good" | null = ratingRef.current === "good" ? "good" : null;
    prevRatingRef.current = prev;
    minSeqRef.current = seqRef.current + 1;
    pendingMutRef.current += 1;

    const currentItems = itemsRef.current;
    const itemIds = new Set(currentItems.map((m) => m.id));
    const explicitIds = savedMemories
      .filter((m) => currentItems.length === 0 || itemIds.has(m.id))
      .map((m) => m.id);
    const removedCount = new Set([
      ...currentItems.map((m) => m.id),
      ...explicitIds,
    ]).size;

    applyRating("bad");
    setSuppressed(true);
    updateItems([]);
    setMemListOpen(false);
    setMessageRating(messageId, "bad");
    resetReviewPrompt();
    setToast({
      id: nextToastId(),
      message:
        removedCount > 0
          ? `Not good — removing ${removedCount} memory item${removedCount === 1 ? "" : "s"}`
          : "Not good — memory from this answer won't be kept",
      actionLabel: "Undo",
      undo: () => undoNotGood(prev),
    });

    try {
      await forgetTurnMemories({
        message_id: messageId,
        question,
        answer,
        thread_id: threadId ?? null,
        explicit_memory_ids: explicitIds,
      });
    } catch {
      // Optimistic Not good stays active; Undo remains available on the toast.
    } finally {
      pendingMutRef.current -= 1;
      minSeqRef.current = seqRef.current + 1;
    }
  }

  async function undoNotGood(prevOverride?: "good" | null): Promise<void> {
    const prev = prevOverride !== undefined ? prevOverride : prevRatingRef.current;
    minSeqRef.current = seqRef.current + 1;
    pendingMutRef.current += 1;
    applyRating(prev);
    setSuppressed(false);
    setMessageRating(messageId, prev);
    setMemListOpen(false);
    resetReviewPrompt();
    setToast(null);
    try {
      const restored = await restoreTurnMemories({
        message_id: messageId,
        previous_rating: prev,
      });
      updateItems(cleanMemorySources(Array.isArray(restored) ? restored : []));
    } catch {
      // Keep prior restored attempt state clean; user can retry rating.
    } finally {
      pendingMutRef.current -= 1;
      minSeqRef.current = seqRef.current + 1;
    }
  }

  async function runGood(): Promise<void> {
    if (notGoodRef.current) {
      minSeqRef.current = seqRef.current + 1;
      pendingMutRef.current += 1;
      applyRating("good");
      setSuppressed(false);
      setMessageRating(messageId, "good");
      resetReviewPrompt();
      setToast(null);
      try {
        const restored = await restoreTurnMemories({
          message_id: messageId,
          previous_rating: "good",
        });
        updateItems(cleanMemorySources(Array.isArray(restored) ? restored : []));
      } catch {
        // Best-effort restore; server state remains authoritative on next poll.
      } finally {
        pendingMutRef.current -= 1;
        minSeqRef.current = seqRef.current + 1;
      }
      return;
    }

    const next: "good" | null = ratingRef.current === "good" ? null : "good";
    applyRating(next);
    setMessageRating(messageId, next);
    minSeqRef.current = seqRef.current + 1;
    pendingMutRef.current += 1;
    try {
      const st = await setTurnRating({
        message_id: messageId,
        thread_id: threadId ?? null,
        rating: next,
      });
      if (st) {
        applyRating(st.rating === "good" || st.rating === "bad" ? st.rating : next);
        if (!st.suppressed) setSuppressed(false);
      }
    } catch {
      // Optimistic local rating kept; next poll reconciles.
    } finally {
      pendingMutRef.current -= 1;
      minSeqRef.current = seqRef.current + 1;
    }
  }

  function toggleReviewSelection(id: string) {
    setSelectedReviewIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function confirmForgetSelected(): Promise<void> {
    if (confirmBusyRef.current) return;
    const ids = Array.from(selectedReviewIds);
    if (ids.length === 0) return;
    confirmBusyRef.current = true;
    const deletedIds = new Set<string>();
    for (const id of ids) {
      try {
        await deleteMemory(id);
        deletedIds.add(id);
      } catch {
        // Keep failed items in review list so user can retry or keep them.
      }
    }
    confirmBusyRef.current = false;
    setReviewItems((prev) => prev.filter((m) => !deletedIds.has(m.id)));
    setSelectedReviewIds((prev) => new Set(Array.from(prev).filter((id) => !deletedIds.has(id))));
    setConfirmingReview(false);
    const failedCount = ids.length - deletedIds.size;
    if (failedCount > 0) {
      setReviewNote(`Could not forget ${failedCount} item${failedCount === 1 ? "" : "s"}`);
    } else {
      setReviewNote(null);
    }
    setToast({
      id: nextToastId(),
      message:
        deletedIds.size > 0
          ? `Forgot ${deletedIds.size} recalled ${deletedIds.size === 1 ? "memory" : "memories"}`
          : "Nothing forgotten — selected memories could not be deleted",
    });
  }

  const good = rating === "good" && !notGood;
  const buttons = (
    <div className="cdb-actions">
      <button
        type="button"
        className={`cdb-abtn${good ? " is-on-good" : ""}`}
        aria-pressed={good}
        title={good ? "Marked as good" : "Mark answer as good"}
        onClick={() => {
          void runGood();
        }}
      >
        {IC_THUMB} <span>Good</span>
      </button>
      <button
        type="button"
        className={`cdb-abtn cdb-notgood-btn${notGood ? " is-on-notgood" : ""}`}
        aria-pressed={notGood}
        title={notGood ? "Marked as not good — click to undo rating" : "Not good — don't keep this answer's info in memory"}
        onClick={() => {
          void runNotGood();
        }}
      >
        {IC_THUMB_DOWN} <span>Not good</span>
      </button>
    </div>
  );

  const chip =
    !notGood && items.length > 0 ? (
      <div className="cdb-mem-wrap">
        <button
          type="button"
          className="cdb-mem-chip"
          aria-expanded={memListOpen}
          title="Memory items saved from this answer — click to view"
          onClick={() => setMemListOpen((v) => !v)}
        >
          <span className="cdb-mem-dot" aria-hidden="true" />
          Saved to memory ({items.length})
        </button>
        {memListOpen && (
          <ul className="cdb-mem-list">
            {items.map((m) => (
              <li key={m.id}>{m.text}</li>
            ))}
          </ul>
        )}
      </div>
    ) : null;

  const effectiveCitationsCount = citationsCount ?? 0;
  const reviewEligible =
    answerOrigin === "memory_only" ||
    (effectiveCitationsCount === 0 && reviewItems.length > 0 && answerOrigin !== "structured");
  const showReview = notGood && !reviewDismissed && reviewItems.length > 0 && reviewEligible;

  const review = showReview ? (
    <div className="trc-review" role="group" aria-label="Review recalled memories">
      <div className="trc-review-title">Review recalled memories — choose which to forget</div>
      <ul className="trc-rev-list">
        {reviewItems.map((m) => (
          <li key={m.id} className="trc-rev-item">
            <label>
              <input
                type="checkbox"
                checked={selectedReviewIds.has(m.id)}
                onChange={() => toggleReviewSelection(m.id)}
              />
              <span>{m.text}</span>
            </label>
          </li>
        ))}
      </ul>
      {reviewNote && <div className="trc-review-note muted">{reviewNote}</div>}
      <div className="trc-review-actions">
        {!confirmingReview ? (
          <button
            type="button"
            className="cdb-abtn cdb-notgood-btn"
            disabled={selectedReviewIds.size === 0}
            onClick={() => setConfirmingReview(true)}
          >
            Forget selected
          </button>
        ) : (
          <>
            <button
              type="button"
              className="cdb-abtn cdb-notgood-btn"
              onClick={() => {
                void confirmForgetSelected();
              }}
            >
              Confirm forget ({selectedReviewIds.size})
            </button>
            <button type="button" className="cdb-abtn" onClick={() => setConfirmingReview(false)}>
              Cancel
            </button>
          </>
        )}
        <button
          type="button"
          className="link-button"
          onClick={() => {
            setReviewDismissed(true);
            setConfirmingReview(false);
            setSelectedReviewIds(new Set());
          }}
        >
          Keep all
        </button>
      </div>
    </div>
  ) : null;

  const toastNode = (
    <ActionToast
      key={toast?.id ?? 0}
      open={toast !== null}
      message={toast?.message ?? ""}
      detail={toast?.detail ?? null}
      actionLabel={toast?.actionLabel ?? (toast?.undo ? "Undo" : null)}
      onAction={toast?.undo ?? null}
      onClose={() => {
        const closingId = toast?.id;
        setToast((cur) => (cur && cur.id === closingId ? null : cur));
      }}
      durationMs={5000}
    />
  );

  if (layout === "bucket") {
    return (
      <>
        <div className="cdb-subrow">
          <span className="cdb-hint muted">{bucketHint}</span>
          {buttons}
        </div>
        {chip}
        {review}
        {toastNode}
      </>
    );
  }

  if (layout === "advanced") {
    return (
      <>
        {buttons}
        {review}
        {toastNode}
      </>
    );
  }

  return (
    <div className="trc-standalone">
      <div className="trc-row">{buttons}</div>
      {chip}
      {review}
      {toastNode}
    </div>
  );
}
