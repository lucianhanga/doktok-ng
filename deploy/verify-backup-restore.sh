#!/usr/bin/env bash
#
# Isolated end-to-end cutover verification (never touches live DB, live files volume, or prod
# containers). Spins up ONE throwaway Postgres container on an ephemeral internal-only setup
# (no host port published), restores:
#   - test_local from local restic pg-restic snapshot
#   - test_azure from latest (or --date) Azure daily encrypted DB archive
# Optionally (--with-files) downloads Azure objects/ via azcopy into a scratch host dir and
# verifies blob count/bytes + SHA-256 of restored files against live source files.
# Cleans up the scratch container and scratch directory via trap ALWAYS (even on failure).
set -euo pipefail
set +x 2>/dev/null || true
cd "$(dirname "$0")/.."

usage() {
    cat <<'EOF'
Usage: deploy/verify-backup-restore.sh [--date YYYY-MM-DD] [--local-snapshot ID|latest]
                                      [--with-files] [--sample-hashes N] [--strict-counts]

Options:
  --with-files       Also azcopy-download objects/ (~11 GB) into scratch dir and verify hashes.
  --sample-hashes N  Hash only N random restored files (default 0 = hash ALL files).
  --strict-counts    Require exact equality of Azure-restored counts vs manifest table_counts.
EOF
}

DATE=""
LOCAL_SNAP="latest"
WITH_FILES=0
SAMPLE_HASHES=0
STRICT_COUNTS=0
while [ $# -gt 0 ]; do
    case "$1" in
        --date) DATE="${2:?--date needs YYYY-MM-DD}"; shift 2 ;;
        --local-snapshot) LOCAL_SNAP="${2:?--local-snapshot needs id}"; shift 2 ;;
        --with-files) WITH_FILES=1; shift ;;
        --sample-hashes) SAMPLE_HASHES="${2:?--sample-hashes needs N}"; shift 2 ;;
        --strict-counts) STRICT_COUNTS=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "unknown argument: $1" >&2; usage >&2; exit 2 ;;
    esac
done

: "${DOKTOK_RESTIC_PASSWORD:?set DOKTOK_RESTIC_PASSWORD (and DOKTOK_AZURE_SAS + DOKTOK_ARCHIVE_KEY)}"
: "${DOKTOK_AZURE_SAS:?set DOKTOK_AZURE_SAS}"
: "${DOKTOK_ARCHIVE_KEY:?set DOKTOK_ARCHIVE_KEY}"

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

SCRATCH_NAME="doktok-verify-pg-$(date +%s)-$$"
case "$SCRATCH_NAME" in
    doktok-verify-pg-*) ;;
    *) echo "unsafe scratch container name" >&2; exit 2 ;;
esac
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/doktok-verify.XXXXXX")"
chmod 0700 "$WORK_DIR"

cleanup() {
    local rc=$?
    trap - EXIT INT TERM
    case "${SCRATCH_NAME:-}" in
        doktok-verify-pg-*) docker rm -fv "$SCRATCH_NAME" >/dev/null 2>&1 || true ;;
    esac
    case "${WORK_DIR:-}" in
        */doktok-verify.*) [ -n "${WORK_DIR}" ] && rm -rf "$WORK_DIR" ;;
    esac
    exit "$rc"
}
trap cleanup EXIT INT TERM

# Pick scratch Postgres image matching prod (major version + extensions) unless overridden.
PG_IMAGE="${DOKTOK_VERIFY_PG_IMAGE:-}"
if [ -z "$PG_IMAGE" ]; then
    PG_IMAGE="$(docker inspect --format '{{.Config.Image}}' doktok-prod-db 2>/dev/null | head -1 || true)"
fi
PG_IMAGE="${PG_IMAGE:-pgvector/pgvector:pg17}"

SCRATCH_PW="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
echo "Starting isolated scratch Postgres container $SCRATCH_NAME (image: $PG_IMAGE, no host port published)..."
docker run -d --name "$SCRATCH_NAME" \
    -e POSTGRES_USER=postgres \
    -e "POSTGRES_PASSWORD=$SCRATCH_PW" \
    -e POSTGRES_DB=postgres \
    "$PG_IMAGE" >/dev/null

ready=0
for _ in $(seq 1 60); do
    if docker exec "$SCRATCH_NAME" pg_isready -U postgres >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 1
done
[ "$ready" -eq 1 ] || { echo "scratch Postgres did not become ready in 60s" >&2; exit 1; }

for dbname in test_local test_azure; do
    docker exec "$SCRATCH_NAME" psql -U postgres -d postgres -v ON_ERROR_STOP=1 \
        -c "CREATE DATABASE $dbname" >/dev/null
    docker exec "$SCRATCH_NAME" psql -U postgres -d "$dbname" -v ON_ERROR_STOP=1 \
        -c "CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS pg_trgm; CREATE EXTENSION IF NOT EXISTS unaccent;" >/dev/null
done

echo "== Restoring local restic snapshot '$LOCAL_SNAP' into test_local =="
python3 deploy/restore-backup.py local-pg \
    --snapshot "$LOCAL_SNAP" \
    --pg-container "$SCRATCH_NAME" --pg-db test_local --pg-user postgres \
    --confirm-restore-to "$SCRATCH_NAME"

echo "== Restoring Azure daily DB archive (date=${DATE:-latest}) into test_azure =="
python3 deploy/restore-backup.py azure \
    ${DATE:+--date "$DATE"} \
    --pg-container "$SCRATCH_NAME" --pg-db test_azure --pg-user postgres \
    --confirm-restore-to "$SCRATCH_NAME" \
    --scratch-dir "$WORK_DIR/db"

echo "== Verifying extensions, pg_isready, and table row counts =="
LIVE_PSQL_JSON="$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' "${compose[@]}" exec -T db psql)"
V_SCRATCH_CTR="$SCRATCH_NAME" V_LIVE_PSQL_JSON="$LIVE_PSQL_JSON" V_STRICT="$STRICT_COUNTS" python3 - <<'PY'
import importlib.util, json, os, subprocess, sys
from pathlib import Path

spec = importlib.util.spec_from_file_location("azure_db_manifest", str(Path("deploy/azure_db_manifest.py").resolve()))
mod = importlib.util.module_from_spec(spec)
sys.modules["azure_db_manifest"] = mod
spec.loader.exec_module(mod)

ctr = os.environ["V_SCRATCH_CTR"]
strict = os.environ["V_STRICT"] == "1"
live_psql = json.loads(os.environ["V_LIVE_PSQL_JSON"])

live = mod.query_table_counts(live_psql)
local = mod.query_table_counts(["docker", "exec", ctr, "psql"], pg_user="postgres", pg_db="test_local")
azure = mod.query_table_counts(["docker", "exec", ctr, "psql"], pg_user="postgres", pg_db="test_azure")

for db in ("test_local", "test_azure"):
    proc = subprocess.run(
        ["docker", "exec", ctr, "psql", "-U", "postgres", "-d", db, "-tAc",
         "SELECT extname FROM pg_extension WHERE extname IN ('vector','pg_trgm','unaccent')"],
        capture_output=True, text=True, check=False, input="",
    )
    exts = {ln.strip() for ln in proc.stdout.splitlines() if ln.strip()}
    missing = {"vector", "pg_trgm", "unaccent"} - exts
    if proc.returncode != 0 or missing:
        raise SystemExit(f"{db}: missing extensions {sorted(missing)}")

if subprocess.run(["docker", "exec", ctr, "pg_isready", "-U", "postgres"], capture_output=True).returncode != 0:
    raise SystemExit("scratch container pg_isready failed after restore")

sas = os.environ["DOKTOK_AZURE_SAS"]
blobs = sys.modules["azure_blob_io"].list_blobs("db/manifest-", sas)
names = sorted(b["name"] for b in blobs if b["name"].endswith(".json"))
manifest = sys.modules["azure_blob_io"].get_json(names[-1], sas)

print(f"{'table':28s} {'live':>10s} {'local':>10s} {'azure':>10s} {'manifest':>10s}")
for t in sorted(set(live) | set(local) | set(azure) | set(manifest["table_counts"])):
    print(f"{t:28s} {live.get(t, 0):10d} {local.get(t, 0):10d} {azure.get(t, 0):10d} {manifest['table_counts'].get(t, 0):10d}")

issues = mod.compare_table_counts(azure, manifest["table_counts"], strict=strict, tolerance_pct=0.02)
if live.get("documents", 0) > 0 and (local.get("documents", 0) == 0 or azure.get("documents", 0) == 0):
    issues.append("documents restored as 0 despite non-empty live DB")
if issues:
    for msg in issues:
        print("COUNT MISMATCH: " + msg, file=sys.stderr)
    raise SystemExit(1)
print("DB row counts and extensions verified OK")
PY

if [ "$WITH_FILES" -eq 1 ]; then
    echo "== Restoring Azure objects/ via azcopy into scratch dir and verifying hashes =="
    FILES_DEST="$WORK_DIR/files"
    mkdir -p "$FILES_DEST"
    python3 deploy/restore-backup.py azure ${DATE:+--date "$DATE"} \
        --files-dest "$FILES_DEST" --azcopy-bin "${AZCOPY_BIN:-/opt/doktok/bin/azcopy}"

    cid="$("${compose[@]}" ps -q backend 2>/dev/null | head -1 | tr -d '[:space:]')"
    [ -n "$cid" ] || { echo "cannot resolve backend container for live files comparison" >&2; exit 1; }
    LIVE_FILES_SRC="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/data/files"}}{{.Source}}{{end}}{{end}}' "$cid" | head -1)"
    V_FILES_DEST="$FILES_DEST" V_LIVE_FILES_SRC="$LIVE_FILES_SRC" V_SAMPLE="$SAMPLE_HASHES" python3 - <<'PY'
import hashlib, os, random, sys
from pathlib import Path
import importlib.util

spec = importlib.util.spec_from_file_location("azure_blob_io", str(Path("deploy/azure_blob_io.py").resolve()))
bio = importlib.util.module_from_spec(spec)
sys.modules["azure_blob_io"] = bio
spec.loader.exec_module(bio)

dest = Path(os.environ["V_FILES_DEST"])
live_root = Path(os.environ["V_LIVE_FILES_SRC"])
sample = int(os.environ["V_SAMPLE"])

blobs = [b for b in bio.list_blobs("objects/", os.environ["DOKTOK_AZURE_SAS"]) if not b["name"].endswith("/")]
files = [p for p in dest.rglob("*") if p.is_file()]
blob_bytes = sum(int(b["size"]) for b in blobs)
file_bytes = sum(p.stat().st_size for p in files)
print(f"objects/ blob count={len(blobs)} bytes={blob_bytes}; restored file count={len(files)} bytes={file_bytes}")
if len(blobs) != len(files) or blob_bytes != file_bytes:
    raise SystemExit("restored file count/bytes do not match Azure objects/ blob inventory")

candidates = sorted(files)
if sample > 0 and sample < len(candidates):
    candidates = random.Random(42).sample(candidates, sample)

def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

mismatches = 0
missing_live = 0
checked = 0
for p in candidates:
    rel = p.relative_to(dest)
    lp = live_root / rel
    if not lp.is_file():
        missing_live += 1
        continue
    checked += 1
    if sha(p) != sha(lp):
        mismatches += 1
        print(f"SHA-256 MISMATCH: {rel}", file=sys.stderr)
print(f"SHA-256 checked={checked} mismatches={mismatches} deleted_or_missing_in_live={missing_live} (sampled from {len(files)})")
if mismatches > 0:
    raise SystemExit("file SHA-256 verification failed")
PY
else
    echo "(files content download skipped; pass --with-files for full objects/ restore + SHA-256 verification)"
fi

echo "ISOLATED BACKUP VERIFICATION PASSED"
