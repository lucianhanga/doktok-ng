#!/usr/bin/env bash
#
# Postgres backup into the local pgBackRest repository (M12 #347/DB-A1 local half). pgBackRest gives
# incremental/differential/full base backups + continuous WAL archiving + one-command PITR; the repo
# is staged in a local folder ($DOKTOK_BACKUP_DIR/pg) and shipped offsite later by azure-sync.sh.
#
# The folder-based WAL+base+PITR mechanism this wraps is proven in deploy/test-pitr.sh.
# pgBackRest does an ONLINE backup, so it needs the Postgres server running with its archive_command
# set to `pgbackrest --stanza=doktok archive-push %p` (wired into the db container on the box, DB-A1).
#
# Env: DOKTOK_PGDATA (the data dir pgBackRest reads), DOKTOK_PGBACKREST_CIPHER_PASS (repo encryption,
#      store OFF the box), DOKTOK_BACKUP_DIR (default ./backups). Arg 1: full|diff|incr (default incr).
set -euo pipefail
cd "$(dirname "$0")/.."
source deploy/lib.sh

# Shared backup lock (#1229): skip cleanly (exit 0) on overlap; nested scripts inherit marker.
if ! acquire_backup_lock; then
    exit 0
fi

require pgbackrest
: "${DOKTOK_PGDATA:?set DOKTOK_PGDATA (the Postgres data directory pgBackRest can read)}"
: "${DOKTOK_PGBACKREST_CIPHER_PASS:?set DOKTOK_PGBACKREST_CIPHER_PASS (and store it off the box)}"
trap 'update_pg_base_status false "pgbackrest base backup failed"; log_event pg failure false "backup failed"; err "postgres backup FAILED"; exit 1' ERR

pg_t0="$(date +%s%3N 2>/dev/null || echo 0)"
# The log/lock dirs are NOT created by stanza-create; without them every pgbackrest run warns
# "unable to open log file" and logs nowhere.
mkdir -p "$PG_DIR" "$PG_DIR/log" "$PG_DIR/lock"
conf="${BACKUP_DIR}/pgbackrest.conf"
cat >"$conf" <<CONF
[global]
repo1-path=$(cd "$PG_DIR" && pwd)
# Time-based retention (#747): count-based retention lets N post-disaster runs expire the last good
# full; 7 days of fulls + WAL survive regardless of how many backups run after an incident.
repo1-retention-full-type=${DOKTOK_PG_RETENTION_TYPE:-time}
repo1-retention-full=${DOKTOK_PG_RETENTION_FULL:-7}
repo1-cipher-type=aes-256-cbc
repo1-cipher-pass=${DOKTOK_PGBACKREST_CIPHER_PASS}
compress-type=lz4
process-max=${DOKTOK_PG_PROCESS_MAX:-2}
start-fast=y

[doktok]
pg1-path=${DOKTOK_PGDATA}
CONF
chmod 600 "$conf"

type="${1:-incr}"
log_event pg start true "pgbackrest ${type}"
pgbackrest --config="$conf" --stanza=doktok stanza-create 2>/dev/null || true
pgbackrest --config="$conf" --stanza=doktok check
pgbackrest --config="$conf" --stanza=doktok backup --type="$type"
# Capture pg metrics (db size, backup label) for the DRP (M12 #380); best-effort.
pg_extra="$(pgbackrest --config="$conf" --stanza=doktok info --output=json 2>/dev/null | pg_backup_extra || true)"
# Record the live document count as the anomaly guard's next baseline (#747); best-effort.
if command -v psql >/dev/null 2>&1; then
    cur_docs="$(_pg_run psql -tAc 'select count(*) from documents' 2>/dev/null \
        | tr -d '[:space:]' || true)"
    case "$cur_docs" in
        ''|*[!0-9]*) ;;
        *) pg_extra="${pg_extra:+${pg_extra},}\"doc_count\":${cur_docs}" ;;
    esac
fi
update_pg_base_status true "pgbackrest ${type}" "$pg_extra"
pg_dur=0
[ "${pg_t0:-0}" -gt 0 ] && pg_dur="$(( $(date +%s%3N 2>/dev/null || echo 0) - pg_t0 ))"
log_event pg success true "pgbackrest ${type}" "${pg_extra:+${pg_extra},}\"duration_ms\":${pg_dur}"
# pgBackRest applies repo1-retention-full as part of the backup; record it as a prune event.
log_event prune prune true "pgbackrest retention (${DOKTOK_PG_RETENTION_TYPE:-time}=${DOKTOK_PG_RETENTION_FULL:-7})"
ok "pgBackRest ${type} backup complete -> ${PG_DIR}"
pgbackrest --config="$conf" --stanza=doktok info
