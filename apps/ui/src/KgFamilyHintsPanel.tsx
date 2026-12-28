import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ActionToast } from "./ActionToast";
import { summarizeFamilyHints } from "./duplicatesStats";
import type { UiMode } from "./mode";
import { UniteEntitiesModal } from "./UniteEntitiesModal";
import type { UniteCandidate, UniteCompletedInfo } from "./UniteEntitiesModal";

import {
  addFamilyFocus,
  confirmFamilyRelation,
  dismissFamilyPair,
  entityDisplayName,
  fetchFamilyFocus,
  fetchFamilySuggestions,
  fetchKgNodes,
  removeFamilyFocus,
  renameEntity,
  splitEntity,
  type FamilyFocusPerson,
  type KgEntity,
  type KgSurnameGroup,
} from "./api";

// Possible-family (shared-surname) hint tuning (#532).
const FAMILY_PAIRS_COLLAPSED = 4; // show this many pairs per group before "Show all N pairs"

/** Order-independent key for a pair of entity ids (a family link is symmetric). */
function familyPairKey(a: string, b: string): string {
  return [a, b].sort().join("|");
}

/** All unordered member pairs of a group, ordered by display name for stable rows. */
function familyPairs(members: KgEntity[]): [KgEntity, KgEntity][] {
  const sorted = [...members].sort((a, b) =>
    entityDisplayName(a).localeCompare(entityDisplayName(b)),
  );
  const pairs: [KgEntity, KgEntity][] = [];
  for (let i = 0; i < sorted.length; i++) {
    for (let j = i + 1; j < sorted.length; j++) {
      pairs.push([sorted[i], sorted[j]]);
    }
  }
  return pairs;
}

function countUndecidedPairs(groups: KgSurnameGroup[]): number {
  let count = 0;
  for (const g of groups) {
    const hidden = new Set(
      (g.hidden_pairs ?? []).filter(p => p.length === 2).map(p => familyPairKey(p[0], p[1])),
    );
    const allowed = g.focus_pairs
      ? new Set(g.focus_pairs.filter(p => p.length === 2).map(p => familyPairKey(p[0], p[1])))
      : null;
    for (const [a, b] of familyPairs(g.members)) {
      const key = familyPairKey(a.id, b.id);
      if (!hidden.has(key) && (!allowed || allowed.has(key))) count += 1;
    }
  }
  return count;
}

interface UniteUndoState {
  message: string;
  aliasIds: string[];
  survivorId: string;
  prevName: string | null;
}

export function KgFamilyHintsPanel({
  onViewInGraph,
  mode = "advanced",
  onSwitchToAdvanced,
}: {
  onViewInGraph?: (entity: KgEntity) => void;
  mode?: UiMode;
  onSwitchToAdvanced?: () => void;
} = {}) {
  const [familyGroups, setFamilyGroups] = useState<KgSurnameGroup[]>([]);
  const [familyLoading, setFamilyLoading] = useState(false);
  const [familyError, setFamilyError] = useState<string | null>(null);
  const [confirmingPairKey, setConfirmingPairKey] = useState<string | null>(null);
  const [confirmedPairKeys, setConfirmedPairKeys] = useState<Set<string>>(new Set());
  const [dismissedPairKeys, setDismissedPairKeys] = useState<Set<string>>(new Set());
  const [familyErrorKey, setFamilyErrorKey] = useState<{ key: string; text: string } | null>(null);
  const [expandedFamilies, setExpandedFamilies] = useState<Set<string>>(new Set());
  const [rescanning, setRescanning] = useState(false);
  const [rescanNote, setRescanNote] = useState<string | null>(null);
  const [unitePair, setUnitePair] = useState<[KgEntity, KgEntity] | null>(null);
  const [undoState, setUndoState] = useState<UniteUndoState | null>(null);
  const [undoVisible, setUndoVisible] = useState(false);
  const [undoBusy, setUndoBusy] = useState(false);
  const [undoSeq, setUndoSeq] = useState(0);
  const [focusList, setFocusList] = useState<FamilyFocusPerson[]>([]);
  const [focusInput, setFocusInput] = useState("");
  const [focusSuggestions, setFocusSuggestions] = useState<KgEntity[]>([]);
  const [focusBusy, setFocusBusy] = useState(false);
  const [focusError, setFocusError] = useState<string | null>(null);
  const justConfirmedKeyRef = useRef<string | null>(null);

  const applyFreshGroups = useCallback((data: KgSurnameGroup[]) => {
    setFamilyGroups(data);
    setDismissedPairKeys(new Set());
    setConfirmedPairKeys(new Set());
    setFamilyErrorKey(null);
  }, []);

  useEffect(() => {
    const c = new AbortController();
    setFamilyLoading(true);
    setFamilyError(null);
    fetchFamilySuggestions(100, c.signal)
      .then(data => {
        setFamilyGroups(data);
        setFamilyLoading(false);
      })
      .catch(err => {
        if (c.signal.aborted) return;
        setFamilyError(err instanceof Error ? err.message : "Could not load family hints.");
        setFamilyLoading(false);
      });
    fetchFamilyFocus(c.signal)
      .then(rows => {
        if (!c.signal.aborted) setFocusList(rows);
      })
      .catch(() => {
        // Focus box stays usable; a failed load leaves list empty until user interacts.
      });
    return () => c.abort();
  }, []);

  useEffect(() => {
    const q = focusInput.trim();
    if (!q) {
      setFocusSuggestions([]);
      return;
    }
    const c = new AbortController();
    const timer = window.setTimeout(() => {
      fetchKgNodes({ type: "PERSON", q, limit: 6 }, c.signal)
        .then(rows => {
          if (!c.signal.aborted) {
            setFocusSuggestions(rows.filter(r => r.entity_type === "PERSON"));
          }
        })
        .catch(() => {
          if (!c.signal.aborted) setFocusSuggestions([]);
        });
    }, 200);
    return () => {
      window.clearTimeout(timer);
      c.abort();
    };
  }, [focusInput]);

  async function refreshFilteredHints(): Promise<void> {
    const data = await fetchFamilySuggestions(100);
    applyFreshGroups(data);
  }

  async function handleAddFocus(label: string, entityId?: string | null): Promise<void> {
    const clean = label.trim();
    if (!clean || focusBusy) return;
    setFocusBusy(true);
    setFocusError(null);
    try {
      const entry = await addFamilyFocus(clean, entityId ?? null);
      setFocusList(prev =>
        prev.some(p => p.id === entry.id)
          ? prev
          : [...prev, entry].sort((a, b) => a.label.localeCompare(b.label)),
      );
      setFocusInput("");
      setFocusSuggestions([]);
      await refreshFilteredHints();
    } catch (err) {
      setFocusError(err instanceof Error ? err.message : "Could not add focus person.");
    } finally {
      setFocusBusy(false);
    }
  }

  async function handleRemoveFocus(entry: FamilyFocusPerson): Promise<void> {
    if (focusBusy) return;
    setFocusBusy(true);
    setFocusError(null);
    try {
      await removeFamilyFocus(entry.id);
      setFocusList(prev => prev.filter(p => p.id !== entry.id));
      await refreshFilteredHints();
    } catch (err) {
      setFocusError(err instanceof Error ? err.message : "Could not remove focus person.");
      try {
        setFocusList(await fetchFamilyFocus());
      } catch {
        // Keep current chips on failed refresh.
      }
    } finally {
      setFocusBusy(false);
    }
  }

  async function handleRescan(): Promise<void> {
    if (rescanning) return;
    setRescanning(true);
    setFamilyError(null);
    try {
      const data = await fetchFamilySuggestions(100);
      applyFreshGroups(data);
      const remaining = countUndecidedPairs(data);
      setRescanNote(
        `Rescanned from current graph — ${remaining} pair${remaining === 1 ? "" : "s"} to review.`,
      );
    } catch (err) {
      setRescanNote(err instanceof Error ? err.message : "Could not rescan family hints.");
    } finally {
      setRescanning(false);
    }
  }

  const familyView = useMemo(() => {
    const serverHidden = new Set<string>();
    for (const g of familyGroups) {
      for (const p of g.hidden_pairs ?? []) {
        if (p.length === 2) serverHidden.add(familyPairKey(p[0], p[1]));
      }
    }
    return familyGroups
      .map(group => {
        const allowed = group.focus_pairs
          ? new Set(
              group.focus_pairs
                .filter(p => p.length === 2)
                .map(p => familyPairKey(p[0], p[1])),
            )
          : null;
        return {
          group,
          pairs: familyPairs(group.members).filter(([a, b]) => {
            const key = familyPairKey(a.id, b.id);
            return (!allowed || allowed.has(key)) && !serverHidden.has(key) && !dismissedPairKeys.has(key);
          }),
        };
      })
      .filter(v => v.pairs.length > 0);
  }, [familyGroups, dismissedPairKeys]);

  async function handleConfirmFamily(a: KgEntity, b: KgEntity): Promise<void> {
    const key = familyPairKey(a.id, b.id);
    setConfirmingPairKey(key);
    setFamilyErrorKey(null);
    try {
      await confirmFamilyRelation(a.id, b.id);
      justConfirmedKeyRef.current = key;
      setConfirmedPairKeys(prev => new Set([...prev, key]));
    } catch (err) {
      setFamilyErrorKey({
        key,
        text: err instanceof Error ? err.message : "Could not confirm.",
      });
    } finally {
      setConfirmingPairKey(null);
    }
  }

  function handleDismissFamily(a: KgEntity, b: KgEntity): void {
    const key = familyPairKey(a.id, b.id);
    setDismissedPairKeys(prev => new Set([...prev, key]));
    void dismissFamilyPair(a.id, b.id).catch(() => {});
  }

  function toggleFamilyExpanded(key: string): void {
    setExpandedFamilies(prev => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  async function handleUniteCompleted(info: UniteCompletedInfo): Promise<void> {
    const mergedAway = new Set(
      info.items.filter(i => i.id !== info.survivorId).map(i => i.id),
    );
    setFamilyGroups(prev =>
      prev
        .map(g => ({ ...g, members: g.members.filter(m => !mergedAway.has(m.id)) }))
        .filter(g => g.members.length >= 2),
    );
    setUnitePair(null);
    const survItem = info.items.find(i => i.id === info.survivorId);
    setUndoState({
      message: `United into "${info.finalName.trim() || survItem?.label || "one"}" (${info.result.merged_count} merged).`,
      aliasIds: [...mergedAway],
      survivorId: info.survivorId,
      prevName: survItem?.prevDisplayName ?? null,
    });
    setUndoSeq(n => n + 1);
    setUndoVisible(true);
    try {
      const data = await fetchFamilySuggestions(100);
      applyFreshGroups(data);
    } catch {
      // Optimistic removal already hid merged pairs; manual Rescan retries the refresh.
    }
  }

  async function handleUndoUnite(): Promise<void> {
    if (!undoState || undoBusy) return;
    setUndoBusy(true);
    try {
      for (const aid of undoState.aliasIds) {
        try {
          await splitEntity(aid);
        } catch {
          // Already split or no longer an alias — continue restoring the rest.
        }
      }
      if (undoState.prevName !== null) {
        try {
          await renameEntity(undoState.survivorId, undoState.prevName);
        } catch {
          // Name restore best-effort; split already restored structure.
        }
      }
      setUndoVisible(false);
      setUndoState(null);
      try {
        const data = await fetchFamilySuggestions(100);
        applyFreshGroups(data);
      } catch {
        // Keep current view if refresh fails; Rescan button retries.
      }
    } finally {
      setUndoBusy(false);
    }
  }

  const uniteCandidates: UniteCandidate[] = useMemo(() => {
    if (!unitePair) return [];
    return unitePair.map(ent => ({
      id: ent.id,
      label: entityDisplayName(ent),
      value: ent.normalized_value,
      type: ent.entity_type,
      prevDisplayName: ent.display_name ?? null,
    }));
  }, [unitePair]);

  const preferredSurvivorId = useMemo(() => {
    const sorted = [...uniteCandidates].sort((a, b) => b.label.length - a.label.length);
    return sorted[0]?.id;
  }, [uniteCandidates]);

  const rescanButton = (
    <button
      type="button"
      className="kg-merge-btn kg-fam-rescan-btn"
      disabled={rescanning || familyLoading}
      onClick={() => void handleRescan()}
    >
      {rescanning ? "Rescanning…" : "Rescan family hints"}
    </button>
  );

  if (mode === "simple") {
    const summary = summarizeFamilyHints(familyGroups);
    return (
      <section className="kg-fam-simple" aria-label="Family hint statistics" role="region">
        <h4 className="kgd-title">Family hints</h4>
        <p className="muted small" style={{ margin: "2px 0 10px" }}>
          Shared-surname hints — a weak signal, not a fact.
        </p>
        {familyLoading ? (
          <p role="status" className="muted">Loading family hints…</p>
        ) : familyError ? (
          <p role="alert" className="status-error">{familyError}</p>
        ) : (
          <>
            <div className="kgd-big-stat">
              <div className="muted small">Undecided pairs</div>
              <div className="kgd-big-num">{summary.pairs}</div>
            </div>
            <div className="kgd-stat-line"><span className="muted">Surname groups with hints</span><strong>{summary.groups}</strong></div>
            <div className="kgd-stat-line"><span className="muted">People involved</span><strong>{summary.people}</strong></div>
            {focusList.length > 0 && (
              <p className="muted small" style={{ margin: "8px 0 0" }}>
                Filtered to {focusList.length} focus {focusList.length === 1 ? "person" : "people"}.
              </p>
            )}
            <p className="muted" style={{ fontSize: 12.5, lineHeight: 1.45, margin: "16px 0 10px" }}>
              Confirming or dismissing family hints is available in Advanced mode.
            </p>
            <button
              type="button"
              className="kgd-p-btn kgd-p-acc"
              style={{ width: "100%", minHeight: 46 }}
              onClick={() => onSwitchToAdvanced?.()}
            >
              Switch to Advanced mode
            </button>
          </>
        )}
      </section>
    );
  }

  const visibleFocusSuggestions = focusSuggestions.filter(
    s =>
      !focusList.some(
        f =>
          f.entity_id === s.id ||
          f.label.trim().toLowerCase() === entityDisplayName(s).trim().toLowerCase(),
      ),
  );

  return (
    <div className="kg-fam-standalone">
      <section className="kg-fam-focus-box" aria-label="Family focus people">
        <div className="kg-fam-focus-head">
          <h4 className="kgd-title">Focus people</h4>
          <span className="muted small">{focusList.length} listed</span>
        </div>
        <p className="muted small kg-fam-focus-help">
          Only show hints related to these people — close spellings and partial names match too.
          Empty list shows all shared-surname hints.
        </p>
        {focusList.length > 0 && (
          <ul className="kg-fam-focus-chips" aria-label="Focus people list">
            {focusList.map(f => (
              <li key={f.id} className="kg-fam-focus-chip">
                <span title={f.entity_id ? "Linked knowledge-graph person" : "Name / partial-name pattern"}>
                  {f.label}
                </span>
                <button
                  type="button"
                  aria-label={`Remove ${f.label} from focus list`}
                  disabled={focusBusy}
                  onClick={() => void handleRemoveFocus(f)}
                >
                  ×
                </button>
              </li>
            ))}
          </ul>
        )}
        <div className="kg-fam-focus-add-row">
          <input
            type="text"
            className="kgd-input"
            value={focusInput}
            aria-label="Add focus person"
            placeholder="Name, partial name or surname…"
            maxLength={120}
            onChange={e => setFocusInput(e.target.value)}
            onKeyDown={e => {
              if (e.key === "Enter") {
                e.preventDefault();
                void handleAddFocus(focusInput);
              }
            }}
          />
          <button
            type="button"
            className="kg-merge-btn"
            disabled={focusBusy || !focusInput.trim()}
            onClick={() => void handleAddFocus(focusInput)}
          >
            Add
          </button>
        </div>
        {focusInput.trim() && visibleFocusSuggestions.length > 0 && (
          <div className="kg-fam-focus-suggest" aria-label="Matching knowledge-graph people">
            <div className="muted small">Pick from knowledge graph to track exact person:</div>
            {visibleFocusSuggestions.map(e => (
              <button
                key={e.id}
                type="button"
                className="kg-fam-focus-suggest-item"
                disabled={focusBusy}
                onClick={() => void handleAddFocus(entityDisplayName(e), e.id)}
              >
                {entityDisplayName(e)}
              </button>
            ))}
          </div>
        )}
        {focusError && (
          <p role="alert" className="status-error kg-fam-focus-error">
            {focusError}
          </p>
        )}
      </section>
      <section className="kg-fam-section" aria-label="Possible family, shared surname">
        <div className="kg-fam-head-row">
          <h4 className="kg-detail-section-label kg-fam-heading">
            Possible family
            <span className="kg-fam-hint-pill" aria-hidden="true">
              ? Hint
            </span>
          </h4>
          {rescanButton}
        </div>
        <p className="kg-fam-caveat muted">
          People who share a surname. A weak hint, not a fact — a shared surname is not a family.
          Not family hides the hint; Family links them; Same person merges them into one node.
        </p>
        {rescanNote && (
          <p role="status" className="kg-fam-rescan-note muted">
            {rescanNote}
          </p>
        )}
        {familyLoading ? (
          <p role="status" className="kg-status muted">
            Loading family hints...
          </p>
        ) : familyError ? (
          <p role="alert" className="kg-status status-error">
            {familyError}
          </p>
        ) : familyView.length === 0 ? (
          <p className="kg-status muted">No shared surnames — no family hints to review.</p>
        ) : (
          <ul className="kg-fam-list">
            {familyView.map(({ group, pairs }) => {
              const groupKey = group.family_name.toLowerCase();
              const expanded = expandedFamilies.has(groupKey);
              const shown =
                expanded || pairs.length <= FAMILY_PAIRS_COLLAPSED
                  ? pairs
                  : pairs.slice(0, FAMILY_PAIRS_COLLAPSED);
              return (
                <li key={groupKey} className="kg-fam-card">
                  <div className="kg-fam-card-head">
                    <span className="kg-fam-surname" title={group.family_name}>
                      {group.family_name}
                    </span>
                    <span className="kg-fam-count muted">
                      {group.members.length} people
                    </span>
                  </div>
                  <ul className="kg-fam-pairs">
                    {shown.map(([a, b]) => {
                      const key = familyPairKey(a.id, b.id);
                      const nameA = entityDisplayName(a);
                      const nameB = entityDisplayName(b);
                      const confirmed = confirmedPairKeys.has(key);
                      const confirming = confirmingPairKey === key;
                      const err = familyErrorKey?.key === key ? familyErrorKey.text : null;
                      return (
                        <li key={key} className="kg-fam-pair">
                          <div
                            className="kg-fam-tie"
                            aria-label={`${nameA} and ${nameB} share the surname ${group.family_name}`}
                          >
                            <span className="kg-fam-name" title={nameA}>
                              {nameA}
                            </span>
                            <span className="kg-fam-tie-glyph" aria-hidden="true">
                              ··········
                            </span>
                            <span className="kg-fam-name" title={nameB}>
                              {nameB}
                            </span>
                          </div>
                          {confirmed ? (
                            <div className="kg-fam-confirmed">
                              <span className="kg-fam-check" role="status">
                                ✓ Related — confirmed
                              </span>
                              <button
                                type="button"
                                className="kg-merge-btn kg-fam-view-btn"
                                ref={el => {
                                  if (el && justConfirmedKeyRef.current === key) {
                                    el.focus();
                                    justConfirmedKeyRef.current = null;
                                  }
                                }}
                                onClick={() => onViewInGraph?.(a)}
                              >
                                View in graph
                              </button>
                            </div>
                          ) : (
                            <div className="kg-fam-actions">
                              <button
                                type="button"
                                className="kg-merge-btn reject"
                                disabled={confirming}
                                aria-label={`Dismiss ${nameA} and ${nameB} - not family`}
                                onClick={() => handleDismissFamily(a, b)}
                              >
                                Not family
                              </button>
                              <button
                                type="button"
                                className="kg-merge-btn approve"
                                disabled={confirming}
                                aria-label={`Confirm ${nameA} and ${nameB} are family`}
                                onClick={() => void handleConfirmFamily(a, b)}
                              >
                                {confirming ? "Confirming..." : "Family"}
                              </button>
                              <button
                                type="button"
                                className="kg-merge-btn"
                                disabled={confirming}
                                aria-label={`Unite ${nameA} and ${nameB} as same person`}
                                onClick={() => setUnitePair([a, b])}
                              >
                                Same person
                              </button>
                              {err && (
                                <span role="alert" className="kg-fam-pair-error status-error">
                                  {err}
                                </span>
                              )}
                            </div>
                          )}
                        </li>
                      );
                    })}
                  </ul>
                  {pairs.length > FAMILY_PAIRS_COLLAPSED && (
                    <button
                      type="button"
                      className="kg-fam-more"
                      aria-expanded={expanded}
                      onClick={() => toggleFamilyExpanded(groupKey)}
                    >
                      {expanded ? "Show fewer" : `Show all ${pairs.length} pairs`}
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </section>
      {unitePair && (
        <UniteEntitiesModal
          items={uniteCandidates}
          initialSurvivorId={preferredSurvivorId}
          onClose={() => setUnitePair(null)}
          onCompleted={handleUniteCompleted}
        />
      )}
      <ActionToast
        key={undoSeq}
        open={undoVisible && undoState !== null}
        message={undoState?.message ?? ""}
        actionLabel="Undo"
        busyLabel="Undoing…"
        onAction={undoState ? handleUndoUnite : null}
        actionBusy={undoBusy}
        onClose={() => setUndoVisible(false)}
        durationMs={5000}
        pauseOnHover
        showDrain
        showClose
        ariaLabel="Family hint merge result"
        closeLabel="Dismiss merge result"
      />
    </div>
  );
}
