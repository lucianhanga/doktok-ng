#!/usr/bin/env bash
#
# Scheduled + on-demand restore drill against ACTIVE backups (#1347, replaces retired legacy
# stanza drill). Proves backups actually restore into throwaway, isolated targets while NEVER touching
# the live DB, live files volume, or prod containers:
#   - local scope: restores a pg-restic snapshot (default latest, or --local-snapshot) into scratch
#     Postgres db drill_local via deploy/restore-backup.py local-pg. Verifies local files snapshot
#     entries + bounded restic-dump SHA-256 sample against live volume inside one throwaway
#     backup-runner container (or full restore into scratch with --with-files).
#   - azure scope: restores encrypted daily DB archive into scratch db drill_azure via
#     deploy/restore-backup.py azure (SHA-256 verified + decrypted there), compares table_counts
#     against the chosen db/manifest-*.json via azure_db_manifest.py, and verifies bounded Azure
#     objects/ sample downloads (size/SHA-256) or full --files-dest download with --with-files.
#
# Never writes ok=true unless EVERY requested leg passed. Always cleans scratch container and
# scratch dir via EXIT trap. Writes drill.json via write_status + log_event drill drill_pass/drill_fail.
set -uo pipefail
set +x 2>/dev/null || true
cd "$(dirname "$0")/.."
source deploy/lib.sh
source deploy/lib-drill-verify.sh

usage() {
    cat <<'EOF'
Usage: deploy/restore-drill.sh [--scope local|azure|all] [--date YYYY-MM-DD|YYYY-MM-DDTHHMMSSZ]
                              [--local-snapshot ID|latest] [--local-files-snapshot ID|latest]
                              [--sample-hashes N] [--with-files] [--request-json PATH]
EOF
}

SCOPE="all"
DATE=""
LOCAL_SNAP="latest"
LOCAL_FILES_SNAP="${DOKTOK_DRILL_FILES_SNAPSHOT:-latest}"
SAMPLE_HASHES=50
WITH_FILES=0
REQUEST_JSON=""

# Pass 1: optional --request-json supplies safe defaults via python json.load.
argv=("$@")
REQUEST_JSON=""
for ((idx = 0; idx < ${#argv[@]}; idx++)); do
    if [ "${argv[$idx]}" = "--request-json" ] && [ $((idx + 1)) -lt ${#argv[@]} ]; then
        REQUEST_JSON="${argv[$((idx + 1))]}"
    fi
done

if [ -n "$REQUEST_JSON" ] && [ -f "$REQUEST_JSON" ] && [ -r "$REQUEST_JSON" ]; then
    if ! REQ_DEFAULTS="$(python3 - "$REQUEST_JSON" <<'PY'
import json, re, sys
from pathlib import Path
try:
    raw = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
except Exception:
    raw = {}
if not isinstance(raw, dict):
    raw = {}
scope = raw.get("scope")
print(scope if scope in ("local", "azure", "all") else "all")
date = raw.get("date")
ok_date = isinstance(date, str) and bool(
    re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date)
    or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{6}Z", date)
)
print(date if ok_date else "")
ls = raw.get("local_snapshot")
print(ls if isinstance(ls, str) and (ls == "latest" or re.fullmatch(r"[0-9a-f]{8,64}", ls)) else "latest")
PY
)"; then
        REQ_DEFAULTS="all

latest"
    fi
    SCOPE="$(sed -n '1p' <<<"$REQ_DEFAULTS")"
    DATE="$(sed -n '2p' <<<"$REQ_DEFAULTS")"
    LOCAL_SNAP="$(sed -n '3p' <<<"$REQ_DEFAULTS")"
    [ -n "$LOCAL_SNAP" ] || LOCAL_SNAP="latest"
fi

# Pass 2: explicit CLI flags override request defaults.
while [ $# -gt 0 ]; do
    case "$1" in
        --scope) SCOPE="${2:?--scope needs local|azure|all}"; shift 2 ;;
        --date) DATE="${2:?--date needs YYYY-MM-DD or TS}"; shift 2 ;;
        --local-snapshot) LOCAL_SNAP="${2:?--local-snapshot needs id}"; shift 2 ;;
        --local-files-snapshot) LOCAL_FILES_SNAP="${2:?needs id}"; shift 2 ;;
        --sample-hashes) SAMPLE_HASHES="${2:?--sample-hashes needs N}"; shift 2 ;;
        --with-files) WITH_FILES=1; shift ;;
        --request-json) REQUEST_JSON="${2:-}"; shift 2 ;;
        -h|--help) usage; exit 0 ;;
        *) err "unknown argument: $1"; usage >&2; exit 2 ;;
    esac
done

case "$SCOPE" in local|azure|all) ;; *) err "invalid --scope"; exit 2 ;; esac
[[ "$SAMPLE_HASHES" =~ ^[0-9]+$ ]] || { err "invalid --sample-hashes"; exit 2; }
if [ -n "$DATE" ]; then
    [[ "$DATE" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}(T[0-9]{6}Z)?$ ]] || { err "invalid --date"; exit 2; }
fi
if [ "$LOCAL_SNAP" != "latest" ]; then
    [[ "$LOCAL_SNAP" =~ ^[0-9a-f]{8,64}$ ]] || { err "invalid --local-snapshot"; exit 2; }
fi
if [ "$LOCAL_FILES_SNAP" != "latest" ]; then
    [[ "$LOCAL_FILES_SNAP" =~ ^[0-9a-f]{8,64}$ ]] || { err "invalid --local-files-snapshot"; exit 2; }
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
export DOKTOK_COMPOSE_ENV_FILE="$COMPOSE_ENV_FILE"
compose=(docker compose)
for f in ${COMPOSE_FILES//,/ }; do
    compose+=(-f "$f")
done
compose+=(--env-file "$COMPOSE_ENV_FILE")

PG_REPO_C="${DOKTOK_PG_RESTIC_REPO:-/backups/pg-restic}"
FILES_REPO_C="${DOKTOK_FILES_RESTIC_REPO:-/backups/files}"

mkdir -p "$STATUS_DIR"
STATUS_DIR="$(cd "$STATUS_DIR" && pwd)"

# Never drill concurrently with a restore/maintenance window; touch nothing (no scratch/prod calls).
if [ -f "${STATUS_DIR}/maintenance.flag" ]; then
    write_status drill false "maintenance active - drill skipped"
    log_event drill drill_fail false "maintenance active - drill skipped"
    err "drill skipped: maintenance active"
    exit 1
fi

# Internal drill lock (distinct file from /run/doktok-restore-drill.lock which the ondemand systemd
# unit already holds via outer /usr/bin/flock - separate open descriptions on the same path would
# self-conflict).
DRILL_LOCK_FILE="${DOKTOK_DRILL_LOCK_FILE:-${STATUS_DIR}/.drill-run.lock}"
exec 6>"$DRILL_LOCK_FILE"
if command -v flock >/dev/null 2>&1; then
    if ! flock -n 6; then
        write_status drill false "another restore drill is already running"
        log_event drill drill_fail false "another restore drill is already running"
        exit 1
    fi
fi

SCRATCH_NAME="doktok-drill-pg-$(date +%s)-$$"
case "$SCRATCH_NAME" in
    doktok-drill-pg-*) ;;
    *) echo "unsafe scratch container name" >&2; exit 2 ;;
esac
WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/doktok-drill.XXXXXX")"
chmod 0700 "$WORK_DIR"
drill_t0_ms="$(python3 -c 'import time; print(int(time.time() * 1000))')"

cleanup() {
    local rc=$?
    trap - EXIT INT TERM
    case "${SCRATCH_NAME:-}" in
        doktok-drill-pg-*) docker rm -fv "$SCRATCH_NAME" >/dev/null 2>&1 || true ;;
    esac
    case "${WORK_DIR:-}" in
        */doktok-drill.*) [ -n "${WORK_DIR}" ] && rm -rf -- "$WORK_DIR" ;;
    esac
    exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

PG_IMAGE=""
SCRATCH_STARTED=0
SCRATCH_SETUP_REASON=""

setup_scratch() {
    SCRATCH_SETUP_REASON=""
    PG_IMAGE="${DOKTOK_DRILL_PG_IMAGE:-}"
    if [ -z "$PG_IMAGE" ]; then
        PG_IMAGE="$(docker inspect --format '{{.Config.Image}}' doktok-prod-db 2>/dev/null | head -1 || true)"
    fi
    if [ -z "$PG_IMAGE" ]; then
        local db_cid
        db_cid="$("${compose[@]}" ps -q db 2>/dev/null | head -1 || true)"
        if [ -n "$db_cid" ]; then
            PG_IMAGE="$(docker inspect --format '{{.Config.Image}}' "$db_cid" 2>/dev/null || true)"
        fi
    fi
    PG_IMAGE="${PG_IMAGE:-pgvector/pgvector:pg17}"

    # Name-only -e POSTGRES_PASSWORD keeps the password off docker argv; docker CLI forwards the
    # shell's POSTGRES_PASSWORD variable, so export it explicitly from DRILL_PG_PASS and unset
    # right after docker run.
    DRILL_PG_PASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
    POSTGRES_PASSWORD="$DRILL_PG_PASS"
    export POSTGRES_PASSWORD
    if ! docker run -d --name "$SCRATCH_NAME" \
        -e POSTGRES_USER=postgres \
        -e POSTGRES_PASSWORD \
        -e POSTGRES_DB=postgres \
        "$PG_IMAGE" >/dev/null; then
        unset POSTGRES_PASSWORD
        SCRATCH_SETUP_REASON="scratch container start failed"
        return 1
    fi
    unset POSTGRES_PASSWORD
    SCRATCH_STARTED=1

    local ready=0 _attempt running
    for _attempt in $(seq 1 60); do
        if docker exec "$SCRATCH_NAME" pg_isready -U postgres >/dev/null 2>&1; then
            ready=1
            break
        fi
        running="$(docker inspect --format '{{.State.Running}}' "$SCRATCH_NAME" 2>/dev/null | tr -d '[:space:]' || true)"
        if [ "$running" = "false" ]; then
            SCRATCH_SETUP_REASON="scratch postgres exited before ready"
            docker logs --tail 30 "$SCRATCH_NAME" >&2 || true
            return 1
        fi
        sleep "${DOKTOK_DRILL_PG_WAIT_SLEEP:-1}"
    done
    if [ "$ready" != "1" ]; then
        SCRATCH_SETUP_REASON="scratch postgres not ready within timeout"
        docker logs --tail 30 "$SCRATCH_NAME" >&2 || true
        return 1
    fi

    local dbname
    if [ "$SCOPE" != "azure" ]; then
        dbname="drill_local"
        if ! docker exec "$SCRATCH_NAME" psql -U postgres -d postgres -v ON_ERROR_STOP=1 \
            -c "CREATE DATABASE $dbname" >/dev/null 2>&1; then
            SCRATCH_SETUP_REASON="create database $dbname failed"
            return 1
        fi
    fi
    if [ "$SCOPE" != "local" ]; then
        dbname="drill_azure"
        if ! docker exec "$SCRATCH_NAME" psql -U postgres -d postgres -v ON_ERROR_STOP=1 \
            -c "CREATE DATABASE $dbname" >/dev/null 2>&1; then
            SCRATCH_SETUP_REASON="create database $dbname failed"
            return 1
        fi
    fi
    return 0
}

# Optional live files mount source on host (for --with-files SHA-256 comparison). Never fails.
live_files_source_dir() {
    local cid src
    cid="$("${compose[@]}" ps -q backend 2>/dev/null | head -1 | tr -d '[:space:]')"
    [ -n "$cid" ] || return 0
    src="$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/data/files"}}{{.Source}}{{end}}{{end}}' "$cid" 2>/dev/null | head -1 || true)"
    printf '%s' "$src"
}

LOCAL_REASON=""
LOCAL_FILES_COUNT=0

run_local_leg() {
    LOCAL_REASON=""
    LOCAL_FILES_COUNT=0
    if [ -z "${DOKTOK_RESTIC_PASSWORD:-}" ]; then
        LOCAL_REASON="missing_restic_password"
        return 1
    fi
    export RESTIC_PASSWORD="$DOKTOK_RESTIC_PASSWORD"

    python3 deploy/restore-backup.py local-pg \
        --snapshot "$LOCAL_SNAP" --pg-repo "$PG_REPO_C" \
        --pg-container "$SCRATCH_NAME" --pg-db drill_local --pg-user postgres \
        --confirm-restore-to "$SCRATCH_NAME" >"$WORK_DIR/local_pg.out" 2>"$WORK_DIR/local_pg.err" \
        || { LOCAL_REASON="db_restore"; return 1; }

    local doc_count
    doc_count="$(docker exec "$SCRATCH_NAME" psql -U postgres -d drill_local -tAc \
        "SELECT count(*) FROM documents" 2>/dev/null | tr -d '[:space:]' || true)"
    [[ "$doc_count" =~ ^[0-9]+$ ]] || { LOCAL_REASON="scratch_count_query"; return 1; }

    if [ "$WITH_FILES" = "1" ]; then
        local files_dest="$WORK_DIR/local_files_full"
        python3 deploy/restore-backup.py local-files \
            --snapshot "$LOCAL_FILES_SNAP" --files-repo "$FILES_REPO_C" \
            --target-dir "$files_dest" >"$WORK_DIR/local_files.out" 2>"$WORK_DIR/local_files.err" \
            || { LOCAL_REASON="files_restore"; return 1; }
        local live_dir vjson verified
        live_dir="$(live_files_source_dir)"
        if ! vjson="$(python3 deploy/recovery_helpers.py verify-restored-files \
            --dest-root "$files_dest" --sample "$SAMPLE_HASHES" --live-files-dir "$live_dir" 2>"$WORK_DIR/lf_verify.err")"; then
            LOCAL_REASON="files_verify"
            return 1
        fi
        verified="$(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(d["restored_files"] if int(d["hashes_checked"]) == 0 else d["hashes_checked"])' "$vjson")"
        LOCAL_FILES_COUNT="$verified"
        return 0
    fi

    # Bounded default: snapshot exists + restic ls entry count + sampled restic dump SHA-256 vs live
    # volume file bytes (inside ONE throwaway backup-runner container; /data/files mounted ro there).
    local sample_out
    sample_out="$("${compose[@]}" run --rm -T -e RESTIC_PASSWORD backup-runner bash -s -- \
        "$FILES_REPO_C" "$LOCAL_FILES_SNAP" "$SAMPLE_HASHES" 2>"$WORK_DIR/local_sample.err" <<'INNER_EOF'
set -uo pipefail
repo="$1"; snap="$2"; sample="$3"
restic -r "$repo" snapshots "$snap" --json >/dev/null 2>&1 || exit 3
tmp_list="$(mktemp)" || exit 4
trap 'rm -f "$tmp_list"' EXIT
restic -r "$repo" ls "$snap" >"$tmp_list" 2>/dev/null || exit 5
total="$(grep -c '^/' "$tmp_list" || true)"
all=()
while IFS= read -r line; do
    [ -n "$line" ] && all+=("$line")
done < <(grep '^/' "$tmp_list" | sort)
n="${#all[@]}"
checked=0; matched=0; mismatch=0
if [ "$sample" -gt 0 ] && [ "$n" -gt 0 ]; then
    count_target="$sample"
    [ "$n" -lt "$sample" ] && count_target="$n"
    step=$(( n / count_target ))
    [ "$step" -lt 1 ] && step=1
    idx=0; taken=0
    while [ "$taken" -lt "$count_target" ] && [ "$idx" -lt "$n" ]; do
        p="${all[$idx]}"
        if restic -r "$repo" dump "$snap" "$p" >"$tmp_list.dump" 2>/dev/null && [ -s "$tmp_list.dump" ]; then
            h_repo="$(sha256sum "$tmp_list.dump" | cut -d' ' -f1)"
            h_live=""
            if [ -f "$p" ]; then h_live="$(sha256sum "$p" 2>/dev/null | cut -d' ' -f1 || true)"; fi
            if [ -n "$h_live" ]; then
                if [ "$h_repo" = "$h_live" ]; then
                    matched=$((matched + 1))
                else
                    mismatch=$((mismatch + 1))
                fi
            fi
            checked=$((checked + 1))
        fi
        rm -f "$tmp_list.dump"
        idx=$((idx + step))
        taken=$((taken + 1))
    done
fi
rm -f "$tmp_list.dump"
printf 'LOCAL_SAMPLE_RESULT checked=%s matched=%s total_entries=%s mismatch=%s\n' \
    "$checked" "$matched" "$total" "$mismatch"
INNER_EOF
)" || { LOCAL_REASON="files_repo_check"; return 1; }

    local checked=0 matched=0 total_entries=0 mismatch=0
    if [[ "$sample_out" =~ checked=([0-9]+)[[:space:]]+matched=([0-9]+)[[:space:]]+total_entries=([0-9]+)[[:space:]]+mismatch=([0-9]+) ]]; then
        checked="${BASH_REMATCH[1]}"
        matched="${BASH_REMATCH[2]}"
        total_entries="${BASH_REMATCH[3]}"
        mismatch="${BASH_REMATCH[4]}"
    else
        LOCAL_REASON="files_sample_unparsed"
        return 1
    fi
    if [ "$total_entries" -le 0 ] || [ "$mismatch" -gt 0 ]; then
        LOCAL_REASON="files_sample_mismatch_or_empty"
        return 1
    fi
    if [ "$SAMPLE_HASHES" -gt 0 ] && [ "$checked" -le 0 ]; then
        LOCAL_REASON="files_sample_zero_checked"
        return 1
    fi
    LOCAL_FILES_COUNT="$checked"
    LOCAL_FILES_NOTE="verified ${checked} restic file dump(s) (${matched} live sha256 match, ${total_entries} entries listed; full volume restore via --with-files)"
    return 0
}

AZURE_REASON=""
AZURE_TABLES=0
AZURE_OBJECTS_CHECKED=0
AZURE_OBJECTS_TOTAL=0

run_azure_leg() {
    AZURE_REASON=""
    AZURE_TABLES=0
    AZURE_OBJECTS_CHECKED=0
    AZURE_OBJECTS_TOTAL=0
    if [ -z "${DOKTOK_AZURE_SAS:-}" ]; then
        AZURE_REASON="missing_sas"
        return 1
    fi
    if [ -z "${DOKTOK_ARCHIVE_KEY:-${ARCHIVE_PASS:-}}" ]; then
        AZURE_REASON="missing_archive_key"
        return 1
    fi

    local selector_args=()
    local manifest_mode="" manifest_val=""
    if [ -n "$DATE" ]; then
        if [[ "$DATE" =~ T[0-9]{6}Z$ ]]; then
            selector_args=(--manifest-id "$DATE")
            manifest_mode="ts"
            manifest_val="$DATE"
        else
            selector_args=(--date "$DATE")
            manifest_mode="date"
            manifest_val="$DATE"
        fi
    fi

    python3 deploy/restore-backup.py azure ${selector_args[@]+"${selector_args[@]}"} \
        --pg-container "$SCRATCH_NAME" --pg-db drill_azure --pg-user postgres \
        --confirm-restore-to "$SCRATCH_NAME" --scratch-dir "$WORK_DIR/azure_scratch" \
        >"$WORK_DIR/azure_pg.out" 2>"$WORK_DIR/azure_pg.err" \
        || { AZURE_REASON="db_restore"; return 1; }

    local base_url="${DOKTOK_AZURE_BASE_URL:-}"
    local strict_counts="${DOKTOK_DRILL_STRICT_COUNTS:-0}"
    if ! python3 - "$SCRATCH_NAME" "$manifest_mode" "$manifest_val" "$base_url" "$strict_counts" \
        "$WORK_DIR/azure_counts_result.json" \
        >"$WORK_DIR/azure_counts.log" 2>"$WORK_DIR/azure_counts.err" <<'PY'
import importlib.util, json, os, sys
from pathlib import Path

deploy = Path("deploy").resolve()
spec = importlib.util.spec_from_file_location("azure_db_manifest", deploy / "azure_db_manifest.py")
mod = importlib.util.module_from_spec(spec)
sys.modules["azure_db_manifest"] = mod
spec.loader.exec_module(mod)
bio = mod.bio

ctr, mode, val, base_url, strict, report_path = sys.argv[1:7]
sas = os.environ.get("DOKTOK_AZURE_SAS", "")
kw = {"base_url": base_url} if base_url else {}
if mode == "ts":
    name = f"db/manifest-{val}.json"
else:
    names = sorted(
        b["name"] for b in bio.list_blobs("db/manifest-", sas, **kw)
        if str(b.get("name", "")).endswith(".json")
        and (not mode or str(b["name"]).startswith(f"db/manifest-{val}"))
    )
    if not names:
        raise SystemExit("no matching Azure manifest found")
    name = names[-1]
manifest = bio.get_json(name, sas, **kw)
expected = manifest.get("table_counts") or {}
restored = mod.query_table_counts(
    ["docker", "exec", ctr, "psql"], pg_user="postgres", pg_db="drill_azure"
)
issues = mod.compare_table_counts(
    restored, expected, strict=(strict == "1"), tolerance_pct=0.02
)
if expected.get("documents", 0) > 0 and restored.get("documents", 0) == 0:
    issues.append("documents restored as 0 despite manifest count > 0")
checked_tables = sum(1 for t in expected if t in restored)
Path(report_path).write_text(json.dumps({"checked_tables": checked_tables, "issues": issues}))
if issues:
    for msg in issues:
        print(msg, file=sys.stderr)
    raise SystemExit(1)
PY
    then
        AZURE_REASON="table_counts"
        return 1
    fi
    AZURE_TABLES="$(python3 -c 'import json,sys; print(int(json.load(open(sys.argv[1]))["checked_tables"]))' \
        "$WORK_DIR/azure_counts_result.json" 2>/dev/null || echo 0)"

    if [ "$WITH_FILES" = "1" ]; then
        local files_dest="$WORK_DIR/azure_files_full" live_dir vjson verified
        mkdir -p "$files_dest"
        python3 deploy/restore-backup.py azure ${selector_args[@]+"${selector_args[@]}"} \
            --files-dest "$files_dest" --azcopy-bin "${AZCOPY_BIN:-/opt/doktok/bin/azcopy}" \
            >"$WORK_DIR/azure_files.out" 2>"$WORK_DIR/azure_files.err" \
            || { AZURE_REASON="objects_restore"; return 1; }
        live_dir="$(live_files_source_dir)"
        if ! vjson="$(python3 deploy/recovery_helpers.py verify-restored-files \
            --dest-root "$files_dest" --sample "$SAMPLE_HASHES" --live-files-dir "$live_dir" 2>"$WORK_DIR/af_verify.err")"; then
            AZURE_REASON="objects_verify"
            return 1
        fi
        verified="$(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(d["restored_files"] if int(d["hashes_checked"]) == 0 else d["hashes_checked"])' "$vjson")"
        AZURE_OBJECTS_CHECKED="$verified"
        AZURE_OBJECTS_TOTAL="$verified"
    else
        local rep
        if ! rep="$(python3 deploy/recovery_helpers.py azure-objects-sample \
            --sample "$SAMPLE_HASHES" --report-json "$WORK_DIR/azure_objects.json" 2>"$WORK_DIR/az_obj.err")"; then
            AZURE_REASON="objects_sample"
            return 1
        fi
        AZURE_OBJECTS_CHECKED="$(python3 -c 'import json,sys; print(int(json.loads(sys.argv[1])["checked"]))' "$rep")"
        AZURE_OBJECTS_TOTAL="$(python3 -c 'import json,sys; print(int(json.loads(sys.argv[1])["total_blobs"]))' "$rep")"
    fi
    return 0
}

local_wanted=0
azure_wanted=0
[ "$SCOPE" = "local" ] || [ "$SCOPE" = "all" ] && local_wanted=1
[ "$SCOPE" = "azure" ] || [ "$SCOPE" = "all" ] && azure_wanted=1

local_ok_json="null"
azure_ok_json="null"
local_passed=0
azure_passed=0
if [ "$local_wanted" = "0" ]; then local_passed=1; fi
if [ "$azure_wanted" = "0" ]; then azure_passed=1; fi
LOCAL_FILES_NOTE=""

setup_ok=0
if setup_scratch; then
    setup_ok=1
fi

if [ "$setup_ok" = "1" ]; then
    if [ "$local_wanted" = "1" ]; then
        if run_local_leg; then
            local_ok_json="true"
            local_passed=1
        else
            local_ok_json="false"
            local_passed=0
        fi
    fi
    if [ "$azure_wanted" = "1" ]; then
        if run_azure_leg; then
            azure_ok_json="true"
            azure_passed=1
        else
            azure_ok_json="false"
            azure_passed=0
        fi
    fi
else
    if [ "$local_wanted" = "1" ]; then local_ok_json="false"; fi
    if [ "$azure_wanted" = "1" ]; then azure_ok_json="false"; fi
fi

# Sum scratch DB sizes for a real measured size metric (best-effort; 0 on failure).
size_bytes=0
if [ "$setup_ok" = "1" ]; then
    raw_size="$(docker exec "$SCRATCH_NAME" psql -U postgres -d postgres -tAc \
        "SELECT coalesce(sum(pg_database_size(datname)),0) FROM pg_database WHERE datname IN ('drill_local','drill_azure')" 2>/dev/null | tr -d '[:space:]' || true)"
    [[ "$raw_size" =~ ^[0-9]+$ ]] && size_bytes="$raw_size"
fi
size_human="$(python3 -c '
import sys
n = float(int(sys.argv[1] or 0))
for u in ("B", "KiB", "MiB", "GiB", "TiB"):
    if n < 1024 or u == "TiB":
        print(f"{n:.1f} {u}" if u != "B" else f"{int(n)} B")
        break
    n /= 1024
' "$size_bytes")"

now_ms="$(python3 -c 'import time; print(int(time.time() * 1000))')"
duration_ms="$(( now_ms - drill_t0_ms ))"
[ "$duration_ms" -ge 0 ] || duration_ms=0

checked_tables="$AZURE_TABLES"
files_checked=$(( LOCAL_FILES_COUNT + AZURE_OBJECTS_CHECKED ))

detail_parts=()
if [ "$setup_ok" != "1" ]; then
    detail_parts+=("scratch setup failed: ${SCRATCH_SETUP_REASON:-unknown}")
else
    if [ "$SCOPE" = "local" ] || [ "$SCOPE" = "all" ]; then
        if [ "$local_passed" = "1" ]; then
            if [ -z "$LOCAL_FILES_NOTE" ]; then
                LOCAL_FILES_NOTE="files checked=${LOCAL_FILES_COUNT}"
            fi
            detail_parts+=("local ok(db+files: ${LOCAL_FILES_NOTE})")
        else
            detail_parts+=("local failed(${LOCAL_REASON:-unknown})")
        fi
    fi
    if [ "$SCOPE" = "azure" ] || [ "$SCOPE" = "all" ]; then
        if [ "$azure_passed" = "1" ]; then
            detail_parts+=("azure ok(${checked_tables} manifest tables matched, ${AZURE_OBJECTS_CHECKED}/${AZURE_OBJECTS_TOTAL} objects verified)")
        else
            detail_parts+=("azure failed(${AZURE_REASON:-unknown})")
        fi
    fi
fi
detail_summary="drill(${SCOPE}) "
detail_summary="$detail_summary$(IFS='; '; printf '%s' "${detail_parts[*]}")"

overall_ok=1
[ "$setup_ok" = "1" ] || overall_ok=0
[ "$local_passed" = "1" ] || overall_ok=0
[ "$azure_passed" = "1" ] || overall_ok=0

extra="\"scope\":\"${SCOPE}\",\"drill_local_ok\":${local_ok_json},\"drill_azure_ok\":${azure_ok_json},\"checked_tables\":${checked_tables},\"files_checked\":${files_checked},\"duration_ms\":${duration_ms},\"size\":\"${size_human}\""

if [ "$overall_ok" = "1" ]; then
    write_status drill true "$detail_summary" "$extra"
    log_event drill drill_pass true "$detail_summary" "\"item_count\":${files_checked},\"duration_ms\":${duration_ms}"
    ok "restore drill PASSED: $detail_summary"
    exit 0
else
    write_status drill false "$detail_summary" "$extra"
    log_event drill drill_fail false "$detail_summary" "\"item_count\":${files_checked},\"duration_ms\":${duration_ms}"
    err "restore drill FAILED: $detail_summary"
    exit 1
fi
