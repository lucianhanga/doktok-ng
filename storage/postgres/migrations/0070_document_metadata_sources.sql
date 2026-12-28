-- #1095: user-edited Location and Document Date must survive reprocessing, mirroring title_source
-- (#537). 'auto' = doc_metadata (set_metadata) may update the effective column; 'manual' = user
-- override that set_metadata leaves untouched. auto_document_date / auto_location track the latest
-- extracted values on every run so reset-to-auto can restore them even after a reprocess.

ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS document_date_source text NOT NULL DEFAULT 'auto'
        CHECK (document_date_source IN ('auto', 'manual'));
ALTER TABLE documents
    ADD COLUMN IF NOT EXISTS location_source text NOT NULL DEFAULT 'auto'
        CHECK (location_source IN ('auto', 'manual'));
ALTER TABLE documents ADD COLUMN IF NOT EXISTS auto_document_date date;
ALTER TABLE documents ADD COLUMN IF NOT EXISTS auto_location text;

UPDATE documents
SET auto_document_date = document_date, auto_location = location
WHERE auto_document_date IS NULL AND auto_location IS NULL;
