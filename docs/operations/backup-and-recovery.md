# Backup & recovery (local-first, Azure offsite)

The running, low-RPO backup design for the hybrid deployment (M12). **Local-first:** every backup is
staged into a local repository folder first, then a thin step ships it offsite to Azure Blob - so the
whole engine works and is testable with no cloud account. See also
[backup-restore-consistency.md](backup-restore-consistency.md) (the app-level guarantees) and the
M12 epic (#366).

> **Visual guide:** open the [interactive animated backup & DRP guide](backup-architecture.html)
> offline in a browser — self-contained HTML/SVG/JS with packet flow animations, a restic dedup
> simulator, key-unlock demo, and a step-by-step disaster restore walkthrough. Key points are
> summarized below in [Encryption, restic and off-box secrets](#encryption-restic-and-off-box-secrets-drp-essentials).

## Targets

| Data | RPO | Mechanism |
|---|---|---|
| Postgres | ~1 min | pgBackRest: continuous WAL archiving + base/diff backups (PITR) |
| files_root | ~15 min | restic dedup snapshots (encrypted) |
| Offsite (both) | ~1 h | `azure-sync.sh` incremental restic sync to Azure Blob (two repos, chunk dedup; ADR-0026) |

RTO ~2-4 h to a working stack (restore is bandwidth-bound from Azure; the offsite restic repos
stay online in Hot - only the legacy pre-#827 tarballs ride a tiering lifecycle, and nothing a
restore needs is in Archive).

## Architecture at a glance

```
ingest/worker ──> live system (db + files_root)
        │  every 15 min (*/15 dev cron / host-mode files timer); hourly compose diff timer + weekly full
        ▼
local repo (./backups): restic files repo (AES-256) + pgBackRest repo (aes-256-cbc, WAL ~60s)
        │  anomaly guard refuses to back up a destroyed DB (#747)
        │  sentinels + append-only history feed the DRP panel; WAL freshness stamped every minute
        ▼  hourly
Azure Blob: two restic repos, azure:<container>:/files + :/pg (chunk-deduped; ADR-0026)
        │   retention = restic forget/prune (7d/4w/12m/1y) over shared chunks
        │   30d blob soft-delete + two-SAS split (sync SAS rwcl no-delete; prune SAS host-only);
        │   audit enforces a minimum offsite snapshot count
        ▼
restore paths: restore.sh (local, PITR) | azure-fetch.sh -> restore.sh (offsite)
             | rebuild-registry (files ahead of DB) | portable export/import (no containers)
drills: no-risk verified drill (prod+dev, weekly + on-demand) + destructive dev loop (#755)
```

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
and the Settings -> DRP panel.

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
- The **portable backup** (Settings -> DRP -> Create/Download) and `make drp-selftest` work in any dev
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
  `/metrics` gauges and the Settings -> DRP panel; `.github/workflows/backup-watchdog.yml` is an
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

## Settings -> DRP panel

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

The Settings -> DRP tab has a **"Run drill now"** button that calls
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
# start the dev stack + backend/worker as usual, open Settings -> DRP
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
