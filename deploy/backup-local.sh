#!/usr/bin/env bash
#
# Local 4-hourly restic backups (replaces pgBackRest hourly/full local timers):
#   - DB leg: pg_dump custom format (uncompressed) streamed on stdin into local restic repo
#     /backups/pg-restic (inside backup-runner) - content-defined chunking dedups unchanged pages.
#   - Files leg: each tenant's non-empty /data/files/<tenant>/docs.active (thumbnails INCLUDED
#     locally) into the existing local files restic repo /backups/files.
# Both repos are separate and single-purpose, so forget without tag filters is safe.
set -euo pipefail
set +x 2>/dev/null || true
cd "$(dirname "$0")/.."
REPO_ROOT="$(pwd)"
source deploy/lib.sh

if ! acquire_backup_lock; then
    exit 0
fi

ACTIVE_BACKUP_FILE="${STATUS_DIR}/active-backup.json"
write_active_backup() {
    local now tmp
    now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    mkdir -p "$STATUS_DIR"
    tmp="${ACTIVE_BACKUP_FILE}.$$"
    printf '{"leg":"local","started_at":"%s"}\n' "$now" >"$tmp"
    chmod 0644 "$tmp" 2>/dev/null || true
    mv -f "$tmp" "$ACTIVE_BACKUP_FILE"
}
write_active_backup
cleanup_active_backup() {
    local rc=$?
    rm -f "$ACTIVE_BACKUP_FILE"
    return "$rc"
}
trap cleanup_active_backup EXIT

: "${DOKTOK_RESTIC_PASSWORD:?set DOKTOK_RESTIC_PASSWORD}"
export RESTIC_PASSWORD="$DOKTOK_RESTIC_PASSWORD"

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
STAMP="$(date -u +%Y-%m-%d-%H%M%S)"
STATUS_DIR_HOST="$STATUS_DIR"

now_ms() { python3 -c 'import time; print(int(time.time() * 1000))'; }

SECRETS_FP="$(python3 "${REPO_ROOT}/deploy/secrets_fp.py" 2>/dev/null || true)"
SECRETS_FP="$(printf '%s' "$SECRETS_FP" | tr -d '[:space:]')"
MIGRATION_HEAD="$("${compose[@]}" exec -T db psql -U doktok -d doktok -tAc \
    "SELECT max(version) FROM schema_migrations" 2>/dev/null | tr -d '[:space:]' || true)"

restic_runner() {
    "${compose[@]}" run --rm -T -e RESTIC_PASSWORD backup-runner restic "$@"
}

ensure_repo() {
    local repo="$1"
    if ! restic_runner -r "$repo" cat config >/dev/null 2>&1; then
        restic_runner -r "$repo" init >/dev/null
    fi
}

_db_leg() {
    ensure_repo "$PG_REPO_C" || return 1
    local fname="pg-${STAMP}.dump" out snap
    out="$("${compose[@]}" exec -T db pg_dump -U doktok -d doktok --format=custom --compress=0 \
        | restic_runner -r "$PG_REPO_C" backup --stdin --stdin-filename "$fname" \
            --tag pg-dump --host doktok)" || { printf '%s\n' "$out" | tail -n 10 >&2; return 1; }
    snap="$(printf '%s\n' "$out" | grep -oE 'snapshot [0-9a-f]+ saved' | sed -E 's/snapshot ([0-9a-f]+) saved/\1/' | head -1 || true)"
    restic_runner -r "$PG_REPO_C" forget --keep-last 12 --keep-daily 7 --keep-weekly 4 --prune >/dev/null || return 1
    printf '%s' "${snap:-unknown}"
}

_files_leg() {
    ensure_repo "$FILES_REPO_C" || return 1
    local dirs_out line
    local targets=()
    dirs_out="$("${compose[@]}" run --rm -T backup-runner bash -c '
        for d in /data/files/*/docs.active; do
            [ -d "$d" ] || continue
            [ -n "$(find "$d" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null)" ] || continue
            printf "%s\n" "$d"
        done
    ')" || return 1
    while IFS= read -r line; do
        [ -n "$line" ] && targets+=("$line")
    done <<EOF
$dirs_out
EOF
    if [ "${#targets[@]}" -eq 0 ]; then
        echo "no non-empty tenant docs.active directories found under /data/files" >&2
        return 1
    fi
    local out fcount fsize snap
    out="$(restic_runner -r "$FILES_REPO_C" backup "${targets[@]}" --tag files_root --host doktok \
        --exclude=.DS_Store --exclude=Thumbs.db)" || { printf '%s\n' "$out" | tail -n 10 >&2; return 1; }
    fcount="$(printf '%s\n' "$out" | grep -oE 'processed [0-9]+ files' | grep -oE '[0-9]+' | head -1 || true)"
    fsize="$(printf '%s\n' "$out" | grep -oE 'processed [0-9]+ files, [0-9.]+ [KMGTP]?i?B' | sed -E 's/.*files, //' | head -1 || true)"
    snap="$(printf '%s\n' "$out" | grep -oE 'snapshot [0-9a-f]+ saved' | sed -E 's/snapshot ([0-9a-f]+) saved/\1/' | head -1 || true)"
    restic_runner -r "$FILES_REPO_C" forget --keep-last 12 --keep-daily 7 --keep-weekly 4 --prune >/dev/null || return 1
    printf '%s|%s|%s' "${snap:-unknown}" "${fcount:-0}" "${fsize:-0 B}"
}

overall_ok=0

pg_start_ms="$(now_ms)"
if db_snap="$(_db_leg)"; then
    pg_ms="$(( $(now_ms) - pg_start_ms ))"
    now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    extra="$(python3 -c '
import json, sys
d = {
    "backup_id": sys.argv[1],
    "base_backup_at": sys.argv[2],
    "source": "local-restic",
    "duration_ms": int(sys.argv[3]),
    "migration_head": sys.argv[4],
    "secrets_key_fingerprint": sys.argv[5],
}
print(json.dumps(d, separators=(",", ":"))[1:-1])
' "$db_snap" "$now" "$pg_ms" "$MIGRATION_HEAD" "$SECRETS_FP")"
    update_pg_base_status true "pg_dump local restic (4h)" "$extra"
    PG_UPDATE_MODE=patch \
    PG_STATUS_PATCH="$(python3 -c '
import json, sys
print(json.dumps({
    "ok": True,
    "last_run_at": sys.argv[1],
    "detail": "pg_dump local restic (4h)",
    "source": "local-restic",
    "duration_ms": int(sys.argv[2]),
    "migration_head": sys.argv[3],
    "secrets_key_fingerprint": sys.argv[4],
    "backup_id": sys.argv[5],
    "base_backup_at": sys.argv[1],
}))
' "$now" "$pg_ms" "$MIGRATION_HEAD" "$SECRETS_FP" "$db_snap")" \
        python3 "${REPO_ROOT}/deploy/update_pg_status.py" "${STATUS_DIR_HOST}/pg.json"
    write_status pg_base true "pg_dump local restic (4h)" "\"base_backup_at\":\"${now}\",\"backup_id\":\"${db_snap}\""
    log_event pg success true "pg_dump local restic (4h)" "\"backup_id\":\"${db_snap}\",\"duration_ms\":${pg_ms}" || true
    ok "local pg restic backup complete (snapshot ${db_snap})"
else
    pg_ms="$(( $(now_ms) - pg_start_ms ))"
    err "local pg restic backup FAILED"
    fail_extra="\"source\":\"local-restic\",\"duration_ms\":${pg_ms},\"secrets_key_fingerprint\":\"${SECRETS_FP}\""
    update_pg_base_status false "local pg_dump restic backup failed" "$fail_extra" || true
    write_status pg_base false "local pg_dump restic backup failed" || true
    log_event pg failure false "local pg_dump restic backup failed" || true
    overall_ok=1
fi

files_start_ms="$(now_ms)"
if files_res="$(_files_leg)"; then
    files_ms="$(( $(now_ms) - files_start_ms ))"
    IFS='|' read -r f_snap f_count f_size <<EOF
$files_res
EOF
    extra="\"size\":\"${f_size}\",\"file_count\":${f_count},\"backup_id\":\"${f_snap}\",\"duration_ms\":${files_ms}"
    write_status files true "local restic docs.active (4h, thumbnails included)" "$extra"
    log_event files success true "local restic docs.active (4h, thumbnails included)" "\"backup_id\":\"${f_snap}\",\"duration_ms\":${files_ms}" || true
    ok "local files restic backup complete (snapshot ${f_snap})"
else
    err "local files restic backup FAILED"
    write_status files false "local files restic backup failed" || true
    log_event files failure false "local files restic backup failed" || true
    overall_ok=1
fi

python3 "${REPO_ROOT}/deploy/restore_points_index.py" >/dev/null 2>&1 || true

exit "$overall_ok"
