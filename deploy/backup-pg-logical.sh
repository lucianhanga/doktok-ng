#!/usr/bin/env bash
#
# Weekly LOGICAL safety-net dump (M12 #355). pgBackRest physical+WAL is the low-RPO primary; this is
# a portable, corruption- and cross-major-version-independent escape hatch (custom-format pg_dump)
# kept alongside it. Staged into the local repo folder; pruned to the last few.
#
# Security (#1140 M2, M9): umask 077 + explicit chmod 0600 from the moment the dump is created (a
# logical dump contains every table's plaintext rows), root-only output dir, and DB password via
# PGPASSWORD env (never on psql/pg_dump argv). In compose mode pg_dump runs INSIDE the db container
# (no published host DB port needed, no password on host argv) and streams to the 0600 host file.
#
# Env: DOKTOK_DATABASE_URL (host mode), DOKTOK_BACKUP_DIR, DOKTOK_DEPLOY_MODE. Run weekly via systemd.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
source deploy/lib.sh

# Shared backup lock (#1229): skip cleanly (exit 0) on overlap; nested scripts inherit marker.
if ! acquire_backup_lock; then
    exit 0
fi

trap 'err "logical pg_dump FAILED"; exit 1' ERR

out="${PG_DIR}/logical"
mkdir -p "$out"
chmod 700 "$out" 2>/dev/null || true
ts="$(date -u +%Y%m%dT%H%M%SZ)"
dump="${out}/doktok-${ts}.dump"

# Pre-create 0600 before pg_dump opens it so the file is never 0644 even for an instant.
install -m 600 /dev/null "$dump"

mode="${DOKTOK_DEPLOY_MODE:-host}"
if [ "$mode" = "compose" ]; then
    COMPOSE_FILES="${DOKTOK_COMPOSE_FILES:-docker-compose.prod.yml}"
    COMPOSE_ENV_FILE="${DOKTOK_COMPOSE_ENV_FILE:-.env.production}"
    compose=(docker compose)
    for f in ${COMPOSE_FILES//,/ }; do
        compose+=(-f "$f")
    done
    compose+=(--env-file "$COMPOSE_ENV_FILE")
    echo "logical pg_dump (compose, custom format) -> ${dump}"
    "${compose[@]}" exec -T db pg_dump -U doktok -d doktok --format=custom --clean --if-exists >"$dump"
else
    require pg_dump
    echo "logical pg_dump (custom format) -> ${dump}"
    _pg_run pg_dump --format=custom --clean --if-exists -f "$dump"
fi
chmod 600 "$dump"
# Keep the last 4 weekly dumps.
ls -1t "$out"/doktok-*.dump 2>/dev/null | tail -n +5 | xargs -r rm -f

ok "logical dump complete ($(du -h "$dump" | cut -f1))"
