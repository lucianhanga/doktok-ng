#!/usr/bin/env bash
#
# Per-minute Postgres WAL recovery-point stamp for the DRP (M12 #377), hardened for #1140 M3.
#
# WAL archiving gives a ~60s RPO, but base backups run on their own cadence (hourly diff / weekly
# full). A fresh WAL stamp must NEVER mask a failed or overdue pg base backup:
#   - WAL health (`wal_ok`, `wal_lag_s`, `last_run_at` = last archived WAL time) is computed from
#     pg_stat_archiver as before;
#   - base-backup health is computed SEPARATELY from the last successful base backup timestamp
#     (pgBackRest `info --output=json` ground truth + `base_backup_at` in the prior sentinel), its
#     last failure time (`base_backup_error_at` / `base_backup_ok` from backup-pg.sh / backup.sh),
#     and pgBackRest stanza `status.code` errors from `info --output=json`;
#   - `pg.json` records BOTH: `ok` is true ONLY when BOTH WAL and base backup are healthy. Also
#     writes a separate `pg_base.json` sentinel so consumers can read base recency independently.
#
# Mode-aware like backup.sh: compose -> `docker compose exec db`; host -> local psql/pgbackrest.
# Best-effort on unreachable Postgres: leaves the existing sentinel untouched so it ages on its own.
#
# Env: DOKTOK_DEPLOY_MODE (host|compose), DOKTOK_BACKUP_DIR, DOKTOK_DATABASE_URL (host mode),
#      DOKTOK_PG_BASE_MAX_AGE_S (max base backup age in s, default 10800 = 3h for hourly diffs).
set -euo pipefail
cd "$(dirname "$0")/.."
source deploy/lib.sh

mode="${DOKTOK_DEPLOY_MODE:-host}"
BASE_MAX_AGE_S="${DOKTOK_PG_BASE_MAX_AGE_S:-10800}"

COMPOSE_FILES="${DOKTOK_COMPOSE_FILES:-docker-compose.prod.yml}"
COMPOSE_ENV_FILE="${DOKTOK_COMPOSE_ENV_FILE:-.env.production}"
compose=(docker compose)
for f in ${COMPOSE_FILES//,/ }; do
    compose+=(-f "$f")
done
compose+=(--env-file "$COMPOSE_ENV_FILE")

sql="SELECT COALESCE(EXTRACT(EPOCH FROM last_archived_time)::bigint, 0)
  || '|' || COALESCE(EXTRACT(EPOCH FROM (now() - last_archived_time))::bigint, -1)
  || '|' || COALESCE(failed_count, 0)
  || '|' || COALESCE(EXTRACT(EPOCH FROM (now() - last_failed_time))::bigint, 999999)
  FROM pg_stat_archiver;"

if [ "$mode" = "compose" ]; then
    row="$("${compose[@]}" exec -T db psql -U doktok -d doktok -tAc "$sql" 2>/dev/null | tr -d '[:space:]' || true)"
else
    row="$(_pg_run psql -tAc "$sql" 2>/dev/null | tr -d '[:space:]' || true)"
fi

if [ -z "$row" ]; then
    warn "pg WAL-freshness: Postgres unreachable; leaving the pg sentinel untouched"
    exit 0
fi

arch_epoch="${row%%|*}"
rest="${row#*|}"
lag="${rest%%|*}"
rest="${rest#*|}"
failed_count="${rest%%|*}"
failed_age="${rest##*|}"

if [ "${lag}" = "-1" ] || [ "${arch_epoch}" = "0" ]; then
    warn "pg WAL-freshness: no WAL archived yet (run a pg base backup first); skipping"
    exit 0
fi

ts="$(date -u -d "@${arch_epoch}" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null \
    || date -u -r "${arch_epoch}" +%Y-%m-%dT%H:%M:%SZ)"

# pgBackRest ground-truth: last base backup stop epoch + stanza status errors (backup/info errors).
info_json=""
if [ "$mode" = "compose" ]; then
    info_json="$("${compose[@]}" exec -u postgres -T db pgbackrest --stanza=doktok info --output=json 2>/dev/null || true)"
elif command -v pgbackrest >/dev/null 2>&1 && [ -f "${BACKUP_DIR}/pgbackrest.conf" ]; then
    info_json="$(pgbackrest --config="${BACKUP_DIR}/pgbackrest.conf" --stanza=doktok info --output=json 2>/dev/null || true)"
fi

WAL_HELPER="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/update_pg_status.py"
PG_UPDATE_MODE=wal PG_SENTINEL="${STATUS_DIR}/pg.json" \
PG_BASE_SENTINEL="${STATUS_DIR}/pg_base.json" \
PG_TS="$ts" PG_LAG="$lag" PG_FAILED_COUNT="$failed_count" PG_FAILED_AGE="$failed_age" \
PG_BASE_MAX_AGE="$BASE_MAX_AGE_S" PG_INFO_JSON="$info_json" \
python3 "$WAL_HELPER" "${STATUS_DIR}/pg.json"

ok "pg WAL recovery point stamped: ${ts} (lag ${lag}s; base health checked separately)"
