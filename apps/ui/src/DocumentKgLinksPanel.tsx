import { useCallback, useEffect, useRef, useState } from "react";

import { ActionToast } from "./ActionToast";
import {
  addDocumentKgLink,
  entityDisplayName,
  fetchDocumentKgLinks,
  fetchKgNodes,
  removeDocumentKgLink,
  type AddDocumentKgLinkInput,
  type DocumentKgLink,
  type KgEntity,
} from "./api";

interface SelectedPerson {
  id: string;
  label: string;
}

interface ToastUndoState {
  seq: number;
  message: string;
  run: () => Promise<void>;
}

function vehiclePlate(vehicle: KgEntity): string | null {
  const metaPlate = vehicle.metadata?.plate ?? vehicle.metadata?.license_plate;
  if (typeof metaPlate === "string" && metaPlate.trim()) return metaPlate;
  const label = entityDisplayName(vehicle);
  return vehicle.normalized_value !== label ? vehicle.normalized_value : null;
}

export function DocumentKgLinksPanel({
  documentId,
  canWrite,
  defaultVehicleLabel,
}: {
  documentId: string;
  canWrite: boolean;
  defaultVehicleLabel?: string;
}) {
  const [links, setLinks] = useState<DocumentKgLink[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [personInput, setPersonInput] = useState("");
  const [personSuggestions, setPersonSuggestions] = useState<KgEntity[]>([]);
  const [selectedPerson, setSelectedPerson] = useState<SelectedPerson | null>(null);
  const [customPerson, setCustomPerson] = useState<string | null>(null);

  const [vehicleInput, setVehicleInput] = useState("");
  const [vehicleSuggestions, setVehicleSuggestions] = useState<KgEntity[]>([]);
  const [selectedVehicle, setSelectedVehicle] = useState<KgEntity | null>(null);
  const [vehicleLabel, setVehicleLabel] = useState(defaultVehicleLabel ?? "");
  const vehicleLabelEditedRef = useRef(false);

  const [predicate, setPredicate] = useState<"OWNS" | "USES">("OWNS");
  const [toast, setToast] = useState<ToastUndoState | null>(null);
  const seqRef = useRef(0);

  const loadLinks = useCallback(
    (signal?: AbortSignal) => fetchDocumentKgLinks(documentId, signal),
    [documentId],
  );

  useEffect(() => {
    const c = new AbortController();
    setLinks([]);
    setLoading(true);
    setError(null);
    setBusy(false);
    setPersonInput("");
    setPersonSuggestions([]);
    setSelectedPerson(null);
    setCustomPerson(null);
    setVehicleInput("");
    setVehicleSuggestions([]);
    setSelectedVehicle(null);
    vehicleLabelEditedRef.current = false;
    setPredicate("OWNS");
    setToast(null);
    loadLinks(c.signal).then(
      rows => {
        if (!c.signal.aborted) {
          setLinks(Array.isArray(rows) ? rows : []);
          setLoading(false);
        }
      },
      (err: unknown) => {
        if (!c.signal.aborted) {
          setError(err instanceof Error ? err.message : "Could not load knowledge links.");
          setLoading(false);
        }
      },
    );
    return () => c.abort();
  }, [loadLinks, documentId]);

  useEffect(() => {
    if (!vehicleLabelEditedRef.current) setVehicleLabel(defaultVehicleLabel ?? "");
  }, [defaultVehicleLabel, documentId]);

  const trimmedPerson = personInput.trim();
  useEffect(() => {
    if (!trimmedPerson || selectedPerson) {
      setPersonSuggestions([]);
      return;
    }
    const c = new AbortController();
    const timer = window.setTimeout(() => {
      fetchKgNodes({ type: "PERSON", q: trimmedPerson, limit: 6 }, c.signal)
        .then(rows => {
          if (!c.signal.aborted) {
            setPersonSuggestions(rows.filter(r => r.entity_type === "PERSON"));
          }
        })
        .catch(() => {
          if (!c.signal.aborted) setPersonSuggestions([]);
        });
    }, 200);
    return () => {
      window.clearTimeout(timer);
      c.abort();
    };
  }, [trimmedPerson, selectedPerson]);

  const trimmedVehicle = vehicleInput.trim();
  useEffect(() => {
    if (!trimmedVehicle || selectedVehicle) {
      setVehicleSuggestions([]);
      return;
    }
    const c = new AbortController();
    const timer = window.setTimeout(() => {
      fetchKgNodes({ type: "VEHICLE", q: trimmedVehicle, limit: 6 }, c.signal)
        .then(rows => {
          if (!c.signal.aborted) {
            setVehicleSuggestions(rows.filter(r => r.entity_type === "VEHICLE"));
          }
        })
        .catch(() => {
          if (!c.signal.aborted) setVehicleSuggestions([]);
        });
    }, 200);
    return () => {
      window.clearTimeout(timer);
      c.abort();
    };
  }, [trimmedVehicle, selectedVehicle]);

  const freePersonLabel = customPerson ?? trimmedPerson;
  const canSubmit = Boolean(
    !busy &&
      !loading &&
      (selectedPerson || freePersonLabel) &&
      (selectedVehicle || trimmedVehicle),
  );

  async function handleAdd(): Promise<void> {
    if (!canSubmit) return;
    setBusy(true);
    setError(null);
    try {
      const body: AddDocumentKgLinkInput = { predicate };
      if (selectedPerson) body.person_id = selectedPerson.id;
      else body.person_label = freePersonLabel;
      if (selectedVehicle) body.vehicle_id = selectedVehicle.id;
      else body.plate = trimmedVehicle;
      if (vehicleLabel.trim()) body.vehicle_label = vehicleLabel.trim();

      const created = await addDocumentKgLink(documentId, body);
      setSelectedPerson(null);
      setCustomPerson(null);
      setPersonInput("");
      setPersonSuggestions([]);
      setSelectedVehicle(null);
      setVehicleInput("");
      setVehicleSuggestions([]);
      vehicleLabelEditedRef.current = false;
      setVehicleLabel(defaultVehicleLabel ?? "");
      const rows = await loadLinks();
      setLinks(Array.isArray(rows) ? rows : []);
      setToast({
        seq: ++seqRef.current,
        message: `Linked ${created.person_label} to ${created.vehicle_label}.`,
        run: async () => {
          await removeDocumentKgLink(documentId, created.id);
        },
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not add knowledge link.");
    } finally {
      setBusy(false);
    }
  }

  async function handleRemove(link: DocumentKgLink): Promise<void> {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await removeDocumentKgLink(documentId, link.id);
      setLinks(prev => prev.filter(l => l.id !== link.id));
      setToast({
        seq: ++seqRef.current,
        message: `Removed link ${link.person_label} to ${link.vehicle_label}.`,
        run: async () => {
          await addDocumentKgLink(documentId, {
            person_id: link.person_id || undefined,
            person_label: link.person_id ? undefined : link.person_label,
            vehicle_id: link.vehicle_id || undefined,
            plate: link.plate || undefined,
            vehicle_label: link.vehicle_label || undefined,
            vin: link.vin ?? undefined,
            predicate: link.predicate === "USES" ? "USES" : "OWNS",
          });
        },
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not remove knowledge link.");
    } finally {
      setBusy(false);
    }
  }

  async function handleUndo(): Promise<void> {
    if (!toast) return;
    try {
      await toast.run();
      const rows = await loadLinks();
      setLinks(Array.isArray(rows) ? rows : []);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not undo the last action.");
      throw err;
    }
  }

  const showPersonSuggest =
    canWrite && Boolean(trimmedPerson) && !selectedPerson && !customPerson;
  const showVehicleSuggest = canWrite && Boolean(trimmedVehicle) && !selectedVehicle;

  return (
    <section className="entity-group doc-kg-links" aria-label="Knowledge links">
      <div className="entity-group-head">
        <h4>Knowledge links</h4>
      </div>
      <p className="muted help-text">
        Link this document to people or a vehicle in your knowledge graph so search and chat find it.
      </p>

      {canWrite && (
        <form
          className="doc-kg-link-form"
          onSubmit={e => {
            e.preventDefault();
            void handleAdd();
          }}
        >
          <div className="doc-kg-link-field">
            <label htmlFor="doc-kg-person" className="muted small">
              Person name
            </label>
            {(selectedPerson || customPerson) && (
              <ul className="kg-fam-focus-chips" aria-label="Selected person">
                <li className="kg-fam-focus-chip">
                  <span>Person: {selectedPerson ? selectedPerson.label : customPerson}</span>
                  <button
                    type="button"
                    aria-label="Clear person"
                    disabled={busy}
                    onClick={() => {
                      setSelectedPerson(null);
                      setCustomPerson(null);
                    }}
                  >
                    ×
                  </button>
                </li>
              </ul>
            )}
            <input
              id="doc-kg-person"
              type="text"
              aria-label="Link person"
              placeholder="Person name…"
              value={personInput}
              maxLength={200}
              disabled={busy}
              onChange={e => {
                setPersonInput(e.target.value);
                setCustomPerson(null);
              }}
            />
            {showPersonSuggest && (
              <div className="kg-fam-focus-suggest" aria-label="Matching people">
                {personSuggestions.map(p => (
                  <button
                    key={p.id}
                    type="button"
                    className="kg-fam-focus-suggest-item"
                    disabled={busy}
                    onClick={() => {
                      setSelectedPerson({ id: p.id, label: entityDisplayName(p) });
                      setCustomPerson(null);
                      setPersonInput("");
                      setPersonSuggestions([]);
                    }}
                  >
                    {entityDisplayName(p)}
                  </button>
                ))}
                <button
                  type="button"
                  className="kg-fam-focus-suggest-item muted"
                  disabled={busy}
                  onClick={() => {
                    setCustomPerson(trimmedPerson);
                    setPersonInput("");
                    setPersonSuggestions([]);
                  }}
                >
                  Use new person &apos;{trimmedPerson}&apos;
                </button>
              </div>
            )}
            {!selectedPerson && (customPerson || trimmedPerson) && (
              <span className="muted small">Links by name if no existing person is picked.</span>
            )}
          </div>

          <div className="doc-kg-link-field">
            <label htmlFor="doc-kg-plate" className="muted small">
              Vehicle plate
            </label>
            {selectedVehicle && (
              <ul className="kg-fam-focus-chips" aria-label="Selected vehicle">
                <li className="kg-fam-focus-chip">
                  <span>
                    Vehicle: {entityDisplayName(selectedVehicle)}
                    {vehiclePlate(selectedVehicle) ? ` · ${vehiclePlate(selectedVehicle)}` : ""}
                  </span>
                  <button
                    type="button"
                    aria-label="Clear vehicle"
                    disabled={busy}
                    onClick={() => setSelectedVehicle(null)}
                  >
                    ×
                  </button>
                </li>
              </ul>
            )}
            <input
              id="doc-kg-plate"
              type="text"
              aria-label="Vehicle plate"
              placeholder="Plate, e.g. M DH 2008 E"
              value={vehicleInput}
              minLength={2}
              maxLength={20}
              disabled={busy}
              onChange={e => setVehicleInput(e.target.value)}
            />
            <span className="muted small">2–20 characters</span>
            {showVehicleSuggest && vehicleSuggestions.length > 0 && (
              <div className="kg-fam-focus-suggest" aria-label="Matching vehicles">
                {vehicleSuggestions.map(v => {
                  const plate = vehiclePlate(v);
                  return (
                    <button
                      key={v.id}
                      type="button"
                      className="kg-fam-focus-suggest-item"
                      disabled={busy}
                      onClick={() => {
                        setSelectedVehicle(v);
                        setVehicleInput("");
                        setVehicleSuggestions([]);
                      }}
                    >
                      {entityDisplayName(v)}
                      {plate ? ` · ${plate}` : ""}
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          <div className="doc-kg-link-field">
            <label htmlFor="doc-kg-vehicle-label" className="muted small">
              Vehicle label (optional)
            </label>
            <input
              id="doc-kg-vehicle-label"
              type="text"
              aria-label="Vehicle label"
              placeholder="e.g. BMW i4"
              value={vehicleLabel}
              maxLength={120}
              disabled={busy}
              onChange={e => {
                vehicleLabelEditedRef.current = true;
                setVehicleLabel(e.target.value);
              }}
            />
          </div>

          <div className="doc-kg-link-field">
            <label htmlFor="doc-kg-predicate" className="muted small">
              Relationship
            </label>
            <select
              id="doc-kg-predicate"
              aria-label="Link relationship"
              value={predicate}
              disabled={busy}
              onChange={e => setPredicate(e.target.value === "USES" ? "USES" : "OWNS")}
            >
              <option value="OWNS">Owns</option>
              <option value="USES">Uses</option>
            </select>
          </div>

          <div className="doc-kg-link-form-actions">
            <button
              type="submit"
              className="kg-merge-btn"
              disabled={!canSubmit}
            >
              {busy ? "Linking…" : "Link to graph"}
            </button>
          </div>
        </form>
      )}

      {loading ? (
        <p role="status" className="muted">
          Loading knowledge links…
        </p>
      ) : links.length === 0 && !error ? (
        <p className="muted">No knowledge links yet.</p>
      ) : links.length > 0 ? (
        <ul className="doc-kg-link-list">
          {links.map(link => (
            <li key={link.id} className="doc-kg-link-row">
              <span className="doc-kg-link-summary">
                <strong>{link.person_label}</strong> — {link.predicate_label} →{" "}
                <strong>{link.vehicle_label}</strong>{" "}
                <span className="muted">
                  ({link.plate}
                  {link.vin ? ` · VIN ${link.vin}` : ""})
                </span>
              </span>
              {canWrite && (
                <button
                  type="button"
                  className="kg-merge-btn"
                  disabled={busy}
                  aria-label={`Remove link ${link.person_label} to ${link.vehicle_label}`}
                  onClick={() => void handleRemove(link)}
                >
                  Remove
                </button>
              )}
            </li>
          ))}
        </ul>
      ) : null}

      {error && (
        <p role="alert" className="status-error">
          {error}
        </p>
      )}

      <ActionToast
        key={toast?.seq ?? 0}
        open={toast !== null}
        message={toast?.message ?? ""}
        actionLabel="Undo"
        busyLabel="Undoing…"
        onAction={toast ? handleUndo : null}
        onClose={() => setToast(null)}
        durationMs={5000}
        pauseOnHover
        showDrain
        showClose
        ariaLabel="Knowledge link action result"
        closeLabel="Dismiss link notification"
      />
    </section>
  );
}
