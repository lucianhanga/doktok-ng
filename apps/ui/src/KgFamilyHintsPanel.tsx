import { useEffect, useMemo, useRef, useState } from "react";

import { summarizeFamilyHints } from "./duplicatesStats";
import type { UiMode } from "./mode";

import {
  confirmFamilyRelation,
  dismissFamilyPair,
  entityDisplayName,
  fetchFamilySuggestions,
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
  const justConfirmedKeyRef = useRef<string | null>(null);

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
    return () => c.abort();
  }, []);

  const familyView = useMemo(() => {
    const serverHidden = new Set<string>();
    for (const g of familyGroups) {
      for (const p of g.hidden_pairs ?? []) {
        if (p.length === 2) serverHidden.add(familyPairKey(p[0], p[1]));
      }
    }
    return familyGroups
      .map(group => ({
        group,
        pairs: familyPairs(group.members).filter(([a, b]) => {
          const key = familyPairKey(a.id, b.id);
          return !serverHidden.has(key) && !dismissedPairKeys.has(key);
        }),
      }))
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

  return (
    <div className="kg-fam-standalone">
  <section className="kg-fam-section" aria-label="Possible family, shared surname">
          <h4 className="kg-detail-section-label kg-fam-heading">
            Possible family
            <span className="kg-fam-hint-pill" aria-hidden="true">
              ? Hint
            </span>
          </h4>
          <p className="kg-fam-caveat muted">
            People who share a surname. A weak hint, not a fact — a shared surname is not a family.
            Confirm only pairs you know are related; each confirm asserts a link in the graph.
          </p>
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
                                  className="kg-merge-btn approve"
                                  disabled={confirming}
                                  aria-label={`Confirm ${nameA} and ${nameB} are family`}
                                  onClick={() => void handleConfirmFamily(a, b)}
                                >
                                  {confirming ? "Confirming..." : "Confirm family"}
                                </button>
                                <button
                                  type="button"
                                  className="kg-merge-btn reject"
                                  disabled={confirming}
                                  aria-label={`Dismiss ${nameA} and ${nameB} - not family`}
                                  onClick={() => handleDismissFamily(a, b)}
                                >
                                  Not family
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
    </div>
  );
}
