#!/usr/bin/env bash
#
# Orchestrate a full restore from the local repository (M12 #363): Postgres (pgBackRest, optional
# PITR) + files_root (restic). DESTRUCTIVE. Restore the DB to a point AT OR BEFORE the files restore
# point (files must be >= the DB restore point), then run `doktok-worker repair` to reconcile.
#
# Usage:  ./deploy/restore.sh <files-target-dir> ["YYYY-MM-DD HH:MM:SS+00"]
#
# Modes: host (tools on the machine) and compose (DOKTOK_DEPLOY_MODE=compose) - the SAME script on
# the Mac dev box and on the prod host (#745).
#
# Safety (#1133):
# - Exact canonical path matching only (no glob prefixes like ./storage/files* which redirected a
#   test restore into live /data/files). Live files are restored ONLY into the exact files_root;
#   staging restores go only to non-repo subdirectories under $BACKUP_DIR.
# - Compose data volume is mounted READ-WRITE only into the one-off backup-runner restore container
#   (via a temporary compose override that replaces /data/files:ro with /data/files:rw). Backend and
#   worker are stopped during a live files restore so the rw volume is never shared into backend.
# - A fail-safe trap restarts stopped services in deterministic order (db -> backend -> worker) on
#   failure; maintenance.flag is left ON and a failed restore.json sentinel is written either way
#   (a clear blocked state until a human inspects and removes maintenance.flag).
set -euo pipefail
cd "$(dirname "$0")/.."
source deploy/lib.sh

files_target="${1:?usage: restore.sh <files-target-dir> [pitr-time]}"
pitr="${2:-}"

case "$files_target" in
    *"*"*|*"?"*|*"["*|*$'\n'*)
        err "files target must be an exact path without glob characters: $files_target"
        exit 2 ;;
esac

mode="${DOKTOK_DEPLOY_MODE:-host}"
COMPOSE_FILES="${DOKTOK_COMPOSE_FILES:-docker-compose.prod.yml}"
COMPOSE_ENV_FILE="${DOKTOK_COMPOSE_ENV_FILE:-.env.production}"
compose=(docker compose)
for f in ${COMPOSE_FILES//,/ }; do
    compose+=(-f "$f")
done
compose+=(--env-file "$COMPOSE_ENV_FILE")

_realpath() {
    python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$1"
}

write_restore_state() {
    local state="$1" step="$2" detail="$3"
    mkdir -p "$STATUS_DIR"
    local tmp
    tmp="$(mktemp "${STATUS_DIR}/.restore.XXXXXX")"
    printf '{"state":"%s","step":"%s","detail":"%s","finished_at":"%s"}\n' \
        "$state" "$step" "$(_json_escape "$detail")" \
        "$([ "$state" = done ] || [ "$state" = failed ] && date -u +%Y-%m-%dT%H:%M:%SZ || true)" >"$tmp"
    mv -f "$tmp" "${STATUS_DIR}/restore.json"
    chmod 0644 "${STATUS_DIR}/restore.json"
}

if [ "$mode" = "compose" ]; then
    real_target="$(_realpath "$files_target")"
    real_files_root="$(_realpath "$FILES_ROOT")"
    real_backup_dir="$(_realpath "$BACKUP_DIR")"
    live_files=0
    if [ "$real_target" = "$real_files_root" ]; then
        runner_target="/data/files"
        live_files=1
    elif [[ "$real_target" == "$real_backup_dir"/* ]]; then
        rel="${real_target#"$real_backup_dir"/}"
        top="${rel%%/*}"
        case "$top" in
            pg|files|status|exports|restores)
                err "refusing to restore files into backup repository subdir '$top' under $BACKUP_DIR"
                exit 2 ;;
        esac
        runner_target="/backups/$rel"
    else
        err "in compose mode restore into the exact files_root ($FILES_ROOT) or a non-repo dir under $BACKUP_DIR"
        exit 1
    fi

    MAINT_FLAG="${STATUS_DIR}/maintenance.flag"
    stopped_db=0; stopped_backend=0; stopped_worker=0
    restore_ok=0
    override_yml=""

    cleanup() {
        local rc=$?
        [ -n "$override_yml" ] && rm -f "$override_yml"
        if [ "$restore_ok" = 1 ]; then
            return 0
        fi
        warn "restore did not complete - restarting stopped services in deterministic order (db -> backend -> worker)"
        local restart_ok=1
        if [ "$stopped_db" = 1 ]; then
            "${compose[@]}" up -d db || restart_ok=0
        fi
        if [ "$stopped_backend" = 1 ]; then
            "${compose[@]}" up -d backend || restart_ok=0
        fi
        if [ "$stopped_worker" = 1 ]; then
            "${compose[@]}" up -d worker || restart_ok=0
        fi
        mkdir -p "$STATUS_DIR"
        date -u +%Y-%m-%dT%H:%M:%SZ >"$MAINT_FLAG"
        chmod 0644 "$MAINT_FLAG" 2>/dev/null || true
        local msg="restore failed; Postgres/backend/worker restarted; maintenance mode left ON"
        if [ "$restart_ok" != 1 ]; then
            msg="restore failed and service restart INCOMPLETE; services may remain stopped and maintenance is ON"
        fi
        write_restore_state failed rollback "$msg"
        log_event restore failure false "compose restore failed"
        exit "${rc:-1}" 2>/dev/null || exit 1
    }
    trap cleanup EXIT
    trap 'exit 130' INT
    trap 'exit 143' TERM

    warn "this restores Postgres (stop it first) and files_root. Ctrl-C within 5s to abort."
    sleep 5
    mkdir -p "$STATUS_DIR"
    date -u +%Y-%m-%dT%H:%M:%SZ >"$MAINT_FLAG"
    chmod 0644 "$MAINT_FLAG"
    write_restore_state applying pg "pgBackRest restore in progress"

    # Log/lock dirs must exist for pgbackrest inside the container.
    "${compose[@]}" exec -u postgres -T db mkdir -p /var/lib/doktok/pg/log /var/lib/doktok/pg/lock 2>/dev/null || true

    # Stop backend/worker BEFORE db and BEFORE files restore so nothing writes concurrently and
    # the live files volume is never shared into a running backend while restored.
    if [ "$live_files" = 1 ] || [ "$stopped_backend" = 0 ]; then
        "${compose[@]}" stop backend
        stopped_backend=1
    fi
    "${compose[@]}" stop worker
    stopped_worker=1
    "${compose[@]}" stop db
    stopped_db=1

    pitr_args=()
    if [ -n "$pitr" ]; then
        pitr_args=(--type=time "--target=$pitr" --target-action=promote)
    fi
    "${compose[@]}" run --rm -u postgres --entrypoint pgbackrest db --stanza=doktok restore --delta \
        ${pitr_args[@]+"${pitr_args[@]}"}

    # Start db so dependent services can come up cleanly after files restore; files volume stays
    # rw ONLY in the one-off backup-runner override, never shared into a live backend.
    "${compose[@]}" up -d db
    stopped_db=0

    if [ "$live_files" = 1 ]; then
        override_yml="$(mktemp "${TMPDIR:-/tmp}/doktok-restore-rw.XXXXXX.yml")"
        cat >"$override_yml" <<'YAML'
services:
  backup-runner:
    volumes:
      - doktok-files:/data/files:rw
YAML
        "${compose[@]}" --profile tools -f "$override_yml" run --rm --no-deps backup-runner \
            deploy/restore-files.sh "$runner_target"
    else
        "${compose[@]}" --profile tools run --rm --no-deps backup-runner \
            deploy/restore-files.sh "$runner_target"
    fi

    "${compose[@]}" up -d backend
    stopped_backend=0
    "${compose[@]}" up -d worker
    stopped_worker=0

    rm -f "$MAINT_FLAG"
    write_restore_state done done "restore complete"
    log_event restore success true "compose restore complete"
    restore_ok=1
    ok "restore complete - run: doktok-worker repair"
    exit 0
fi

warn "this restores Postgres (stop it first) and files_root. Ctrl-C within 5s to abort."
sleep 5
MAINT_FLAG="${STATUS_DIR}/maintenance.flag"
mkdir -p "$STATUS_DIR"
date -u +%Y-%m-%dT%H:%M:%SZ >"$MAINT_FLAG"
chmod 0644 "$MAINT_FLAG"
write_restore_state applying pg "pgBackRest restore in progress"
./deploy/restore-pg.sh "$pitr"
./deploy/restore-files.sh "$files_target"
ok "restore complete - start the stack, then run: doktok-worker repair"
