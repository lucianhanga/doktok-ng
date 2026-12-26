import { useState } from "react";

import { uniteKgEntities, type KgUniteResult } from "./api";

export interface UniteCandidate {
  id: string;
  label: string;
  value: string;
  type: string;
  docs?: number;
  prevDisplayName?: string | null;
}

export interface UniteCompletedInfo {
  result: KgUniteResult;
  items: UniteCandidate[];
  survivorId: string;
  finalName: string;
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

function isCleanNameLabel(label: string): boolean {
  const words = label.trim().split(/\s+/).filter(Boolean);
  return words.length >= 2 && !/[\d,/@]/.test(label);
}

/** Soft warning for manual selection; never blocks a human steward's unite. */
export function manualUniteWarning(items: UniteCandidate[]): string | null {
  const persons = items.filter((i) => i.type === "PERSON" && isCleanNameLabel(i.label));
  const wordsOf = (l: string) =>
    l.replace(/[()]/g, " ").toLowerCase().split(/\s+/).filter(Boolean);
  for (let i = 0; i < persons.length; i += 1) {
    for (let j = i + 1; j < persons.length; j += 1) {
      const ga = firstGivenWord(persons[i].label);
      const gb = firstGivenWord(persons[j].label);
      const wa = wordsOf(persons[i].label);
      const wb = wordsOf(persons[j].label);
      if (wa.includes(gb) || wb.includes(ga)) continue;
      if (ga.length >= 3 && gb.length >= 3 && ga !== gb && editDistanceAtLeast3(ga, gb)) {
        return `Possible different people: "${persons[i].label}" and "${persons[j].label}" have different given names. Unite only if you are sure they are the same person.`;
      }
    }
  }
  return null;
}

export function UniteEntitiesModal({
  items,
  initialSurvivorId,
  initialName,
  onClose,
  onCompleted,
}: {
  items: UniteCandidate[];
  initialSurvivorId?: string;
  initialName?: string;
  onClose: () => void;
  onCompleted: (info: UniteCompletedInfo) => void | Promise<void>;
}) {
  const [survivor, setSurvivor] = useState<string>(
    () =>
      (initialSurvivorId && items.some((i) => i.id === initialSurvivorId)
        ? initialSurvivorId
        : items[0]?.id) ?? "",
  );
  const initialSurvLabel = items.find((i) => i.id === survivor)?.label ?? "";
  const [name, setName] = useState<string>(
    initialName !== undefined ? initialName : initialSurvLabel,
  );
  const [nameEdited, setNameEdited] = useState<boolean>(initialName !== undefined);
  const [ack, setAck] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const survItem = items.find((m) => m.id === survivor);
  const effectiveName = nameEdited ? name : (survItem?.label ?? name);
  const warning = manualUniteWarning(items);
  const typesPresent = Array.from(new Set(items.map((i) => i.type))).sort();
  const mixedTypes = typesPresent.length > 1;

  async function confirm() {
    if (!ack || busy || items.length < 2) return;
    setBusy(true);
    setError(null);
    try {
      const res = await uniteKgEntities({
        canonical_id: survivor,
        alias_ids: items.map((i) => i.id).filter((id) => id !== survivor),
        display_name: effectiveName.trim() ? effectiveName.trim() : null,
      });
      await onCompleted({
        result: res,
        items,
        survivorId: survivor,
        finalName: effectiveName,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Request failed - please try again.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div
      className="admin-dialog-backdrop"
      onClick={(e) => {
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <div className="kgd-modal" role="dialog" aria-modal="true" aria-label="Unite selected entities">
        <div className="kgd-modal-head">
          <strong>Unite {items.length} records into one</strong>
          <button
            type="button"
            className="kgd-icon-btn"
            aria-label="Close unite dialog"
            disabled={busy}
            onClick={onClose}
          >
            ✕
          </button>
        </div>
        <div className="kgd-modal-body">
          <p className="kgd-muted kgd-small kgd-modal-lead">
            Choose which record survives, then give the united node any name you want.
          </p>
          <div className="kgd-modal-cands">
            {items.map((m) => {
              const isSurv = m.id === survivor;
              return (
                <label className={`kgd-cand-card${isSurv ? " chosen" : ""}`} key={m.id}>
                  <input
                    type="radio"
                    name="modal-survivor"
                    checked={isSurv}
                    aria-label={`Unite survivor ${m.label}`}
                    onChange={() => setSurvivor(m.id)}
                  />
                  <div className="kgd-cand-info">
                    <div className="kgd-cand-title">
                      <strong>{m.label}</strong>
                      <span style={{ display: "flex", gap: "0.35rem", alignItems: "center" }}>
                        <span className="kgd-chip">{m.type}</span>
                        {isSurv && <span className="kgd-chip tok_set">Survives</span>}
                      </span>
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
              value={effectiveName}
              onChange={(e) => {
                setName(e.target.value);
                setNameEdited(true);
              }}
            />
            <span className="kgd-muted kgd-small">
              Edit this if the suggested name isn&apos;t right — you can give the united node any name you want.
            </span>
          </div>

          {mixedTypes ? (
            <div className="kgd-warn-box" role="note">
              Different entity types selected ({typesPresent.join(", ")}). Please unite only nodes
              of the same type — for example GPE places with GPE places, not postal codes (Z) with places (G).
            </div>
          ) : warning ? (
            <div className="kgd-warn-box">{warning}</div>
          ) : (
            <div className="kgd-ok-box">
              All selected names look compatible. Old names remain searchable aliases, and you
              can undo this merge afterwards.
            </div>
          )}

          {error && (
            <p role="alert" className="status-error kgd-error">
              {error}
            </p>
          )}

          <label className="kgd-ack-check">
            <input type="checkbox" checked={ack} onChange={(e) => setAck(e.target.checked)} />
            I checked that these records belong to the same real-world entity
          </label>
        </div>
        <div className="kgd-modal-foot">
          <button type="button" className="btn-secondary kgd-btn" disabled={busy} onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="kgd-primary-btn"
            disabled={!ack || busy || items.length < 2 || mixedTypes}
            onClick={() => void confirm()}
          >
            {busy ? "Uniting…" : "Unite into one"}
          </button>
        </div>
      </div>
    </div>
  );
}
