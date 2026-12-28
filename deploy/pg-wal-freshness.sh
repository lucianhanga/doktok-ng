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

PG_SENTINEL="${STATUS_DIR}/pg.json" \
PG_BASE_SENTINEL="${STATUS_DIR}/pg_base.json" \
PG_TS="$ts" PG_LAG="$lag" PG_FAILED_COUNT="$failed_count" PG_FAILED_AGE="$failed_age" \
PG_BASE_MAX_AGE="$BASE_MAX_AGE_S" PG_INFO_JSON="$info_json" \
python3 - <<'EOF'
import datetime, json, os, time

path = os.environ["PG_SENTINEL"]
try:
    with open(path, encoding="utf-8") as fh:
        prev = json.load(fh)
    if not isinstance(prev, dict):
        prev = {}
except Exception:
    prev = {}

now_s = int(time.time())
lag = int(os.environ["PG_LAG"])
failed_count = int(os.environ["PG_FAILED_COUNT"])
failed_age = int(os.environ["PG_FAILED_AGE"])
wal_ok = not (failed_count > 0 and failed_age < lag)

base_at = prev.get("base_backup_at") if isinstance(prev.get("base_backup_at"), str) else ""
base_error_at = prev.get("base_backup_error_at") if isinstance(prev.get("base_backup_error_at"), str) else ""
prev_base_ok = prev.get("base_backup_ok", True)
base_ok = prev_base_ok if isinstance(prev_base_ok, bool) else True
base_note = "base backup recorded"

def iso_from_epoch(ep):
    return datetime.datetime.fromtimestamp(int(ep), datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

def epoch_from_iso(val):
    try:
        return int(datetime.datetime.fromisoformat(val.replace("Z", "+00:00")).timestamp())
    except Exception:
        return 0

raw_info = os.environ.get("PG_INFO_JSON") or ""
if raw_info.strip():
    try:
        stanzas = json.loads(raw_info)
        stanza = stanzas[0] if isinstance(stanzas, list) and stanzas else {}
        status = stanza.get("status") or {}
        code = status.get("code", 0)
        backups = stanza.get("backup") or []
        if backups:
            ts_stop = ((backups[-1].get("timestamp") or {}).get("stop"))
            if ts_stop is not None:
                base_at = iso_from_epoch(ts_stop)
        if code not in (0, None):
            base_ok = False
            base_note = f"pgBackRest stanza status error: {status.get('message', code)}"
        elif not backups:
            base_ok = False
            base_note = "pgBackRest reports no base backup"
    except Exception:
        pass

if base_error_at and epoch_from_iso(base_error_at) > epoch_from_iso(base_at):
    base_ok = False
    base_note = "last pg base backup attempt failed"

base_age = now_s - epoch_from_iso(base_at) if base_at else None
max_base_age = int(os.environ["PG_BASE_MAX_AGE"])
if base_at and base_age is not None and base_age > max_base_age:
    base_ok = False
    base_note = f"base backup stale ({base_age}s > {max_base_age}s)"
elif not base_at:
    base_ok = False
    base_note = "no successful base backup timestamp recorded"

prev_size = prev.get("size") if isinstance(prev.get("size"), str) else ""
prev_id = prev.get("backup_id") if isinstance(prev.get("backup_id"), str) else ""
detail = f"WAL archiving (base: {prev_id or 'unknown'}, base_ok={str(base_ok).lower()})"
if not base_ok:
    detail = f"{detail} - {base_note}"

out = dict(prev)
out.update({
    "leg": "pg",
    "ok": wal_ok and base_ok,
    "wal_ok": wal_ok,
    "last_run_at": os.environ["PG_TS"],
    "wal_lag_s": lag,
    "detail": detail,
    "size": prev_size,
    "backup_id": prev_id,
    "base_backup_at": base_at,
    "base_backup_ok": base_ok,
    "base_backup_age_s": base_age,
    "base_backup_error_at": base_error_at,
})
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    fh.write(json.dumps(out) + "\n")
os.chmod(tmp, 0o644)
os.replace(tmp, path)

base_sentinel = {
    "leg": "pg_base",
    "ok": base_ok,
    "last_run_at": base_at,
    "base_backup_age_s": base_age,
    "detail": base_note,
}
bpath = os.environ["PG_BASE_SENTINEL"]
btmp = bpath + ".tmp"
with open(btmp, "w", encoding="utf-8") as fh:
    fh.write(json.dumps(base_sentinel) + "\n")
os.chmod(btmp, 0o644)
os.replace(btmp, bpath)
EOF

ok "pg WAL recovery point stamped: ${ts} (lag ${lag}s; base health checked separately)"
