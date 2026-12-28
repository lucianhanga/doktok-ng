-- Family hints focus list (#1148): tenant-scoped list of people whose family hints we care about.
-- Hints are cross-referenced against this list (linked KG node, fuzzy misspellings, partial names).
-- Legacy pre-focus "not family" dismissals are cleared once: they belong to the old unfiltered queue.

CREATE TABLE IF NOT EXISTS kg_family_focus (
    tenant_id  text NOT NULL,
    id         text NOT NULL,
    label      text NOT NULL,
    entity_id  text NULL,
    actor      text NOT NULL DEFAULT 'user',
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
);

CREATE UNIQUE INDEX IF NOT EXISTS kg_family_focus_label_uniq
    ON kg_family_focus (tenant_id, lower(label));

CREATE INDEX IF NOT EXISTS kg_family_focus_entity_idx
    ON kg_family_focus (tenant_id, entity_id)
    WHERE entity_id IS NOT NULL;

DELETE FROM kg_family_dismissal;
