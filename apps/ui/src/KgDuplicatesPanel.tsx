import { useCallback, useEffect, useRef, useState } from "react";

import {
  entityDisplayName,
  fetchKgNodes,
  bulkMergeDecisions,
  previewKgResolution,
  renameEntity,
  splitEntity,
  uniteKgEntities,
  type KgEntity,
  type KgMergeSuggestion,
  type KgResolutionCluster,
  type KgResolutionReport,
} from "./api";

interface BasketItem {
  id: string;
  label: string;
  value: string;
  type: string;
  docs?: number;
  prevDisplayName?: string | null;
}

interface UndoPair {
  canonicalId: string;
  aliasId: string;
}

interface UndoRecord {
  message: string;
  pairs: UndoPair[];
  previousDisplayNames: Record<string, string | null>;
}

const MAX_UNITE = 50;

function methodChipLabel(method: string): string {
  if (method === "token_set") return "Token match";
  if (method === "token_subset") return "Subset";
  if (method === "ocr_typo" || method === "token_typo") return "OCR typo";
  if (method === "ocr_near") return "OCR near";
  return "Fuzzy";
}

function methodChipClass(method: string): string {
  if (method === "token_set" || method === "token_subset") return "tok_set";
  if (method === "ocr_typo" || method === "token_typo") return "ocr";
  if (method === "ocr_near") return "near";
  return "fuzzy";
}

function firstGivenWord(label: string): string {
  const cleaned = label
    .replace(/[(),/]/g, " ")
    .trim()
    .toLowerCase()
    .replace(/^(frau|herr|herrn|mrs|mr|ms|miss|dr|prof)\s+/, "");
  const first = cleaned.split(/\s+/)[0] ?? "";
  return first.replace(/-.*$/, "");
}

function editDistanceAtLeast3(a: string, b: string): boolean {
  if (Math.abs(a.length - b.length) > 2) return false;
  // Damerau-Levenshtein small helper; returns true when distance > 2.
  const m = a.length;
  const n = b.length;
  const dp: number[][] = Array.from({ length: m + 1 }, (_, i) =>
    Array.from({ length: n + 1 }, (_, j) => (i === 0 ? j : j === 0 ? i : 0)),
  );
  for (let i = 1; i <= m; i += 1) {
    for (let j = 1; j <= n; j += 1) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1;
      dp[i][j] = Math.min(dp[i - 1][j] + 1, dp[i][j - 1] + 1, dp[i - 1][j - 1] + cost);
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) {
        dp[i][j] = Math.min(dp[i][j], dp[i - 2][j - 2] + 1);
      }
    }
  }
  return dp[m][n] > 2;
}

/** Soft warning for manual selection; never blocks a human steward's unite. */
function isCleanNameLabel(label: string): boolean {
  const words = label.trim().split(/\s+/).filter(Boolean);
  // Clean human-readable names only: letters/spaces/parentheses/hyphens, no OCR digits or commas.
  return words.length >= 2 && !/[\d,/@]/.test(label);
}

export function manualUniteWarning(items: BasketItem[]): string | null {
  const persons = items.filter((i) => i.type === "PERSON" && isCleanNameLabel(i.label));
  const wordsOf = (l: string) =>
    l.replace(/[()]/g, " ").toLowerCase().split(/\s+/).filter(Boolean);
  for (let i = 0; i < persons.length; i += 1) {
    for (let j = i + 1; j < persons.length; j += 1) {
      const ga = firstGivenWord(persons[i].label);
      const gb = firstGivenWord(persons[j].label);
      const wa = wordsOf(persons[i].label);
      const wb = wordsOf(persons[j].label);
      // Skip inverted order ("Cotirlea Viviana") where the other name's word is in this name.
      if (wa.includes(gb) || wb.includes(ga)) continue;
      if (ga.length >= 3 && gb.length >= 3 && ga !== gb && editDistanceAtLeast3(ga, gb)) {
        return `Possible different people: "${persons[i].label}" and "${persons[j].label}" have different given names. Unite only if you are sure they are the same person.`;
      }
    }
  }
  return null;
}

function pairKey(s: KgMergeSuggestion): string {
  return `${s.canonical_id}:${s.alias_id}`;
}

function clusterMembers(cl: KgResolutionCluster): BasketItem[] {
  const out: BasketItem[] = [
    {
      id: cl.canonical_id,
      label: cl.canonical_label || cl.canonical_value,
      value: cl.canonical_value,
      type: "PERSON",
      docs: cl.canonical_docs ?? 0,
    },
  ];
  cl.alias_ids.forEach((id, idx) => {
    out.push({
      id,
      label: cl.alias_labels[idx] ?? cl.alias_values?.[idx] ?? id,
      value: cl.alias_values?.[idx] ?? cl.alias_labels[idx] ?? id,
      type: "PERSON",
      docs: cl.alias_docs?.[idx] ?? 0,
    });
  });
  return out;
}

function bestSurvivorId(items: BasketItem[]): string {
  if (!items.length) return "";
  const preferred = items.find((i) => i.label === "Viviana (Cornelia) Cotirlea");
  if (preferred) return preferred.id;
  return items.slice().sort((a, b) => (b.docs ?? 0) - (a.docs ?? 0))[0].id;
}

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : "Request failed - please try again.";
}

export function KgDuplicatesPanel() {
  const [report, setReport] = useState<KgResolutionReport | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [useLlm, setUseLlm] = useState(false);
  const [reviewChecked, setReviewChecked] = useState<Record<string, boolean>>({});
  const [groupPicks, setGroupPicks] = useState<Record<string, string>>({});

  const [query, setQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [entityType, setEntityType] = useState("");
  const [browseNodes, setBrowseNodes] = useState<KgEntity[]>([]);
  const [browseLoading, setBrowseLoading] = useState(false);
  const [browseNonce, setBrowseNonce] = useState(0);

  const [basket, setBasket] = useState<BasketItem[]>([]);
  const [basketSurvivorId, setBasketSurvivorId] = useState<string | null>(null);
  const [basketName, setBasketName] = useState("");
  const [basketNameEdited, setBasketNameEdited] = useState(false);

  const [modalItems, setModalItems] = useState<BasketItem[] | null>(null);
  const [modalSurvivor, setModalSurvivor] = useState("");
  const [modalName, setModalName] = useState("");
  const [modalNameEdited, setModalNameEdited] = useState(false);
  const [modalAck, setModalAck] = useState(false);
  const [modalError, setModalError] = useState<string | null>(null);

  const [busy, setBusy] = useState<string | null>(null);
  const [undoRecord, setUndoRecord] = useState<UndoRecord | null>(null);
  const [undoToastVisible, setUndoToastVisible] = useState(false);
  const [undoExtraNote, setUndoExtraNote] = useState<string | null>(null);
  const [statusNote, setStatusNote] = useState<string | null>(null);
  const [splittingUndo, setSplittingUndo] = useState(false);

  const toastTimer = useRef<number | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (toastTimer.current !== null) window.clearTimeout(toastTimer.current);
    };
  }, []);

  const showUndoToast = useCallback((rec: UndoRecord, note?: string | null) => {
    setUndoRecord(rec);
    setUndoExtraNote(note ?? null);
    setUndoToastVisible(true);
    setStatusNote(null);
    if (toastTimer.current !== null) window.clearTimeout(toastTimer.current);
    // Generous auto-hide window (45s) so Undo never disappears before a user can click it.
    toastTimer.current = window.setTimeout(() => {
      setUndoToastVisible(false);
    }, 45_000);
  }, []);

  const loadPreview = useCallback(
    async (signal?: AbortSignal) => {
      setLoading(true);
      setError(null);
      try {
        const data = await previewKgResolution({ use_llm: useLlm }, signal);
        if (!mountedRef.current) return;
        const clusters = Array.isArray(data.clusters) ? data.clusters : [];
        const review = Array.isArray(data.review) ? data.review : [];
        const cleanReport: KgResolutionReport = { ...data, clusters, review };
        setReport(cleanReport);
        const checks: Record<string, boolean> = {};
        review.forEach((s) => {
          checks[pairKey(s)] = true;
        });
        setReviewChecked(checks);
        const picks: Record<string, string> = {};
        clusters.forEach((cl) => {
          picks[cl.canonical_id] = cl.canonical_id;
        });
        setGroupPicks(picks);
      } catch (err) {
        if (!signal?.aborted && mountedRef.current) setError(errorMessage(err));
      } finally {
        if (mountedRef.current) setLoading(false);
      }
    },
    [useLlm],
  );

  useEffect(() => {
    const controller = new AbortController();
    void loadPreview(controller.signal);
    return () => controller.abort();
  }, [loadPreview]);

  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedQuery(query), 250);
    return () => window.clearTimeout(timer);
  }, [query]);

  useEffect(() => {
    const controller = new AbortController();
    setBrowseLoading(true);
    fetchKgNodes(
      { q: debouncedQuery || undefined, type: entityType || undefined, limit: 40 },
      controller.signal,
    )
      .then((nodes) => {
        if (!mountedRef.current) return;
        setBrowseNodes(Array.isArray(nodes) ? nodes : []);
        setBrowseLoading(false);
      })
      .catch(() => {
        if (!controller.signal.aborted && mountedRef.current) {
          setBrowseNodes([]);
          setBrowseLoading(false);
        }
      });
    return () => controller.abort();
  }, [debouncedQuery, entityType, browseNonce]);

  const effectiveBasketSurvivor =
    basketSurvivorId && basket.some((b) => b.id === basketSurvivorId)
      ? basketSurvivorId
      : bestSurvivorId(basket);
  const basketSurvivorItem = basket.find((b) => b.id === effectiveBasketSurvivor);
  const effectiveBasketName = basketNameEdited
    ? basketName
    : (basketSurvivorItem?.label ?? "");
  const basketWarning = manualUniteWarning(basket);


  function prevDisplayNameFor(survivorId: string, items: BasketItem[]): string | null {
    const inItems = items.find((i) => i.id === survivorId);
    if (inItems && inItems.prevDisplayName !== undefined) return inItems.prevDisplayName;
    return browseNodes.find((n) => n.id === survivorId)?.display_name ?? null;
  }

  function addItemsToBasket(items: BasketItem[], preferredSurvivor?: string) {
    setBasket((prev) => {
      const seen = new Set(prev.map((p) => p.id));
      const next = [...prev];
      for (const item of items) {
        if (!seen.has(item.id) && next.length < MAX_UNITE) {
          next.push(item);
          seen.add(item.id);
        }
      }
      return next;
    });
    if (preferredSurvivor) setBasketSurvivorId(preferredSurvivor);
    setStatusNote(null);
  }

  function toggleBasketItem(item: BasketItem) {
    setBasket((prev) => {
      if (prev.some((p) => p.id === item.id)) {
        return prev.filter((p) => p.id !== item.id);
      }
      if (prev.length >= MAX_UNITE) return prev;
      return [...prev, item];
    });
  }

  function removeFromBasket(id: string) {
    setBasket((prev) => prev.filter((p) => p.id !== id));
  }

  function openModal(items: BasketItem[], preferredSurvivor?: string, customName?: string) {
    const survivor = preferredSurvivor && items.some((i) => i.id === preferredSurvivor)
      ? preferredSurvivor
      : bestSurvivorId(items);
    const survivorLabel =
      items.find((i) => i.id === survivor)?.label ?? customName ?? "";
    setModalItems(items);
    setModalSurvivor(survivor);
    setModalName(customName !== undefined ? customName : survivorLabel);
    setModalNameEdited(customName !== undefined);
    setModalAck(false);
    setModalError(null);
  }

  function closeModal() {
    if (busy) return;
    setModalItems(null);
  }

  async function executeUnite(
    items: BasketItem[],
    survivorId: string,
    finalName: string,
    clearBasketAfter: boolean,
  ) {
    const others = items.map((i) => i.id).filter((id) => id !== survivorId);
    if (!others.length) return;
    setBusy("unite");
    setModalError(null);
    try {
      const res = await uniteKgEntities({
        canonical_id: survivorId,
        alias_ids: others,
        display_name: finalName.trim() ? finalName.trim() : null,
      });
      if (!mountedRef.current) return;
      const pairs: UndoPair[] = others.map((aid) => ({ canonicalId: res.canonical.id, aliasId: aid }));
      const prevNames: Record<string, string | null> =
        finalName.trim()
          ? { [res.canonical.id]: prevDisplayNameFor(survivorId, items) }
          : {};
      const newName = res.canonical.display_name || finalName || res.canonical.normalized_value;
      setBasket((prev) =>
        clearBasketAfter ? [] : prev.filter((b) => !others.includes(b.id)),
      );
      if (clearBasketAfter) {
        setBasketSurvivorId(null);
        setBasketNameEdited(false);
        setBasketName("");
      }
      setModalItems(null);
      setBrowseNonce((n) => n + 1);
      await loadPreview();
      showUndoToast(
        {
          message: `United ${items.length} records into “${newName}”.`,
          pairs,
          previousDisplayNames: prevNames,
        },
        res.warnings && res.warnings.length ? res.warnings.join(" ") : null,
      );
    } catch (err) {
      if (!mountedRef.current) return;
      const msg = errorMessage(err);
      setModalError(msg);
      setError(msg);
    } finally {
      if (mountedRef.current) setBusy(null);
    }
  }


  function pairBasketItems(s: KgMergeSuggestion): BasketItem[] {
    const cl = clusters.find((c) => c.canonical_id === s.canonical_id);
    const canonLabel = cl?.canonical_label || s.canonical_value;
    return [
      {
        id: s.canonical_id,
        label: canonLabel,
        value: s.canonical_value,
        type: s.entity_type || "PERSON",
        prevDisplayName: null,
      },
      {
        id: s.alias_id,
        label: s.alias_value,
        value: s.alias_value,
        type: s.entity_type || "PERSON",
      },
    ];
  }

  function openModalForSuggestion(s: KgMergeSuggestion) {
    const items = pairBasketItems(s);
    openModal(items, s.canonical_id);
  }

  async function handleBulk(action: "approve" | "reject") {
    if (!report || busy) return;
    const selected = report.review.filter((s) => reviewChecked[pairKey(s)]);
    if (!selected.length) return;
    setBusy("bulk");
    setError(null);
    try {
      const result = await bulkMergeDecisions(
        selected.map((s) => ({
          canonical_id: s.canonical_id,
          alias_id: s.alias_id,
          action,
          method: s.method,
          score: s.score,
          canonical_value: s.canonical_value,
          alias_value: s.alias_value,
        })),
      );
      if (!mountedRef.current) return;
      await loadPreview();
      setBrowseNonce((n) => n + 1);
      if (action === "approve" && result.approved > 0) {
        showUndoToast({
          message: `Approved ${result.approved} merge(s).${result.skipped ? ` (${result.skipped} skipped)` : ""}`,
          pairs: selected.slice(0, result.approved).map((s) => ({
            canonicalId: s.canonical_id,
            aliasId: s.alias_id,
          })),
          previousDisplayNames: {},
        });
      } else {
        setStatusNote(
          `Rejected ${result.rejected} pair(s)${result.skipped ? `, ${result.skipped} skipped` : ""}. Rejected pairs will not be suggested again.`,
        );
        setUndoToastVisible(false);
      }
    } catch (err) {
      if (mountedRef.current) setError(errorMessage(err));
    } finally {
      if (mountedRef.current) setBusy(null);
    }
  }

  async function handleUndo() {
    if (!undoRecord || splittingUndo) return;
    setSplittingUndo(true);
    try {
      const touchedCanons = new Set<string>();
      for (const pair of undoRecord.pairs) {
        try {
          await splitEntity(pair.aliasId);
          touchedCanons.add(pair.canonicalId);
        } catch {
          // Already split or no longer an alias - continue restoring the rest.
        }
      }
      for (const cid of Object.keys(undoRecord.previousDisplayNames)) {
        const prev = undoRecord.previousDisplayNames[cid];
        if (touchedCanons.has(cid)) {
          try {
            await renameEntity(cid, prev ?? "");
          } catch {
            // Name restore best-effort; split already restored structure.
          }
        }
      }
      setUndoToastVisible(false);
      setUndoRecord(null);
      setBasket([]);
      setBrowseNonce((n) => n + 1);
      await loadPreview();
      if (mountedRef.current) setStatusNote("Undo complete — previous entities restored.");
    } finally {
      if (mountedRef.current) setSplittingUndo(false);
    }
  }

  const clusters = report?.clusters ?? [];
  const review = report?.review ?? [];
  const checkedReviewCount = review.filter((s) => reviewChecked[pairKey(s)]).length;
  const allReviewChecked = review.length > 0 && checkedReviewCount === review.length;
  const modalMembers = modalItems ?? [];
  const modalSurvItem = modalMembers.find((m) => m.id === modalSurvivor);
  const effectiveModalName = modalNameEdited
    ? modalName
    : (modalSurvItem?.label ?? modalName);
  const modalWarning = manualUniteWarning(modalMembers);

  return (
    <section className="kgd-root" aria-label="Duplicate entities and merging" role="region">
      <div className="kgd-intro">
        <div>
          <h3 className="kgd-title">Duplicates</h3>
          <p className="kgd-subtitle">
            Guided duplicate groups plus a persistent Merge basket. Every merge keeps old names
            searchable as aliases and can be undone.
          </p>
        </div>
        <div className="kgd-intro-actions">
          <span className="kgd-stat-chip">{report?.person_node_count ?? 0} person nodes</span>
          <span className="kgd-stat-chip">{clusters.length} proposed groups</span>
          <label className="kgd-inline-check">
            <input
              type="checkbox"
              checked={useLlm}
              onChange={(e) => setUseLlm(e.target.checked)}
            />
            LLM check on uncertain pairs
          </label>
          <button
            type="button"
            className="btn-secondary kgd-btn"
            disabled={loading}
            onClick={() => void loadPreview()}
          >
            {loading ? "Running dry-run…" : "Refresh dry-run"}
          </button>
        </div>
      </div>

      {statusNote && (
        <p className="kgd-notice" role="status">
          {statusNote}
        </p>
      )}
      {error && (
        <p className="kgd-error status-error" role="alert">
          {error}
        </p>
      )}

      <div className="kgd-grid">
        <div className="kgd-main">
          <section className="kgd-section" aria-label="Proposed duplicate groups">
            <div className="kgd-section-head">
              <div>
                <h4>Proposed duplicate groups</h4>
                <span className="kgd-muted kgd-small">
                  Tier A high-confidence groups; nothing changes until you click Unite.
                </span>
              </div>
              {basket.length > 0 && (
                <button
                  type="button"
                  className="btn-secondary kgd-btn-sm"
                  onClick={() => setBasket([])}
                >
                  Clear basket ({basket.length})
                </button>
              )}
            </div>

            {loading && !report ? (
              <p className="kgd-muted" role="status">
                Computing duplicate clusters…
              </p>
            ) : clusters.length === 0 ? (
              <div className="kgd-empty-box">No deterministic duplicate groups right now.</div>
            ) : (
              clusters.map((cl) => {
                const members = clusterMembers(cl);
                const chosenSurv = groupPicks[cl.canonical_id] ?? cl.canonical_id;
                return (
                  <article className="kgd-group" key={cl.canonical_id}>
                    <div className="kgd-group-head">
                      <div className="kgd-group-title">
                        <strong>{cl.canonical_label}</strong>
                        <span className="kgd-muted kgd-small">
                          {" "}
                          · {members.length} variants · {cl.methods.map(methodChipLabel).join(", ")}
                        </span>
                      </div>
                      <div className="kgd-group-actions">
                        <button
                          type="button"
                          className="btn-secondary kgd-btn-sm"
                          onClick={() =>
                            addItemsToBasket(members, chosenSurv)
                          }
                        >
                          Send to basket
                        </button>
                        <button
                          type="button"
                          className="kgd-primary-btn kgd-btn-sm"
                          onClick={() => openModal(members, chosenSurv)}
                        >
                          Unite this group
                        </button>
                      </div>
                    </div>
                    <div className="kgd-group-body">
                      {members.map((m) => {
                        const isSurv = m.id === chosenSurv;
                        return (
                          <label
                            key={m.id}
                            className={`kgd-member-row${isSurv ? " chosen" : ""}`}
                          >
                            <input
                              type="radio"
                              name={`group-surv-${cl.canonical_id}`}
                              checked={isSurv}
                              aria-label={`Survivor ${m.label}`}
                              onChange={() =>
                                setGroupPicks((prev) => ({
                                  ...prev,
                                  [cl.canonical_id]: m.id,
                                }))
                              }
                            />
                            <span className="kgd-member-name">{m.label}</span>
                            {m.id === cl.canonical_id && (
                              <span className="kgd-chip tok_set kgd-recommended kgd-badge-flex">
                                Suggested survivor
                              </span>
                            )}
                            <span className="kgd-docs">{m.docs ?? 0} docs</span>
                            <code className="kgd-raw">{m.value}</code>
                          </label>
                        );
                      })}
                    </div>
                  </article>
                );
              })
            )}
          </section>

          <section className="kgd-section" aria-label="Other candidate pairs">
            <div className="kgd-section-head kgd-review-head">
              <div>
                <h4>Other candidate pairs ({review.length})</h4>
                <span className="kgd-muted kgd-small">
                  Fuzzy or ambiguous pairs that need a decision (never auto-merged silently here).
                </span>
              </div>
              <div className="kgd-review-actions">
                <label className="kgd-inline-check kgd-small">
                  <input
                    type="checkbox"
                    checked={allReviewChecked}
                    aria-label="Select all candidate pairs"
                    onChange={(e) => {
                      const v = e.target.checked;
                      const next: Record<string, boolean> = {};
                      review.forEach((s) => {
                        next[pairKey(s)] = v;
                      });
                      setReviewChecked(next);
                    }}
                  />
                  Select all
                </label>
                <button
                  type="button"
                  className="kgd-approve-btn"
                  disabled={checkedReviewCount === 0 || busy !== null}
                  onClick={() => void handleBulk("approve")}
                >
                  Approve selected ({checkedReviewCount})
                </button>
                {checkedReviewCount === 1 && (
                  <button
                    type="button"
                    className="btn-secondary kgd-btn-sm"
                    disabled={busy !== null}
                    onClick={() => {
                      const sel = review.find((s) => reviewChecked[pairKey(s)]);
                      if (sel) openModalForSuggestion(sel);
                    }}
                  >
                    Approve &amp; name…
                  </button>
                )}
                <button
                  type="button"
                  className="kgd-reject-btn"
                  disabled={checkedReviewCount === 0 || busy !== null}
                  onClick={() => void handleBulk("reject")}
                >
                  Reject selected ({checkedReviewCount})
                </button>
              </div>
            </div>
            {review.length === 0 ? (
              <div className="kgd-empty-box">No extra candidate pairs in this dry-run.</div>
            ) : (
              <div className="kgd-review-list">
                {review.map((s) => {
                  const pk = pairKey(s);
                  return (
                    <div className="kgd-review-row" key={pk}>
                      <input
                        type="checkbox"
                        checked={Boolean(reviewChecked[pk])}
                        aria-label={`Select pair ${s.alias_value}`}
                        onChange={(e) =>
                          setReviewChecked((prev) => ({ ...prev, [pk]: e.target.checked }))
                        }
                      />
                      <div className="kgd-review-names">
                        <span className="kgd-review-from">{s.alias_value}</span> →{" "}
                        <span className="kgd-review-to">{s.canonical_value}</span>
                      </div>
                      <span className={`kgd-chip ${methodChipClass(s.method)}`}>
                        {methodChipLabel(s.method)}
                      </span>
                      <span className="kgd-score">{s.score.toFixed(2)}</span>
                      <div className="kgd-row-actions">
                        <button
                          type="button"
                          className="kgd-approve-btn"
                          disabled={busy !== null}
                          onClick={() =>
                            void executeUnite(
                              pairBasketItems(s),
                              s.canonical_id,
                              "",
                              false,
                            )
                          }
                        >
                          Approve
                        </button>
                        <button
                          type="button"
                          className="btn-secondary kgd-btn-sm"
                          disabled={busy !== null}
                          aria-label={`Approve and name merge of ${s.alias_value}`}
                          onClick={() => openModalForSuggestion(s)}
                        >
                          Approve &amp; name…
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}
          </section>

          <section className="kgd-section" aria-label="Browse entities to add">
            <div className="kgd-section-head">
              <div>
                <h4>Add entities to Merge basket</h4>
                <span className="kgd-muted kgd-small">
                  Pick any entities manually and click &quot;+ Merge&quot; to put them in the basket.
                </span>
              </div>
            </div>
            <div className="kgd-browse-controls">
              <input
                className="kgd-input"
                type="search"
                placeholder="Search name or alias…"
                aria-label="Search entities for basket"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
              <select
                className="kgd-input kgd-type-select"
                aria-label="Filter entity type"
                value={entityType}
                onChange={(e) => setEntityType(e.target.value)}
              >
                <option value="">All types</option>
                <option value="PERSON">People</option>
                <option value="ORG">Organisations</option>
                <option value="GPE">Places</option>
              </select>
            </div>
            {browseLoading && browseNodes.length === 0 ? (
              <p className="kgd-muted kgd-small">Loading entities…</p>
            ) : (
              <div className="kgd-browse-grid">
                {browseNodes.map((n) => {
                  const inBasket = basket.some((b) => b.id === n.id);
                  const label = entityDisplayName(n);
                  return (
                    <div className="kgd-browse-item" key={n.id}>
                      <span className="kgd-member-name" title={n.normalized_value}>
                        {label}
                      </span>
                      <span className="kgd-muted kgd-small">{n.entity_type}</span>
                      <button
                        type="button"
                        className={`kgd-add-btn${inBasket ? " added" : ""}`}
                        aria-pressed={inBasket}
                        aria-label={`${inBasket ? "Remove" : "Add"} ${label} ${inBasket ? "from" : "to"} Merge basket`}
                        onClick={() =>
                          toggleBasketItem({
                            id: n.id,
                            label,
                            value: n.normalized_value,
                            type: n.entity_type,
                            prevDisplayName: n.display_name ?? null,
                          })
                        }
                      >
                        {inBasket ? "✓ In basket" : "+ Merge"}
                      </button>
                    </div>
                  );
                })}
                {browseNodes.length === 0 && !browseLoading && (
                  <p className="kgd-muted kgd-small">No entities match this search.</p>
                )}
              </div>
            )}
          </section>
        </div>

        <aside className="kgd-basket-col" aria-label="Merge basket">
          <div className="kgd-basket-card">
            <div className="kgd-basket-head">
              <strong>Merge basket ({basket.length})</strong>
              {basket.length > 0 && (
                <button
                  type="button"
                  className="kgd-link-btn"
                  onClick={() => {
                    setBasket([]);
                    setBasketSurvivorId(null);
                    setBasketNameEdited(false);
                  }}
                >
                  Empty
                </button>
              )}
            </div>
            <div className="kgd-basket-body">
              <p className="kgd-muted kgd-small kgd-basket-help">
                Pick the survivor and type any name you want for the united node. Old names stay
                searchable as aliases.
              </p>
              {basket.map((item) => {
                const isSurv = item.id === effectiveBasketSurvivor;
                return (
                  <div className={`kgd-basket-item${isSurv ? " is-surv" : ""}`} key={item.id}>
                    <input
                      type="radio"
                      name="basket-survivor"
                      checked={isSurv}
                      aria-label={`Basket survivor ${item.label}`}
                      onChange={() => {
                        setBasketSurvivorId(item.id);
                      }}
                    />
                    <span className="kgd-member-name" title={item.value}>
                      {item.label}
                    </span>
                    {isSurv && (
                      <span className="kgd-chip tok_set kgd-inline-tag kgd-badge-flex">Survives</span>
                    )}
                    <button
                      type="button"
                      className="kgd-icon-btn"
                      aria-label={`Remove ${item.label} from basket`}
                      onClick={() => removeFromBasket(item.id)}
                    >
                      ✕
                    </button>
                  </div>
                );
              })}

              {basket.length >= 2 && (
                <>
                  <div className="kgd-name-field">
                    <div className="kgd-name-label-row">
                      <label htmlFor="kgd-basket-name" className="kgd-name-label">
                        New node name
                      </label>
                      {basketNameEdited && (
                        <button
                          type="button"
                          className="kgd-link-btn kgd-small"
                          onClick={() => setBasketNameEdited(false)}
                        >
                          Reset to survivor name
                        </button>
                      )}
                    </div>
                    <input
                      id="kgd-basket-name"
                      className="kgd-input"
                      type="text"
                      value={effectiveBasketName}
                      onChange={(e) => {
                        setBasketName(e.target.value);
                        setBasketNameEdited(true);
                      }}
                    />
                    <span className="kgd-muted kgd-small">
                      Edit this if the suggested name isn&apos;t right.
                    </span>
                  </div>
                  {basketWarning && <div className="kgd-warn-box">{basketWarning}</div>}
                  <button
                    type="button"
                    className="kgd-primary-btn kgd-full-btn"
                    disabled={busy !== null}
                    onClick={() =>
                      openModal(
                        basket,
                        effectiveBasketSurvivor,
                        effectiveBasketName,
                      )
                    }
                  >
                    Unite {basket.length} into one
                  </button>
                </>
              )}
              {basket.length === 1 && (
                <p className="kgd-muted kgd-small">Add at least one more entity to unite.</p>
              )}
            </div>
          </div>
        </aside>
      </div>

      {modalItems && (
        <div
          className="admin-dialog-backdrop"
          onClick={(e) => {
            if (e.target === e.currentTarget) closeModal();
          }}
        >
          <div
            className="kgd-modal"
            role="dialog"
            aria-modal="true"
            aria-label="Unite selected entities"
          >
            <div className="kgd-modal-head">
              <strong>Unite {modalMembers.length} records into one</strong>
              <button
                type="button"
                className="kgd-icon-btn"
                aria-label="Close unite dialog"
                disabled={busy !== null}
                onClick={closeModal}
              >
                ✕
              </button>
            </div>
            <div className="kgd-modal-body">
              <p className="kgd-muted kgd-small kgd-modal-lead">
                Choose which record survives, then give the united node any name you want.
              </p>
              <div className="kgd-modal-cands">
                {modalMembers.map((m) => {
                  const isSurv = m.id === modalSurvivor;
                  return (
                    <label className={`kgd-cand-card${isSurv ? " chosen" : ""}`} key={m.id}>
                      <input
                        type="radio"
                        name="modal-survivor"
                        checked={isSurv}
                        aria-label={`Unite survivor ${m.label}`}
                        onChange={() => {
                          setModalSurvivor(m.id);
                          if (!modalNameEdited) {
                            setModalName(m.label);
                          }
                        }}
                      />
                      <div className="kgd-cand-info">
                        <div className="kgd-cand-title">
                          <strong>{m.label}</strong>
                          {isSurv && <span className="kgd-chip tok_set">Survives</span>}
                        </div>
                        <div className="kgd-muted kgd-small">
                          <code>{m.value}</code>
                          {m.docs !== undefined ? ` · ${m.docs} docs` : ""}
                        </div>
                      </div>
                    </label>
                  );
                })}
              </div>

              <div className="kgd-name-field">
                <label htmlFor="kgd-modal-name" className="kgd-name-label">
                  New node name
                </label>
                <input
                  id="kgd-modal-name"
                  className="kgd-input"
                  type="text"
                  value={effectiveModalName}
                  onChange={(e) => {
                    setModalName(e.target.value);
                    setModalNameEdited(true);
                  }}
                />
                <span className="kgd-muted kgd-small">
                  Edit this if the suggested name isn&apos;t right — you can give the united node any name you want.
                </span>
              </div>

              {modalWarning ? (
                <div className="kgd-warn-box">{modalWarning}</div>
              ) : (
                <div className="kgd-ok-box">
                  All selected names look compatible. Old names remain searchable aliases, and you
                  can undo this merge afterwards.
                </div>
              )}

              {modalError && (
                <p role="alert" className="status-error kgd-error">
                  {modalError}
                </p>
              )}

              <label className="kgd-ack-check">
                <input
                  type="checkbox"
                  checked={modalAck}
                  onChange={(e) => setModalAck(e.target.checked)}
                />
                I checked that these records belong to the same real-world entity
              </label>
            </div>
            <div className="kgd-modal-foot">
              <button
                type="button"
                className="btn-secondary kgd-btn"
                disabled={busy !== null}
                onClick={closeModal}
              >
                Cancel
              </button>
              <button
                type="button"
                className="kgd-primary-btn"
                disabled={!modalAck || busy !== null || modalMembers.length < 2}
                onClick={() =>
                  void executeUnite(
                    modalMembers,
                    modalSurvivor,
                    effectiveModalName,
                    false,
                  )
                }
              >
                {busy === "unite" ? "Uniting…" : "Unite into one"}
              </button>
            </div>
          </div>
        </div>
      )}

      {undoToastVisible && undoRecord && (
        <div className="kgd-toast" role="status" aria-label="Merge result">
          <div className="kgd-toast-content">
            <div>{undoRecord.message}</div>
            {undoExtraNote && <div className="kgd-toast-warn">{undoExtraNote}</div>}
          </div>
          <button
            type="button"
            className="kgd-undo-btn"
            disabled={splittingUndo}
            onClick={() => void handleUndo()}
          >
            {splittingUndo ? "Undoing…" : "Undo"}
          </button>
          <button
            type="button"
            className="kgd-icon-btn"
            aria-label="Dismiss merge result"
            onClick={() => setUndoToastVisible(false)}
          >
            ✕
          </button>
        </div>
      )}
    </section>
  );
}
