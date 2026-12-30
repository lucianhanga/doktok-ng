#!/usr/bin/env bash
#
# Portable RESTORE - the DESTRUCTIVE importer (M12 portable restore, Phase 2). Runs as ROOT, OUT OF
# BAND from the backend (a systemd path-unit consumes the request file and invokes this), so the
# live backend never runs `pg_restore --clean` on the DB it is connected to.
#
# Consumes a PRE-VALIDATED staged tree AND re-verifies it at apply time (#1133 item 5 / M1):
# `.validated` marker + manifest HMAC + member SHA-256 hashes are checked again immediately before
# destructive DB import against a private root-owned 0700 copy of staging (so preview->apply TOCTOU
# tampering is refused).
#
# Sequence (banners are asserted by tests - keep order 1 snapshot, 2 quiesce, 3 db, 4 files):
#   1. MANDATORY pre-restore safety snapshot (`backup-local.sh`) of CURRENT state.
#   2. Quiesce: maintenance flag ON, quiesce+stop worker, lock out backup timers (systemd + flock),
#      terminate other DB sessions.
#   3. Re-verify private staging copy, take a same-mode logical `pg_dump` rollback artifact, then
#      DB import (search_path-safe SQL stream, --clean --if-exists), ensure extensions, migrate forward, ANALYZE.
#   4. Files swap (atomic rename on host; safe content swap inside named volume in compose; old kept).
#   5. Finish: deterministic service/timer restart, clear maintenance, clean staging, status=done.
#   6. Rollback on ANY failure: restore the same-mode DB dump into running Postgres + restore prior
#      files swap, restart worker & timers in deterministic order, LEAVE maintenance ON for human.
#
# Usage (the systemd service passes the staged_id):  ./deploy/restore-import.sh <staged_id>
# -E (errtrace): ERR trap must also fire for failures inside helper shell functions (e.g. _pg_run).
set -Eeuo pipefail
cd "$(dirname "$0")/.."
DEPLOY_DIR="$(pwd)/deploy"
source deploy/lib.sh

staged_id="${1:?usage: restore-import.sh <staged_id>}"
# F-29 (#641): refuse anything but uuid4-hex BEFORE any path or directory is used (exit 2, no dirs).
if [[ ! "$staged_id" =~ ^[0-9a-f]{32}$ ]]; then
    err "invalid staged_id (expected 32 lowercase hex chars): ${staged_id}"
    exit 2
fi

mode="${DOKTOK_DEPLOY_MODE:-host}"
COMPOSE_FILES="${DOKTOK_COMPOSE_FILES:-docker-compose.prod.yml}"
COMPOSE_ENV_FILE="${DOKTOK_COMPOSE_ENV_FILE:-.env.production}"
compose=(docker compose)
for f in ${COMPOSE_FILES//,/ }; do
    compose+=(-f "$f")
done
compose+=(--env-file "$COMPOSE_ENV_FILE")

STATUS_DIR="${STATUS_DIR:-${BACKUP_DIR}/status}"
MAINT_FLAG="${STATUS_DIR}/maintenance.flag"

# Resolve host-visible staging (host mode, or explicit host dir override), else named volume path.
STAGING=""
if [ -n "${DOKTOK_STAGING_HOST_DIR:-}" ]; then
    STAGING="${DOKTOK_STAGING_HOST_DIR%/}/restores/${staged_id}"
    if [ ! -d "$STAGING" ] && [ -d "${DOKTOK_STAGING_HOST_DIR%/}/${staged_id}" ]; then
        STAGING="${DOKTOK_STAGING_HOST_DIR%/}/${staged_id}"
    fi
elif [ "$mode" = "host" ]; then
    EXPORT_DIR="${DOKTOK_BACKUP_EXPORT_DIR:-${BACKUP_DIR}/exports}"
    STAGING="${EXPORT_DIR}/restores/${staged_id}"
fi

DB_DUMP=""
[ -n "$STAGING" ] && DB_DUMP="${STAGING}/extracted/db.dump"

WORK_DIR=""
STAGING_COPY=""
files_root="${FILES_ROOT}"
files_old=""
files_new=""
files_tag=""
worker_stopped=0
timers_stopped=0
maintenance_set=0
destruction_started=0
db_touched=0
files_swapped=0
status_applying_started=0
final_status_written=0
failing=0
TIMERS_WERE_ACTIVE=()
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
)

# restore_status <state> <step> [detail] - mirror the backend's restore.json sentinel writer.
# Keep the first six fields in exact order; append kind=portable + progress at the end.
restore_status() {
    local state="$1" step="$2" detail="${3:-}"
    local now progress="0.0"
    now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    case "$step" in
        snapshot) progress="0.1" ;;
        quiesce) progress="0.25" ;;
        db) progress="0.45" ;;
        files) progress="0.75" ;;
        finish) progress="0.95" ;;
    esac
    [ "$state" = "done" ] && progress="1.0"
    mkdir -p "$STATUS_DIR"
    chmod 0755 "$STATUS_DIR" 2>/dev/null || true
    local tmp
    tmp="$(mktemp "${STATUS_DIR}/.restore.XXXXXX")"
    printf '{"state":"%s","step":"%s","detail":"%s","restore_id":"%s","finished_at":"%s","updated_at":"%s","kind":"portable","progress":%s}\n' \
        "$state" "$step" "$(_json_escape "$detail")" "${RESTORE_ID:-}" \
        "$([ "$state" = done ] || [ "$state" = failed ] && echo "$now" || echo "")" "$now" "$progress" >"$tmp"
    mv -f "$tmp" "${STATUS_DIR}/restore.json"
    chmod 0644 "${STATUS_DIR}/restore.json"
    if [ "$state" = "done" ] || [ "$state" = "failed" ]; then
        final_status_written=1
    fi
}

_start_worker_and_quiesce_off() {
    [ "$worker_stopped" = 1 ] || return 0
    if [ "$mode" = "compose" ]; then
        "${compose[@]}" up -d --no-deps worker >/dev/null 2>&1 || "${compose[@]}" start worker >/dev/null 2>&1 || true
        "${compose[@]}" exec -T worker doktok-worker quiesce --off >/dev/null 2>&1 || true
    else
        if command -v systemctl >/dev/null 2>&1 && systemctl cat doktok-worker.service >/dev/null 2>&1; then
            systemctl start doktok-worker.service >/dev/null 2>&1 || true
        fi
        doktok-worker quiesce --off >/dev/null 2>&1 || true
    fi
    worker_stopped=0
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
    if [ "$mode" = "compose" ]; then
        "${compose[@]}" exec -T db psql -U doktok -d doktok -tAc \
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='doktok' AND pid<>pg_backend_pid()" \
            >/dev/null 2>&1 || true
    else
        _pg_run psql -tAc \
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=current_database() AND pid<>pg_backend_pid()" \
            >/dev/null 2>&1 || true
    fi
}

_pg_restore_stream() {
    local dump_file="$1"
    if [ "$mode" = "compose" ]; then
        local restore_base psql_base
        restore_base="$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' "${compose[@]}" exec -T db pg_restore)"
        psql_base="$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' "${compose[@]}" exec -T db psql -U doktok -d doktok)"
        python3 "$DEPLOY_DIR/pg_restore_sql.py" --clean --dump-file "$dump_file" \
            --pg-user doktok --pg-db doktok \
            --pg-restore-cmd-json "$restore_base" --psql-cmd-json "$psql_base"
    else
        local dsn pw
        dsn="$(_pg_safe_dsn "$DATABASE_URL")"
        pw="$(_pg_password "$DATABASE_URL")"
        if [ -n "$pw" ]; then
            PGPASSWORD="$pw" python3 "$DEPLOY_DIR/pg_restore_sql.py" --local --pg-dsn "$dsn" \
                --clean --dump-file "$dump_file"
        else
            python3 "$DEPLOY_DIR/pg_restore_sql.py" --local --pg-dsn "$dsn" \
                --clean --dump-file "$dump_file"
        fi
    fi
}

_rollback_files() {
    if [ "$mode" = "compose" ]; then
        "${compose[@]}" run --rm -T --no-deps backend sh -s -- /data/files "$files_tag" <<'EOF'
set -eu
dst="$1"; tag="$2"
old="$dst/.old.$tag"
failed="$dst/.failed.$tag"
[ -d "$old" ] || { echo "no .old tree for rollback" >&2; exit 1; }
mkdir -p "$failed"
find "$dst" -mindepth 1 -maxdepth 1 ! -name ".old.$tag" ! -name ".failed.$tag" -exec mv -f {} "$failed"/ \;
find "$old" -mindepth 1 -maxdepth 1 -exec mv -f {} "$dst"/ \;
rmdir "$old"
EOF
    else
        if [ -n "$files_old" ] && [ -d "$files_old" ]; then
            local failed="${files_root}.failed.$(date +%s)"
            [ ! -e "$files_root" ] || mv -f "$files_root" "$failed" || return 1
            mv -f "$files_old" "$files_root" || return 1
        fi
    fi
}

# pg_dump/pg_restore --clean only drop objects PRESENT IN THE DUMP; objects added by post-import
# `migrate` would survive. Reset public schema first so rollback restores the exact prior schema.
_pg_reset_schema_for_rollback() {
    local sql="DROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public; GRANT ALL ON SCHEMA public TO PUBLIC; CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_trgm; CREATE EXTENSION IF NOT EXISTS unaccent;"
    if [ "$mode" = "compose" ]; then
        "${compose[@]}" exec -T db psql -U doktok -d doktok -v ON_ERROR_STOP=1 -c "$sql" >/dev/null
    else
        _pg_run psql -v ON_ERROR_STOP=1 -c "$sql" >/dev/null
    fi
}

# Fail-safe rollback: restore same-mode DB dump + prior files. Restart worker + clear quiesce +
# restart timers ONLY when BOTH rollbacks succeeded; otherwise leave worker/timers STOPPED and
# maintenance ON for manual recovery (#1228). Maintenance stays ON for a human either way.
fail_restore() {
    local msg="$1"
    trap - ERR
    if [ "$failing" = "1" ]; then
        exit 1
    fi
    failing=1
    set +e
    err "restore FAILED: ${msg}"
    restore_status failed rollback "restore failed: ${msg}"
    log_event restore failure false "restore failed: ${msg}"
    local db_ok=1 files_ok=1
    if [ "$db_touched" = 1 ] && [ -n "$WORK_DIR" ] && [ -f "${WORK_DIR}/rollback-db.dump" ]; then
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
    fi
    if [ "$files_swapped" = 1 ]; then
        warn "rolling back files root from pre-restore tree"
        if ! _rollback_files; then
            files_ok=0
            warn "files rollback failed - manual recovery needed"
        fi
    fi
    if [ "$db_ok" = 1 ] && [ "$files_ok" = 1 ]; then
        # Deterministic recovery order: DB is running (never stopped here) -> worker -> timers.
        _start_worker_and_quiesce_off
        _restart_timers
    else
        warn "rollback incomplete (db_ok=${db_ok} files_ok=${files_ok}); worker and timers left STOPPED - manual recovery required"
    fi
    if [ "$maintenance_set" = 1 ] || [ "$destruction_started" = 1 ] || [ "$db_ok" != 1 ] || [ "$files_ok" != 1 ]; then
        mkdir -p "$STATUS_DIR"
        date -u +%Y-%m-%dT%H:%M:%SZ >"$MAINT_FLAG"
        chmod 0644 "$MAINT_FLAG" 2>/dev/null || true
        warn "maintenance mode left ON (${MAINT_FLAG}); inspect, then remove it to resume"
    fi
    if [ "$db_ok" != 1 ] || [ "$files_ok" != 1 ]; then
        restore_status failed rollback "restore failed (${msg}); manual recovery required (manual intervention required): rollback incomplete, worker/timers stopped, maintenance ON"
    fi
    exit 1
}
trap 'fail_restore "unexpected error"' ERR

_cleanup_work() {
    if [ -n "$WORK_DIR" ] && [ -d "$WORK_DIR" ]; then
        rm -rf "$WORK_DIR"
    fi
}
_on_exit() {
    local rc=$?
    trap - EXIT ERR
    if [ "$rc" -ne 0 ] && [ "$status_applying_started" = "1" ] && [ "$final_status_written" != "1" ]; then
        restore_status failed failed "restore exited unexpectedly (rc=${rc}) before completion" || true
        log_event restore failure false "restore exited unexpectedly (rc=${rc})" || true
    fi
    _cleanup_work
    exit "$rc"
}
trap _on_exit EXIT

# Early read-only existence check on host-resolvable staging (before lock dirs are created).
RESTORE_ID="$(sed -n 's/.*"restore_id":[[:space:]]*"\([^"]*\)".*/\1/p' "${STATUS_DIR}/requests/restore.request" 2>/dev/null || true)"
if [ -z "$RESTORE_ID" ]; then
    RESTORE_ID="$(sed -n 's/.*"restore_id":[[:space:]]*"\([^"]*\)".*/\1/p' "${STATUS_DIR}/restore.json" 2>/dev/null || true)"
fi
if [ -n "$STAGING" ] && [ ! -f "$DB_DUMP" ]; then
    fail_restore "staged db.dump not found (was preview run?)"
fi

# Single-flight lock across restores (#1133); single owner here (systemd ExecStart calls us directly).
LOCK_FILE="${DOKTOK_RESTORE_LOCK_FILE:-/run/doktok-restore-import.lock}"
if [ ! -w "$(dirname "$LOCK_FILE")" ] 2>/dev/null; then
    mkdir -p "$STATUS_DIR"
    LOCK_FILE="${STATUS_DIR}/.restore-import.lock"
fi
exec 9>"$LOCK_FILE"
if command -v flock >/dev/null 2>&1; then
    if ! flock -n 9; then
        err "another restore is already running (lock busy)"
        # Never clobber a DIFFERENT (newer) request's status; never leave our request applying.
        cur_id="$(sed -n 's/.*"restore_id":[[:space:]]*"\([^"]*\)".*/\1/p' "${STATUS_DIR}/restore.json" 2>/dev/null || true)"
        if [ -z "$RESTORE_ID" ] || [ -z "$cur_id" ] || [ "$cur_id" = "$RESTORE_ID" ]; then
            restore_status failed lock "another restore holds the restore lock - request aborted"
        fi
        exit 1
    fi
fi

# Stage a private root-only copy of staging NOW; verify and apply THIS exact copy so tampering with
# backend-writable staging between verify and use cannot take effect (TOCTOU M1).
WORK_DIR="$(mktemp -d "${DOKTOK_RESTORE_WORK_BASE:-${TMPDIR:-/var/tmp}}/doktok-restore.XXXXXX")"
chmod 700 "$WORK_DIR"
STAGING_COPY="${WORK_DIR}/staging"
mkdir -p "$STAGING_COPY"

ok "portable restore starting (staged_id=${staged_id} mode=${mode})"

if [ -n "$STAGING" ] && [ -d "${STAGING}/extracted" ] && [ "$mode" = "host" ]; then
    cp -a "${STAGING}/extracted" "${STAGING_COPY}/extracted"
    [ ! -f "${STAGING}/.validated" ] || cp -a "${STAGING}/.validated" "${STAGING_COPY}/.validated"
elif [ -n "${DOKTOK_STAGING_HOST_DIR:-}" ] && [ -d "${STAGING}/extracted" ]; then
    cp -a "${STAGING}/extracted" "${STAGING_COPY}/extracted"
    [ ! -f "${STAGING}/.validated" ] || cp -a "${STAGING}/.validated" "${STAGING_COPY}/.validated"
fi

# --- 1) Mandatory pre-restore safety snapshot of the CURRENT state -------------------------------
echo "=== restore 1/5: pre-restore safety snapshot ==="
status_applying_started=1
restore_status applying snapshot "taking the pre-restore safety snapshot"
log_event restore start true "portable restore starting"
if [ ! -d "${STAGING_COPY}/extracted" ] && [ "$mode" = "compose" ]; then
    # Staged archive lives on the doktok-exports named volume (backend's DOKTOK_BACKUP_EXPORT_DIR),
    # NOT on host ./backups/exports - stream-copy it out of that volume to our private host copy.
    if ! "${compose[@]}" run --rm -T --no-deps -v "${STAGING_COPY}:/restore-dst:rw" backend \
        sh -s -- "/var/lib/doktok/exports/restores/${staged_id}" /restore-dst <<'EOF'
set -eu
src="$1"; dst="$2"
case "$src" in /var/lib/doktok/exports/restores/*) ;; *) exit 1 ;; esac
[ -d "$src/extracted" ] || { echo "staged extracted tree missing in exports volume" >&2; exit 3; }
cp -a "$src/extracted" "$dst/extracted"
if [ -f "$src/.validated" ]; then cp -a "$src/.validated" "$dst/.validated"; fi
EOF
    then
        fail_restore "staged db.dump not found in exports volume (was preview run?)"
    fi
fi
if [ ! -f "${STAGING_COPY}/extracted/db.dump" ]; then
    fail_restore "staged db.dump not found (was preview run?)"
fi
[ -f "${STAGING_COPY}/.validated" ] || fail_restore ".validated marker missing - run preview first"

# Lock out scheduled backups / WAL stampers during the destructive window (#1229): stopping a
# .timer does NOT stop an already-running .service oneshot, so stop BOTH timers and active backup
# services, then acquire the SAME shared backup flock (fd 8) backups use. Restore holds it for the
# rest of the run and exports DOKTOK_BACKUP_LOCK_HELD=1 so the nested safety-snapshot backup-local.sh
# inherits our lock instead of skipping or self-conflicting. Only timers that were active BEFORE
# restore are restarted at finish/rollback so retired legacy timers stay stopped.
if [ "${DOKTOK_RESTORE_MANAGE_TIMERS:-1}" != "0" ] && command -v systemctl >/dev/null 2>&1; then
    for t in "${LOCK_TIMERS[@]}"; do
        if systemctl is-active "$t" >/dev/null 2>&1; then
            TIMERS_WERE_ACTIVE+=("$t")
        fi
    done
    systemctl stop "${LOCK_TIMERS[@]}" "${LOCK_SERVICES[@]}" >/dev/null 2>&1 || true
    timers_stopped=1
fi
BACKUP_LOCK_FILE="${DOKTOK_BACKUP_LOCK_FILE:-/run/doktok-backup.lock}"
if [ ! -w "$(dirname "$BACKUP_LOCK_FILE")" ] 2>/dev/null; then
    mkdir -p "$STATUS_DIR"
    BACKUP_LOCK_FILE="${STATUS_DIR}/.backup.lock"
fi
if command -v flock >/dev/null 2>&1; then
    exec 8>"$BACKUP_LOCK_FILE"
    flock -w "${DOKTOK_BACKUP_LOCK_WAIT:-120}" 8 \
        || fail_restore "another backup still holds the shared backup lock - aborting restore before any destruction"
fi
export DOKTOK_BACKUP_LOCK_HELD=1

if ! DOKTOK_BACKUP_LOCK_HELD=1 ./deploy/backup-local.sh >/dev/null 2>&1; then
    fail_restore "pre-restore safety snapshot failed - aborting before any destruction"
fi
ok "safety snapshot complete"

# --- 2) Quiesce: maintenance ON, stop the worker, terminate other DB sessions --------------------
echo "=== restore 2/5: quiesce ==="
restore_status applying quiesce "entering maintenance + stopping the worker"
mkdir -p "$STATUS_DIR"
date -u +%Y-%m-%dT%H:%M:%SZ >"$MAINT_FLAG"
chmod 0644 "$MAINT_FLAG"
maintenance_set=1
if [ "$mode" = "compose" ]; then
    "${compose[@]}" exec -T worker doktok-worker quiesce >/dev/null 2>&1 || true
    "${compose[@]}" stop worker >/dev/null 2>&1 || true
else
    doktok-worker quiesce >/dev/null 2>&1 || true
    if command -v systemctl >/dev/null 2>&1 && systemctl cat doktok-worker.service >/dev/null 2>&1; then
        systemctl stop doktok-worker.service >/dev/null 2>&1 || true
    fi
fi
worker_stopped=1
_pg_terminate_others
ok "quiesced"

# --- 3) DB import: re-verify HMAC + member hashes IMMEDIATELY BEFORE destructive apply, then load -
echo "=== restore 3/5: database import ==="
restore_status applying db "re-verifying staged tree + restoring the database"
break_glass_args=()
if [ "${DOKTOK_BACKUP_RESTORE_BREAK_GLASS:-0}" = "1" ] || [ "${DOKTOK_BACKUP_RESTORE_BREAK_GLASS:-false}" = "true" ]; then
    break_glass_args=(--break-glass)
fi
verify_rc=0
if [ "$mode" = "compose" ]; then
    # backend image already ships doktok_core + pydantic and carries DOKTOK_SECRETS_KEY in env.
    "${compose[@]}" run --rm -T --no-deps -v "${STAGING_COPY}:/apply-check:ro" backend \
        python -m doktok_core.backup.restore --verify-apply /apply-check ${break_glass_args[@]+"${break_glass_args[@]}"} \
        || verify_rc=$?
else
    host_py="${DOKTOK_PYTHON:-python3}"
    PYTHONPATH="$(pwd)/core:$(pwd)/contracts${PYTHONPATH:+:${PYTHONPATH}}" \
        "$host_py" -m doktok_core.backup.restore --verify-apply "$STAGING_COPY" \
        ${break_glass_args[@]+"${break_glass_args[@]}"} || verify_rc=$?
fi
if [ "$verify_rc" -ne 0 ]; then
    fail_restore "apply-time verification failed (.validated marker, manifest HMAC or member sha256)"
fi
ok "apply-time HMAC + member checksum verification passed"

# Same-mode local logical rollback artifact (into running Postgres - never restore-pg.sh into live PG).
if [ "$mode" = "compose" ]; then
    "${compose[@]}" exec -T db pg_dump -U doktok -d doktok --format=custom --clean --if-exists \
        >"${WORK_DIR}/rollback-db.dump" \
        || fail_restore "could not create local rollback pg_dump"
else
    _pg_run pg_dump --format=custom --clean --if-exists >"${WORK_DIR}/rollback-db.dump" \
        || fail_restore "could not create local rollback pg_dump"
fi
chmod 600 "${WORK_DIR}/rollback-db.dump"

destruction_started=1
db_touched=1
if [ "$mode" = "compose" ]; then
    "${compose[@]}" exec -T db psql -U doktok -d doktok -v ON_ERROR_STOP=1 -c \
        "CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_trgm; CREATE EXTENSION IF NOT EXISTS unaccent;" >/dev/null
else
    _pg_run psql -v ON_ERROR_STOP=1 -c \
        "CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_trgm; CREATE EXTENSION IF NOT EXISTS unaccent;" >/dev/null
fi
_pg_restore_stream "${STAGING_COPY}/extracted/db.dump"
if [ "$mode" = "compose" ]; then
    "${compose[@]}" run --rm --no-deps backend python -m doktok_api migrate >/dev/null
    "${compose[@]}" exec -T db psql -U doktok -d doktok -c "ANALYZE" >/dev/null
else
    python -m doktok_api migrate >/dev/null
    _pg_run psql -c "ANALYZE" >/dev/null
fi
ok "database restored + migrated forward"

# --- 4) Files swap: replace files_root with the staged files/ (keep .old for rollback) -----------
echo "=== restore 4/5: files swap ==="
restore_status applying files "swapping the files root"
FILES_SRC="${STAGING_COPY}/extracted/files"
files_tag="$(date +%s).$$"
if [ -d "$FILES_SRC" ]; then
    if [ "$mode" = "compose" ]; then
        # In compose files_root is the doktok-files named volume mounted at /data/files (a mountpoint
        # cannot be renamed itself). Swap contents inside the volume in a one-off rw container while
        # the staged tree is bind-mounted ro; prior tree is kept in .old.<tag> for rollback.
        "${compose[@]}" run --rm -T --no-deps -v "${FILES_SRC}:/restore-src:ro" backend \
            sh -s -- /data/files /restore-src "$files_tag" <<'EOF'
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
    else
        case "$files_root" in
            ""|"/"|".") fail_restore "unsafe files_root '$files_root'" ;;
        esac
        files_old="${files_root}.old.${files_tag}"
        files_new="${files_root}.new.${files_tag}"
        rm -rf "$files_new"
        cp -a "$FILES_SRC" "$files_new"
        if [ -e "$files_root" ]; then
            mv -f "$files_root" "$files_old"
        fi
        mv -f "$files_new" "$files_root"
        ok "files root swapped (old kept at ${files_old})"
    fi
    files_swapped=1
else
    warn "archive carried no files/ tree; leaving the existing files root untouched"
fi

# --- 5) Finish: restart worker + timers in order, lift maintenance, clean staging -----------------
echo "=== restore 5/5: finish ==="
restore_status applying finish "lifting maintenance + restarting the worker"
_start_worker_and_quiesce_off
_restart_timers
rm -f "$MAINT_FLAG"
# Drop the ERR trap now that we are past the point of no failure-rollback.
trap - ERR
# Remove the pre-restore .old.<tag> tree ONLY after verified success so disk is not doubled.
# Never runs on the failure/rollback path (which keeps .old for rollback and diagnostics).
if [ "$files_swapped" = "1" ] && [[ "$files_tag" =~ ^[0-9]+\.[0-9]+$ ]]; then
    if [ "$mode" = "compose" ]; then
        "${compose[@]}" run --rm -T --no-deps --user root backend sh -s -- /data/files "$files_tag" <<'EOF' \
            || warn "could not remove pre-restore .old files tree"
set -eu
dst="$1"; tag="$2"
case "$tag" in *..*|*[!0-9.]*|"") exit 2 ;; esac
old="$dst/.old.$tag"
case "$old" in /data/files/.old.*) ;; *) exit 2 ;; esac
if [ -d "$old" ]; then rm -rf -- "$old"; fi
EOF
    elif [ -n "$files_old" ] && [ -d "$files_old" ]; then
        case "$files_old" in
            "${files_root}.old."*) rm -rf -- "$files_old" || warn "could not remove ${files_old}" ;;
        esac
    fi
fi
if [ "$mode" = "compose" ]; then
    # Clean decrypted staging on the named exports volume (path is fixed uuid4-hex, prefix-checked).
    "${compose[@]}" run --rm -T --no-deps backend sh -s -- \
        "/var/lib/doktok/exports/restores/${staged_id}" <<'EOF' || warn "could not clean staged volume dir"
set -eu
target="$1"
case "$target" in /var/lib/doktok/exports/restores/*) ;; *) exit 1 ;; esac
[ -n "${target}" ] && rm -rf "$target"
EOF
elif [ -n "$STAGING" ] && [ -d "$STAGING" ]; then
    rm -rf "$STAGING"
fi
restore_status done finish "restore complete"
log_event restore success true "portable restore complete"
ok "portable restore PASSED (staged_id=${staged_id})"
