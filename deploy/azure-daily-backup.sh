#!/usr/bin/env bash
#
# Daily Azure backup (03:30 timer):
#   2a. Files: azcopy sync of each tenant's docs.active -> objects/<tenant>/docs.active
#       (versioned plain PDF/file blobs, thumbnails excluded, never deletes in Azure).
#   2b. DB: pg_dump custom -> zstd -6 -> openssl AES-256-CBC (PBKDF2, 200k iters) -> streamed
#       directly into Azure block blobs in db/ via azure_blob_io.py (NO local staging, NO /tmp
#       archives, NO Azure DELETE) + db/manifest-<TS>.json with table counts + SHA-256.
# SAS (rcwl, no Delete) comes from DOKTOK_AZURE_SAS; archive key from DOKTOK_ARCHIVE_KEY.
set -euo pipefail
set +x 2>/dev/null || true
cd "$(dirname "$0")/.."
source deploy/lib.sh

if ! acquire_backup_lock; then
    exit 0
fi

AZURE_ACCOUNT="${DOKTOK_AZURE_ACCOUNT:-}"
AZURE_CONTAINER="${DOKTOK_AZURE_CONTAINER:-doktok-backups}"
AZCOPY_BIN="${AZCOPY_BIN:-/opt/doktok/bin/azcopy}"

_clean_detail() {
    local s="$1"
    s="${s//\\/ }"
    s="${s//\"/\'}"
    if [ -n "${DOKTOK_AZURE_SAS:-}" ]; then
        s="${s//"$DOKTOK_AZURE_SAS"/***}"
    fi
    if [ -n "${DOKTOK_ARCHIVE_KEY:-}" ]; then
        s="${s//"$DOKTOK_ARCHIVE_KEY"/***}"
    fi
    printf '%s' "${s:0:220}"
}

record_offsite() {
    local ok_bool="$1" detail="$2" extra="$3" event
    detail="$(_clean_detail "$detail")"
    write_status offsite "$ok_bool" "$detail" "$extra"
    if [ "$ok_bool" = "true" ]; then
        event="success"
    else
        event="failure"
    fi
    log_event offsite "$event" "$ok_bool" "$detail" "$extra" || true
}

for pair in \
    "DOKTOK_AZURE_SAS:${DOKTOK_AZURE_SAS:-}" \
    "DOKTOK_AZURE_ACCOUNT:$AZURE_ACCOUNT" \
    "DOKTOK_ARCHIVE_KEY:${DOKTOK_ARCHIVE_KEY:-}"; do
    name="${pair%%:*}"
    val="${pair#*:}"
    if [ -z "$val" ]; then
        record_offsite false "azure daily backup failed: $name is not set" '"files_sync_ok":false,"db_archive_ok":false'
        err "azure daily backup FAILED: $name is not set"
        exit 1
    fi
done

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

SAS_CLEAN="${DOKTOK_AZURE_SAS#\?}"
BASE_WEB="${DOKTOK_AZURE_BASE_URL:-https://${AZURE_ACCOUNT}.blob.core.windows.net}"
BASE_WEB="${BASE_WEB%/}"
if [ -n "${DOKTOK_AZURE_BASE_URL:-}" ]; then
    # Local/emulator override base already points at container root.
    CONT_BASE="$BASE_WEB"
else
    CONT_BASE="${BASE_WEB}/${AZURE_CONTAINER}"
fi

# ---------------- Leg 2a: files object sync via AzCopy ----------------
files_ok=false
files_detail=""
tenants_ok=0
tenants_failed=0
files_bytes=0

_files_sync() {
    local az_bin="$AZCOPY_BIN"
    if [ -x "$az_bin" ]; then
        :
    elif command -v "$az_bin" >/dev/null 2>&1; then
        az_bin="$(command -v "$az_bin")"
    else
        echo "azcopy binary not found or not executable: $az_bin (set AZCOPY_BIN)" >&2
        echo "RESULT|0|0|0"
        return 1
    fi

    local src_root
    if [ -n "${DOKTOK_FILES_SOURCE:-}" ]; then
        src_root="$DOKTOK_FILES_SOURCE"
    else
        local cid
        cid="$("${compose[@]}" ps -q backend 2>/dev/null | head -1 | tr -d '[:space:]')"
        if [ -z "$cid" ]; then
            echo "could not resolve compose backend container to locate /data/files volume" >&2
            echo "RESULT|0|0|0"
            return 1
        fi
        src_root="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/data/files"}}{{.Source}}{{end}}{{end}}' "$cid" 2>/dev/null | head -1)"
    fi
    if [ -z "$src_root" ] || [ ! -d "$src_root" ]; then
        echo "files source root does not exist or is unreadable: ${src_root:-<empty>}" >&2
        echo "RESULT|0|0|0"
        return 1
    fi

    local found=0 docs_dir tenant dest_base dest az_out rc safe_out tbytes
    local t_ok=0 t_fail=0 t_bytes=0
    for docs_dir in "$src_root"/*/docs.active; do
        [ -d "$docs_dir" ] || continue
        [ -n "$(find "$docs_dir" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null)" ] || continue
        found=$((found + 1))
        tenant="$(basename "$(dirname "$docs_dir")")"
        dest_base="${CONT_BASE}/objects/${tenant}/docs.active"
        dest="${dest_base}?${SAS_CLEAN}"
        if az_out="$("$az_bin" sync "$docs_dir" "$dest" \
            --recursive=true \
            --delete-destination=false \
            --overwrite=true \
            --exclude-regex='(^|/)thumbnails(/|$)' \
            --exclude-pattern='.DS_Store;Thumbs.db' 2>&1)"; then
            t_ok=$((t_ok + 1))
            tbytes="$(python3 -c '
import os, sys
total = 0
for root, dirs, files in os.walk(sys.argv[1]):
    dirs[:] = [d for d in dirs if d != "thumbnails"]
    for f in files:
        try:
            total += os.path.getsize(os.path.join(root, f))
        except OSError:
            pass
print(total)
' "$docs_dir" || echo 0)"
            t_bytes=$((t_bytes + ${tbytes:-0}))
        else
            rc=$?
            t_fail=$((t_fail + 1))
            safe_out="${az_out//"$DOKTOK_AZURE_SAS"/***}"
            safe_out="$(printf '%s\n' "$safe_out" | sed -E 's/(sig=)[^&[:space:]]+/\1***/g')"
            echo "azcopy sync failed for tenant $tenant (rc=$rc): $(printf '%s\n' "$safe_out" | tail -n 3)" >&2
        fi
    done
    echo "RESULT|${t_ok}|${t_fail}|${t_bytes}"
    if [ "$found" -eq 0 ] || [ "$t_fail" -gt 0 ] || [ "$t_ok" -eq 0 ]; then
        [ "$found" -eq 0 ] && echo "no tenant docs.active directories found under $src_root" >&2
        return 1
    fi
    return 0
}

files_rc=0
files_out="$(_files_sync 2>&1)" || files_rc=$?
res_line="${files_out##*$'\n'}"
case "$res_line" in
    RESULT\|*)
        rest="${res_line#RESULT|}"
        tenants_ok="${rest%%|*}"
        rest="${rest#*|}"
        tenants_failed="${rest%%|*}"
        files_bytes="${rest#*|}"
        ;;
    *)
        files_rc=1
        ;;
esac
case "$tenants_ok" in ''|*[!0-9]*) tenants_ok=0 ;; esac
case "$tenants_failed" in ''|*[!0-9]*) tenants_failed=0 ;; esac
case "$files_bytes" in ''|*[!0-9]*) files_bytes=0 ;; esac

if [ "$files_rc" -eq 0 ] && [ "$tenants_failed" -eq 0 ] && [ "$tenants_ok" -gt 0 ]; then
    files_ok=true
    files_detail="objects sync ok (${tenants_ok} tenants)"
else
    files_ok=false
    files_detail="objects sync failed (${tenants_failed} tenants failed): $(printf '%s' "$files_out" | grep -v '^RESULT|' | tail -n 1)"
fi

# ---------------- Leg 2b: DB encrypted archive streamed to Azure ----------------
db_ok=false
db_detail=""
TS="$(date -u +%Y-%m-%dT%H%M%SZ)"
PG_BLOB="db/pg-${TS}.pgdump.zst.enc"
MANIFEST_BLOB="db/manifest-${TS}.json"
psql_cmd_json="$(python3 -c 'import json,sys; print(json.dumps(sys.argv[1:]))' "${compose[@]}" exec -T db psql)"

if upload_summary="$(
    set -o pipefail
    export ARCHIVE_PASS="$DOKTOK_ARCHIVE_KEY"
    "${compose[@]}" exec -T db pg_dump -U doktok -d doktok --format=custom --compress=0 \
        | zstd -T0 -6 \
        | openssl enc -aes-256-cbc -pbkdf2 -iter 200000 -salt -pass env:ARCHIVE_PASS \
        | python3 deploy/azure_blob_io.py upload-stream \
            --account "$AZURE_ACCOUNT" --container "$AZURE_CONTAINER" \
            --blob "$PG_BLOB" --sas-env DOKTOK_AZURE_SAS
)"; then
    if manifest_out="$(printf '%s' "$upload_summary" | python3 deploy/azure_db_manifest.py \
        --account "$AZURE_ACCOUNT" --container "$AZURE_CONTAINER" \
        --manifest-blob "$MANIFEST_BLOB" --archive-blob "$PG_BLOB" \
        --sas-env DOKTOK_AZURE_SAS --psql-cmd-json "$psql_cmd_json" --archive-summary-stdin)"; then
        db_ok=true
        pg_bytes="$(printf '%s' "$upload_summary" | python3 -c 'import json,sys; print(json.load(sys.stdin)["bytes"])')"
        db_detail="db archive ok (${PG_BLOB}, ${pg_bytes} bytes)"
    else
        db_detail="db archive manifest upload failed for ${MANIFEST_BLOB}"
        printf '%s\n' "$manifest_out" | tail -n 5 >&2
    fi
else
    db_detail="db archive stream/upload failed for ${PG_BLOB}"
    err "$db_detail"
fi

extra="\"files_sync_ok\":${files_ok},\"db_archive_ok\":${db_ok},\"files_synced_bytes\":${files_bytes}"
if [ "$files_ok" = "true" ] && [ "$db_ok" = "true" ]; then
    record_offsite true "${files_detail}; ${db_detail}" "$extra"
    ok "azure daily backup complete"
    exit 0
fi

record_offsite false "azure daily backup partial/failed: ${files_detail}; ${db_detail}" "$extra"
exit 1
