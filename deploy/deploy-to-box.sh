#!/usr/bin/env bash
#
# One-shot deploy of the current working tree to a remote compose box (M11/M12). Rsyncs the source,
# rebuilds the images on the box with live build progress, recreates the changed services, and shows
# the resulting health. Idempotent and safe to re-run.
#
# Prerequisite: the box must already have /opt/doktok/.env.production (the secrets file). It is a
# one-time manual bootstrap (gitignored + skipped by rsync, so this never creates it); see
# docs/operations/deploy-fresh-box-runbook.md section 3. This script fails fast if it is missing.
#
# Config (env vars, all have defaults so a bare `make deploy-box` works):
#   DOKTOK_BOX_HOST   ssh target           (default lh@192.168.1.10)
#   DOKTOK_BOX_KEY    ssh private key path  (default the on-prem N95 key)
#   DOKTOK_BOX_DIR    remote deploy dir     (default /opt/doktok)
#   DOKTOK_BOX_SERVICES  images to rebuild  (default "backend caddy worker backup-runner")
#   DOKTOK_BOX_NO_BUILD=1  skip the rebuild (just rsync + up -d; for deploy/*.sh-only changes)
set -euo pipefail
cd "$(dirname "$0")/.."
source deploy/lib.sh  # ok()/warn()/err() colour helpers: green=success, red=failure, yellow=warning

# Transfer list = tracked files ONLY, additionally filtered so local secrets (.env, .env.* except
# *.example), backup repos (backups*, backups.azure-restore), logs and local agent metadata (.kimi)
# can NEVER be shipped over an existing /opt/doktok on the box (#1133). NUL-separated on stdout.
deploy_file_list() {
    git ls-files -z --cached | python3 -c '
import sys
for raw in sys.stdin.buffer.read().split(b"\0"):
    if not raw:
        continue
    p = raw.decode("utf-8", "surrogateescape")
    parts = p.split("/")
    top, name = parts[0], parts[-1]
    if top in (".git", ".kimi", ".claude", "node_modules", ".venv"):
        continue
    if top.startswith("backups"):
        continue
    if name == ".env" or (name.startswith(".env") and not name.endswith(".example")):
        continue
    if name == ".DS_Store" or name.endswith(".log"):
        continue
    sys.stdout.buffer.write(p.encode("utf-8", "surrogateescape") + b"\0")
'
}

if [ "${1:-}" = "--print-files" ]; then
    deploy_file_list
    exit 0
fi

HOST="${DOKTOK_BOX_HOST:-lh@192.168.1.10}"
KEY="${DOKTOK_BOX_KEY:-$HOME/Library/CloudStorage/OneDrive-Personal/Documents/paperless/ssh.keys/onprem.paperless.hostT0003.pem}"
DIR="${DOKTOK_BOX_DIR:-/opt/doktok}"
SERVICES="${DOKTOK_BOX_SERVICES:-backend caddy worker backup-runner}"
COMPOSE="docker compose -f docker-compose.prod.yml --env-file .env.production"

[ -f "$KEY" ] || {
    err "ssh key not found: $KEY (set DOKTOK_BOX_KEY)"
    exit 1
}

warn "deploying $(git rev-parse --short HEAD 2>/dev/null || echo 'working tree') -> ${HOST}:${DIR}"

# Pre-flight: probe the box once and distinguish three outcomes from a single SSH call - reachable +
# file present (proceed), reachable + file absent (the one-time secrets bootstrap is missing), or
# unreachable (network/host/key). A bare `ssh ... test -f` cannot tell "connection failed" from
# "file not found" (both exit non-zero), which misreports an offline box as a missing .env.production.
probe="$(ssh -i "$KEY" -o ConnectTimeout=10 -o BatchMode=yes "$HOST" \
    "test -f '${DIR}/.env.production' && echo __ENV_PRESENT__ || echo __ENV_ABSENT__" 2>/dev/null || true)"
case "$probe" in
*__ENV_PRESENT__*) ;; # reachable and bootstrapped - go
*__ENV_ABSENT__*)
    err "missing ${HOST}:${DIR}/.env.production"
    err "create it once on the box (cp .env.production.example .env.production; fill secrets; chmod 600)"
    err "see docs/operations/deploy-fresh-box-runbook.md section 3"
    exit 1
    ;;
*)
    err "cannot reach ${HOST} over SSH (no response)."
    err "check the box is powered on and on the network, the host/key are right, then retry."
    exit 1
    ;;
esac

# 1. Sync source. Ship tracked files only via --files-from so untracked .env / local backup repos
#    (backups*/restic keys) / *.log / .kimi are NEVER copied onto the box. Tracked .env.production.example
#    ships; .env / .env.* (non-example) and .env.production never appear in the list at all.
ok "[1/4] rsync tracked source files"
deploy_file_list | rsync -az --files-from=- --from0 \
    --exclude '.git' --exclude 'node_modules' --exclude '.venv' --exclude 'dist' \
    --exclude '__pycache__' --exclude '*.pyc' --exclude 'storage/files' \
    --exclude '.DS_Store' --exclude '.env.production' --exclude '.env' \
    -e "ssh -i $KEY" ./ "${HOST}:${DIR}/"

# 2. Rebuild images on the box with live BuildKit progress (ssh -t = a TTY so the progress renders).
if [ "${DOKTOK_BOX_NO_BUILD:-0}" = "1" ]; then
    warn "[2/4] build skipped (DOKTOK_BOX_NO_BUILD=1)"
else
    ok "[2/4] rebuild images on box: ${SERVICES}"
    ssh -t -i "$KEY" "$HOST" "cd '$DIR' && $COMPOSE build ${SERVICES}"
fi

# 3. Apply: up -d recreates only services whose image or config actually changed.
ok "[3/4] recreate changed services"
ssh -i "$KEY" "$HOST" "cd '$DIR' && $COMPOSE up -d"

# 4. Show health.
ok "[4/4] stack status"
ssh -i "$KEY" "$HOST" "cd '$DIR' && $COMPOSE ps"

ok "deploy complete -> ${HOST}:${DIR}"
