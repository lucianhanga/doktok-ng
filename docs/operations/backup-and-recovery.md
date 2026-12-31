# Backup & recovery (DRP runbook)

## Overview — DRP and restore drills in plain language

**DRP** stands for *Disaster Recovery Plan*: how we get DokTok back if the server disk dies, the machine is lost, or files and data are accidentally deleted or corrupted.

A backup alone is not enough — you only know a backup works when you have **successfully restored it**. That is what the restore drill does.

### What gets backed up, and where

| Where | How often | What is saved | What it protects against |
| --- | --- | --- | --- |
| **Local** (on the server itself) | Every **4 hours** | Database dump plus document files (originals and searchable PDFs, with thumbnails) in restic repositories | Deleted/corrupted files or data, recent rollback, very fast restore on the same server |
| **Azure offsite** (separate from your machine) | Once a **day** | Document files as individual **versioned** objects, plus one **encrypted database archive** with a checksum manifest and recovery kit | Losing or damaging the whole server/disk, and unwanted overwrites (older object versions are kept for a retention period) |

Thumbnails are **not** backed up to Azure because they are cheap to regenerate from the documents.

#### Secrets you need to restore

A backup you cannot decrypt is not a backup. Keep these in an offline password manager, not only on the server:

- **`DOKTOK_ARCHIVE_KEY`** — passphrase that decrypts the Azure database archive.
- **Azure SAS token (read + list is enough for recovery)** — temporary permission slip that lets a recovery machine read the backup container without changing or deleting anything in it.
- **`DOKTOK_SECRETS_KEY`** (from `.env` on the server) — needed if you also want to boot DokTok from a restored database, so encrypted settings inside the database remain readable.

For a complete new-server replacement (booting DokTok permanently on a new host), see the **[full new-host secrets checklist](recovery-another-machine.md#secrets-checklist-for-a-new-host-that-will-run-doktok-full-server-replacement)** — or pull the daily encrypted **Recovery Kit** from Azure with just `DOKTOK_ARCHIVE_KEY` and a read-only SAS (it packs both `.env` and `backup.env`).

### What a restore drill is

Think of a **fire drill for backups**. Instead of touching your real data, DokTok:

1. Starts a **separate, throwaway database container** with a fresh random password (nothing is exposed to your network).
2. Restores the **latest local backup** and/or the **daily Azure backup** into it.
3. **Checks the result**: restored table row counts against the backup manifest, and sample file hashes against the real files.
4. **Deletes the temporary database container and scratch files when finished** — pass or fail.

Your **live database is never restored into**, and your **live files are never modified** (read-only access only for hash comparison).

#### How drills run

- **On demand (you trigger it):** in the app open **Admin → DRP** and press **Run drill** (`all`, `local`, or `azure`). It is limited to **one run every 10 minutes** so it cannot pile up on the server. The page shows "running" while the systemd service restores, then tells you **passed** or **failed**.
- **Automatic weekly drill:** a systemd timer (`doktok-restore-drill.timer`) runs it every **Sunday around 03:00**.
- **Where results are recorded:** the DRP status card (for example `Protected` or `Last restore drill failed`), the tamper-evident DRP event log shown in Admin → DRP, and the audit log (`drill_completed` / `backup_failed`).

If a drill fails, the failure reason is recorded in `drill.json` and in the systemd journal — see the troubleshooting commands in the full runbook.

### Want to go further?

- **Try restoring onto another machine yourself:** [Recovery HOWTO on a different machine](recovery-another-machine.md) — step-by-step, non-destructive, works on a Mac or a fresh Linux box.
- **Full technical details, timers, retention and legacy notes:** see **Active strategy** and the detailed runbook sections below in this document, plus the [systemd README](../../deploy/systemd/README.md).

## Active strategy: local 4h restic + daily Azure versioned objects/ + daily encrypted DB archive

> **Status (2026-12+):** this is the current production strategy. It replaces scheduled pgBackRest
> backups (`doktok-backup-diff.timer`, `doktok-backup-full.timer`) and incremental restic-to-Azure
> sync (`doktok-azure-sync.timer`). Sections under **Legacy reference** further down are kept only
> for historical cutover context — do **not** re-enable retired timers.

### Schedules and what runs

| Timer | Schedule (`OnCalendar`) | Script | What it produces |
|---|---|---|---|
| `doktok-local-backup.timer` | `*-*-* 00,04,08,12,16,20:10:00` (every 4 h at :10) | `deploy/backup-local.sh` | Local restic snapshots: DB → `/backups/pg-restic` (container path = `<DOKTOK_BACKUP_DIR>/pg-restic`), files → `/backups/files` |
| `doktok-azure-backup.timer` | `*-*-* 03:30:00` (`Persistent=true`) | `deploy/azure-daily-backup.sh` | Azure Blob `objects/<tenant>/docs.active/...` (plain files, versioned) and `db/pg-<TS>.pgdump.zst.enc` + `db/manifest-<TS>.json` |

`OnCalendar` uses the **host local timezone** (on prod `cmp-02` configured to Europe/Berlin, so
`03:30:00` is 03:30 CET/CEST — check with `timedatectl`). Local backups at `:10` never overlap the
03:30 Azure run. Both scripts acquire the **shared backup lock** (`acquire_backup_lock` from
`deploy/lib.sh`, `/run/doktok-backup.lock` or `$DOKTOK_BACKUP_DIR/status/.backup.lock`, `flock -n`)
and **exit 0 cleanly** ("skipping this cycle") if another backup/restore holds it.

### Browser DRP controls (Admin › DRP, Epic #1344; moved from Settings to Admin in Epic #1365)

`Admin → DRP` renders one consistent DRP layout on phone and laptop (no Simple/Advanced switch). For a
plain-language summary and a cross-machine recovery test, see the
[Overview — DRP and restore drills in plain language](#overview--drp-and-restore-drills-in-plain-language)
above and [recovery-another-machine.md](recovery-another-machine.md). The `Admin → DRP` page mounts
`DrpPanel` with fixed `mode="advanced"` and no Simple/Advanced toggle; non-operators (`canOperate`
false from server-reported `drp_operator`) see a read-only panel with action buttons hidden.
The bullets below document the DRP controls and operator gates (some labels mirror pre-#1365
Simple/Advanced prototypes):

- **Simple** (read-only monitoring + one safe action): overall status headline, 2×2 tiles (`Local (4h)`,
  `Azure (24h)`, `Drill`, `Next local`), and `Back up now` (runs a local backup). Restore and export
  tools are only in **Advanced** (linked via the hint under the button).
- **Advanced**: four clickable status tiles open focused sheets/modals (Local, Azure, Drill,
  Portable archive), plus inline **Restore points** (local restic snapshots and Azure daily
  manifests with source switch, index refresh and per-point `Restore…`) and compact expandable
  **Backup history** (leg filter chips, hash-chain integrity banner).
- **Point-in-time recovery**: `Restore…` → non-destructive preview (`POST /api/v1/settings/drp/recovery/preview`,
  checks point exists and `secrets_key` fingerprint match) → type the server-issued confirmation
  phrase → `apply` drops `status/requests/recovery.request` → `doktok-recovery-ondemand.path` runs
  `deploy/recover-point.sh` as root out-of-band (pre-restore `backup-local.sh` safety snapshot →
  maintenance/quiesce → DB `pg_restore` → files volume swap → verify → finish, with automatic
  rollback). Progress is written to host `restore.json` and polled via `GET /api/v1/settings/backup/restore/status`
  (GETs stay allowed during maintenance). Closing the modal never cancels recovery; reopen via the
  maintenance banner's `View` button.
- **Portable archive**: `Export & download` builds via `/backup/export` and downloads encrypted with
  your passphrase (min 12 chars); `Import archive…` runs non-destructive `/backup/restore/preview`
  first, then applies only after typing `RESTORE`.
- **Who sees actions (`drp_operator`)**: callers need either a host static platform token (`via == "static"`)
  or — when `DOKTOK_DRP_ALLOW_ADMIN_JWT=true` in `.env` (set automatically by `cutover-backup-v2.sh --apply`)
  — a logged-in session JWT (`via == "jwt"`) whose user has role `admin`. Non-admin users (and everyone
  when the flag is off for JWT) get read-only status and history only. The flag is scoped strictly to
  DRP/portable-backup endpoints (`require_drp_operator` in `dependencies.py`); tenant provisioning and
  global AI/OCR settings remain `PlatformAdmin` (static token only). Non-GET requests are automatically
  blocked with 503 by the maintenance middleware while `maintenance.flag` exists.

### 1. Local every-4-hour backups (`deploy/backup-local.sh`)

- Runs restic inside the compose `backup-runner` container (`restic` is baked into that image;
  host needs only `docker compose`, `python3` and bash). Secrets travel via env
  (`-e RESTIC_PASSWORD` with host `RESTIC_PASSWORD` exported from `DOKTOK_RESTIC_PASSWORD`), never
  in argv. Compose files/env follow existing `lib.sh` conventions (`DOKTOK_COMPOSE_FILES` default
  `docker-compose.prod.yml`; `DOKTOK_COMPOSE_ENV_FILE` defaults to `.env` if present, else
  `.env.production`).
- **DB leg:** `docker compose ... exec -T db pg_dump -U doktok -d doktok --format=custom --compress=0`
  piped straight on stdin to `restic -r /backups/pg-restic backup --stdin --stdin-filename pg-<stamp>.dump
  --tag pg-dump --host doktok`. Uncompressed custom-format dump lets restic content-defined chunking
  and compression deduplicate unchanged pages across runs. Repo auto-initialised if `cat config`
  fails. `set -o pipefail` is active and pipeline exit status is checked explicitly (do not rely on
  `set -e` inside functions called in `if` conditions): a failed `pg_dump` (even if restic exits 0 on
  truncated stdin) or failed restic fails the leg, skips `forget`, sets `ok=false` and exits non-zero.
  Broken-pipe failure of `pg_dump` when restic fails also fails the leg.
- **DB retention** (only after successful backup, repo holds only `pg-dump` snapshots so no tag
  filter needed): `restic forget --keep-last 12 --keep-daily 7 --keep-weekly 4 --prune`
  (last 12 four-hourly snapshots ≈ 48 h, plus 7 daily and 4 weekly).
- **Files leg:** lists non-empty `/data/files/<tenant>/docs.active` directories inside
  `backup-runner` (the compose service mounts `doktok-files:/data/files:ro` and backups at `/backups`)
  and snapshots them into the **existing local files restic repo `/backups/files`** with
  `--tag files_root --host doktok` (thumbnails **included** locally; `.DS_Store`/`Thumbs.db` excluded).
  Transient folders (`in.process`, `ingest`, `quarantine`, `duplicates`) are never snapshotted and
  thumbnails are excluded. Retention after success: `restic forget --keep-last 12 --keep-daily 7
  --keep-weekly 4 --prune`.
- **DRP status compatibility (backend-only, no UI changes):** writes the existing sentinels in
  `<DOKTOK_BACKUP_DIR>/status/` via `lib.sh`:
  - `pg.json` through `update_pg_base_status` (`base_backup_ok`, `base_backup_at`, `base_backup_error_at`,
    `backup_id`, `detail`) plus a locked patch setting `ok` and `last_run_at` so `_leg_status` reflects
    the last 4h run; `pg_base.json` also written (`ok`, `last_run_at`, `base_backup_at`, `backup_id`).
    Never reports `ok=true` on a failed leg.
  - `files.json` (`ok`, `last_run_at`, `detail`, `size`, `file_count`, `backup_id`).
  - Append-only hash-chained `history.jsonl` via `log_event` (`leg` = `pg` or `files`, allowed by
    `_HISTORY_LEGS` in `settings.py`).
  - `DrpConfig` RPO defaults (`contracts/doktok_contracts/schemas.py`) updated to 4 h files / 4 h pg /
    24 h offsite so the backend DRP endpoint (`_leg_status` flags age > 3× RPO as stale) matches the
    new cadence instead of showing 4-hourly legs "stale" after 45 min / 3 min.
  - Legacy `doktok-pg-wal-freshness.timer` and `doktok-check-backup.timer` are retired at cutover:
    the WAL timer rewrites `pg.json` from `pgbackrest info` and a 3 h base-age default, which would
    clobber 4-hourly `pg_dump` status and mark it stale. (The db container's own pgBackRest WAL
    `archive_command` is untouched and harmless to the new `pg.json`.)

### 2. Daily Azure backup (`deploy/azure-daily-backup.sh`)

Runs under the same backup lock. Never writes Azure restic repos (legacy restic sync to a versioned
container is retired), never runs Azure `DELETE`, and never stages DB dumps or 77 GB copies in
`/tmp` (or any local staging file). Both legs run independently; `offsite.json` records
`ok=true` **only if both** legs succeed, otherwise `ok=false` with per-leg booleans
(`files_sync_ok`, `db_archive_ok`) and a sanitized `detail`.

#### 2a. Files object sync → prefix `objects/` (AzCopy)

- `AZCOPY_BIN` (default `/opt/doktok/bin/azcopy`) must exist and be executable (or be on `PATH`);
  missing binary fails the files leg with a clear message and honest `offsite.json`. Parent downloads
  official Linux AzCopy to `/opt/doktok/bin/azcopy` on prod before starting.
- Source root is the host mount path of `/data/files` resolved dynamically via
  `docker inspect` on `docker compose ... ps -q backend` (never hardcoded volume name); non-root dev/
  test can override with `DOKTOK_FILES_SOURCE`.
- For every `<src_root>/<tenant>/docs.active` directory (non-empty):
  ```
  azcopy sync <docs_dir> https://doktokng.blob.core.windows.net/doktok-backups/objects/<tenant>/docs.active?<SAS> \
      --recursive=true --delete-destination=false \
      --exclude-regex='(^|/)thumbnails(/|$)' --exclude-pattern='.DS_Store;Thumbs.db'
  ```
  - SAS URL format `<virtual-dir>?<SAS>` with container SAS (`sr=c`) follows `azcopy sync --help`.
  - `--delete-destination=false` is mandatory: SAS has **no `d` (Delete)** permission and deleted
    local documents must remain preserved in Azure (versioning also protects overwrites).
  - AzCopy `sync` has **no `--overwrite` flag** (passing it fails with `unknown flag: --overwrite`);
    `sync` compares source vs destination LMT/size and uploads only new/changed files (overwriting
    conflicting blobs by default), so unchanged files do not create new versions.
  - **Verified against real AzCopy 10.34.4:** `sync --help` flags confirmed (`--delete-destination`
    `true`/`false`/`prompt` default false (script passes `false` explicitly), `--recursive` default true,
    `--exclude-pattern`, `--exclude-regex`, `--dry-run`). Tested `sync --dry-run` on a local tree with
    `d1/thumbnails/t.jpg` against a local mock list endpoint: `--exclude-pattern 'thumbnails'` and
    `'thumbnails/*;*/thumbnails/*'` still scheduled `d1/thumbnails/t.jpg`, whereas
    **`--exclude-regex '(^|/)thumbnails(/|$)'` excluded it cleanly** while copying `original.pdf` and
    `normalized/searchable.pdf`. (`--from-to LocalBlob` is only needed for non-Azure IP/HTTP test
    endpoints; real `*.blob.core.windows.net` URLs are inferred automatically.)
  - SAS is appended verbatim into a shell variable and never echoed; captured AzCopy error output
    has `$DOKTOK_AZURE_SAS` and `sig=...` values redacted before logging. `set +x` at script start
    prevents xtrace leaks.

#### 2b. DB daily encrypted archive → prefix `db/` (`deploy/azure_blob_io.py` + `azure_db_manifest.py`)

- Stream pipeline (zero local archive files):
  ```
  docker compose ... exec -T db pg_dump -U doktok -d doktok --format=custom --compress=0 \
      | zstd -T0 -6 \
      | openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass env:ARCHIVE_PASS \
      | python3 deploy/azure_blob_io.py upload-stream --account ... --container ... \
            --blob db/pg-<TS>.pgdump.zst.enc --sas-env DOKTOK_AZURE_SAS
  ```
  - `ARCHIVE_PASS` exported from `DOKTOK_ARCHIVE_KEY` in subshell only → openssl `-pass env:ARCHIVE_PASS`
    keeps passphrase out of `ps` argv (OpenSSL 3 on Debian supports `env:`). TS is
    `YYYY-MM-DDTHHMMSSZ` UTC (lexicographically sortable and prefix-matches `YYYY-MM-DD`).
  - `pipefail` + checked exit codes: failure in `pg_dump`, `zstd`, `openssl`, or the Python uploader
    (including blocklist commit failure) fails the DB leg and skips manifest upload, so partial
    uploads are never reported as `ok=true` and no manifest points at an incomplete dump.
- `deploy/azure_blob_io.py` (stdlib only, Python 3.9+ compatible):
  - Reads 8 MiB blocks (configurable `chunk_size`), base64 block IDs of equal byte length, `PUT
    /{blob}?comp=block&blockid=<urlencoded>` (no `x-ms-blob-type` needed — verified 201). Retries 3×
    with exponential backoff on HTTP 408/429/5xx and network errors; non-retryable 4xx fails fast.
    Tracks streaming SHA-256 and byte count of ciphertext uploaded.
  - Commits with `PUT /{blob}?comp=blocklist`, `Content-Type: application/xml`, `<BlockList><Latest>...`
    and **NO `x-ms-blob-type` header** (verified live: sending it returns `400 InvalidHeaderValue` on
    API version `2026-02-06`).
  - **SAS URL rule:** own params encoded with `urllib.parse.urlencode`, then SAS appended verbatim
    (`&` + `sas.lstrip("?")`) — never parse SAS into a dict and re-run `urlencode` (turns `%2B` into
    `%252B` → `403 AuthenticationFailed`). Unit-tested with a local `http.server` asserting raw
    `sig` unchanged.
  - Small JSON manifest (`db/manifest-<TS>.json`) uses single `PUT /<blob>` with
    `x-ms-blob-type: BlockBlob` and `Content-Type: application/json` (verified 201). Manifest
    contents: `created_at`, `pg_archive_blob`, `pg_archive_bytes`, `pg_archive_sha256` (of uploaded
    ciphertext), `cipher` (`aes-256-cbc pbkdf2-sha256 iter=200000 + zstd`), `git_commit` (short HEAD or
    `"unknown"`), `migration_head` (`max(version)` from `schema_migrations`, best-effort), and
    `table_counts` for `documents`, `tags`, `document_tags`, `chat_threads`, `chat_messages`,
    `user_document_favorites`, `document_activity`, `users` — existence-filtered through one
    `information_schema.tables` query so older schemas missing a table (e.g.
    `user_document_favorites` before migration 0077) are handled cleanly, then one `UNION ALL`
    count query over only existing tables.
  - CLI secrets: `--sas-env DOKTOK_AZURE_SAS` reads SAS from env by variable name (SAS never in argv).
  - Also provides `get_json`, `download_stream_to_file` (atomic temp sibling + `os.replace`, optional
    SHA-256 check that deletes partial file on mismatch), `download_version` (`versionid` param via
    our own urlencoded params), and namespace-agnostic `list_blobs` with `NextMarker` pagination.
  - Restore/decrypt counterpart in `restore-backup.py`: `openssl enc -d -aes-256-cbc -pbkdf2 -iter
    200000 -pass env:ARCHIVE_PASS` | `zstd -dc` | `pg_restore --no-owner --no-privileges`.

### Azure versioning, SAS permissions, and retention rules

- Storage account `doktokng` has **Blob Versioning enabled account-wide**, public access disabled.
  Because versioning is account-wide, **never run old restic syncs to Azure** (`azure-sync.sh`,
  `azure-sync-tarball.sh`, or legacy restic `make drp-selftest` offsite repos): their lock/pack
  rewrites create versions and old prune SAS cannot delete versions.
- Prefix layout in container `doktok-backups`:
  - `objects/` → new plain PDF/file blobs (`objects/<tenant>/docs.active/...`), individually
    downloadable from Azure Portal without decryption. Azure encrypts at rest server-side.
  - `db/` → new daily encrypted DB archives + manifests, unique timestamped filenames (never
    overwritten → Put Block List creates no extra versions).
  - Legacy `pg/`, `files/`, `healthcheck/` (old restic repos / checks) — retired and purged by
    lifecycle below; keep distinct from `db/` and `objects/`.
- Sync SAS `DOKTOK_AZURE_SAS` permissions **`rcwl`** are **sufficient for all new jobs and restores**:
  `r` read/download, `c` create, `w` write (Put Blob / Put Block / Put Block List / Put Block List
  overwrite), `l` list. **No `d` Delete and no `a` Add** needed. `DOKTOK_AZURE_SAS_PRUNE` (`rcwdl`, no
  `x` version-delete) is **never read** by new scripts — it cannot delete versions anyway (plain
  DELETE = 202, DELETE by `versionid` = 403 `OperationNotAllowedOnAutomaticSnapshot`), which is why
  **all Azure cleanup is server-side Lifecycle Management**.
- Keep `objects/` versions in **Hot tier**:
  - Do **not** add lifecycle `tierToCool` / `tierToArchive` rules on `objects/` (explicit tiering
    charges full object length and loses cross-version block sharing; un-tiered billing counts
    unique blocks once across versions).
  - Do **not** add any version-delete rule on `objects/` (version age uses original creation date,
    and accidental short version expiry destroys point-in-time rollback). Unchanged files are not
    re-uploaded by `azcopy sync`, so unchanged files don't accumulate versions.
- `db/` blobs use unique names so they are never overwritten and don't create versions; `baseBlob`
  30-day delete keeps `db/` bounded.

#### Exact lifecycle policy to apply on container `doktok-backups`

Saved in repo as [`deploy/azure-lifecycle-policy.json`](../../deploy/azure-lifecycle-policy.json):

```json
{
  "rules": [
    {
      "enabled": true,
      "name": "db-daily-archives-30d",
      "type": "Lifecycle",
      "definition": {
        "actions": {
          "baseBlob": {
            "delete": {
              "daysAfterModificationGreaterThan": 30
            }
          }
        },
        "filters": {
          "blobTypes": [
            "blockBlob"
          ],
          "prefixMatch": [
            "db/"
          ]
        }
      }
    },
    {
      "enabled": true,
      "name": "purge-legacy-restic-and-healthcheck",
      "type": "Lifecycle",
      "definition": {
        "actions": {
          "baseBlob": {
            "delete": {
              "daysAfterModificationGreaterThan": 1
            }
          },
          "snapshot": {
            "delete": {
              "daysAfterCreationGreaterThan": 1
            }
          },
          "version": {
            "delete": {
              "daysAfterCreationGreaterThan": 1
            }
          }
        },
        "filters": {
          "blobTypes": [
            "blockBlob"
          ],
          "prefixMatch": [
            "pg/",
            "files/",
            "healthcheck/"
          ]
        }
      }
    },
    {
      "enabled": true,
      "name": "recovery-kit-keep-14d",
      "type": "Lifecycle",
      "definition": {
        "actions": {
          "baseBlob": {
            "delete": {
              "daysAfterModificationGreaterThan": 14
            }
          },
          "version": {
            "delete": {
              "daysAfterCreationGreaterThan": 14
            }
          }
        },
        "filters": {
          "blobTypes": [
            "blockBlob"
          ],
          "prefixMatch": [
            "kit/"
          ]
        }
      }
    }
  ]
}
```

- `db-daily-archives-30d`: deletes base blobs in `db/` 30 days after last modification.
- `recovery-kit-keep-14d`: deletes encrypted recovery-kit archives (and old versions) under `kit/` after 14 days.
- `purge-legacy-restic-and-healthcheck`: deletes base blobs (1 day after modification), snapshots
  (1 day after creation), **and versions** (1 day after creation) under legacy prefixes `pg/`,
  `files/`, `healthcheck/`. Azure Lifecycle Management executes server-side with the storage
  service's authority, so it purges the ~86 GiB of legacy versioned restic blobs **without needing
  SAS `d` or `x` permissions**. Minimum lifecycle age Azure accepts is `1` day; Azure runs lifecycle
  once every 24 hours, so allow ~24–48 h after applying for full reclamation, then check container
  size / blob count in Portal. (`prefixMatch` uses `pg/` — distinct from new `db/` — and never
  matches `objects/`.)
- **Important:** applying a management policy replaces the policy on the storage account. Check any
  existing rules first (`az storage account management-policy show --account-name doktokng
  --resource-group <RG>`); if other rules must be kept, merge `rules` arrays. Apply via:
  ```
  az storage account management-policy create --account-name doktokng \
      --resource-group <RG> --policy @deploy/azure-lifecycle-policy.json
  ```
  or Azure Portal → storage account `doktokng` → Lifecycle management → Code view (`{"rules": [...]}`).
  Apply the legacy purge **after** cutover verification passes (see below).

### Secrets and `/etc/doktok/backup.env`

Root-owned `0600` file read by both systemd services (`EnvironmentFile=/etc/doktok/backup.env`):

```dotenv
DOKTOK_RESTIC_PASSWORD=...        # unlocks local restic repos pg-restic and files
DOKTOK_AZURE_ACCOUNT=doktokng
DOKTOK_AZURE_CONTAINER=doktok-backups
DOKTOK_AZURE_SAS=...              # rcwl sync SAS (no Delete, no version-delete)
DOKTOK_ARCHIVE_KEY=...            # long random passphrase for AES-256-CBC DB archive encryption
# Optional overrides:
# DOKTOK_BACKUP_DIR=/opt/doktok/backups
# DOKTOK_COMPOSE_ENV_FILE=.env
# AZCOPY_BIN=/opt/doktok/bin/azcopy
```

Keep **offline copies of `DOKTOK_ARCHIVE_KEY` and `DOKTOK_RESTIC_PASSWORD`** (plus account/SAS
recovery details) off the box — an encrypted `db/` archive or restic repo cannot be decrypted
without its key. Note the legacy Settings → DRP panel boolean `encryption_keys_configured` also
checks `pgbackrest_cipher_pass` presence (`settings.py`); existing env secret values are unchanged.

### Restore commands (`deploy/restore-backup.py`)

All restore modes refuse production by default:

- `local-pg` requires explicit `--pg-container` AND matching `--confirm-restore-to <pg-container>`;
  `doktok-prod-db` additionally requires `--allow-prod-container` (never pass it for verification).
  Pipes `restic dump <snapshot> <dump-file>` into `docker exec -i <container> pg_restore -U ... -d ...`
  and checks **both** process exit codes (never silently ignores broken pipes on either side).
  Also lists snapshots (`--list`), `--dry-run`, restores into target DB after ensuring `vector`,
  `pg_trgm`, `unaccent` extensions exist.
- `local-files` restores a snapshot from `/backups/files` into an explicit `--target-dir` (refuses
  `/` and cwd), recreating the snapshot's recorded path tree under that target dir.
- `azure` mode:
  - With neither `--pg-container` nor `--files-dest`: read-only inspection, prints latest (or
    `--date YYYY-MM-DD`) manifest JSON without downloading or restoring anything.
  - With `--pg-container` + `--confirm-restore-to`: finds matching `db/manifest-<TS>.json` via
    `list_blobs("db/manifest-")` sorted descending, downloads `pg_archive_blob` to a scratch path
    (auto-created `mktemp` dir or `--scratch-dir`) with streaming SHA-256 verification **and** byte
    size check, decrypts + zstd-decompresses in a stream into `pg_restore --no-owner
    --no-privileges` against `--pg-container`, and deletes scratch archive in `finally` even on
    failure.
  - With `--files-dest <scratch_dir>`: runs host `azcopy copy` from `.../objects/?<SAS>` (or
    `objects/<tenant>/docs.active` with `--tenant`) into the target dir with `--recursive=true
    --overwrite=true`. Errors are SAS-sanitized.
- Single-file previous-version rollback (`objects/` versioned blobs): list versions in Portal or
  Azure tooling to get `versionid`, then download that exact version without SAS on argv:
  ```
  python3 deploy/azure_blob_io.py download --blob objects/<tenant>/docs.active/<path> \
      --version-id '<versionid>' --dest /tmp/restored-file.pdf --sas-env DOKTOK_AZURE_SAS
  ```
  (Uses `versionid` as our own urlencoded parameter with SAS appended verbatim.) Move the verified
  file into place manually after checking its contents.

### Cutover runbook on prod (parent executes; do NOT run from CI/Mac)

1. **Prepare AzCopy binary** (official Linux x86_64 build matching host arch) at
   `/opt/doktok/bin/azcopy` and `chmod 0755`. Verify `/opt/doktok/bin/azcopy --version` and
   `openssl version` (OpenSSL 3) and `zstd --version`.
2. **Add `DOKTOK_ARCHIVE_KEY`** (and confirm `DOKTOK_AZURE_SAS` is the `rcwl` SAS, `DOKTOK_AZURE_ACCOUNT`
   `doktokng`, `DOKTOK_AZURE_CONTAINER` `doktok-backups`, `DOKTOK_RESTIC_PASSWORD` set) to
   `/etc/doktok/backup.env`; store `DOKTOK_ARCHIVE_KEY` offline. Set
   `DOKTOK_COMPOSE_ENV_FILE=/opt/doktok/.env` if not default (scripts auto-pick `.env`).
3. **Retire legacy timers BEFORE enabling new ones** (shared lock is the second line of defense):
   ```
   sudo systemctl disable --now doktok-azure-sync.timer doktok-backup-diff.timer doktok-backup-full.timer \
       doktok-pg-wal-freshness.timer doktok-check-backup.timer
   sudo systemctl stop doktok-azure-sync.service doktok-backup-diff.service doktok-backup-full.service || true
   ```
   (`deploy/install-systemd.sh` does this automatically, installs the new units, enables the new
   timers plus the retained weekly logical safety-net `doktok-backup-pg-logical.timer` and drill /
   portable-restore on-demand path units.) Do not remove old unit files from repo — legacy tests and
   manual rollback reference them; the README marks them retired.
4. **Deploy new checkout + rebuild `backup-runner` image if needed** so restic is present (scripts run
   `restic` binary directly via `compose run backup-runner restic`, so image's baked scripts aren't
   used; `restic` must be installed in image — `deploy/docker/backup-runner.Dockerfile` installs it).
5. **First runs manually and inspect sentinels** (systemd loads `EnvironmentFile=` automatically;
   for manual runs under `sudo` source `/etc/doktok/backup.env` inside a root shell first):
   ```
   sudo bash -c 'set -a; source /etc/doktok/backup.env; set +a; exec /opt/doktok/deploy/backup-local.sh'
   sudo bash -c 'set -a; source /etc/doktok/backup.env; set +a; exec /opt/doktok/deploy/azure-daily-backup.sh'
   cat <DOKTOK_BACKUP_DIR>/status/pg.json <DOKTOK_BACKUP_DIR>/status/files.json <DOKTOK_BACKUP_DIR>/status/offsite.json
   ```
   Expect all `ok:true`, Azure `objects/<tenant>/docs.active/...` populated, `db/pg-...enc` + manifest
   uploaded. Check `docker logs` / `journalctl -u doktok-local-backup.service`.
6. **Isolated end-to-end verification before deleting anything old** (`deploy/verify-backup-restore.sh`):
   ```
   sudo bash -c 'set -a; source /etc/doktok/backup.env; set +a; exec /opt/doktok/deploy/verify-backup-restore.sh --with-files --strict-counts'
   ```
   - Creates ONE scratch Postgres container `doktok-verify-pg-<epoch>-<pid>` from the exact prod DB
     image (`docker inspect doktok-prod-db` image, fallback `pgvector/pgvector:pg17`) with random
     temp password and **no host port published**, databases `test_local` and `test_azure`, and
     extensions `vector`, `pg_trgm`, `unaccent`.
   - Restores fresh local restic dump into `test_local` and fresh Azure `db/` archive into
     `test_azure` via `restore-backup.py` (explicit `--confirm-restore-to <scratch-name>`).
   - Verifies `pg_isready`, extensions present, and compares table row counts across live DB
     (`compose exec -T db psql` read-only `SELECT count(*)`), `test_local`, `test_azure`, and manifest
     `table_counts` (Azure counts must match manifest within 2% or exact with `--strict-counts`;
     non-empty live `documents` must not restore as 0).
   - With `--with-files`: downloads `objects/` via azcopy into a scratch host dir and verifies exact
     file count and byte total against `list_blobs("objects/")` inventory, plus SHA-256 of every
     restored file against its live source counterpart (`--sample-hashes N` to sample N files).
   - Trap ALWAYS (`EXIT`/`INT`/`TERM`) runs `docker rm -f` on the scratch container (name strictly
     checked `doktok-verify-pg-*`) and removes the `mktemp` scratch dir. It **never** stops, removes,
     or restores into `doktok-prod-db`, live `doktok` DB, or `doktok-files` volume.
7. **Apply the Azure Lifecycle policy** above once verification passes to purge legacy `pg/`,
   `files/`, `healthcheck/` blobs + versions server-side (~86 GiB; allow 24–48 h). Keep `doktok-backup-pg-logical.timer`
   (weekly portable logical dump safety net) if desired; it is independent of pgBackRest WAL timers.
8. **Old local backups / pgBackRest repo cleanup:** local `<DOKTOK_BACKUP_DIR>/pg` (pgBackRest repo)
   and legacy Azure restic prefixes can be left to age out or be removed manually by the operator
   *after* several good days of the new backups. Never delete `doktok-files` live data.

### Thumbnails note

Local 4-hour restic snapshots **include** thumbnails (`deploy/backup-local.sh` excludes only
`.DS_Store`/`Thumbs.db`); Azure `objects/` sync **excludes** thumbnails
(`--exclude-regex '(^|/)thumbnails(/|$)'`), because they are cheap to regenerate. After an Azure-only
restore, regenerate missing thumbnails by re-running the `thumbnail` feature processor (feature
re-run / reprocess API or normal document reprocessing from the backend). Original PDFs and
normalized/searchable PDFs **are** backed up in both `objects/` and local files restic snapshots.

> **Known security gap — plaintext files in Azure ([#1364](https://github.com/lucianhanga/doktok-ng/issues/1364)):**
> `objects/<tenant>/docs.active/...` blobs are uploaded **without client-side encryption** (plain PDFs,
> `content.md`/`content.json` and filenames are readable by anyone holding the `rcwl` `DOKTOK_AZURE_SAS`
> token; versioning protects against loss, not disclosure). Only `db/` database archives and `kit/`
> Recovery Kits are client-side encrypted today with `DOKTOK_ARCHIVE_KEY`. Until #1364 lands, store the
> upload SAS with extreme care and treat SAS read access as read access to the document corpus.

---

## Legacy reference (pgBackRest + Azure restic pipeline — superseded, retained for cutover only)

Do not schedule or re-enable `doktok-azure-sync.timer`, `doktok-backup-diff.timer`,
`doktok-backup-full.timer`, `doktok-pg-wal-freshness.timer`, or `doktok-check-backup.timer` on a
versioned Azure account with the new strategy. `deploy/backup.sh` remains available only for
explicit manual/deploy safety invocations.

## Layout

```
$DOKTOK_BACKUP_DIR/            # default ./backups (gitignored); on the box a real volume
  files/                      # restic repo (files_root: dedup + AES-256)
  pg/                         # pgBackRest repo (base + WAL, aes-256-cbc)
  pgbackrest.conf             # generated from env (chmod 600)
  status/                     # per-leg freshness sentinels (JSON, chmod 0644) - see below
    history.jsonl             # append-only, tamper-evident backup-event history (chmod 0644)
    requests/drill.request    # on-demand drill request file (dropped by the backend, consumed by a root path-unit)
```


## Encryption, restic and off-box secrets (DRP essentials)

![Backup and encryption pipeline — local repositories to Azure](diagrams/backup-pipeline-overview.svg)

### What restic is (and why DokTok uses it next to pgBackRest)

[restic](https://restic.net/) is an open-source, cross-platform snapshot backup program. DokTok uses
it for filesystem snapshots and encrypted shipping to Azure; **pgBackRest** handles database-native
Postgres backups and WAL archiving.

- **Versioned snapshots:** each run writes an immutable point-in-time snapshot (`restic snapshots`
  lists them; you restore a chosen snapshot, not one overwritten archive).
- **Deduplication first:** restic splits files into variable-size chunks and hashes each chunk. Chunks
  already in the repo index are reused — subsequent snapshots only pack and upload **new/changed
  chunks**, even across different folders or snapshots.
- **Client-side encryption, always on:** restic encrypts packs locally with **AES-256-CTR** plus
  **Poly1305-AES** authentication before a byte leaves the host. Restic has no unencrypted mode —
  local disks and Azure Blob only ever hold ciphertext. (The tiny root `config` blob holds public
  format metadata like `version`, `id` and chunker hash — not document data.)
- **Master key wrapped by your password:** each restic repository generates a random master key and
  stores it inside an encrypted `keys/<keyid>` blob. Your password derives the unwrapping key via
  **scrypt** (memory-hard KDF with salt and cost parameters `N`, `r`, `p`). Wrong password → key unwrap
  fails authentication → every pack stays unreadable. Passwords cannot be recovered from `config`
  or from Azure.
- **Retention:** `restic forget --prune` deletes snapshot manifests per retention schedule and removes
  only pack chunks no longer referenced by any surviving snapshot.

![Inside restic — deduplication, snapshots and encryption](diagrams/restic-internals.svg)

### Encryption and repository map

| Leg / destination | Engine | Encryption | Unlock secret | Location / Azure path |
|---|---|---|---|---|
| Postgres base + WAL (local) | pgBackRest | **AES-256-CBC** | `DOKTOK_PGBACKREST_CIPHER_PASS` | `$DOKTOK_BACKUP_DIR/pg` (`/var/lib/doktok/pg` in DB container) |
| Document files (local) | restic | AES-256-CTR + Poly1305 (scrypt-wrapped key) | `DOKTOK_RESTIC_PASSWORD` | `$DOKTOK_BACKUP_DIR/files` |
| Azure offsite `files` | restic (`azure-sync.sh` files leg) | AES-256-CTR + Poly1305 | `DOKTOK_RESTIC_PASSWORD` (same repo password on this box) | `azure:<container>:/files` (prefix `files/`) |
| Azure offsite `pg` | restic wrapping local pgBackRest repo | restic AES outer **plus** pgBackRest AES-CBC inside | `DOKTOK_RESTIC_PASSWORD` (outer) + `DOKTOK_PGBACKREST_CIPHER_PASS` (when restoring pg files) | `azure:<container>:/pg` (prefix `pg/`) |

`azure-sync.sh` uploads via **direct `restic backup`** into Azure's own repos — it never mirrors local
repo IDs. So wiping/recreating the **local** restic repo does not break future Azure syncs.

### Where the secrets live on the server

| File | Mode / owner | Secret keys it holds |
|---|---|---|
| `/etc/doktok/backup.env` | `0600`, `root:root` | `DOKTOK_RESTIC_PASSWORD`, `DOKTOK_PGBACKREST_CIPHER_PASS`, `DOKTOK_AZURE_SAS` (`rwcl` no-delete), `DOKTOK_AZURE_SAS_PRUNE` (`rwcld` delete), non-secret `DOKTOK_AZURE_ACCOUNT` / `DOKTOK_AZURE_CONTAINER` |
| Repo `.env` (or `.env.production` per `DOKTOK_COMPOSE_ENV_FILE`) | `0600`, deploy user | `DOKTOK_SECRETS_KEY` (encrypts API keys in DB `app_settings`), `DOKTOK_DB_PASSWORD` (Postgres password), restic/pgBackRest passphrases for compose substitution |

`DOKTOK_SECRETS_KEY` note (#1140 M8): for **pgBackRest + restic full-system restores**, DB + files
restore without it, but encrypted API keys stored in Settings cannot be decrypted — you re-enter them
in Settings. For **portable `.tgz.enc` restore**, `manifest_hmac` is HMAC-SHA256 keyed by a purpose-derived
key from `DOKTOK_SECRETS_KEY` (never an unkeyed SHA-256 fallback — export refuses an empty key). The HMAC
is verified **before full tree extraction** and **again immediately before destructive apply**. Restoring
on a box with a DIFFERENT (or empty) `DOKTOK_SECRETS_KEY` therefore fails HMAC and is refused by default.
Cross-box portable restore is supported by carrying the same `DOKTOK_SECRETS_KEY` to B (recommended).
A cross-key restore is only possible via the explicit **break-glass** override
(`DOKTOK_BACKUP_RESTORE_BREAK_GLASS=true` for backend preview AND `DOKTOK_BACKUP_RESTORE_BREAK_GLASS=1`
in `/etc/doktok/backup.env` for the root importer): break-glass skips HMAC equality ONLY — member SHA-256
hashes are still verified, the OpenAI key still won't decrypt, and the override is recorded in warnings.
`DOKTOK_COMPOSE_ENV_FILE` must match the
actual env file name on that box (production `.81` uses `.env`; some scripts default to
`.env.production` if unset).

### Off-box DRP secret backup (required — do this on day 1)

A server loss without off-box passphrases means **permanent, unrecoverable loss of encrypted backups**.

1. **View on the box** (over SSH; never paste into tickets, chat logs, git, or public notes):
   `sudo less /etc/doktok/backup.env` and `less .env` (in the repo checkout).
2. **Copy out these four secrets:** `DOKTOK_RESTIC_PASSWORD`, `DOKTOK_PGBACKREST_CIPHER_PASS`,
   `DOKTOK_SECRETS_KEY`, `DOKTOK_DB_PASSWORD`. Add a non-secret reference line with Azure storage
   account, container name, resource group and region.
3. **Store in two places outside the server:**
   - a **password manager** secure note (synced off this machine);
   - a second **offline / physical copy** (encrypted KeePass file on USB, or printed sheet in a safe)
     kept at a **different physical location**.
4. **Never store the passwords inside the backup they unlock** (circular) or in the git repo.
5. **SAS tokens vs passwords — know the difference:**
   - **Passphrases cannot be regenerated.** Azure/Microsoft cannot recover them for you.
   - **SAS tokens can be replaced at restore time.** Current tokens expire `2027-12-27`; in an
     emergency log into Azure Portal with your Microsoft/Entra account → Storage account → container
     → generate a fresh **Read + List** SAS (`rl`, HTTPS-only). `deploy/azure-fetch.sh` only needs to
     read/list blobs. You do **not** need to preserve an expiring SAS for years.

### Why the two SAS tokens are split (and lock-retry noise is normal)

- `DOKTOK_AZURE_SAS` has permissions **`rwcl` (no delete)** — used for every upload, so a compromised
  app/server cannot wipe offsite history. Under this SAS, restic's exit-time deletion of its own lock
  blob returns `403 AuthorizationPermissionMismatch` and retries with backoff before exiting
  (non-fatal); `azure-sync.sh` also passes `--no-lock` on sync uploads.
- `DOKTOK_AZURE_SAS_PRUNE` has **`rwcld` (delete)** — used **only** by the final prune step for
  `restic forget --prune` (7d / 4w / 12m / 1y) and `restic unlock --remove-all`, which sweeps those
  orphan locks cleanly. Both SAS are HTTPS-only (`spr=https`) and container-scoped.

### Clean-slate reset of local backup repositories

If you deliberately discard all local backup history and start from one fresh full backup:

1. Pause `doktok-backup-diff.timer` and `doktok-pg-wal-freshness.timer`; confirm no backup service is
   currently running. Record `pg_stat_archiver` before.
2. **Delete contents only — never remove the `pg/` directory itself:**
   `find "$PG_DIR" -mindepth 1 -delete` and `find "$FILES_DIR" -mindepth 1 -delete`.
   Removing or renaming the bind-mounted `pg/` directory breaks Postgres's container mount inode and
   stops `archive_command` until DB restart. Keep `status/` (holds anomaly-guard baselines).
3. Run the official full backup with the systemd env (`deploy/backup.sh full` in compose mode). It
   explicitly bootstraps a wiped pgBackRest repo (`mkdir log/lock` + `pgbackrest stanza-create` as
   `postgres` before `pgbackrest backup --type=full`) and initializes a fresh encrypted restic repo.
4. **Verify before declaring done:** `pgbackrest --stanza=doktok info` shows `status: ok` and a new full,
   `pgbackrest --stanza=doktok check` passes, `restic check` on `backups/files` reports no errors, and
   `pg_stat_archiver.last_archived_time` advances past backup start (brief transient WAL push failures
   during the few seconds of stanza recreation retry automatically in Postgres).
5. **Restart the timers** you stopped and verify `systemctl is-active` is `active`. Offsite Azure repos
   are independent (next step to refresh offsite is running `deploy/azure-sync.sh`).

## Freshness sentinels (the DRP source of truth)

Each backup leg writes one JSON file under `$DOKTOK_BACKUP_DIR/status/<leg>.json` (written by
`write_status` in `deploy/lib.sh`, atomically via a temp file + rename, `chmod 0644` so the backend -
a different uid in compose - can read it). The sentinels live **outside** Postgres so a DB restore
can't roll backup status back. They feed `deploy/check-backup-freshness.sh`, the `/metrics` gauges,
and the Admin -> DRP panel.

Schema (common fields plus optional per-leg metrics captured during the backup, M12 #380):

```json
{
  "leg": "files",
  "ok": true,
  "last_run_at": "2026-06-25T20:00:00Z",
  "detail": "restic snapshot",
  "size": "662.7 MiB",
  "file_count": 287,
  "backup_id": "a1b2c3d4"
}
```

- `last_run_at` is normally the run time, but for the **pg** leg it is the **recovery point** - the
  last archived WAL time, stamped each minute by `deploy/pg-wal-freshness.sh` via the
  `WRITE_STATUS_TS` override (see below).
- **files** leg (restic, parsed from `restic backup` output in `deploy/backup-files.sh`): `size`,
  `file_count`, `backup_id` (snapshot id).
- **pg** leg (pgBackRest, parsed from `pgbackrest info --output=json` by the `pg_backup_extra` helper
  in `deploy/lib.sh`): `size` (database size), `backup_id` (backup label), plus `wal_lag_s` (seconds
  since the last archived WAL) added by `pg-wal-freshness.sh`.

## Backup-event history (append-only, tamper-evident)

The sentinels answer "**is the latest backup of each leg fresh?**" (a latest-state snapshot, overwritten
each run). They cannot answer "**what happened over time?**" - a failed run that is later retried
overwrites the failure. That timeline lives in a separate, append-only history file:

```
$DOKTOK_BACKUP_DIR/status/history.jsonl       # one JSON object per line, newest at the bottom
$DOKTOK_BACKUP_DIR/status/history.jsonl.1     # previous segment after rotation (~5000 lines)
```

`log_event` in `deploy/lib.sh` appends one line per event (the compose-mode wrapper is
`deploy/log-event.sh`, used when a step runs inside the `backup-runner` container). Like the
sentinels, the history lives **outside Postgres** (same dir, `chmod 0644`) so a DB restore cannot roll
the timeline back, and it is shipped offsite with the rest of the repo.

**Who emits events:** `backup-files.sh` and `backup-pg.sh` (per leg: `start`, then `success` with
metrics, or `failure`; plus a `prune` event after retention), `backup.sh` (the compose pre-deploy path
records a `pg success`), and `restore-drill.sh` (`drill_pass` / `drill_fail`).

Line schema (fields are **whitelisted** - only `detail` is free text, and it is JSON-escaped and
truncated to ~200 chars host-side; no secrets, command lines, raw stderr, filenames, or tenant /
document content ever enter it):

```json
{"schema":1,"seq":42,"prev_sha256":"<hex>","ts":"2026-06-25T20:00:00Z","leg":"files","event":"success","ok":true,"size":"662 MiB","item_count":287,"backup_id":"a1b2c3d4","duration_ms":48213,"detail":"restic snapshot"}
```

- `leg`: `files` | `pg` | `offsite` | `drill` | `prune`
- `event`: `start` | `success` | `failure` | `prune` | `drill_pass` | `drill_fail`
- `seq` + `prev_sha256` form a **tamper-evident hash chain**: each line carries a monotonically
  increasing sequence number and the SHA-256 of the **previous** line. A reader that recomputes the
  chain can detect any edited, reordered, deleted, or truncated line - that is what the API's
  `integrity_ok=false` (below) signals. `seq` continues across rotation so the counter never resets.
- **Rotation:** when the file passes ~5000 lines (`DOKTOK_HISTORY_MAX_LINES`) it is rolled to
  `history.jsonl.1` and a fresh file is started whose first line chains off the last archived line, so
  the chain is unbroken across the rotation boundary.
- **Concurrency:** appends are serialized with `flock` (when available) so two legs running at once
  cannot interleave and corrupt the chain; otherwise a single `O_APPEND` write is the best-effort
  fallback.

The sentinels and the history are complementary: **sentinels = "is the latest backup fresh"**
(source of truth for the DRP state badges and `/metrics`); **history = "what happened over time"**
(source of truth for the timeline, see the API and the activity-log mirror below).

## Scripts (`deploy/`)

| Script | Purpose |
|---|---|
| `backup-files.sh` | restic snapshot of files_root -> local repo (+ prune/retention) |
| `restore-files.sh <target> [snap]` | restore files_root from the local repo |
| `backup-pg.sh [full\|diff\|incr]` | pgBackRest backup -> local repo |
| `restore-pg.sh ["<time>"]` | pgBackRest restore / PITR into `$DOKTOK_PGDATA` |
| `azure-sync.sh [--dry-run]` | incremental restic sync of both legs to Azure (offsite leg); `DOKTOK_OFFSITE_TRANSPORT=tarball` selects the legacy one-release fallback (`azure-sync-tarball.sh`) |
| `test-pitr.sh` | self-contained proof that folder-based WAL+base+PITR works (throwaway containers) |
| `restore-drill.sh` | live restore drill into throwaway dirs/containers; asserts row counts + records RPO/RTO (drill sentinel + history) |
| `log-event.sh` | compose-mode wrapper to append one history event (`log_event`) from inside `backup-runner` |
| `backup.sh` / `restore.sh` | the dependency-light pre-deploy snapshot (pg_dump + tar), called by deploy.yml |

`backup.sh` (M11/DEVOPS-6) is the simple, Docker-only **pre-deploy snapshot**; the restic/pgBackRest
scripts above are the scheduled **low-RPO running backups**.

## What is verified locally vs box-side

- **Verified here:** files backup -> restore round-trips identically and the restic repo is
  encrypted; the folder-based WAL+base+PITR mechanism (`test-pitr.sh`: restore to a target time
  contains only pre-target data). The `repair`/`verify-restore` reconciler runs against the live DB.
- **Box-side (needs the host / Azure account):** wiring Postgres `archive_command=pgbackrest
  --stanza=doktok archive-push %p` into the db container (DB-A1); systemd timers + resource caps;
  Azure account, blob soft-delete/versioning/lifecycle (no container WORM since #827 - it blocks
  restic prune); the firewall. These are M12 infra tickets to apply on the N95.

## Back up (scheduled on the box)

```bash
# files + Postgres (*/15 cron in dev; hourly diff + weekly full systemd timers on the box); then offsite
DOKTOK_RESTIC_PASSWORD=... ./deploy/backup-files.sh
DOKTOK_PGDATA=/var/lib/postgresql/data DOKTOK_PGBACKREST_CIPHER_PASS=... ./deploy/backup-pg.sh diff
DOKTOK_AZURE_ACCOUNT=... DOKTOK_AZURE_CONTAINER=... DOKTOK_AZURE_SAS=... DOKTOK_AZURE_SAS_PRUNE=... DOKTOK_RESTIC_PASSWORD=... ./deploy/azure-sync.sh
```

Wrap with the quiesce hook for a still snapshot: `doktok-worker quiesce` -> back up -> `quiesce --off`.

### On demand: `make backup` (dev / any host, no systemd needed)

`make backup` runs the same mode-aware `deploy/backup.sh` the timers run, so you can populate the DRP
(sentinels + history) on demand without systemd - useful in **dev**, where there is no host scheduler.
It honours `DOKTOK_DEPLOY_MODE`; override the type with `TYPE=full|diff|incr` (default `full`).

- **Treat dev as a device (recommended):** run the prod compose stack locally and set
  `DOKTOK_DEPLOY_MODE=compose` (in `.env`) - then `make backup` uses the same containerized engine as
  the box (the `backup-runner` + pgBackRest + WAL-archiving db image), and the DRP fills in exactly as
  on the device. The lightweight dev `docker-compose.yml` (db + gotenberg only) has no backup engine.
- **Bare host mode** (`DOKTOK_DEPLOY_MODE=host`) needs the host tools: `restic` (`brew install restic`)
  for the files leg, and pgBackRest for the pg leg (awkward on macOS - prefer the compose path above).
- The **portable backup** (Admin -> DRP -> Create/Download) and `make drp-selftest` work in any dev
  with just `pg_dump` (`brew install libpq && brew link --force libpq` gives you pg_dump@17).

Note: scheduled backups still require the host **systemd timers** (Linux only); `make backup` is the
on-demand equivalent for dev/macOS.

## Restore

1. (If offsite) pull the offsite state from Azure into a staging dir with `deploy/azure-fetch.sh`
   (latest or a `yyyymmdd[-hhmmss]` timestamp; it restic-restores both Azure repos into the
   staging layout and verifies they are readable), then run the SAME restore against it:
   `DOKTOK_BACKUP_DIR=./backups.azure-restore ./deploy/restore.sh ./storage/files`
   (dev: `make dev-azure-fetch`, then `DOKTOK_BACKUP_DIR=./backups.azure-restore make dev-restore
   FILES_TARGET=./storage/files`). The live local repo is never touched by the fetch.
2. Stop the stack. Restore Postgres to a point at or before the latest files snapshot:
   `DOKTOK_PGDATA=... DOKTOK_PGBACKREST_CIPHER_PASS=... ./deploy/restore-pg.sh "2026-06-16 20:00:00+00"`
3. Restore files_root (>= the DB restore point): `./deploy/restore-files.sh /var/lib/doktok/files`
4. Start the stack, then `doktok-worker repair` to reconcile DB <-> files and re-queue any
   re-derivable gaps (the reconciler backfills derived artifacts).

### If the DB is lost or behind the files tree (files ahead of DB)

When the newest usable pg recovery point is older than the files on disk (or the DB is rebuilt
from scratch), the documents list is empty even though every byte survives. Rebuild the registry
from the on-disk manifests instead of re-ingesting:

```bash
doktok-worker rebuild-registry --tenant <id> [--dry-run]
```

It re-creates the `documents` rows with their ORIGINAL ids (status ACTIVE, storage path and
timestamps from `docs.active/<id>/manifest.json`), marks `extract` done (no OCR re-run), and
re-queues only the DB-resident enrichment stages for the normal reconciler. Idempotent; orphans
(dirs without a valid manifest) are reported, never deleted. Tenant/users must exist first
(re-seed or recreate them).

### Restoring across schema versions (older backup, newer code)

A common case: you back up at version V1, upgrade the app to V2 (which adds a new migration), then
restore the **old** V1 backup. **This is safe and automatic.** The backup carries the schema *and*
the `schema_migrations` ledger as they were at V1. On the next backend/worker start, the ordered
`.sql` migration runner (ADR-0002, `storage/postgres/.../db.py`) reads the ledger, sees the newer
migrations are not yet applied, and **applies them forward** onto the restored data - so the old
backup is brought up to the running code's schema with your documents + enrichment intact. This
works because migrations are **additive, ordered, and idempotent**; it is exactly what makes an
old backup restorable under new code.

Two rules bound it:

- **Forward only - never restore a *newer* backup under *older* code.** The runner only applies
  pending migrations; it never rolls back. A backup whose `schema_migrations` is ahead of the code
  leaves schema the old code doesn't understand. Upgrade the code first, then restore.
- **Same PostgreSQL major version** (pg17 -> pg17); `restore-pg.sh` refuses a mismatch (#356). The
  portable-backup "Check backup" preview also validates version compatibility before you apply.

(Data-transforming migrations - e.g. dropping a constraint, deleting rows of a retired type - run
against the restored old data just like they did originally, so the upgrade is faithful.)

## Recover onto a new / different device

The backup repos are **portable** - a backup taken on one device restores on another (this is the
real test of a backup). restic (files) is content-addressed + encrypted; pgBackRest (Postgres)
restores its repo into a fresh data dir. Three things must travel with the repos:

1. **The repos** - the whole `$DOKTOK_BACKUP_DIR` (its `files/`, `pg/`, and `status/` dirs). When
   the source has the Azure offsite configured, B pulls the offsite copy instead - step 1 of
   [Restore](#restore). Without it, moving A -> B means **copying `$DOKTOK_BACKUP_DIR` by hand**
   (USB / `scp` / rsync).
2. **The passphrases** - `DOKTOK_RESTIC_PASSWORD` and `DOKTOK_PGBACKREST_CIPHER_PASS`. They are NOT
   in the backup (off-box by design); the repos are unrecoverable without them (full checklist and
   Azure/SAS rules: [Off-box DRP secret backup](#off-box-drp-secret-backup-required--do-this-on-day-1)). Carry
   `DOKTOK_SECRETS_KEY` too - for pgBackRest/restic restores B needs it to decrypt the stored OpenAI key
   (without it you re-enter the key in Settings), and for **portable `.tgz.enc` restore** B needs the SAME
   `DOKTOK_SECRETS_KEY` to verify the keyed manifest HMAC (a different key fails verification and is
   refused unless explicit break-glass is enabled).
3. **The same PostgreSQL major version** - pg17 -> pg17 (`restore-pg.sh` refuses a mismatch; #356).
   Dev and the device both run `pgvector/pgvector:pg17`, so this holds across them.

This procedure is the same whether the source is a device or the **dev** machine - DRP treats dev as
a device (host mode). It is OS-independent: a restic/pgBackRest repo made on dev (macOS) restores on
the Linux box. (Caveat: dev's compose `db` isn't wired for pgBackRest WAL archiving, so a real `pg`
repo only exists in dev if you ran a host-mode pg backup there; the **files** repo is always
portable. `test-pitr.sh` proves PITR in dev but produces no persistent repo.)

### Steps on the target device

```bash
# 0) Get the code + secrets onto B
#    - deploy the app (e.g. `make deploy-box`) but DO NOT start the stack yet
#    - copy the backup repo from A:
scp -r A:/var/lib/doktok/backups  /var/lib/doktok/backups          # or USB/rsync
#    - put the three secrets in /opt/doktok/.env.production (DB_PASSWORD, RESTIC_PASSWORD,
#      PGBACKREST_CIPHER_PASS, SECRETS_KEY, TENANT_TOKENS, ...) - see the fresh-box runbook section 3.

# 1) Restore Postgres into a fresh data dir (server STOPPED), then files_root, in one shot:
export DOKTOK_BACKUP_DIR=/var/lib/doktok/backups
export DOKTOK_PGDATA=/path/to/empty/pgdata           # the target cluster's data dir
export DOKTOK_PGBACKREST_CIPHER_PASS=...  DOKTOK_RESTIC_PASSWORD=...
./deploy/restore.sh /var/lib/doktok/files            # pg (latest) + files; add a PITR time as arg 2

# 2) Start the stack, then reconcile DB <-> files and backfill any re-derivable gaps:
doktok-worker repair
```

`restore.sh` restores Postgres **at or before** the files snapshot (the safe-restore rule: files
restore point >= DB restore point), then `restore-files.sh`. Restores are **destructive** - run them
on a fresh/empty target (or stage + swap), never against a live `files_root`/`PGDATA`. In compose
mode, run the equivalent inside the db container / backup-runner as the existing scripts do; the
contract and `$DOKTOK_BACKUP_DIR` layout are identical in both modes.

> Simpler one-file path: the **portable backup** ships a single encrypted `.tgz.enc` (DB + files)
> via the host-console endpoints (`POST /api/v1/settings/backup/export`, then download) - the
> easiest A -> B path for non-PITR full recovery (see [Testing the DRP](#testing-the-drp)). The SPA
> deliberately has no export/restore UI (#700); these are host-credential operations. This section
> covers the restic/pgBackRest mechanism.

## Box-side: scheduling, monitoring, offsite

- **WAL archiving:** the prod `db` image (`deploy/docker/db.Dockerfile`) bundles pgBackRest; the
  compose `db` service sets `archive_command=pgbackrest --stanza=doktok archive-push %p` so WAL ships
  continuously into the local repo (`deploy/pgbackrest/pgbackrest.conf`, cipher pass from env). It
  also sets `archive_timeout=60` so an idle DB still switches and ships one WAL segment each minute,
  keeping the recovery point fresh.
- **Scheduling:** host systemd timers run the scripts capped (`Nice`/`idle` IO/`MemoryMax`) so they
  never starve OCR/ingest. The shipped units are installed by `deploy/install-systemd.sh` (run as
  root, after writing `/etc/doktok/backup.env`): `doktok-backup-diff` (hourly -> `backup.sh diff`),
  `doktok-backup-full` (weekly Sun 03:00 -> `backup.sh full`), and `doktok-pg-wal-freshness` (every
  minute -> `pg-wal-freshness.sh`). The units are **mode-aware** via `DOKTOK_DEPLOY_MODE` in
  `backup.env`: in `compose` mode they drive the containerized tools; in `host` mode they run the host
  tools. `doktok-azure-sync` (hourly -> `azure-sync.sh`) and the restore-drill units ship and
  install the same way; the check-backup / ollama-autostop timers are documented as example units
  in `deploy/systemd/README.md`.
- **pg WAL-freshness:** `deploy/pg-wal-freshness.sh` (every minute) stamps the pg sentinel's
  `last_run_at` to the last archived WAL time (the real recovery point) and records `wal_lag_s`,
  **preserving** the base backup's `size`/`backup_id`. Without it the pg leg would flap "stale"
  between the hourly/weekly base backups even though continuous WAL archiving holds the ~60s RPO.
- **Freshness/monitoring:** each script writes a per-leg sentinel `$DOKTOK_BACKUP_DIR/status/<leg>.json`
  (outside Postgres, so a DB restore can't roll status back) carrying the captured size/file-count/id
  metrics (see [Freshness sentinels](#freshness-sentinels-the-drp-source-of-truth) above).
  `deploy/check-backup-freshness.sh` alerts on stale/failed legs; the same sentinels feed the
  `/metrics` gauges and the Admin -> DRP panel; `.github/workflows/backup-watchdog.yml` is an
  independent off-box watchdog.
- **Restore drills:** `deploy/restore-drill.sh` restores the latest files snapshot + runs the
  Postgres PITR proof into throwaway locations, asserts row counts, and records measured RPO/RTO.
  Scheduled weekly and triggerable on demand - see [Recovery drills](#recovery-drills) below.
- **Azure offsite (incremental restic, #827 / ADR-0026):** `deploy/azure-sync.sh` keeps two
  restic repos on Azure Blob (created once by `azure-provision.sh`): `azure:<container>:/files`
  (an hourly `restic backup` of the files tree - same source as the local repo, so chunk dedup
  means only churn crosses the wire) and `azure:<container>:/pg` (an hourly backup of the local
  pgBackRest repo dir, whose write-once files dedup exactly; the WAL stream rides inside, so the
  offsite pg recovery point tracks the local one within the sync cadence). GFS retention is
  `restic forget --prune --keep-daily 7 --keep-weekly 4 --keep-monthly 12 --keep-yearly 1` on
  both repos - snapshot metadata over shared chunks, no duplicate bytes. The protection model is
  **30-day blob soft-delete** (account level, plus versioning) and a **two-SAS split** instead of
  the old container WORM (dropped in #827: it blocks the deletes restic prune needs): the hourly
  sync SAS `DOKTOK_AZURE_SAS` is `rwcl` WITHOUT delete (its compromise cannot destroy history),
  and the delete-capable `DOKTOK_AZURE_SAS_PRUNE` is host-only and exported only around the
  forget/prune step. After each run an audit counts the offsite snapshots per repo and flags the
  DRP offsite leg below `DOKTOK_OFFSITE_MIN_SETS` (default 3). Provision with Terraform
  (`deploy/terraform/`) or `azure-provision.sh`. The pre-#827 tarball transport survives one
  release behind `DOKTOK_OFFSITE_TRANSPORT=tarball` (`deploy/azure-sync-tarball.sh`).
- **Legacy tarball expiry (migration note):** the pre-#827 tarball sets are NOT migrated. The
  account-level lifecycle rule - rescoped in #827 to the legacy `pg-repo-`/`files-repo-` prefixes
  only, so it can never touch the restic repos (`files/`, `pg/`), where a lifecycle delete would
  corrupt the repo - expires them automatically (Cool after 30d, delete after 90d as provisioned
  by `azure-provision.sh`). The 2026-07-28 LTS sets sit in their 30-day WORM window until
  ~2026-08-27 and can be deleted (or age out) from then on; that is the last WORM holdover.

## Admin -> DRP panel

The backend reads the sentinels and exposes them at `GET /api/v1/settings/drp` (`apps/backend/doktok_api/routers/settings.py`,
`DrpStatus`/`BackupLegStatus` in `contracts/doktok_contracts/schemas.py`). For each leg the backend
**derives a state** from the sentinel: `ok` is `false` -> **failed**; else age `> 3 x` the leg's
target RPO -> **stale**; else **ok**; a missing or never-run sentinel -> **unknown**.

The Settings -> **DRP** tab (`apps/ui/src/SettingsPanel.tsx` `DrpSection`, polled every 45s) renders
one status **card** per leg - **Files (restic)**, **Postgres (pgBackRest)**, **Offsite (Azure)**, and
**Last restore drill**. Each card shows:

- a colour-coded state **badge** - green `ok`, amber `stale`, red `failed`, grey `unknown` (the badge
  text is the state word itself; colour comes from CSS in `apps/ui/src/styles.css`);
- the last-run **age** (for the pg leg this is the WAL recovery point, not the base-backup time);
- the captured **metrics** as a small list: `Size`, `Files` (files leg), `ID` (restic snapshot id /
  pgBackRest label, truncated with the full id in a tooltip), and the leg's `Target RPO`.

A **WAL shipping lag** note under the grid surfaces `wal_lag_seconds` (from the pg sentinel's
`wal_lag_s`), and a configuration block shows the repo location, deploy mode, and Azure container.

### Backup-history window + API

`GET /api/v1/settings/drp/history?limit=&leg=` (`apps/backend/doktok_api/routers/settings.py`,
returning `DrpHistoryResponse` in `contracts/doktok_contracts/schemas.py`) is a **read-only window**
over `history.jsonl`. The reader is a bounded tail read in the Postgres repo adapter (behind the
`AppSettingsRepository` port): newest-first, capped by `limit` (default 100, max 500), optionally
filtered by `leg`, skipping malformed lines and **never returning 500** even if the file is missing or
unreadable.

Response fields:

- `events`: the projected `BackupEvent[]` (the wire model exposes `ts`/`leg`/`event`/`ok`/`size`/
  `item_count`/`backup_id`/`duration_ms`/`detail`/`seq`; the chain fields `prev_sha256`/`schema` are
  **deliberately not exposed** - only `seq` is, so a consumer can see ordering).
- `source_available`: false when the history file does not exist yet (a never-backed-up box).
- `total_returned`: number of events in this window.
- `truncated`: true when more events exist than the read cap surfaced.
- `integrity_ok`: false when the `prev_sha256` hash chain is broken across the read window - i.e. the
  authoritative history was edited, reordered, or truncated. **This is the tamper signal.**

The Settings -> **DRP** tab renders this as a **backup-history table** below the status cards
(`apps/ui/src/SettingsPanel.tsx`, `BackupHistory`): a **leg filter**, a neutral "No backup history
yet" empty state, a **"truncated" footer** when the window is capped, and - when `integrity_ok` is
false - a prominent **red integrity-failure banner** ("Backup history integrity check failed - the log
may be tampered or corrupt"). Treat that banner as a real incident, not a display glitch: the
authoritative log no longer verifies.

## Recovery drills

An untested backup is not a backup. `deploy/restore-drill.sh` proves the backups actually restore,
into **throwaway** containers/dirs only (it touches no production data), and records the outcome in
**both** the `drill` sentinel (latest-state, drives the DRP "Last restore drill" card) and the
append-only history (`drill_pass` / `drill_fail`).

What a drill now proves (#755, 4-layer verification):

1. **Files restore is complete:** restores the latest restic snapshot into a temp dir and asserts the
   restored file count **equals the live files_root count**, plus sha256 spot-checks of restored
   originals against `documents.sha256` (the DB is the manifest).
2. **Postgres restore matches live:** restores the latest pgBackRest backup into a throwaway
   container (clone of the db image, archive replay to end-of-WAL) and compares per-table row counts
   (documents, chunks, entities, tags, notes, users, tenants, features done) **exactly** against the
   live DB.
3. **Measured RPO/RTO:** records **RPO** (now minus the latest archived WAL recovery point, taken from
   the pg sentinel's `last_run_at`) and **RTO** (wall-clock of the whole drill, a proxy for
   time-to-recover), plus an `evidence` string (e.g.
   `files=106/106 hashes=ok rows=[12|83|133|0|0|4|1|120] rpo=56s rto=7s`) stamped into the sentinel
   `detail` and the history line. Run drills when ingestion is idle - the restored DB lags the live
   one by up to the WAL interval.

There is also a **destructive dev drill** (`make restore-drill-dev`, confirms first): the full loop
on the real engine - baseline -> `backup.sh` -> DROP SCHEMA + wipe files_root -> `restore.sh` with
PITR to just before the wipe -> the same 4-layer verify + API smoke. It writes the drill sentinel
too. Two hard rules it exists to teach: always PITR for logical disasters (restoring "latest"
replays the destructive statement), and never run a backup between disaster and recovery (the
anomaly guard enforces the second one).

### Weekly timer

`doktok-restore-drill.{service,timer}` runs the drill **weekly** (Sun 03:00, randomized delay,
resource-capped) and is installed by `deploy/install-systemd.sh`. See
[deploy/systemd/README.md](../../deploy/systemd/README.md) for the unit shapes and cadence.

### Run a drill on demand

The Admin -> DRP section has a **"Run drill"** button that calls
`POST /api/v1/settings/drp/drill` and then polls the DRP status for the result. The flow is designed
so the **backend never execs anything as root**:

1. The backend only **drops a fixed, argument-free request file** at
   `$DOKTOK_BACKUP_DIR/status/requests/drill.request`. It rejects with **429** if a request is already
   pending, or if the last drill ran within the **10-minute cooldown** (`_DRILL_COOLDOWN_SECONDS`,
   measured from the drill sentinel's `last_run_at`).
2. A **root** systemd path-unit (`doktok-restore-drill-ondemand.path`) watches that file; when it
   appears, the matching service deletes the request file first (so a failed drill can't loop) and
   runs the one drill under `flock` (single-flight, so it can never overlap the weekly timer) with its
   own systemd `StartLimit` cooldown backing up the backend's rate-limit.

The same request file is also dropped by no other path, so the backend's two 429 rate-limits plus the
root-side `flock`/`StartLimit` give at most one on-demand drill per ~10 minutes.

## Activity-log mirror (non-authoritative)

For convenience, terminal backup/drill events are also **mirrored** into the in-DB activity log (the
Settings -> Activity tab). The mirror is explicitly **non-authoritative**, **idempotent**, and
**forward-only**: only the events surfaced by a `/drp/history` read are mirrored (the whole file is
never replayed), each row gets a deterministic id derived from `(seq, ts, leg, event)` so re-reads
collapse to one row, and every row is tagged `{"source":"drp","authoritative":false}`.

The mapping (`_MIRROR_EVENT_TYPES`) uses three new `AuditEventType` values - `backup.completed`
(a leg `success`), `backup.failed` (a leg `failure` or `drill_fail`), and `drill.completed`
(`drill_pass`); transient `start`/`prune` events are skipped as noise.

**The history file remains the source of truth.** Because the mirror lives inside Postgres, a DB
restore rolls the mirror back, but **not** the `history.jsonl` timeline. If the Activity tab and the
DRP history table ever disagree, trust the DRP history.

## Testing the DRP

An untested backup is not a backup. The restore *apply* runs via a root systemd path-unit, so the
full destructive path needs a Linux host; everything else is testable anywhere with Docker.

- **Tier 0 - automated (CI):** `deploy/test-pitr.sh` (PITR proof) + the backup/restore unit +
  integration tests run on every push.
- **Tier 1 - one command, no risk (dev or any box):** `make drp-selftest` runs, in throwaway
  containers that touch no real data, the PITR proof **and** a portable export -> encrypt -> decrypt
  -> restore round-trip (`deploy/restore-roundtrip.sh`) asserting rows + a pgvector value + a file
  come across A -> B. Also: create a portable export from the host console
  (`POST /api/v1/settings/backup/export`, host token), download the `.tgz.enc`, and validate it
  non-destructively with `POST /api/v1/settings/backup/restore/preview` (the preview parses the real
  archive end-to-end without touching anything).
- **Tier 2 - cross-device (the real DR test, no risk to prod):** stand up a throwaway second stack,
  export from A, restore into B, and confirm documents/search/chat came across. `restore-roundtrip.sh`
  proves the data/format leg of this self-contained; the full app-level B is a manual stand-up.
- **Tier 3 - in place on the box:** real backups, an on-demand drill (`POST /api/v1/settings/drp/drill`
  with the host credential - a systemd path unit picks it up), and a real restore. The restore
  takes a **mandatory pre-restore safety snapshot and rolls back on failure**, so it is recoverable
  even in place - but Tier 2 (a separate B) is the safer first proof.

### Step-by-step on a dev machine

Dev (macOS/host) has no systemd, so the **destructive restore *apply* cannot run on macOS** (it needs
the root path-unit on Linux). Everything else - making a backup, downloading it, and **validating that
it would restore** - is fully testable in dev. Three things you can do, fastest first:

**1. One-command proof (no setup beyond Docker):**
```bash
make drp-selftest
```
Runs the PITR proof + a full portable export -> encrypt -> decrypt -> restore round-trip in throwaway
containers, asserting rows + a pgvector value + a file survive A -> B. Touches nothing real.

**1b. Round-trip YOUR real dev data (no install, no risk):**
```bash
make verify-recovery
```
The "did my documents + enrichment actually come back?" check. It dumps the **live dev database**
(read-only, via the db container's own `pg_dump`), restores it into a **throwaway** Postgres
container, and asserts the row count of every key table - `documents`, `document_entities`,
`document_chunks`, `extracted_records`, the `kg_*` tables, `categories`, `ingestion_jobs`, chat, and
`app_settings` - matches live -> restored, plus that `files_root` re-extracts with the same file
count. It touches neither the live DB nor `files_root` (`deploy/verify-recovery-dev.sh`). Run it
**after ingesting** for a concrete proof that your real data survives a restore. Unlike
`make drp-selftest` it does not exercise the encrypted portable archive or WAL/PITR - it verifies the
data leg on your actual corpus.

**1c. Full destructive drill on dev - actually wipe and restore (`make restore-drill-dev`):**
```bash
make restore-drill-dev      # stop run-backend/run-worker first; FORCE=1 to skip the prompt
```
The real "delete the database and bring it back" drill against your **actual** dev stack: it records
baseline counts, **backs up** (kept under `./backups/dev-drill`, aborts before wiping if the backup
fails), **DROPs + recreates** the dev database and empties `files_root`, **restores** from the
backup, and **asserts** the post-restore counts match the pre-wipe baseline
(`deploy/restore-drill-dev.sh`). This is destructive - it genuinely wipes the real dev DB - but a kept
backup is taken first and it only ever targets the local `doktok-db` container. It exercises the
**logical** dump/restore path (same engine as the portable `.tgz.enc`); it does **not** exercise
WAL/PITR (dev's `db` isn't wired for WAL archiving - that's a box concern, and `make drp-selftest`
proves the PITR mechanism separately). The productized **UI** "Restore now" is still Linux-only (root
systemd path-unit, by design); this script is the manual equivalent for a dev disaster drill.

**2. Exercise the real backup + recovery-validate UI (your actual data):**
```bash
brew install libpq && brew link --force libpq   # gives dev pg_dump@17 (one-time)
# start the dev stack + backend/worker as usual, open Admin -> DRP
```
- **Make a backup:** the "Portable backup" card -> set a passphrase -> **Create backup** -> **Download**
  the `.tgz.enc`. (Or `make backup` to populate the DRP sentinels + history - see "On demand" above.)
- **Test recovery non-destructively:** "Restore from a backup file" -> pick the `.tgz.enc` you just
  downloaded + the passphrase -> **Check backup**. The *preview* decrypts, safe-extracts, verifies the
  manifest checksums/HMAC, and checks version compatibility - i.e. it proves the archive **would**
  restore - **without** wiping anything. This is the safe dev recovery test. Do NOT run the final
  "Restore now" against your dev data unless you mean to replace it (and that step only executes on a
  Linux host anyway).

**3. Full destructive round-trip (recover onto a clean instance):** to actually exercise the wipe +
import, do it on Linux - either `deploy/restore-roundtrip.sh` (self-contained, throwaway containers,
proves the data/format leg), or run the **prod compose stack** locally with `DOKTOK_DEPLOY_MODE=compose`
+ `sudo ./deploy/install-systemd.sh` so the restore path-unit exists, then drive the full
upload -> preview -> confirm -> apply flow. See [Recover onto a new / different
device](#recover-onto-a-new--different-device).

## Gotchas

- **Run pgBackRest in the db container as the `postgres` user.** `deploy/backup.sh` runs
  `docker compose exec -u postgres -T db pgbackrest ...`, **not** as root. `exec` defaults to root,
  which rewrites the repo's `archive.info` as root-owned `0640`; the WAL `archive_command` then runs
  as the postgres **server** uid (999) and can no longer read it, so all WAL archiving fails with
  `WAL segment ... not archived before the 60000ms timeout`. If a manual `pgbackrest` run as root has
  already broken it on a box, fix the ownership:
  ```bash
  sudo chown -R 999:999 $DOKTOK_BACKUP_DIR/pg
  ```
- **pg leg shows "stale" but WAL is fine.** The pg sentinel's freshness comes from
  `pg-wal-freshness.sh` (last archived WAL), not the base backup. If the leg ages, check that the
  `doktok-pg-wal-freshness.timer` is active (`systemctl list-timers 'doktok-*'`) and that
  `archive_timeout=60` is set on the db, so an idle DB still ships a segment each minute.
- **Never run a backup between a disaster and the recovery.** Post-disaster backups snapshot the
  wreckage and prune good history. The anomaly guard (#747) refuses to back up a database whose
  document count collapsed below half of the previous sentinel's baseline
  (`DOKTOK_BACKUP_FORCE=1` for intentional clean slates).
- **"Latest" is not always what you want.** A plain restore replays archived WAL to the end -
  including the destructive statement itself. For logical disasters (DROP/DELETE) always restore
  with PITR to just before the incident.
- **After wiping a bind-mounted backups dir, restart the containers.** `rm -rf` of a mount point
  leaves a stale deleted inode inside running containers; pgbackrest crashes (exit 139) until the
  restart. `backup.sh` bootstraps the stanza afterwards, but the mount must be live first.
- **restic reads on Docker Desktop virtiofs fail with EIO when O_NOATIME is set via fcntl**
  (docker/for-mac#6812). In dev the backup-runner stages the files tree through a container-local
  volume (`DOKTOK_FILES_STAGE_SRC`) so restic never reads the bind mount directly; prod (Linux) is
  unaffected.
- **Time-based container WORM conflicts with restic prune.** Prune deletes pack/index/lock files,
  which an immutability policy forbids for its whole window (the 2026-08-18 incident left 4.65 GB
  undeletable for 30 days). #827 therefore dropped container WORM: ransomware resistance is 30-day
  blob soft-delete + the two-SAS split (the hourly sync SAS has no delete permission; the
  delete-capable prune SAS stays host-only). Soft-delete is not WORM - a prune-credential
  compromise can destroy history within the soft-delete window.
- **Azure tier minimums bill early deletes.** Cool=30d, Cold=90d, Archive=180d minimum retention:
  a blob deleted or moved earlier is charged the remainder. The offsite restic repos therefore
  stay in Hot (prune deletes/rewrites packs every run), and only the legacy pre-#827 tarballs
  ride the Cool/Cold/Archive lifecycle ladder on their way out.

## Secrets

`DOKTOK_RESTIC_PASSWORD` and `DOKTOK_PGBACKREST_CIPHER_PASS` encrypt the repos - **store them off the
box** (a repo is useless without its key, and an SSD failure would take both). Azure credentials
(`DOKTOK_AZURE_SAS` sync, `DOKTOK_AZURE_SAS_PRUNE` prune) are write secrets; the prune SAS is
delete-capable and stays host-only (never read by the app). Names only in env examples; see the
security runbook.
