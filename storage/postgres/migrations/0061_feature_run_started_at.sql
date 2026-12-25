-- Per-feature run-batch stamp (#920): when a feature row is seeded or reset for a new run. Reset
-- clears attempt timestamps so per-document processing start never reads stale prior-run times.
ALTER TABLE document_features
    ADD COLUMN IF NOT EXISTS run_started_at timestamptz DEFAULT now();
