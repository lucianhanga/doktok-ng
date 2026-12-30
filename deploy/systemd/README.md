# Backup scheduling via systemd timers

Host timers run the backup scripts on a schedule with resource caps and `OnFailure` hooks. All
units run as **root** (`User=` unset), `WorkingDirectory=/opt/doktok`, and load
`EnvironmentFile=/etc/doktok/backup.env`. Full architecture, Azure lifecycle JSON, restore and
cutover runbook: [`docs/operations/backup-and-recovery.md`](../../docs/operations/backup-and-recovery.md).

## Active timers (installed by `deploy/install-systemd.sh`)

| Timer | `OnCalendar` | `ExecStart` | Purpose |
|---|---|---|---|
| `doktok-local-backup.timer` | `*-*-* 00,04,08,12,16,20:10:00` (`Persistent=true`) | `/opt/doktok/deploy/backup-local.sh` | Local 4-hourly restic: `pg_dump` → `/backups/pg-restic`, `docs.active` (no thumbnails) → `/backups/files` |
| `doktok-azure-backup.timer` | `*-*-* 03:30:00` (`Persistent=true`) | `/opt/doktok/deploy/azure-daily-backup.sh` | Daily AzCopy sync to `objects/` + streamed AES-256-CBC/zstd DB archive to `db/` |
| `doktok-backup-pg-logical.timer` (retained) | weekly Sun 04:30 | `deploy/backup-pg-logical.sh` | Weekly portable logical dump safety net (`0600`, `UMask=0077`) |
| `doktok-restore-drill.timer` (legacy drill script) | weekly Sun 03:00 | `deploy/restore-drill.sh` | Legacy drill (see note below) |

`doktok-restore-drill.timer` and `doktok-restore-drill-ondemand.path` still run the legacy
`deploy/restore-drill.sh` (pgBackRest/files staging drill). For cutover and DRP verification of the
**new** local + Azure backups use `deploy/verify-backup-restore.sh` (isolated scratch container +
scratch files dir, always cleans up). Check whether the legacy drill fits your post-cutover policy
before relying on its sentinel.

`doktok-azure-backup.service` uses
`TimeoutStartSec=7200` because the initial ~11 GB AzCopy seed upload can take 20–60 min.
`doktok-local-backup.service` uses `MemoryMax=1G`, `TimeoutStartSec=3600`, `Nice=10`.

`deploy/install-systemd.sh` (run as root, requires `/etc/doktok/backup.env`):
1. Disables (`disable --now`) legacy timers `doktok-azure-sync.timer`, `doktok-backup-diff.timer`,
   `doktok-backup-full.timer`, `doktok-pg-wal-freshness.timer`, `doktok-check-backup.timer` and stops
   their active oneshot `.service`s so an old run cannot overlap cutover.
2. Installs new `doktok-local-backup.{service,timer}` and `doktok-azure-backup.{service,timer}`
   (plus retained logical/drill/portable-restore units), runs `systemctl daemon-reload`, and enables
   `--now` the new timers.
3. Provisions `<DOKTOK_BACKUP_DIR>/status/requests` for backend uid `10001` (`ensure_status_requests_dir`).

Old unit files (`doktok-azure-sync.*`, `doktok-backup-diff.*`, `doktok-backup-full.*`,
`doktok-pg-wal-freshness.*`, `doktok-check-backup.*`) remain in `deploy/systemd/` marked deprecated
here — they are intentionally not enabled by `install-systemd.sh`. Manual retirement if not using
`install-systemd.sh`:

```bash
sudo systemctl disable --now doktok-azure-sync.timer doktok-backup-diff.timer doktok-backup-full.timer \
    doktok-pg-wal-freshness.timer doktok-check-backup.timer
sudo systemctl stop doktok-azure-sync.service doktok-backup-diff.service doktok-backup-full.service || true
sudo systemctl daemon-reload
sudo systemctl list-timers 'doktok-*'
```

## `/etc/doktok/backup.env` (root:root `0600`)

```dotenv
DOKTOK_RESTIC_PASSWORD=...            # local restic repos (pg-restic + files)
DOKTOK_AZURE_ACCOUNT=doktokng
DOKTOK_AZURE_CONTAINER=doktok-backups
DOKTOK_AZURE_SAS=...                  # rcwl sync SAS — NO Delete needed by any new script
DOKTOK_ARCHIVE_KEY=...                # AES-256-CBC + zstd daily DB archive passphrase
# Optional:
# DOKTOK_BACKUP_DIR=/opt/doktok/backups
# DOKTOK_COMPOSE_ENV_FILE=/opt/doktok/.env
# AZCOPY_BIN=/opt/doktok/bin/azcopy    # default; must be executable
```

Notes:
- `DOKTOK_AZURE_SAS_PRUNE` is **not** needed or read by `backup-local.sh` or `azure-daily-backup.sh`.
  Azure cleanup is 100% server-side Lifecycle Management (versions cannot be deleted by either SAS
  `d` alone — `x` version-delete is absent). Never delete by `versionid` from scripts.
- Both scripts acquire the **shared** `acquire_backup_lock` flock (`DOKTOK_BACKUP_LOCK_FILE`, default
  `/run/doktok-backup.lock` with fallback to `$STATUS_DIR/.backup.lock`), so overlapping timer/manual
  invocations exit 0 cleanly without touching status sentinels.
- `pg-wal-freshness.sh` is kept on disk for legacy dev boxes only — on prod it is disabled at cutover
  because it overwrites `pg.json` from `pgbackrest info` with a 3 h base-age assumption.
- Keep offline copies of `DOKTOK_RESTIC_PASSWORD` and `DOKTOK_ARCHIVE_KEY`.

## Manual runs / logs

`EnvironmentFile=` only applies under systemd. For manual runs under `sudo`, load `backup.env` into the environment first (values are never echoed):

```bash
cd /opt/doktok
sudo bash -c 'set -a; source /etc/doktok/backup.env; set +a; exec /opt/doktok/deploy/backup-local.sh'
sudo bash -c 'set -a; source /etc/doktok/backup.env; set +a; exec /opt/doktok/deploy/azure-daily-backup.sh'
sudo bash -c 'set -a; source /etc/doktok/backup.env; set +a; exec /opt/doktok/deploy/verify-backup-restore.sh --with-files'
journalctl -u doktok-local-backup.service -n 100 --no-pager
journalctl -u doktok-azure-backup.service -n 100 --no-pager
systemctl list-timers 'doktok-*'
```

Prerequisites on prod host: `python3` (stdlib; SAS read from env, never argv), `zstd`, `openssl`
(OpenSSL 3, supports `-pass env:VAR`), `curl`, `docker compose` with service `db` (pg_dump) and
`backup-runner` (restic + `/data/files:ro` + `/backups` mounts) and `backend` (`/data/files` mount).
Host does **not** need `restic` or `az` installed. Official `azcopy` Linux binary is placed at
`/opt/doktok/bin/azcopy` by the operator (`AZCOPY_BIN` overrides).

## Restore drill (scheduled + on-demand)

`doktok-restore-drill.timer` runs the drill weekly (`OnCalendar=Sun 03:00`, `Persistent`,
`RandomizedDelaySec=1800`, `Nice=15`/`IOSchedulingClass=idle`/`MemoryMax=1G`). The drill restores the
latest files snapshot into a throwaway dir, runs the self-contained Postgres PITR proof (asserting a
core table has > 0 rows in the restored throwaway instance), measures RPO/RTO, and records an
evidence string into BOTH the `drill` sentinel (latest-state, read by the DRP panel) and the
append-only history (`drill_pass`/`drill_fail`). It touches NO production data.

### On-demand drill (request file)

The backend exposes `POST /api/v1/settings/drp/drill`. The backend NEVER runs the drill - it only
drops a fixed, argument-free request file:

```
<DOKTOK_BACKUP_DIR>/status/requests/drill.request
```

`doktok-restore-drill-ondemand.path` watches that file (`PathExists=`). systemd `.path` units cannot
interpolate `EnvironmentFile`, so the shipped unit HARDCODES the documented default
`/var/lib/doktok/backups/status/requests/drill.request`; if you set a non-default `DOKTOK_BACKUP_DIR`
in `/etc/doktok/backup.env`, edit `PathExists=` to match. When the file appears, the matching oneshot
`doktok-restore-drill-ondemand.service` (a) DELETES the request file first (`ExecStartPre=rm -f`) so a
failed drill can't loop, then (b) runs the drill under `flock -n /run/doktok-restore-drill.lock`
(root-side single-flight, so an on-demand run and the weekly timer can never overlap). The service
also carries `StartLimitIntervalSec=600`/`StartLimitBurst=1` - at most one on-demand drill per 10 min
on the box, backing up the backend's own 10-min rate-limit (the backend rejects with 429 if a request
is already pending or the last drill ran within the cooldown).

## Portable restore (on-demand, DESTRUCTIVE)

The portable RESTORE (M12 portable restore, Phase 2) is the most dangerous operation in the app. The
NON-destructive preview/validate runs in the backend (it decrypts + safe-extracts + checksum/HMAC/
version-validates the upload into `<DOKTOK_BACKUP_EXPORT_DIR>/restores/<staged_id>/`). The DESTRUCTIVE
apply runs OUT OF BAND as root, exactly like the on-demand drill, so the live backend never runs
`pg_restore --clean` on the DB it is connected to.

`POST /api/v1/settings/backup/restore/{staged_id}/apply` (requires `confirm:true` and a staged_id that
passed preview) drops a fixed request file carrying ONLY the staged_id + restore_id (NO passphrase -
the archive was already decrypted into staging at preview time):

```
<DOKTOK_BACKUP_DIR>/status/requests/restore.request
```

`doktok-restore-import-ondemand.path` watches that file (`PathExists=`, HARDCODED default
`/var/lib/doktok/backups/status/requests/restore.request` - edit it if `DOKTOK_BACKUP_DIR` differs).
The oneshot `doktok-restore-import-ondemand.service` (a) reads the staged_id out of the request file,
(b) DELETES the request file first so a failed restore can't loop, then (c) runs
`deploy/restore-import.sh <staged_id>` under `flock -n /run/doktok-restore-import.lock`
(`StartLimitIntervalSec=3600`/`StartLimitBurst=1` - at most one restore per hour, belt-and-braces for
the backend's own single-flight). The importer:

0. copies staging (including `.validated` from the `doktok-exports` named volume in compose mode) into a
   private root-only 0700 work dir, acquires `flock` + stops backup/WAL timers for the duration;
1. takes a MANDATORY pre-restore safety snapshot (`backup.sh full`) - aborts if it fails;
2. quiesces (sets `<DOKTOK_BACKUP_DIR>/status/maintenance.flag`, which the backend reads to park all
   mutating requests with 503; quiesces+stops the worker; terminates other DB sessions);
3. **re-verifies `.validated` marker, manifest HMAC (via `DOKTOK_SECRETS_KEY`) and every member SHA-256**
   on the private copy immediately before apply (TOCTOU guard), takes a local `pg_dump` rollback dump,
   then imports the DB (`pg_restore --clean --if-exists`, ensure pgvector, `migrate` forward, `ANALYZE`);
4. swaps `files_root` with the staged `files/` (atomic rename on host; safe content swap in the named
   volume in compose; prior tree kept in `.old` for rollback);
5. restarts the worker and timers, lifts maintenance, cleans staging, writes `status/restore.json`
   state=done + a `restore` history event.

On ANY failure the ERR trap rolls back the DB from the local same-mode logical dump **into running
Postgres** (never a physical `restore-pg.sh` pgBackRest restore into a live data dir) and restores the
prior files tree, restarts worker + timers in deterministic order, and LEAVES `maintenance.flag` ON for a
human (the system never comes back half-restored or left with services stopped). The backend polls progress via
`GET /api/v1/settings/backup/restore/status`, which reads `status/restore.json` (OUTSIDE Postgres,
because the DB is being rewritten mid-restore).
