#!/usr/bin/env bash
#
# Point-in-time live recovery from an ACTIVE local restic snapshot or an Azure daily backup
# point (#1346). Runs as root from doktok-recovery-ondemand.service AFTER
# validate_recovery_request.py consumed and validated status/requests/recovery.request.
#
# Usage: deploy/recover-point.sh /run/doktok-recovery-current.json
#
# Architecture mirrors deploy/restore-import.sh:
#   0. Precheck (point/manifest exists, secrets + azcopy present, restic repos reachable).
#      Shared backup flock fd 8 + private recovery lock fd 7 held for the entire run.
#   1. Mandatory pre-restore safety snapshot via deploy/backup-local.sh (active local restic),
#      never retired backup.sh full.
#   2. Quiesce: maintenance.flag ON (backend stays UP serving GET status; non-GET -> 503), stop
#      worker, stop backup timers (remember which were active to restart ONLY those), terminate
#      other DB sessions. Timers restarted only if previously active.
#   3. Database restore (scope database/both): stage verified PGDMP dump (0600, host WORK_DIR),
#      same-mode rollback pg_dump, search_path-safe SQL-stream restore (--clean), migrate forward, ANALYZE.
#   4. Files restore (scope files/both): stage verified non-empty tree, atomic .old.<tag> content
#      swap inside the doktok-files named volume (/data/files).
#   5. Verify + finish: document count sanity + backend /health retry, worker + quiesce off +
#      prior-active timers, lift maintenance, remove .old.<tag> ONLY on verified success.
#   Rollback on failure after destruction: same-mode DB dump + prior .old files; restart worker &
#      prior-active timers and clear maintenance ONLY when rollback succeeds; otherwise leave
#      worker STOPPED, timers STOPPED and maintenance ON for manual intervention (#1228).
set -Eeuo pipefail
set +x 2>/dev/null || true
cd "$(dirname "$0")/.."
DEPLOY_DIR="$(pwd)/deploy"
source deploy/lib.sh

REQ_JSON="${1:?usage: recover-point.sh <validated_json_path>}"
if [ ! -f "$REQ_JSON" ] || [ ! -r "$REQ_JSON" ]; then
    err "validated recovery json missing or unreadable"
    exit 2
fi

mode="${DOKTOK_DEPLOY_MODE:-compose}"
COMPOSE_FILES="${DOKTOK_COMPOSE_FILES:-docker-compose.prod.yml}"
if [ -n "${DOKTOK_COMPOSE_ENV_FILE:-}" ]; then
    COMPOSE_ENV_FILE="$DOKTOK_COMPOSE_ENV_FILE"
elif [ -f .env ]; then
    COMPOSE_ENV_FILE=".env"
else
    COMPOSE_ENV_FILE=".env.production"
fi
compose=(docker compose)
for f in ${COMPOSE_FILES//,/ }; do
    compose+=(-f "$f")
done
compose+=(--env-file "$COMPOSE_ENV_FILE")

PG_REPO_C="${DOKTOK_PG_RESTIC_REPO:-/backups/pg-restic}"
FILES_REPO_C="${DOKTOK_FILES_RESTIC_REPO:-/backups/files}"
PG_DB="${DOKTOK_RECOVER_PG_DB:-doktok}"
PG_USER="${DOKTOK_RECOVER_PG_USER:-doktok}"
LOCK_TIMERS=(
    doktok-local-backup.timer
    doktok-azure-backup.timer
    doktok-backup-diff.timer
    doktok-backup-full.timer
    doktok-pg-wal-freshness.timer
)
LOCK_SERVICES=(
    doktok-local-backup.service
    doktok-azure-backup.service
    doktok-backup-diff.service
    doktok-backup-full.service
    doktok-backup-pg-logical.service
    doktok-pg-wal-freshness.service
)

mkdir -p "$STATUS_DIR"
STATUS_DIR="$(cd "$STATUS_DIR" && pwd)"
MAINT_FLAG="${STATUS_DIR}/maintenance.flag"
STARTED_AT="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

# Re-parse + re-validate JSON via python (never execute JSON as shell code); extract individually.
if ! REQ_FIELDS="$(python3 - "$DEPLOY_DIR" "$REQ_JSON" <<'PY'
import importlib.util, json, sys
from pathlib import Path

deploy = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("validate_recovery_request", deploy / "validate_recovery_request.py")
mod = importlib.util.module_from_spec(spec)
sys.modules["validate_recovery_request"] = mod
spec.loader.exec_module(mod)
try:
    raw = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
except Exception:
    sys.exit(1)
clean, err = mod.validate_payload(raw)
if clean is None:
    print(err, file=sys.stderr)
    sys.exit(1)
for key in ("request_id", "source", "point_id", "scope"):
    print(clean[key])
print("true")
print(clean.get("files_snapshot_id", ""))
print("END")
PY
)"; then
    err "validated recovery json failed defense-in-depth validation"
    exit 2
fi

request_id="$(sed -n '1p' <<<"$REQ_FIELDS")"
source_kind="$(sed -n '2p' <<<"$REQ_FIELDS")"
point_id="$(sed -n '3p' <<<"$REQ_FIELDS")"
scope="$(sed -n '4p' <<<"$REQ_FIELDS")"
confirm_val="$(sed -n '5p' <<<"$REQ_FIELDS")"
explicit_files_snap="$(sed -n '6p' <<<"$REQ_FIELDS")"
end_sentinel="$(sed -n '7p' <<<"$REQ_FIELDS")"

[[ "$request_id" =~ ^[0-9a-f]{32}$ ]] || { err "bad request_id"; exit 2; }
[[ "$source_kind" = "local" || "$source_kind" = "azure" ]] || { err "bad source"; exit 2; }
if [ "$source_kind" = "local" ]; then
    [[ "$point_id" =~ ^[0-9a-f]{8,64}$ ]] || { err "bad local point_id"; exit 2; }
else
    [[ "$point_id" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{6}Z$ ]] || { err "bad azure point_id"; exit 2; }
fi
[[ "$scope" = "database" || "$scope" = "files" || "$scope" = "both" ]] || { err "bad scope"; exit 2; }
[ "$confirm_val" = "true" ] && [ "$end_sentinel" = "END" ] || { err "unconfirmed request"; exit 2; }
[ -z "$explicit_files_snap" ] || [[ "$explicit_files_snap" =~ ^[0-9a-f]{8,64}$ ]] || { err "bad files_snapshot_id"; exit 2; }

export DOKTOK_RESTIC_PASSWORD="${DOKTOK_RESTIC_PASSWORD:-}"
if [ -n "$DOKTOK_RESTIC_PASSWORD" ]; then
    export RESTIC_PASSWORD="$DOKTOK_RESTIC_PASSWORD"
fi

WORK_DIR=""
maintenance_set=0
worker_stopped=0
timers_stopped=0
db_touched=0
files_swapped=0
status_applying_started=0
final_status_written=0
failing=0
files_tag=""
TIMERS_WERE_ACTIVE=()
RESOLVED_FILES_SNAP=""
AZCOPY_BIN_RESOLVED=""

STEP_KEYS=(snapshot quiesce)
if [ "$scope" != "files" ]; then STEP_KEYS+=(db); fi
if [ "$scope" != "database" ]; then STEP_KEYS+=(files); fi
STEP_KEYS+=(verify finish)
STEP_STATES=()
for _ in "${STEP_KEYS[@]}"; do STEP_STATES+=("pending"); done
CURRENT_STEP="precheck"

mark_step() {
    local k="$1" st="$2" i
    for i in "${!STEP_KEYS[@]}"; do
        if [ "${STEP_KEYS[$i]}" = "$k" ]; then
            STEP_STATES[$i]="$st"
            return 0
        fi
    done
    return 0
}

write_point_status() {
    local st="$1" step="$2" detail="$3" prog="${4:-}" i
    local args=(
        --status-dir "$STATUS_DIR"
        --state "$st"
        --step "$step"
        --detail "$detail"
        --restore-id "$request_id"
        --kind point
        --started-at "$STARTED_AT"
    )
    [ -n "$prog" ] && args+=(--progress "$prog")
    for i in "${!STEP_KEYS[@]}"; do
        args+=(--step-state "${STEP_KEYS[$i]}:${STEP_STATES[$i]}")
    done
    python3 "$DEPLOY_DIR/restore_status_io.py" "${args[@]}" >/dev/null
}

_start_worker_and_quiesce_off() {
    [ "$worker_stopped" = 1 ] || return 0
    "${compose[@]}" up -d --no-deps worker >/dev/null 2>&1 || "${compose[@]}" start worker >/dev/null 2>&1 || true
    "${compose[@]}" exec -T worker doktok-worker quiesce --off >/dev/null 2>&1 || true
    worker_stopped=0
    return 0
}

_restart_timers() {
    [ "$timers_stopped" = 1 ] || return 0
    if command -v systemctl >/dev/null 2>&1; then
        local t
        for t in ${TIMERS_WERE_ACTIVE[@]+"${TIMERS_WERE_ACTIVE[@]}"}; do
            [ -n "$t" ] || continue
            systemctl start "$t" >/dev/null 2>&1 || true
        done
    fi
    timers_stopped=0
    return 0
}

_pg_terminate_others() {
    "${compose[@]}" exec -T db psql -U "$PG_USER" -d "$PG_DB" -tAc \
        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='${PG_DB}' AND pid<>pg_backend_pid()" \
        >/dev/null 2>&1 || true
    return 0
}

_pg_restore_stream() {
    local dump_file="$1"
    local restore_base psql_base
    restore_base="$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' "${compose[@]}" exec -T db pg_restore)"
    psql_base="$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' "${compose[@]}" exec -T db psql -U "$PG_USER" -d "$PG_DB")"
    python3 "$DEPLOY_DIR/pg_restore_sql.py" --clean --dump-file "$dump_file" \
        --pg-user "$PG_USER" --pg-db "$PG_DB" \
        --pg-restore-cmd-json "$restore_base" --psql-cmd-json "$psql_base"
}

_pg_reset_schema_for_rollback() {
    local sql="DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public; GRANT ALL ON SCHEMA public TO PUBLIC; CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_trgm; CREATE EXTENSION IF NOT EXISTS unaccent;"
    "${compose[@]}" exec -T db psql -U "$PG_USER" -d "$PG_DB" -v ON_ERROR_STOP=1 -c "$sql" >/dev/null
}

_rollback_files() {
    [ -n "$files_tag" ] || return 1
    "${compose[@]}" run --rm -T --no-deps --user root backend sh -s -- /data/files "$files_tag" <<'EOF'
set -eu
dst="$1"; tag="$2"
case "$tag" in *..*|*[!0-9.]*|"") exit 2 ;; esac
old="$dst/.old.$tag"
failed="$dst/.failed.$tag"
[ -d "$old" ] || { echo "no .old tree for rollback" >&2; exit 1; }
mkdir -p "$failed"
find "$dst" -mindepth 1 -maxdepth 1 ! -name ".old.$tag" ! -name ".failed.$tag" -exec mv -f {} "$failed"/ \;
find "$old" -mindepth 1 -maxdepth 1 -exec mv -f {} "$dst"/ \;
rmdir "$old"
case "$failed" in /data/files/.failed.*) rm -rf -- "$failed" ;; esac
EOF
}

fail_restore() {
    local msg="$1"
    # Never run rollback logic inside a command-substitution subshell (set -E inherits ERR trap).
    if [ "${BASH_SUBSHELL:-0}" -ne 0 ]; then
        exit 1
    fi
    trap - ERR
    if [ "$failing" = "1" ]; then
        exit 1
    fi
    failing=1
    set +e
    msg="${msg:0:140}"
    err "point recovery FAILED: ${msg}"

    case "$CURRENT_STEP" in
        snapshot|quiesce|db|files|verify|finish) mark_step "$CURRENT_STEP" failed ;;
    esac

    local destructive=0
    if [ "$db_touched" = "1" ] || [ "$files_swapped" = "1" ]; then
        destructive=1
    fi
    local db_ok=1 files_ok=1
    if [ "$db_touched" = "1" ] && [ -n "$WORK_DIR" ] && [ -s "${WORK_DIR}/rollback-db.dump" ]; then
        warn "rolling back database from pre-restore logical dump into running Postgres"
        _pg_terminate_others
        if _pg_reset_schema_for_rollback; then
            if ! _pg_restore_stream "${WORK_DIR}/rollback-db.dump"; then
                db_ok=0
                warn "DB logical rollback failed - manual recovery needed"
            fi
        else
            db_ok=0
            warn "DB rollback schema reset failed - manual recovery needed"
        fi
    elif [ "$db_touched" = "1" ]; then
        db_ok=0
    fi
    if [ "$files_swapped" = "1" ]; then
        warn "rolling back files root from pre-restore .old tree"
        if ! _rollback_files; then
            files_ok=0
            warn "files rollback failed - manual recovery needed"
        fi
    fi

    if [ "$db_ok" = "1" ] && [ "$files_ok" = "1" ]; then
        _start_worker_and_quiesce_off
        _restart_timers
        if [ "$maintenance_set" = "1" ]; then
            rm -f "$MAINT_FLAG"
            maintenance_set=0
        fi
        if [ "$destructive" = "1" ]; then
            write_point_status failed rollback "restore failed (${msg}); rolled back to pre-restore state" "" || true
        else
            write_point_status failed "$CURRENT_STEP" "restore failed (${msg}); no destructive changes applied" 0.0 || true
        fi
        final_status_written=1
        log_event restore failure false "restore failed (${msg}); recovered cleanly" "\"backup_id\":\"${request_id:0:12}\"" || true
    else
        warn "rollback incomplete (db_ok=${db_ok} files_ok=${files_ok}); worker and timers left STOPPED - manual intervention required"
        mkdir -p "$STATUS_DIR"
        date -u +%Y-%m-%dT%H:%M:%SZ >"$MAINT_FLAG"
        chmod 0644 "$MAINT_FLAG" 2>/dev/null || true
        maintenance_set=1
        write_point_status failed rollback "restore failed (${msg}); manual intervention required (rollback incomplete, worker stopped, maintenance ON)" "" || true
        final_status_written=1
        log_event restore failure false "restore failed (${msg}); manual intervention required" "\"backup_id\":\"${request_id:0:12}\"" || true
    fi
    exit 1
}
trap 'fail_restore "unexpected error"' ERR
trap 'exit 130' INT
trap 'exit 143' TERM

_cleanup_work() {
    if [ -n "${WORK_DIR:-}" ] && [ -d "$WORK_DIR" ]; then
        case "$WORK_DIR" in
            */doktok-recover.*) rm -rf -- "$WORK_DIR" ;;
        esac
    fi
}
_on_exit() {
    local rc=$?
    trap - EXIT ERR INT TERM
    if [ "$rc" -ne 0 ] && [ "$status_applying_started" = "1" ] && [ "$final_status_written" != "1" ]; then
        write_point_status failed "$CURRENT_STEP" "recovery exited unexpectedly (rc=${rc})" 0.0 || true
        log_event restore failure false "recovery exited unexpectedly (rc=${rc})" || true
    fi
    _cleanup_work
    exit "$rc"
}
trap _on_exit EXIT

# Single-flight recovery lock (fd 7; fallback under STATUS_DIR if /run not writable).
LOCK_FILE="${DOKTOK_RECOVERY_LOCK_FILE:-/run/doktok-recovery.lock}"
if [ ! -w "$(dirname "$LOCK_FILE")" ] 2>/dev/null; then
    LOCK_FILE="${STATUS_DIR}/.recovery.lock"
fi
exec 7>"$LOCK_FILE"
if command -v flock >/dev/null 2>&1; then
    flock -w "${DOKTOK_RECOVERY_LOCK_WAIT:-30}" 7 || {
        write_point_status failed precheck "another recovery is already running (lock busy)" 0.0 || true
        log_event restore failure false "recovery lock busy" || true
        exit 1
    }
fi

WORK_BASE="${DOKTOK_RECOVERY_WORK_BASE:-${TMPDIR:-/var/tmp}}"
WORK_BASE="$(python3 -c 'import os, sys; print(os.path.abspath(sys.argv[1]))' "$WORK_BASE")"
mkdir -p "$WORK_BASE"
WORK_DIR="$(mktemp -d "${WORK_BASE}/doktok-recover.XXXXXX")"
chmod 700 "$WORK_DIR"

restic_runner() {
    "${compose[@]}" run --rm -T -e RESTIC_PASSWORD backup-runner restic "$@"
}

status_applying_started=1
CURRENT_STEP="precheck"
write_point_status applying precheck "checking recovery point and prerequisites" 0.03
log_event restore start true "point recovery starting" "\"backup_id\":\"${request_id:0:12}\""

# --- 0) Precheck (nothing stopped, maintenance not set yet) ---------------------------------------
if [ -f "$MAINT_FLAG" ]; then
    fail_restore "maintenance flag already present - another maintenance operation is active"
fi

if [ "$source_kind" = "local" ]; then
    [ -n "${DOKTOK_RESTIC_PASSWORD:-}" ] || fail_restore "DOKTOK_RESTIC_PASSWORD is not set"
    restic_runner -r "$PG_REPO_C" cat config >/dev/null 2>&1 \
        || fail_restore "local pg restic repository is not reachable"
    if [ "$scope" != "files" ] || [ -z "$explicit_files_snap" ]; then
        restic_runner -r "$PG_REPO_C" snapshots "$point_id" --json >"$WORK_DIR/pg_snap.json" 2>/dev/null \
            || fail_restore "local pg snapshot point_id not found in pg-restic repository"
        [ -s "$WORK_DIR/pg_snap.json" ] \
            || fail_restore "local pg snapshot point_id not found in pg-restic repository"
    fi
    if [ "$scope" != "database" ]; then
        restic_runner -r "$FILES_REPO_C" cat config >/dev/null 2>&1 \
            || fail_restore "local files restic repository is not reachable"
        restic_runner -r "$FILES_REPO_C" snapshots --tag files_root --json >"$WORK_DIR/files_snaps.json" 2>/dev/null \
            || fail_restore "could not list local files restic snapshots"
        point_time="$(python3 - "$WORK_DIR/pg_snap.json" <<'PY'
import json, sys
try:
    items = json.load(open(sys.argv[1], encoding="utf-8"))
    print(str(items[0].get("time") or "") if isinstance(items, list) and items else "")
except Exception:
    print("")
PY
)"
        RESOLVED_FILES_SNAP="$(python3 "$DEPLOY_DIR/recovery_helpers.py" select-files-snapshot \
            --snapshots-json "$WORK_DIR/files_snaps.json" \
            --point-time "$point_time" \
            --restore-points "${STATUS_DIR}/restore-points.json" \
            --point-id "$point_id" \
            --explicit "$explicit_files_snap" 2>"$WORK_DIR/select_fs.err")" \
            || fail_restore "could not resolve a local files snapshot for this recovery point"
        restic_runner -r "$FILES_REPO_C" snapshots "$RESOLVED_FILES_SNAP" --json >/dev/null 2>&1 \
            || fail_restore "selected local files snapshot not found in files restic repo"
    fi
else
    [ -n "${DOKTOK_AZURE_SAS:-}" ] || fail_restore "DOKTOK_AZURE_SAS is not set"
    if [ "$scope" != "files" ]; then
        [ -n "${DOKTOK_ARCHIVE_KEY:-${ARCHIVE_PASS:-}}" ] \
            || fail_restore "DOKTOK_ARCHIVE_KEY is not set"
    fi
    python3 "$DEPLOY_DIR/recovery_helpers.py" azure-check-manifest \
        --manifest-id "$point_id" --out "$WORK_DIR/azure_manifest.json" >/dev/null 2>"$WORK_DIR/az_manifest.err" \
        || fail_restore "azure manifest precheck failed (manifest or sha256 metadata missing)"
    if [ "$scope" != "database" ] && [ -z "${DOKTOK_FILES_SOURCE:-}" ]; then
        AZCOPY_BIN_RESOLVED="$(python3 -c '
import sys
sys.path.insert(0, sys.argv[1])
import recovery_helpers as rh
print(rh.resolve_azcopy_binary(sys.argv[2]))
' "$DEPLOY_DIR" "${AZCOPY_BIN:-}" 2>/dev/null)" \
            || fail_restore "azcopy binary not found/executable - aborting before touching files"
        [ -n "$AZCOPY_BIN_RESOLVED" ] || fail_restore "azcopy binary not found/executable"
    fi
fi

# --- 1) Mandatory pre-restore safety snapshot via active local restic ------------------------------
echo "=== recovery 1/5: pre-restore safety snapshot ==="
CURRENT_STEP="snapshot"
mark_step snapshot running
write_point_status applying snapshot "taking the pre-restore safety snapshot" 0.08
# Hold shared backup flock fd 8 for the ENTIRE remaining run; nested backup inherits it.
BACKUP_LOCK_FILE="${DOKTOK_BACKUP_LOCK_FILE:-/run/doktok-backup.lock}"
if [ ! -w "$(dirname "$BACKUP_LOCK_FILE")" ] 2>/dev/null; then
    BACKUP_LOCK_FILE="${STATUS_DIR}/.backup.lock"
fi
exec 8>"$BACKUP_LOCK_FILE"
if command -v flock >/dev/null 2>&1; then
    flock -w "${DOKTOK_BACKUP_LOCK_WAIT:-120}" 8 \
        || fail_restore "another backup still holds the shared backup lock - aborting before any change"
fi
export DOKTOK_BACKUP_LOCK_HELD=1

if ! DOKTOK_BACKUP_LOCK_HELD=1 "${DOKTOK_RECOVERY_BACKUP_SCRIPT:-./deploy/backup-local.sh}" >/dev/null 2>&1; then
    fail_restore "pre-restore safety snapshot failed - aborting before any destruction"
fi
mark_step snapshot done
ok "safety snapshot complete"

# --- 2) Quiesce ------------------------------------------------------------------------------------
echo "=== recovery 2/5: quiesce ==="
CURRENT_STEP="quiesce"
mark_step quiesce running
write_point_status applying quiesce "entering maintenance + stopping the worker" 0.2
mkdir -p "$STATUS_DIR"
date -u +%Y-%m-%dT%H:%M:%SZ >"$MAINT_FLAG"
chmod 0644 "$MAINT_FLAG"
maintenance_set=1

if [ "${DOKTOK_RESTORE_MANAGE_TIMERS:-1}" = "1" ] && command -v systemctl >/dev/null 2>&1; then
    for t in "${LOCK_TIMERS[@]}"; do
        if systemctl is-active "$t" >/dev/null 2>&1; then
            TIMERS_WERE_ACTIVE+=("$t")
        fi
    done
    systemctl stop "${LOCK_TIMERS[@]}" "${LOCK_SERVICES[@]}" >/dev/null 2>&1 || true
    timers_stopped=1
fi

"${compose[@]}" exec -T worker doktok-worker quiesce >/dev/null 2>&1 || true
"${compose[@]}" stop worker >/dev/null 2>&1 || true
worker_stopped=1
_pg_terminate_others
mark_step quiesce done
ok "quiesced"

# --- 3) Database restore ----------------------------------------------------------------------------
if [ "$scope" != "files" ]; then
    echo "=== recovery 3/5: database restore ==="
    CURRENT_STEP="db"
    mark_step db running
    write_point_status applying db "staging verified dump and restoring the database" 0.4

    if [ "$source_kind" = "local" ]; then
        python3 "$DEPLOY_DIR/restore-backup.py" stage local-pg \
            --snapshot "$point_id" --pg-repo "$PG_REPO_C" --out "$WORK_DIR/db.dump" \
            >/dev/null 2>"$WORK_DIR/stage.err" \
            || fail_restore "could not stage local pg dump for point ${point_id} (nothing applied)"
    else
        python3 "$DEPLOY_DIR/restore-backup.py" stage azure-db \
            --manifest-id "$point_id" --out "$WORK_DIR/db.dump" \
            --scratch-dir "$WORK_DIR/azure-dl" >/dev/null 2>"$WORK_DIR/stage.err" \
            || fail_restore "could not stage Azure database archive for point ${point_id} (nothing applied)"
    fi

    python3 - "$WORK_DIR/db.dump" <<'PY' || fail_restore "staged db.dump failed PGDMP/size check (nothing applied)"
import sys
from pathlib import Path
p = Path(sys.argv[1])
data = p.read_bytes() if p.is_file() else b""
sys.exit(0 if len(data) > 5 and data[:5] == b"PGDMP" else 1)
PY

    "${compose[@]}" exec -T db pg_dump -U "$PG_USER" -d "$PG_DB" --format=custom --clean --if-exists \
        >"${WORK_DIR}/rollback-db.dump" || fail_restore "could not create local rollback pg_dump"
    chmod 600 "${WORK_DIR}/rollback-db.dump"

    "${compose[@]}" exec -T db psql -U "$PG_USER" -d "$PG_DB" -v ON_ERROR_STOP=1 -c \
        "CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_trgm; CREATE EXTENSION IF NOT EXISTS unaccent;" >/dev/null
    db_touched=1
    _pg_restore_stream "${WORK_DIR}/db.dump"
    "${compose[@]}" run --rm -T --no-deps backend python -m doktok_api migrate >/dev/null
    "${compose[@]}" exec -T db psql -U "$PG_USER" -d "$PG_DB" -c "ANALYZE" >/dev/null
    mark_step db done
    ok "database restored + migrated forward"
fi

# --- 4) Files restore -------------------------------------------------------------------------------
STAGED_TREE=""
if [ "$scope" != "database" ]; then
    echo "=== recovery 4/5: files restore ==="
    CURRENT_STEP="files"
    mark_step files running
    write_point_status applying files "staging and swapping the files root" 0.7

    if [ "$source_kind" = "local" ]; then
        mkdir -p "$WORK_DIR/files_unwrap"
        chmod 700 "$WORK_DIR/files_unwrap"
        "${compose[@]}" run --rm -T -e RESTIC_PASSWORD -v "$WORK_DIR:/restore-stage:rw" \
            backup-runner restic -r "$FILES_REPO_C" restore "$RESOLVED_FILES_SNAP" \
            --target /restore-stage/files_unwrap >/dev/null 2>"$WORK_DIR/files_stage.err" \
            || fail_restore "local files restic restore to staging failed (live files untouched)"
        STAGED_TREE="$(python3 "$DEPLOY_DIR/recovery_helpers.py" locate-files-tree \
            --root "$WORK_DIR/files_unwrap" 2>"$WORK_DIR/locate.err" \
            | python3 -c 'import json, sys; print(json.load(sys.stdin)["root"])')" \
            || fail_restore "staged local files tree is missing or empty (live files untouched)"
        case "$STAGED_TREE" in
            "$WORK_DIR"/*) ;;
            *) fail_restore "unexpected staged files tree location" ;;
        esac
    else
        STAGED_TREE="$WORK_DIR/azure_files_tree"
        python3 "$DEPLOY_DIR/recovery_helpers.py" azure-files-stage \
            --dest-root "$STAGED_TREE" --azcopy-bin "$AZCOPY_BIN_RESOLVED" \
            >"$WORK_DIR/azure_files_summary.json" 2>"$WORK_DIR/azure_files.err" \
            || fail_restore "could not stage Azure objects files tree (live files untouched)"
    fi

    python3 - "$STAGED_TREE" <<'PY' || fail_restore "staged files tree verified empty - refusing swap"
import os, sys
n = 0
for _root, _dirs, files in os.walk(sys.argv[1]):
    n += sum(1 for f in files if f != ".DS_Store")
sys.exit(0 if n > 0 else 1)
PY

    files_tag="$(date +%s).$$"
    [[ "$files_tag" =~ ^[0-9]+\.[0-9]+$ ]] || fail_restore "invalid internal files tag"
    "${compose[@]}" run --rm -T --no-deps --user root -v "${STAGED_TREE}:/restore-src:ro" backend \
        sh -s -- /data/files /restore-src "$files_tag" <<'EOF' || fail_restore "files volume swap failed"
set -eu
dst="$1"; src="$2"; tag="$3"
old="$dst/.old.$tag"
new="$dst/.new.$tag"
mkdir -p "$old" "$new"
cp -a "$src/." "$new/"
find "$dst" -mindepth 1 -maxdepth 1 ! -name ".old.$tag" ! -name ".new.$tag" -exec mv -f {} "$old"/ \;
find "$new" -mindepth 1 -maxdepth 1 -exec mv -f {} "$dst"/ \;
rmdir "$new"
EOF
    files_swapped=1
    mark_step files done
    ok "files root swapped (rollback copy retained until verification)"
fi

# --- 5) Verify & finish -----------------------------------------------------------------------------
echo "=== recovery 5/5: verify + finish ==="
CURRENT_STEP="verify"
mark_step verify running
write_point_status applying verify "verifying restored database and files" 0.88

if [ "$scope" != "files" ]; then
    doc_count="$("${compose[@]}" exec -T db psql -U "$PG_USER" -d "$PG_DB" -At -c \
        "SELECT count(*) FROM documents" 2>/dev/null | tr -d '[:space:]')" || true
    [[ "$doc_count" =~ ^[0-9]+$ ]] || fail_restore "post-restore documents count query failed"
    if [ "$source_kind" = "azure" ]; then
        expected_docs="$(python3 - "$WORK_DIR/azure_manifest.json" <<'PY'
import json, sys
try:
    m = json.load(open(sys.argv[1], encoding="utf-8"))
    v = (m.get("table_counts") or {}).get("documents", 0)
    print(int(v or 0))
except Exception:
    print(0)
PY
)"
        if [ "${expected_docs:-0}" -gt 0 ] && [ "$doc_count" -le 0 ]; then
            fail_restore "restored documents count is 0 but manifest expected documents"
        fi
    fi
fi

health_ok=0
for _attempt in 1 2 3 4 5; do
    if "${compose[@]}" exec -T backend python -c \
        "import urllib.request; urllib.request.urlopen('http://localhost:8000/health', timeout=10)" >/dev/null 2>&1; then
        health_ok=1
        break
    fi
    sleep "${DOKTOK_RECOVER_HEALTH_SLEEP:-4}"
done
[ "$health_ok" = "1" ] || fail_restore "backend /health check failed after restore"
mark_step verify done

CURRENT_STEP="finish"
mark_step finish running
write_point_status applying finish "restarting services and lifting maintenance" 0.97
_start_worker_and_quiesce_off
_restart_timers
rm -f "$MAINT_FLAG"
maintenance_set=0

# Remove .old.<tag> ONLY after verified success (never on failure/rollback) so disk is not doubled.
if [ "$files_swapped" = "1" ] && [[ "$files_tag" =~ ^[0-9]+\.[0-9]+$ ]]; then
    "${compose[@]}" run --rm -T --no-deps --user root backend sh -s -- /data/files "$files_tag" <<'EOF' \
        || warn "could not remove pre-restore .old files tree"
set -eu
dst="$1"; tag="$2"
case "$tag" in *..*|*[!0-9.]*|"") exit 2 ;; esac
old="$dst/.old.$tag"
case "$old" in /data/files/.old.*) ;; *) exit 2 ;; esac
if [ -d "$old" ]; then rm -rf -- "$old"; fi
EOF
fi

trap - ERR
done_detail="point recovery complete (source=${source_kind}, point=${point_id}, scope=${scope})"
if [ "$source_kind" = "azure" ] && [ "$scope" != "database" ]; then
    done_detail="point recovery complete (source=azure, scope=${scope}); files restored from Azure objects (thumbnails regenerate on next reconcile)"
fi
mark_step finish done
write_point_status done finish "$done_detail" 1.0
final_status_written=1
log_event restore success true "$done_detail" "\"backup_id\":\"${request_id:0:12}\"" || true
ok "point recovery PASSED (request_id=${request_id})"
