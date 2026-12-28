# Shared helpers + config for the DokTok NG backup/restore scripts (M12).
# Source this from the other deploy/*.sh scripts. The design is local-first: everything is staged
# into a local repository folder ($DOKTOK_BACKUP_DIR), then pushed offsite by azure-sync.sh - so the
# whole backup/restore engine works and is testable without any cloud account.

GREEN='\033[0;32m'
RED='\033[0;31m'
YELLOW='\033[0;33m'
NC='\033[0m'
ok() { printf "${GREEN}%s${NC}\n" "$*"; }
warn() { printf "${YELLOW}%s${NC}\n" "$*"; }
err() { printf "${RED}%s${NC}\n" "$*" >&2; }

# Local staging repository root. Subdirs:
#   files/   restic repo for the files_root tree (dedup + AES-256)
#   pg/      Postgres base backups + archived WAL (point-in-time recovery)
BACKUP_DIR="${DOKTOK_BACKUP_DIR:-./backups}"
FILES_REPO="${BACKUP_DIR}/files"
PG_DIR="${BACKUP_DIR}/pg"
PG_BASE_DIR="${PG_DIR}/base"
PG_WAL_DIR="${PG_DIR}/wal"

# What we back up.
FILES_ROOT="${DOKTOK_FILES_ROOT:-./storage/files}"
DATABASE_URL="${DOKTOK_DATABASE_URL:-postgresql://doktok:doktok@localhost:5433/doktok}"  # pragma: allowlist secret

# Freshness sentinels (M12 DEVOPS-D1): one JSON file per backup leg, written outside the database
# (so a Postgres restore can't roll backup status back). The backend's DRP panel + /metrics read
# these. Per-leg files avoid concurrent-write races between legs.
STATUS_DIR="${BACKUP_DIR}/status"

require() {
    command -v "$1" >/dev/null 2>&1 || {
        err "required tool not found: $1"
        exit 1
    }
}

# backup_anomaly_guard <current-doc-count> - refuse to back up a database that looks destroyed
# (#747). If the previous pg sentinel recorded a doc_count and the live count dropped below half of
# it, return 1 so a post-disaster run can't overwrite/expire the last good backup history. Escape
# hatch: DOKTOK_BACKUP_FORCE=1 (intentional clean-slate rebuilds). No sentinel/no field -> pass
# (first run simply records the baseline).
backup_anomaly_guard() {
    local cur="$1" prev="" sentinel="${STATUS_DIR}/pg.json"
    [ -f "$sentinel" ] || return 0
    prev="$(sed -n 's/.*"doc_count": *\([0-9][0-9]*\).*/\1/p' "$sentinel" | head -1)"
    [ -n "$prev" ] || return 0
    [ "$prev" -gt 0 ] || return 0
    if [ "$((cur * 2))" -lt "$prev" ]; then
        if [ "${DOKTOK_BACKUP_FORCE:-0}" = "1" ]; then
            warn "anomaly guard: documents dropped $prev -> $cur; continuing (DOKTOK_BACKUP_FORCE=1)"
            return 0
        fi
        err "anomaly guard: documents dropped $prev -> $cur - the database looks destroyed."
        err "refusing to overwrite good backup history. Restore first, or re-run with DOKTOK_BACKUP_FORCE=1 if this is intentional."
        return 1
    fi
    return 0
}

# pg_backup_extra - read `pgbackrest info --output=json` from stdin and emit a JSON metric fragment
# (size + backup_id) for write_status's 4th arg (M12 #380). Parsed with python3 (always on the host;
# the db container has none, so this runs host-side). Prints nothing if parsing fails.
pg_backup_extra() {
    command -v python3 >/dev/null 2>&1 || return 0
    # Pass the program via -c (not a heredoc) so stdin stays bound to the piped JSON, not the script.
    python3 -c '
import sys, json
def human(n):
    n = float(n)
    for u in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or u == "TiB":
            return f"{n:.1f} {u}"
        n /= 1024
try:
    data = json.load(sys.stdin)
    backups = data[0]["backup"]
    if not backups:
        sys.exit(0)
    b = backups[-1]
    size = human(b["info"]["size"])
    label = b["label"]
    print(f"\"size\":\"{size}\",\"backup_id\":\"{label}\"", end="")
except Exception:
    pass
' || true
}

# write_status <leg> <true|false> [detail] - atomic per-leg freshness sentinel.
write_status() {
    # write_status <leg> <true|false> [detail] [extra-json]
    # extra-json is an optional JSON fragment of metric fields, e.g. '"size":"662 MiB","file_count":287'
    local leg="$1" ok="$2" detail="${3:-}" extra="${4:-}"
    # WRITE_STATUS_TS lets a caller stamp an explicit recovery-point time instead of "now" - the pg
    # WAL-freshness updater uses it so last_run_at reflects the last archived WAL, not the run time.
    local ts="${WRITE_STATUS_TS:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}"
    mkdir -p "$STATUS_DIR"
    chmod 0755 "$STATUS_DIR" 2>/dev/null || true
    local tmp
    tmp="$(mktemp "${STATUS_DIR}/.${leg}.XXXXXX")"
    printf '{"leg":"%s","ok":%s,"last_run_at":"%s","detail":"%s"%s}\n' \
        "$leg" "$ok" "$ts" "$detail" "${extra:+,$extra}" >"$tmp"
    mv -f "$tmp" "${STATUS_DIR}/${leg}.json"
    # Non-secret status; must be readable by the backend (a different uid in compose). (M12 #377)
    chmod 0644 "${STATUS_DIR}/${leg}.json"
}

# _sha256 <string> - sha256 hex of the given string (no trailing filename), portable across
# coreutils (sha256sum) and BSD/macOS (shasum). Empty output if neither is available.
_sha256() {
    if command -v sha256sum >/dev/null 2>&1; then
        printf '%s' "$1" | sha256sum | cut -d' ' -f1
    elif command -v shasum >/dev/null 2>&1; then
        printf '%s' "$1" | shasum -a 256 | cut -d' ' -f1
    else
        printf ''
    fi
}

# _json_escape <string> - escape a string for safe embedding in a JSON string value. Handles
# backslash, double-quote, tab, newline, carriage-return. This is the ONLY way free text enters the
# append-only history - write_status's raw printf is NOT reused, so tampered/quoted detail strings
# can never break the one-line-per-event JSONL invariant or inject extra fields.
_json_escape() {
    local s="$1"
    s="${s//\\/\\\\}" # backslash first
    s="${s//\"/\\\"}" # double quote
    s="${s//$'\t'/\\t}"
    s="${s//$'\r'/\\r}"
    s="${s//$'\n'/\\n}"
    printf '%s' "$s"
}

# History rotation threshold (lines). When history.jsonl grows past this it is rolled to .1 and a
# fresh file is started whose first line chains off the last archived line (hash chain continues).
HISTORY_MAX_LINES="${DOKTOK_HISTORY_MAX_LINES:-5000}"

# _history_append <line> - the serialized read-last + append step. flock-guarded when available so
# concurrent legs can't interleave and corrupt the seq/prev_sha256 chain; otherwise a single
# O_APPEND printf (atomic for short lines on a local fs) is the best-effort fallback.
_history_append() {
    local file="$1" line="$2"
    printf '%s\n' "$line" >>"$file"
    chmod 0644 "$file" 2>/dev/null || true
}

# log_event <leg> <event> <ok:true|false> [detail] [extra-json] - append ONE JSON line to the
# append-only, tamper-evident history (M12 DRP hardening). Outside Postgres (same dir/perms as the
# sentinels) so a DB restore can't roll history back. Fields are whitelisted; only the detail is free
# text (escaped + truncated). NEVER pass a secret, command line, raw stderr, filename, or tenant /
# document content as detail - the history is operator-visible and shipped offsite.
#   extra-json: a PRE-ESCAPED JSON metric fragment, e.g.
#     '"size":"662 MiB","item_count":287,"backup_id":"abc","duration_ms":48213'
log_event() {
    local leg="$1" event="$2" ok="${3:-false}" detail="${4:-}" extra="${5:-}"
    local ts="${WRITE_STATUS_TS:-$(date -u +%Y-%m-%dT%H:%M:%SZ)}"
    mkdir -p "$STATUS_DIR"
    chmod 0755 "$STATUS_DIR" 2>/dev/null || true
    local file="${STATUS_DIR}/history.jsonl"
    local lock="${STATUS_DIR}/.history.lock"

    # Truncate detail to ~200 chars BEFORE escaping (so the limit is on the human text, not escapes),
    # then JSON-escape it. extra is trusted (callers build it from known-safe metric values).
    detail="${detail:0:200}"
    local esc_detail
    esc_detail="$(_json_escape "$detail")"

    # Serialize read-last + compute-chain + append. flock guards against interleaving legs.
    _emit() {
        local last_line="" prev_sha="" seq=1
        # Rotate when the file is too long; chain the new file off the last archived line.
        if [ -f "$file" ]; then
            local nlines
            nlines="$(wc -l <"$file" | tr -d ' ')"
            if [ "${nlines:-0}" -ge "$HISTORY_MAX_LINES" ]; then
                mv -f "$file" "${file}.1"
                last_line="$(tail -n 1 "${file}.1" 2>/dev/null || true)"
                prev_sha="$(_sha256 "$last_line")"
                # seq continues from the archived last line so the monotonic counter never resets.
                seq="$(printf '%s' "$last_line" | sed -n 's/.*"seq":\([0-9]\{1,\}\).*/\1/p')"
                seq="$((${seq:-0} + 1))"
                last_line=""
            fi
        fi
        if [ -f "$file" ] && [ -s "$file" ]; then
            last_line="$(tail -n 1 "$file" 2>/dev/null || true)"
            prev_sha="$(_sha256 "$last_line")"
            seq="$(printf '%s' "$last_line" | sed -n 's/.*"seq":\([0-9]\{1,\}\).*/\1/p')"
            seq="$((${seq:-0} + 1))"
        fi
        local line
        line="$(printf '{"schema":1,"seq":%d,"prev_sha256":"%s","ts":"%s","leg":"%s","event":"%s","ok":%s,"detail":"%s"%s}' \
            "$seq" "$prev_sha" "$ts" "$leg" "$event" "$ok" "$esc_detail" "${extra:+,$extra}")"
        _history_append "$file" "$line"
    }

    if command -v flock >/dev/null 2>&1; then
        (
            flock 9
            _emit
        ) 9>"$lock"
    else
        _emit
    fi
}

# --- Offsite (Azure) restic transport (#827) -----------------------------------------------

# offsite_restic <restic-args...> - run restic for the OFFSITE copy, mode-aware like backup.sh:
# host mode runs the local restic; compose mode runs restic in the backup-runner image (it bakes
# restic + sees $BACKUP_DIR at /backups). The caller exports RESTIC_REPOSITORY / RESTIC_PASSWORD /
# AZURE_ACCOUNT_NAME / AZURE_ACCOUNT_SAS first; compose mode passes them through by name.
# Secrets travel via env only - never on the command line (ps-visible) or in logs.
offsite_restic() {
    if [ "${mode:-host}" = "compose" ]; then
        "${compose[@]}" run --rm \
            -e RESTIC_REPOSITORY -e RESTIC_PASSWORD \
            -e AZURE_ACCOUNT_NAME -e AZURE_ACCOUNT_SAS \
            backup-runner restic "$@"
    else
        restic "$@"
    fi
}

# offsite_azure_env <sync|prune> - map the DOKTOK_AZURE_* settings onto restic's Azure backend env.
# `sync` uses the NO-delete SAS (ransomware layer: the hourly writer cannot destroy history);
# `prune` alone uses the delete-capable, host-only SAS (forget/prune deletes packs + lock files).
offsite_azure_env() {
    export AZURE_ACCOUNT_NAME="${DOKTOK_AZURE_ACCOUNT:?set DOKTOK_AZURE_ACCOUNT}"
    if [ "$1" = "prune" ]; then
        export AZURE_ACCOUNT_SAS="${DOKTOK_AZURE_SAS_PRUNE:?set DOKTOK_AZURE_SAS_PRUNE (host-only, delete-capable)}"
    else
        export AZURE_ACCOUNT_SAS="${DOKTOK_AZURE_SAS:?set DOKTOK_AZURE_SAS}"
    fi
}

# offsite_snapshot_count - snapshot count of $RESTIC_REPOSITORY (host-side python3 parse; the
# backup-runner image has no python). Prints count on success (exit 0, including a real 0) and
# returns non-zero WITHOUT a fake 0 count when the restic query or JSON parse fails (#1229).
offsite_snapshot_count() {
    local out
    out="$(offsite_restic snapshots --no-lock --json 2>/dev/null)" || return 1
    printf '%s' "$out" | python3 -c '
import sys, json
data = json.load(sys.stdin)
if not isinstance(data, list):
    sys.exit(1)
print(len(data))
' 2>/dev/null || return 1
}

# --- Password-free process argv for PostgreSQL client tools (#1140 M9) ---------------------
# Never pass password-bearing DB URLs on argv (`ps` / `/proc` expose argv). Extract the
# password into PGPASSWORD in the child env and pass a passwordless DSN via `-d`.

_pg_safe_dsn() {
    python3 - "$1" <<'EOF'
import re, sys
from urllib.parse import urlsplit, urlunsplit
url = sys.argv[1]
if url.startswith(("postgresql://", "postgres://")):
    p = urlsplit(url)
    if p.password is not None:
        user = p.username or ""
        host = p.hostname or ""
        if ":" in host and not host.startswith("["):
            host = "[" + host + "]"
        port = f":{p.port}" if p.port else ""
        netloc = f"{user}@{host}{port}" if user else f"{host}{port}"
        url = urlunsplit((p.scheme, netloc, p.path, p.query, p.fragment))
else:
    url = re.sub(r"(?:^|\s)password=('(?:[^']|'')*'|\S+)", " ", url)
print(url.strip())
EOF
}

_pg_password() {
    python3 - "$1" <<'EOF'
import re, sys
from urllib.parse import unquote, urlsplit
url = sys.argv[1]
if url.startswith(("postgresql://", "postgres://")):
    print(unquote(urlsplit(url).password or ""), end="")
else:
    m = re.search(r"(?:^|\s)password=('(?:[^']|'')*'|\S+)", url)
    if m:
        raw = m.group(1)
        print(raw[1:-1].replace("''", "'") if raw.startswith("'") else raw, end="")
EOF
}

# _pg_run <psql|pg_dump|pg_restore> [args...] - runs tool with `-d <passwordless-dsn>` and
# PGPASSWORD set (never password on argv; `-w` so it never blocks on an interactive prompt).
_pg_run() {
    local tool="$1"; shift
    local dsn pw
    dsn="$(_pg_safe_dsn "$DATABASE_URL")"
    pw="$(_pg_password "$DATABASE_URL")"
    if [ -n "$pw" ]; then
        PGPASSWORD="$pw" command "$tool" -w -d "$dsn" "$@"
    else
        command "$tool" -w -d "$dsn" "$@"
    fi
}

# ensure_status_requests_dir - provision $STATUS_DIR/requests so the backend (uid 10001 in the
# compose container) can drop drill/restore request files (#1140 M4). Run as root on the host.
ensure_status_requests_dir() {
    mkdir -p "$STATUS_DIR" "${STATUS_DIR}/requests"
    chmod 0755 "$STATUS_DIR" 2>/dev/null || true
    if [ "$(id -u 2>/dev/null || echo 1)" = "0" ]; then
        chown 10001:10001 "${STATUS_DIR}/requests" 2>/dev/null || true
        chmod 0750 "${STATUS_DIR}/requests" 2>/dev/null || true
    else
        chmod 0775 "${STATUS_DIR}/requests" 2>/dev/null || true
    fi
}

# acquire_backup_lock - shared backup-wide flock on fd 8 (distinct from restore's restore lock on
# fd 9, same FILE as restore-import.sh so backups and restores mutually exclude, #1229).
# Non-blocking skip for timer/scheduled backup entrypoints: caller exits 0 on return 1 so systemd
# oneshot jobs don't report false failures. Nested backup scripts inherit DOKTOK_BACKUP_LOCK_HELD=1
# and skip re-locking (a second open()+flock on a new open file description would self-conflict).
acquire_backup_lock() {
    if [ "${DOKTOK_BACKUP_LOCK_HELD:-0}" = "1" ]; then
        return 0
    fi
    local lock_file="${DOKTOK_BACKUP_LOCK_FILE:-/run/doktok-backup.lock}"
    if [ ! -w "$(dirname "$lock_file")" ] 2>/dev/null; then
        lock_file="${STATUS_DIR}/.backup.lock"
        mkdir -p "$STATUS_DIR"
    fi
    if command -v flock >/dev/null 2>&1; then
        exec 8>"$lock_file"
        if ! flock -n 8; then
            warn "another backup/restore holds lock - skipping this cycle"
            return 1
        fi
    fi
    export DOKTOK_BACKUP_LOCK_HELD=1
    return 0
}

# update_pg_base_status <ok:true|false> <detail> [extra-json] - record a base-backup attempt result
# in pg.json WITHOUT clobbering WAL fields or other concurrent writers' updates (#1140 M3, #1229).
# Read-modify-write + unique-temp os.replace all run under flock on ${STATUS_DIR}/.pg.lock inside
# deploy/update_pg_status.py (shared with pg-wal-freshness.sh).
update_pg_base_status() {
    local base_ok="$1" detail="$2" extra="${3:-}" now helper
    now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    mkdir -p "$STATUS_DIR"
    chmod 0755 "$STATUS_DIR" 2>/dev/null || true
    helper="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/update_pg_status.py"
    PG_UPDATE_MODE=base PG_SENTINEL="${STATUS_DIR}/pg.json" \
    BASE_OK="$base_ok" BASE_DETAIL="$detail" BASE_EXTRA="$extra" BASE_NOW="$now" \
    python3 "$helper" "${STATUS_DIR}/pg.json"
}
