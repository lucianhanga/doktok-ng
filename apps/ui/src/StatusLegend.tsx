import { useState } from "react";

// One legend for the whole app (#848): every status surface (progress bars, badges, tiles, dots)
// uses these same token colors. Keep the list in sync with styles.css (.seg-*/status colors).
const ITEMS = [
  { cls: "seg-processing", label: "Processing", hint: "work is running right now" },
  { cls: "seg-waiting", label: "Queued / waiting", hint: "accepted, waiting its turn" },
  { cls: "seg-failed", label: "Failed", hint: "stopped - needs a decision" },
  { cls: "seg-attention", label: "Needs attention", hint: "a feature errored; retry from Documents" },
  { cls: "seg-done", label: "Done", hint: "fully processed" },
] as const;

// Per-document feature bars and Stage queues share these exact per-stage hues (#920).
const STAGE_HUES = [
  { feature: "extract", cls: "seg-f-extract", label: "Extract / OCR" },
  { feature: "thumbnail", cls: "seg-f-thumbnail", label: "Thumbnails" },
  { feature: "chunk_embed", cls: "seg-f-chunk_embed", label: "Chunk & embed" },
  { feature: "entities", cls: "seg-f-entities", label: "Entities (patterns)" },
  { feature: "ner", cls: "seg-f-ner", label: "Entities (NER)" },
  { feature: "entity_graph", cls: "seg-f-entity_graph", label: "Entity graph" },
  { feature: "relations", cls: "seg-f-relations", label: "Relations" },
  { feature: "doc_metadata", cls: "seg-f-doc_metadata", label: "Metadata" },
  { feature: "doc_classify", cls: "seg-f-doc_classify", label: "Classification" },
  { feature: "structured_records", cls: "seg-f-structured_records", label: "Records" },
] as const;

/** Small (?) button that explains the status color codes on demand. */
export function StatusLegend() {
  const [open, setOpen] = useState(false);
  return (
    <span className="status-legend-wrap">
      <button
        type="button"
        className="status-legend-toggle"
        aria-expanded={open}
        aria-label="Explain status colors"
        title="What do the colors mean?"
        onClick={() => setOpen((o) => !o)}
      >
        ?
      </button>
      {open && (
        <span className="status-legend" role="note">
          {ITEMS.map((item) => (
            <span key={item.cls + item.label} className="status-legend-row">
              <i className={`status-swatch ${item.cls}`} aria-hidden="true" />
              <strong>{item.label}</strong>
              <span className="muted">{item.hint}</span>
            </span>
          ))}
          <span className="status-legend-row status-legend-subhead muted">Pipeline stages</span>
          <span className="status-legend-stages">
            {STAGE_HUES.map((s) => (
              <span key={s.feature} className="status-legend-stage-chip" title={s.label}>
                <i className={`status-swatch ${s.cls}`} aria-hidden="true" />
                {s.label}
              </span>
            ))}
          </span>
          <span className="status-legend-row">
            <i className="status-swatch seg-f-extract" aria-hidden="true" />
            <strong>Done / running</strong>
            <span className="muted">stage hue (pulsing = running)</span>
          </span>
          <span className="status-legend-row">
            <i className="status-swatch seg-blocked" aria-hidden="true" />
            <strong>Not reached yet</strong>
            <span className="muted">dark track - stage not started</span>
          </span>
          <span className="status-legend-row">
            <i className="status-swatch seg-failed" aria-hidden="true" />
            <strong>Failed stage</strong>
            <span className="muted">the stage that stopped the document</span>
          </span>
        </span>
      )}
    </span>
  );
}
