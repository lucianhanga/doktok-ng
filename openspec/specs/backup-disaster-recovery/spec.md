# Backup and Disaster Recovery Specification

## Purpose
Defines how DokTok NG protects and recovers tenant data: local encrypted snapshots every 4 hours, daily offsite backups with explicit encryption boundaries, isolated restore drills, operator-gated point recovery and portable archives, and tamper-evident status and history.

## Requirements

### Requirement: Local four-hourly encrypted snapshots
The local backup job SHALL run on a host timer every 4 hours at minute 10 local time with catch-up after downtime, snapshotting a streamed uncompressed database dump and each non-empty tenant active document tree into separate password-encrypted snapshot repositories. Retention pruning MUST run only after a leg succeeds.

#### Scenario: Both local legs succeed and apply retention
- **GIVEN** non-empty tenant `docs.active` folders and the repository password exported from the host environment into the snapshot runner environment (never command-line arguments)
- **WHEN** the scheduled local backup runs
- **THEN** the uncompressed database dump streams on standard input into the database repository and non-empty `docs.active` trees (including local thumbnails, excluding `.DS_Store` and `Thumbs.db` and never transient ingest or quarantine folders) are snapshotted into the files repository
- **AND** each successful leg applies keep-last 12, keep-daily 7 and keep-weekly 4 pruning and writes its success sentinel and hash-chained history event

#### Scenario: Database dump failure fails the leg without pruning
- **GIVEN** a database dump command that fails mid-stream even if the snapshot writer exits 0 on truncated input
- **WHEN** the local database leg runs with pipeline failure checking enabled
- **THEN** the database leg is marked failed, retention pruning is skipped, status sentinels never report `ok=true` and a failure history event is logged

### Requirement: Daily offsite versioned file sync
Daily at 03:30 host local time with catch-up, the offsite job SHALL sync each non-empty tenant active document tree into versioned cloud blobs under `objects/` using a no-Delete upload token with destination deletion disabled. Synced objects are unencrypted client-side, exclude thumbnails and MUST stay in Hot tier with no lifecycle version-deletion rule.

#### Scenario: Objects sync with versioning and plaintext storage
- **GIVEN** tenant `docs.active` trees with originals, searchable PDFs, extracted text and thumbnails, plus files deleted locally
- **WHEN** the daily sync runs
- **THEN** new and changed files are uploaded under `objects/<tenant>/docs.active` and locally deleted files remain in the bucket because destination deletion is disabled
- **AND** uploaded `objects/` blobs are plain files protected only by HTTPS, provider server-side encryption and blob versioning, so an `rcwl` SAS holder can read them directly (open security ticket #1364)

#### Scenario: Thumbnails excluded and file leg failure isolated
- **GIVEN** document folders containing `thumbnails/` subfolders, `.DS_Store` files, or a missing sync binary / failed tenant upload
- **WHEN** the file sub-leg runs or fails
- **THEN** thumbnail folders and junk files are excluded from sync, and a missing sync binary or any failed tenant makes `files_sync_ok` false so overall offsite `ok` flag is false even when the database leg succeeds
- **AND** captured sync errors redact the SAS token and `sig=` signature before writing to logs or sentinels

### Requirement: Daily encrypted database archive and Recovery Kit
The daily offsite job SHALL stream the database dump through compression and AES-256-CBC encryption (PBKDF2 200,000 iterations) into `db/` cloud blocks with no local staging file and upload a manifest only after full commit. It SHALL also upload an encrypted Recovery Kit under `kit/`; the overall offsite `ok` flag SHALL equal `files_sync_ok AND db_archive_ok` independently of kit outcome.

#### Scenario: Encrypted archive stream and manifest integrity
- **GIVEN** required account, container, upload SAS and archive key environment variables
- **WHEN** the database archive leg runs
- **THEN** dump, compression and AES-256-CBC (PBKDF2 200,000 iterations, salted) output stream in 8 MiB blocks directly to `db/pg-<timestamp>.pgdump.zst.enc` with the archive passphrase supplied only via environment and never a local archive file
- **AND** block upload retries 3 times with exponential backoff on HTTP 408, 429 and 5xx and fails fast on other 4xx, and only after block-list commit succeeds is `db/manifest-<timestamp>.json` uploaded with creation time, ciphertext bytes and SHA-256, cipher description, code commit, migration head and table counts

#### Scenario: Partial archive or manifest failure prevents green status
- **GIVEN** a failure in the dump, compression, encryption, block commit or manifest upload step
- **WHEN** the database leg records its outcome
- **THEN** the database leg fails and skips manifest upload on archive failure so no manifest references an incomplete dump
- **AND** overall offsite status is `ok=false` with per-leg flags `files_sync_ok` and `db_archive_ok` recorded in the offsite sentinel

#### Scenario: Recovery Kit is independently encrypted and non-fatal
- **GIVEN** both host environment files (app environment and root backup settings) present on disk
- **WHEN** the Recovery Kit step runs
- **THEN** the two files are packed in memory as an archive, compressed and encrypted with AES-256-CBC (PBKDF2 200,000 iterations) under the archive key and uploaded as `kit/kit-<timestamp>.tar.gz.enc` without ever writing an unencrypted kit to disk
- **AND** kit failure or skip sets `recovery_kit_ok=false` and logs a kit event without changing the overall offsite `ok` flag; lifecycle rules delete `db/` base blobs at 30 days and `kit/` base blobs and versions at 14 days

### Requirement: Backup mutual exclusion and on-demand backup requests
Local and offsite backups SHALL share a non-blocking host lock and exit 0 without touching status sentinels when another backup or restore holds it. Queueing an on-demand `local` or `azure` backup requires a DRP operator and returns 429 when a request is pending or a backup is active or running. A root consumer SHALL unlink and validate the request before invoking scripts without a shell.

#### Scenario: Lock contention and active-backup indicator
- **GIVEN** a running backup holding the shared host lock
- **WHEN** a second scheduled or manual backup starts
- **THEN** the second process exits 0 with a skip message and never modifies or deletes the active-backup indicator or status sentinels
- **AND** lock holders write the active-backup indicator (`local` or `offsite` leg plus start timestamp) and remove it via an exit trap

#### Scenario: On-demand backup queued and executed as root out of band
- **GIVEN** a DRP operator with no pending request file, no active-backup indicator and no running backup unit
- **WHEN** the operator posts a `local` or `azure` backup request
- **THEN** the API exclusively creates a request file with leg, 32-hex request id, timestamp and actor and records an audit event, and the root path unit runs a consumer with start limit 2 per 600 seconds

#### Scenario: Consumer validates leg after unlinking request file
- **GIVEN** a request file with an unsupported leg value or invalid JSON
- **WHEN** the on-demand backup consumer runs
- **THEN** it attempts to delete the request file before returning and exits with code 2 without spawning any backup script, never evaluating request text in a shell

### Requirement: Restore drill isolation and cleanup
Drills SHALL restore only into a throwaway database container with a fresh random password and no host port published, plus private temporary scratch directories, never writing to the live database or live files. Exit traps MUST remove the scratch container and work directory. Drills MUST fail before creating scratch resources when maintenance is active or another drill holds the drill lock.

#### Scenario: Scratch database uses random env-only password and scratch databases
- **GIVEN** scope `all` on a production-like host
- **WHEN** the drill sets up its throwaway database container
- **THEN** the container uses the live database image (falling back to compose-resolved image or the vector-enabled major-17 database fallback image), a fresh 24-byte-urlsafe random password passed to container start by variable name only (never container-run argv) and publishes no host port
- **AND** target scratch databases separate local and offsite scratch databases are created inside the scratch container only

#### Scenario: Cleanup and live-data safety on failure
- **GIVEN** a drill that fails during restore or verification, or is interrupted
- **WHEN** exit, interrupt or termination cleanup runs
- **THEN** only the exact drill-prefixed scratch scratch container and matching drill temp work directory are removed
- **AND** live files are opened read-only (mounted read-only in a throwaway runner container for sampling) and the live database is never restored into

#### Scenario: Maintenance or concurrent drill refuses to run
- **GIVEN** an existing maintenance flag or a held internal non-blocking drill lock
- **WHEN** the drill script starts
- **THEN** it writes a failed drill sentinel and a drill-fail history event and exits 1 without creating scratch resources

### Requirement: Restore drill verification and outcome recording
Drills SHALL support scope `local`, `azure` or `all` (default `all`) and report `ok=true` only when every requested leg passes. They SHALL verify database restoration, row-count consistency and file hashes or object integrity, and record per-leg results, checked counts, duration and scratch size in the drill sentinel and history.

#### Scenario: Local leg verifies database restore and 50 sampled hashes
- **GIVEN** scope `local` or `all` and a restic repository password
- **WHEN** the local leg runs with default options
- **THEN** the chosen local snapshot (latest, or validated 8–64 hex id) is restored via the database restore helper into the local scratch database, the files snapshot must exist and list non-zero entries, and up to 50 evenly spaced archive files (50 by default) must hash-match live read-only file bytes with at least one checked when sample count > 0
- **AND** full-files mode instead restores the whole snapshot into scratch and verifies file count and SHA-256 against live files

#### Scenario: Offsite leg verifies ciphertext, manifest counts and objects
- **GIVEN** scope `azure` or `all` with SAS and archive key configured
- **WHEN** the offsite leg runs
- **THEN** the selected manifest (latest, date or exact UTC timestamp) archive is SHA-256 and byte-size verified before decrypting into the offsite scratch database, per-table counts must match the manifest within 2% tolerance (or exactly in strict-counts mode) and a positive manifest document count restoring as 0 fails
- **AND** offsite objects are checked by downloading a bounded sample (default 50) verifying size/hash (or fully downloaded and verified in full-files mode)

#### Scenario: Scratch setup fast-fail and detailed sentinel payload
- **GIVEN** a scratch container start failure, early exit before ready, readiness timeout or database creation failure
- **WHEN** the drill finishes reporting
- **THEN** the summary includes the specific recorded setup reason and every requested leg is false, and on success `ok=true` is written only when all requested legs passed
- **AND** the drill sentinel and history event record scope, per-leg pass booleans or null, checked table and file counts, wall duration and measured scratch database size

### Requirement: Restore drill scheduling and cooldown
Weekly drills SHALL run Sunday 03:00 host local time with random delay up to 1800 seconds and persistent catch-up. On-demand drill requests require a DRP operator, return 429 on a pending request or within 600 seconds of the last drill, and are consumed by a root path unit that always unlinks and sanitizes the request before non-overlapping execution.

#### Scenario: Cooldown and pending request rejected with 429
- **GIVEN** a drill sentinel whose `last_run_at` was 4 minutes ago, or an already present unconsumed drill request file
- **WHEN** a DRP operator requests a drill
- **THEN** the API returns 429 and leaves the request directory unchanged, and a request-file write race or unwritable directory returns 429 or 503 respectively without leaking host paths

#### Scenario: Root consumer unlinks malformed input and runs safe defaults
- **GIVEN** a request file containing invalid JSON, an unknown scope or a malicious path value
- **WHEN** the consumer helper runs
- **THEN** it unlinks only an exact the drill request file inside a `requests` directory inside a `finally` block, whitelists scope to `local`/`azure`/`all` (default `all`), validates optional date and hex snapshot format, atomically writes a `0600` JSON file and exits 0
- **AND** the unit executes under a non-blocking outer file lock with start limit 2 per 600 seconds so on-demand and weekly runs never overlap

### Requirement: DRP freshness and read-only status surface
The read-only DRP status endpoint SHALL derive leg freshness from sentinels outside the database: missing `unknown`, failed flag `failed`, age over 3 times target RPO `stale`, else `ok`. It SHALL report offsite sub-legs, next scheduled times and key-presence booleans without exposing secret values.

#### Scenario: Stale threshold uses three times target RPO
- **GIVEN** a files leg last succeeded 13 hours ago with `ok=true` (target RPO 4 h) and an offsite leg 49 hours old with `ok=true` (target RPO 24 h)
- **WHEN** an authenticated tenant user fetches DRP status
- **THEN** the files leg is `stale` while the offsite leg is still `ok`, because staleness triggers above 3× RPO (12 h files, 72 h offsite)

#### Scenario: Status payload includes operational metadata without secrets
- **GIVEN** host status sentinels including recovery kit and base-backup fields
- **WHEN** DRP status is computed
- **THEN** it returns status-source availability, next local and next offsite run times, maintenance and active-backup state, local/offsite sub-leg objects, recovery kit flag and key-configured booleans, and never any passphrase, SAS or API key value

### Requirement: Tamper-evident backup history and audit mirror
Backup scripts SHALL append whitelisted, file-locked events to a hash-chained append-only history file outside the database, linking each line to the previous line SHA-256 and rotating without breaking the chain. The read endpoint SHALL page newest-first with validated leg and limit filters, report chain integrity and never return 500 on missing files.

#### Scenario: Hash chain and rotation integrity
- **GIVEN** concurrent backup legs appending events and a history log reaching about 5000 lines
- **WHEN** appends and rotation occur
- **THEN** appends are serialized under a file lock with monotonically increasing sequence numbers and previous-line SHA-256 links, detail text truncated to ~200 characters and free of secrets
- **AND** rotation carries sequence continuity and chains the new segment's first line off the archived segment's last line

#### Scenario: History API window and integrity flag
- **GIVEN** a caller requesting `limit=100` with an optional leg filter
- **WHEN** the history endpoint reads the log
- **THEN** only valid whitelisted legs (`files`, `pg`, `offsite`, `drill`, `prune`, `portable`, `restore`) are accepted (anything else returns 422), malformed lines are skipped, `limit` is bounded 1–500 (default 100) and missing files return `source_available=false` with HTTP 200
- **AND** responses report `total_returned`, `truncated` and `integrity_ok` while omitting the previous-hash and schema fields from events

#### Scenario: Red integrity banner and non-authoritative mirror
- **GIVEN** a broken hash chain and a window containing leg success, failure and drill events
- **WHEN** the Admin DRP panel displays history and the endpoint mirrors it
- **THEN** the UI shows a prominent red integrity-failure banner when `integrity_ok` is false, and mirrored activity rows are deterministic by event identity, skip transient start/prune events and carry non-authoritative source metadata

### Requirement: DRP access gates and Admin DRP interface
Mutating DRP and portable-backup endpoints SHALL require a DRP operator (host static admin token, or admin session JWT only when `DOKTOK_DRP_ALLOW_ADMIN_JWT` is true; 403 otherwise) and MUST return 503 to non-read-only requests during maintenance. The Admin DRP page MUST render one advanced layout with action controls shown only to operators.

#### Scenario: Operator gate rejects unauthorized callers
- **GIVEN** a database-minted API token, a non-admin session user, or an admin session JWT when `DOKTOK_DRP_ALLOW_ADMIN_JWT` is false
- **WHEN** the caller invokes a DRP trigger, refresh, recovery or portable endpoint
- **THEN** the backend returns 403 platform-administrator-required, whereas a host static platform admin token (or enabled admin JWT) passes
- **AND** read-only DRP status, history and restore-point GET endpoints remain accessible to ordinary authenticated tenant callers

#### Scenario: Maintenance mode blocks writes and fails closed on recent stat errors
- **GIVEN** an existing host maintenance flag file
- **WHEN** any client sends a mutating method versus a GET or HEAD request
- **THEN** non-`GET`/`HEAD`/`OPTIONS` methods receive 503 with `Retry-After: 30` while read-only methods are served
- **AND** if checking the flag raises a filesystem error within 3600 seconds of the process last seeing it, the gate stays closed; an error for a flag never seen stays open

#### Scenario: Single-layout Admin DRP panel and read-only non-operators
- **GIVEN** a caller opening Admin DRP from the Admin section tabs
- **WHEN** the panel mounts and computes operator visibility
- **THEN** it mounts fixed in advanced mode with no Simple/Advanced mode switch and full phone width, computing `canOperate` from server-returned `drp_operator` with fallback to `platform_admin`
- **AND** when `canOperate` is false (or maintenance is active for guarded actions), backup, drill, recovery and export/import controls are hidden or disabled

### Requirement: Point recovery preview and confirmation gates
Point recovery preview and apply SHALL require a DRP operator and verify the point exists in the host restore-point index (404 unknown, 422 malformed id). Apply MUST require `confirm=true`, matching preview token and exact phrase (422), matching secrets-key fingerprint (409) and no maintenance or active/pending recovery (409).

#### Scenario: Restore point listing and refresh
- **GIVEN** a host-written restore-point index with local and offsite entries
- **WHEN** a caller lists points (optional source `local` or `azure`, `limit` 1–100 default 20) or an operator requests a refresh
- **THEN** listing returns points with age, size or archive metadata and per-point `secrets_key_match` without exposing secrets or host paths (invalid source returns 422, missing index returns `source_available=false`)
- **AND** refresh exclusively drops a refresh request file for the root unit (429 if already pending) and audits the request

#### Scenario: Preview binds token and phrase to point and key fingerprint
- **GIVEN** a point found in the index whose secrets-key fingerprint differs from the current server
- **WHEN** an operator requests preview for scope `database`, `files` or `both`
- **THEN** preview returns `ok=false` with a key-mismatch warning and `secrets_key_match=false`, plus planned steps (safety snapshot and maintenance first, then database and/or files, then verify/migrate/restart) and a confirmation phrase `RESTORE ` followed by 8 id characters for local points or 10 for offsite points
- **AND** a point lacking a recorded fingerprint still previews with a manual-verification warning, whereas an unknown point returns 404

#### Scenario: Apply server-side re-verification and atomic request drop
- **GIVEN** a successful preview token and exact phrase from the operator
- **WHEN** apply is called with `confirm=true` while no maintenance or recovery is active
- **THEN** the server re-checks point id format, token HMAC and exact phrase (422 on mismatch) and key fingerprint (409 on mismatch), writes initial initial applying restore status before exclusively creating the the recovery request file file and audits the request
- **AND** the request file contains ids, scope, token, timestamps and actor only, and concurrent/pending/running recovery or active maintenance returns 409

### Requirement: Out-of-band point recovery and rollback
Point recovery MUST run out of band via a root path unit capped at 1 start per 3600 seconds after request validation. The root helper takes a mandatory local safety snapshot before destructive steps, enables maintenance and quiesces services, restores and migrates forward, and rolls back on failure leaving maintenance on if rollback is incomplete.

#### Scenario: Pre-restore snapshot and maintenance sequencing
- **GIVEN** a root recovery unit triggered by the recovery request file (StartLimit 1 per 3600 s)
- **WHEN** the request validator and recovery script execute
- **THEN** the validator produces a root-only JSON argument file and the helper acquires shared backup and recovery locks, refuses an already-set maintenance flag, takes a mandatory pre-restore local safety snapshot (aborting before touching live data if it fails), then raises the maintenance flag and stops/quiesces the worker and backup timers
- **AND** progress and state are written to a status file outside the database so the API status endpoint continues to serve GET polls while mutations get 503

#### Scenario: Restore, verify, migrate and rollback rules
- **GIVEN** a pre-restore snapshot that succeeded
- **WHEN** database and/or file restoration runs for scope `database`, `files` or `both`
- **THEN** database content is restored via a search-path-safe clean stream, files are staged and atomically swapped with the prior tree kept under an `.old` tag, and table counts are verified and pending schema migrations applied forward before restarting services
- **AND** any failure after touching data rolls back from a fresh pre-restore logical database dump (after resetting the public schema so later migrated objects do not survive) and the `.old` files tree, restarting worker and previously active timers and clearing maintenance only if both rollbacks succeed; otherwise worker/timers stay stopped and maintenance stays ON

### Requirement: Portable archive export encryption
Portable export SHALL require a DRP operator, enforce single-flight builds via an exclusive claim and reject new starts within 60 seconds of the previous build with 429. Builds stage database and files read-only with a secrets-key-derived manifest HMAC, refusing an empty key. Download requires a 12–1024 character passphrase in a POST body and streams AES-256-CBC ciphertext.

#### Scenario: Staged export build with manifest HMAC
- **GIVEN** a configured server secrets key and sufficient staging space in the dedicated writable export volume (separate from the read-only backup directory mount)
- **WHEN** an operator starts an export
- **THEN** the API returns `building` immediately and builds in a background task under an exclusive claim, cleaning up stale staged archives and recording portable audit events with ids only
- **AND** staged plaintext archives are mode `0600` with TTL cleanup and the manifest carries HMAC-SHA256 over sorted member checksums keyed by a derived subkey of the server secrets key

#### Scenario: Download passphrase encryption and limits
- **GIVEN** a ready export and a passphrase of 12 or more characters (up to 1024)
- **WHEN** the operator posts the download request with the passphrase in the JSON body
- **THEN** the passphrase is piped to the cipher process on standard input (never argv, URL, query or logs) and the staged archive is encrypted with AES-256-CBC PBKDF2 600,000 iterations into a `0600` temp ciphertext file streamed in bounded chunks and deleted afterwards
- **AND** short passphrases return 422, a concurrent build returns 429 and a rebuild within 60 seconds of the last build start returns 429

### Requirement: Portable restore preview and operator-bound import
Portable restore preview and apply SHALL require a DRP operator. Preview enforces a 12–1024 character passphrase and streamed gigabyte cap under a single-flight lock and verifies HMAC and member hashes before staging. Apply requires `confirm=true`, a preview-validated id and the same operator actor, and drops a root request that re-verifies and snapshots before importing under maintenance with rollback.

#### Scenario: Streamed upload preview cap and single-flight guard
- **GIVEN** an upload larger than the configured `DOKTOK_MAX_RESTORE_GB` limit (default 50 GB) or another preview already running
- **WHEN** preview is called (exempt from the normal API JSON body limit)
- **THEN** streamed bytes (not just Content-Length) over the cap receive 413 and partial staged files are deleted, while a concurrent preview receives 429
- **AND** valid-sized uploads stream to a `0700` staging directory and run decryption and validation in a worker thread so the async event loop is not stalled

#### Scenario: Integrity, HMAC and break-glass verification
- **GIVEN** an uploaded encrypted archive and operator passphrase
- **WHEN** staged validation runs
- **THEN** member paths are safely extracted behind a hostile-archive guard, the manifest HMAC-SHA256 (derived from server secrets key) is verified before full tree extraction and member SHA-256 hashes and database/schema compatibility are checked
- **AND** HMAC failure or cross-key mismatch yields `ok=false` with errors and blocks apply unless break-glass is explicitly enabled on BOTH backend and root host environment, which skips only HMAC equality, still verifies every member SHA-256 and adds a warning

#### Scenario: Operator-bound apply and root importer safeguards
- **GIVEN** a staged archive that passed preview for operator A
- **WHEN** apply is attempted with wrong operator B (403), `confirm` false (422), unvalidated/missing staged id (409) or another restore active (409)
- **THEN** the request is refused without dropping the restore request file
- **AND** for a valid same-operator apply the request file holds only `staged_id`, `restore_id` and timestamps (never the passphrase); the root unit validates 32-hex format, unlinks the request first, enforces 1 start per hour, takes a mandatory local safety backup, quiesces timers/worker under the maintenance flag, re-verifies marker, HMAC and member SHA-256 on a private `0700` copy before importing and migrating, swaps files atomically and on failure rolls back both database and files, clearing maintenance only when rollback fully succeeds
