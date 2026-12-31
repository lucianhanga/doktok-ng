## ADDED Requirements

### Requirement: Automatic document date selects issue date and never birthdate
Automatic metadata extraction (across every supported metadata LLM provider) SHALL define `document_date` as the document's own issue, publication or letter date (for ID cards and driving licences the issue date such as field `4a`/`Ausstellungsdatum`, never a person's date of birth such as field `3`, `Geburtsdatum` or `geboren am`), and SHALL return `'n/a'` (stored as no date) rather than a birthdate or guessed date when no issue/document date is determinable.

#### Scenario: ID card with both birthdate and issue date
- **GIVEN** a driving licence containing field `3` birthdate `17.04.08` and field `4a` issue date `08.01.26`
- **WHEN** automatic metadata extraction extracts `document_date`
- **THEN** the stored automatic document date is `2026-01-08` rather than `2008-04-17`

#### Scenario: Letter with its letter date
- **GIVEN** a letter whose text states its writing date and references an unrelated personal birthday in the body
- **WHEN** automatic metadata extraction extracts `document_date`
- **THEN** `document_date` is the letter date rather than the personal birthday

#### Scenario: Only birthdate present and no issue date
- **GIVEN** a document excerpt that contains a person's birthdate but no issue, letter or publication date
- **WHEN** automatic metadata extraction extracts `document_date`
- **THEN** extraction returns `'n/a'` and normalization stores no document date (`null`) rather than the birthdate

### Requirement: Non-forced prompt rollout and targeted retry safety
Changing the metadata extraction prompt SHALL NOT change the metadata feature's version number or automatically reset existing documents' metadata to pending on deploy. Corrections to existing auto dates SHALL occur only through explicit per-document metadata retry or manual edit, and explicit retry SHALL leave manual date overrides untouched.

#### Scenario: Deploy triggers no corpus metadata re-run
- **GIVEN** existing documents with completed automatic metadata extraction
- **WHEN** the backend and worker deploy the updated metadata prompt
- **THEN** previously completed metadata feature rows keep their version and completion status and are not re-queued

#### Scenario: Explicit retry recomputes auto date under new rule
- **GIVEN** an ID-card document whose automatic date source is `auto` and currently holds a birthdate from an earlier extraction
- **WHEN** a user with editor or admin role triggers single-feature metadata retry and the model returns the issue date
- **THEN** the document's automatic document date is updated to the returned issue date

#### Scenario: Manual date override survives explicit retry
- **GIVEN** a document whose date source is `manual`
- **WHEN** a user triggers single-feature metadata retry
- **THEN** the manual document date remains unchanged while the latest auto candidate is stored separately for reset-to-auto
