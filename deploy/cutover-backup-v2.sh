#!/usr/bin/env bash
#
# Idempotent cutover to DRP backup v2 (local 4h restic + daily Azure object sync / encrypted DB
# archive / Recovery Kit, on-demand systemd request consumers, legacy timer retirement).
#
# Modes:
#   --check (DEFAULT dry-run): non-root friendly, prints JSON {preflight, planned_actions, paths}
#     to stdout and changes NOTHING (no downloads, no env writes, no systemctl, no backups).
#   --apply: performs cutover steps (requires root unless --allow-non-root for test harnesses):
#     1. AzCopy Linux amd64 at ${AZCOPY_BIN:-/opt/doktok/bin/azcopy} (AZCOPY_URL override; 0700 temp
#        dir + trap cleanup, install -m 0755, `azcopy --version` check; SAS never on argv/logged).
#     2. Generate DOKTOK_ARCHIVE_KEY into backup.env if missing/empty (token_urlsafe(32), 0600) and
#        print ONCE: `SAVE THIS OFFLINE (DOKTOK_ARCHIVE_KEY): <value>` (never printed in --check or
#        when already present). Key is NEVER written to any other file on disk.
#     3. Ensure DOKTOK_AZURE_SAS, DOKTOK_AZURE_ACCOUNT (doktokng), DOKTOK_AZURE_CONTAINER
#        (doktok-backups), DOKTOK_RESTIC_PASSWORD (copied from .env when missing) in backup.env.
#     4. Disable legacy timers + stop legacy services, run deploy/install-systemd.sh.
#     5. Retire pgBackRest WAL archiving into legacy <BACKUP_DIR>/pg (Postgres archive_mode is a
#        postmaster-start setting, so restart is required): runs psql `ALTER SYSTEM SET
#        archive_mode = 'off';` then `docker compose ... up -d --no-deps db` restart. Controlled by
#        --retire-wal / --keep-pgbackrest-wal (default in --apply: retire unless --keep-pgbackrest-wal).
#     6. Run backup-local.sh -> azure-daily-backup.sh -> verify-backup-restore.sh --sample-hashes 20
#        (isolated scratch container; never touches live DB). Stops immediately on any failure.
#   --verify-now: run step 6 fresh (used with --prune-legacy to prune after a fresh verification).
#   --prune-legacy: ONLY acts together with --apply or --verify-now after verification passed.
#     Verifies <BACKUP_DIR>/pg-restic non-empty + `restic cat config` via backup-runner and Azure
#     db/manifest-* present in restore_points_index.py output. Requires CONFIRM_PRUNE_LEGACY=pg;
#     without it prints the exact command needed and deletes nothing. Only then removes
#     <BACKUP_DIR>/pg (validated realpath/basename/non-symlink via python shutil.rmtree, never
#     `rm -rf` and never touching pg-restic).
set -euo pipefail
set +x 2>/dev/null || true

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

usage() {
    sed -n '2,40p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

MODE_CHECK=1
EXPLICIT_CHECK=0
MODE_APPLY=0
VERIFY_NOW=0
PRUNE_LEGACY=0
ALLOW_NON_ROOT=0
RETIRE_WAL=1

while [ $# -gt 0 ]; do
    case "$1" in
        --check) MODE_CHECK=1; EXPLICIT_CHECK=1; MODE_APPLY=0; shift ;;
        --apply) MODE_APPLY=1; MODE_CHECK=0; shift ;;
        --verify-now) VERIFY_NOW=1; MODE_CHECK=0; shift ;;
        --prune-legacy) PRUNE_LEGACY=1; shift ;;
        --allow-non-root) ALLOW_NON_ROOT=1; shift ;;
        --retire-wal) RETIRE_WAL=1; shift ;;
        --keep-pgbackrest-wal) RETIRE_WAL=0; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "unknown argument: $1" >&2; usage >&2; exit 2 ;;
    esac
done

# A bare --prune-legacy (without --apply, --verify-now or explicit --check) must refuse loudly.
if [ "$PRUNE_LEGACY" -eq 1 ] && [ "$MODE_APPLY" -eq 0 ] && [ "$VERIFY_NOW" -eq 0 ] && [ "$EXPLICIT_CHECK" -eq 0 ]; then
    echo "error: --prune-legacy requires --apply (after fresh verification) or --verify-now." >&2
    echo "Run: sudo BACKUP_ENV_FILE=${DOKTOK_BACKUP_ENV_FILE:-/etc/doktok/backup.env} CONFIRM_PRUNE_LEGACY=pg $0 --apply --prune-legacy" >&2
    exit 4
fi

BACKUP_ENV_FILE="${BACKUP_ENV_FILE:-${DOKTOK_BACKUP_ENV_FILE:-/etc/doktok/backup.env}}"
DOTENV_FILE="${ENV_FILE:-${DOTENV_FILE:-${DOKTOK_DOTENV_FILE:-.env}}}"
if [[ "$DOTENV_FILE" != /* ]]; then
    DOTENV_FILE="$(python3 -c 'import os,sys; print(os.path.abspath(sys.argv[1]))' "$DOTENV_FILE")"
fi

AZCOPY_BIN="${AZCOPY_BIN:-/opt/doktok/bin/azcopy}"
AZCOPY_URL="${AZCOPY_URL:-https://aka.ms/downloadazcopy-v10-linux}"
AZCOPY_VERSION="10.34.4"
CURL_BIN="${CURL_BIN:-curl}"
BACKUP_LOCAL_SCRIPT="${BACKUP_LOCAL_SCRIPT:-${SCRIPT_DIR}/backup-local.sh}"
AZURE_DAILY_SCRIPT="${AZURE_DAILY_SCRIPT:-${SCRIPT_DIR}/azure-daily-backup.sh}"
VERIFY_RESTORE_SCRIPT="${VERIFY_RESTORE_SCRIPT:-${SCRIPT_DIR}/verify-backup-restore.sh}"
INSTALL_SYSTEMD_SCRIPT="${INSTALL_SYSTEMD_SCRIPT:-${SCRIPT_DIR}/install-systemd.sh}"
STATUS_DIR_OVERRIDE="${DOKTOK_STATUS_DIR:-}"

_env_get() {
    python3 - "$1" "$2" <<'EOF'
import sys
from pathlib import Path

p = Path(sys.argv[1])
name = sys.argv[2]
try:
    lines = p.read_text(encoding="utf-8").splitlines()
except OSError:
    sys.exit(0)
for raw in lines:
    line = raw.strip()
    if not line or line.startswith("#"):
        continue
    if line.startswith("export "):
        line = line[len("export "):].lstrip()
    if "=" not in line:
        continue
    k, _, v = line.partition("=")
    if k.strip() != name:
        continue
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
        v = v[1:-1]
    sys.stdout.write(v)
    break
EOF
}

_env_upsert_json() {
    CUTOVER_UPDATES_JSON="$2" python3 - "$1" <<'EOF'
import json, os, stat, sys, tempfile
from pathlib import Path

target = Path(sys.argv[1])
updates: dict[str, str] = json.loads(os.environ["CUTOVER_UPDATES_JSON"])
target.parent.mkdir(parents=True, exist_ok=True)
st = target.stat() if target.exists() else None
lines: list[str] = []
if st is not None:
    lines = target.read_text(encoding="utf-8").splitlines()

done: set[str] = set()
out: list[str] = []
for raw in lines:
    stripped = raw.strip()
    body = stripped[len("export "):].lstrip() if stripped.startswith("export ") else stripped
    if body and not body.startswith("#") and "=" in body:
        k = body.partition("=")[0].strip()
        if k in updates:
            if k in done:
                continue
            out.append(f"{k}={updates[k]}")
            done.add(k)
            continue
    out.append(raw)

for k, v in updates.items():
    if k not in done:
        out.append(f"{k}={v}")

mode = stat.S_IMODE(st.st_mode) if st is not None else 0o600
fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".backup-env.", suffix=".tmp")
try:
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out) + "\n")
        fh.flush()
        if os.geteuid() == 0:
            if st is not None:
                os.chown(tmp, st.st_uid, st.st_gid)
            elif os.environ.get("SUDO_UID") and os.environ.get("SUDO_GID"):
                os.chown(tmp, int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"]))
        os.fchmod(fh.fileno(), mode)
        os.fsync(fh.fileno())
    os.replace(tmp, target)
finally:
    if os.path.exists(tmp):
        os.unlink(tmp)
EOF
}

# Populate all known backup.env settings in a Python process (never on shell argv / ps output).
_populate_backup_env() {
    python3 - "$BACKUP_ENV_FILE" "$DOTENV_FILE" <<'EOF'
import json, os, sys
from pathlib import Path

backup_path = Path(sys.argv[1])
dotenv_path = Path(sys.argv[2])

def parse(p: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for raw in lines:
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("export "):
            s = s[len("export "):].lstrip()
        if "=" not in s:
            continue
        k, _, v = s.partition("=")
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        out[k.strip()] = v
    return out

cur = parse(backup_path)
dot = parse(dotenv_path)
defaults = {"DOKTOK_AZURE_ACCOUNT": "doktokng", "DOKTOK_AZURE_CONTAINER": "doktok-backups"}
updates: dict[str, str] = {}
for key in ("DOKTOK_AZURE_SAS", "DOKTOK_RESTIC_PASSWORD"):
    if not cur.get(key):
        val = os.environ.get(key) or dot.get(key) or ""
        if val:
            updates[key] = val
for key in ("DOKTOK_AZURE_ACCOUNT", "DOKTOK_AZURE_CONTAINER"):
    if not cur.get(key):
        updates[key] = os.environ.get(key) or dot.get(key) or defaults[key]
if not cur.get("DOKTOK_BACKUP_DIR"):
    bd = os.environ.get("DOKTOK_BACKUP_DIR") or dot.get("DOKTOK_BACKUP_DIR")
    if bd:
        updates["DOKTOK_BACKUP_DIR"] = bd
print(json.dumps(updates))
EOF
}

compose_files_csv="${DOKTOK_COMPOSE_FILES:-docker-compose.prod.yml}"
COMPOSE_ENV_EFFECTIVE="${DOKTOK_COMPOSE_ENV_FILE:-$DOTENV_FILE}"
compose=()
build_compose() {
    compose=(docker compose)
    local f
    IFS=',' read -ra _files <<<"${DOKTOK_COMPOSE_FILES:-docker-compose.prod.yml}"
    for f in "${_files[@]}"; do
        [ -n "$f" ] || continue
        if [[ "$f" != /* ]] && [ -f "${REPO_ROOT}/${f}" ] && [ ! -f "$f" ]; then
            f="${REPO_ROOT}/${f}"
        fi
        compose+=(-f "$f")
    done
    if [ -n "$COMPOSE_ENV_EFFECTIVE" ] && [ -f "$COMPOSE_ENV_EFFECTIVE" ]; then
        compose+=(--env-file "$COMPOSE_ENV_EFFECTIVE")
    fi
}

run_preflight() {
    PREFLIGHT_JSON="$(
        python3 - "$BACKUP_ENV_FILE" "$DOTENV_FILE" "$compose_files_csv" "$REPO_ROOT" <<'EOF'
import json, os, shutil, subprocess, sys
from pathlib import Path

backup_path, dotenv_path, csv_files, repo_root = sys.argv[1:5]

def parse(p: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for raw in lines:
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if s.startswith("export "):
            s = s[len("export "):].lstrip()
        if "=" not in s:
            continue
        k, _, v = s.partition("=")
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        out[k.strip()] = v
    return out

benv = parse(Path(backup_path))
denv = parse(Path(dotenv_path))

def val(name: str, default: str = "") -> str:
    return os.environ.get(name) or benv.get(name) or denv.get(name) or default

checks: list[dict[str, object]] = []
def add(name: str, ok: bool, detail: str, gating: bool = True) -> None:
    checks.append({"name": name, "ok": bool(ok), "detail": detail, "gating": gating})

add("DOKTOK_RESTIC_PASSWORD", bool(val("DOKTOK_RESTIC_PASSWORD")),
    "set" if val("DOKTOK_RESTIC_PASSWORD") else "not set (set/not-set only)")
add("DOKTOK_AZURE_SAS", bool(val("DOKTOK_AZURE_SAS")),
    "set" if val("DOKTOK_AZURE_SAS") else "not set")
acct = val("DOKTOK_AZURE_ACCOUNT", "doktokng")
cont = val("DOKTOK_AZURE_CONTAINER", "doktok-backups")
add("DOKTOK_AZURE_ACCOUNT", bool(acct), acct if acct else "empty")
add("DOKTOK_AZURE_CONTAINER", bool(cont), cont if cont else "empty")
add("zstd", shutil.which("zstd") is not None, "found" if shutil.which("zstd") else "missing")
add("python3", shutil.which("python3") is not None, "found" if shutil.which("python3") else "missing")
add("flock", shutil.which("flock") is not None,
    "found" if shutil.which("flock") else "missing (required on Linux, optional on macOS dev)",
    gating=sys.platform.startswith("linux"))

ossl_ok = False
ossl_detail = "missing"
if shutil.which("openssl"):
    try:
        p = subprocess.run(["openssl", "version"], capture_output=True, text=True, timeout=15)
        text = p.stdout.strip()
        parts = text.split()
        for tok in parts[1:3]:
            major = tok.split(".", 1)[0]
            if major.isdigit():
                ossl_ok = int(major) >= 3 and p.returncode == 0
                ossl_detail = f"{parts[0]} {major} (>=3 required)" if ossl_ok else f"{parts[0]} {major} (<3)"
                break
        else:
            ossl_detail = text[:40]
    except Exception as exc:
        ossl_detail = type(exc).__name__
add("openssl", ossl_ok, ossl_detail)

missing_f = []
for f in [x.strip() for x in csv_files.split(",") if x.strip()]:
    if not (Path(f).is_file() or Path(repo_root, f).is_file()):
        missing_f.append(f)
add("compose_files", not missing_f, "all present" if not missing_f else "missing: " + ", ".join(missing_f))

b_bd = os.environ.get("DOKTOK_BACKUP_DIR") or benv.get("DOKTOK_BACKUP_DIR") or ""
d_bd = denv.get("DOKTOK_BACKUP_DIR") or ""
real_b = os.path.realpath(b_bd) if b_bd else os.path.realpath("/var/lib/doktok/backups")
real_d = os.path.realpath(d_bd) if d_bd else real_b
add("backup_dir_realpath_match", real_b == real_d,
    f"backup.env/env realpath={real_b}; .env realpath={real_d}", gating=False)

fail_gating = [c["name"] for c in checks if c["gating"] and not c["ok"]]
print(json.dumps({
    "ok": not fail_gating,
    "checks": checks,
    "warnings": [c["detail"] for c in checks if not c["ok"] and not c["gating"]],
}, indent=2))
EOF
    )"
}

PLANNED_ACTIONS_JSON="$(
    python3 - "$BACKUP_ENV_FILE" "$AZCOPY_BIN" "$AZCOPY_URL" "$RETIRE_WAL" <<'EOF'
import json, sys
benv, az_bin, az_url, retire = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] == "1"
actions = [
    f"Ensure AzCopy binary at {az_bin} (download {az_url} into 0700 temp dir if missing, install -m 0755, verify --version)",
    f"Ensure DOKTOK_ARCHIVE_KEY in {benv} (generate token_urlsafe(32) + chmod 0600 + one-time SAVE THIS OFFLINE print only if missing)",
    f"Ensure DOKTOK_AZURE_SAS / ACCOUNT / CONTAINER / RESTIC_PASSWORD in {benv} (copy from .env/env without logging values)",
    "Ensure DOKTOK_DRP_ALLOW_ADMIN_JWT=true in .env and recreate backend after verification (enables DRP UI operator controls for admin JWT users)",
    "systemctl disable --now doktok-azure-sync.timer doktok-backup-diff.timer doktok-backup-full.timer doktok-pg-wal-freshness.timer doktok-check-backup.timer (+ stop .services)",
    "Run deploy/install-systemd.sh (render PathExists from backup.env, enable new timers and .path units)",
]
if retire:
    actions.append("Retire pgBackRest WAL: psql ALTER SYSTEM SET archive_mode = 'off', persist DOKTOK_PG_ARCHIVE_MODE=off in .env (compose command param), recreate db and verify show archive_mode == off")
else:
    actions.append("Keep pgBackRest WAL archiving enabled (--keep-pgbackrest-wal)")
actions += [
    "bash deploy/backup-local.sh (abort cutover on failure)",
    "bash deploy/azure-daily-backup.sh (abort cutover on failure)",
    "bash deploy/verify-backup-restore.sh --sample-hashes 20 (isolated verification, abort on failure)",
    "Legacy <BACKUP_DIR>/pg NEVER deleted in default flow; requires --prune-legacy after fresh verification AND CONFIRM_PRUNE_LEGACY=pg",
]
print(json.dumps(actions, indent=2))
EOF
)"

if [ "$MODE_CHECK" -eq 1 ]; then
    run_preflight
    bd_display="${DOKTOK_BACKUP_DIR:-$(_env_get "$BACKUP_ENV_FILE" DOKTOK_BACKUP_DIR || true)}"
    [ -n "$bd_display" ] || bd_display="/var/lib/doktok/backups"
    python3 - "$PREFLIGHT_JSON" "$PLANNED_ACTIONS_JSON" "$BACKUP_ENV_FILE" "$DOTENV_FILE" "$bd_display" <<'EOF'
import json, sys
pf = json.loads(sys.argv[1])
print(json.dumps({
    "mode": "check",
    "dry_run": True,
    "preflight": pf,
    "planned_actions": json.loads(sys.argv[2]),
    "paths": {
        "backup_env_file": sys.argv[3],
        "dotenv_file": sys.argv[4],
        "backup_dir": sys.argv[5],
    },
}, indent=2))
EOF
    exit 0
fi

if [ "$PRUNE_LEGACY" -eq 1 ] && [ "$MODE_APPLY" -eq 0 ] && [ "$VERIFY_NOW" -eq 0 ]; then
    echo "error: --prune-legacy requires --apply (after fresh verification) or --verify-now." >&2
    echo "Run: sudo BACKUP_ENV_FILE=${BACKUP_ENV_FILE} ENV_FILE=${DOTENV_FILE} CONFIRM_PRUNE_LEGACY=pg $0 --apply --prune-legacy" >&2
    exit 4
fi

if [ "$(id -u)" -ne 0 ] && [ "$ALLOW_NON_ROOT" -ne 1 ]; then
    echo "error: --apply / --verify-now must run as root (use --allow-non-root only in test harnesses)" >&2
    exit 1
fi

run_preflight
if [ "$(printf '%s' "$PREFLIGHT_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["ok"])')" != "True" ]; then
    echo "error: preflight checks failed (set/not-set summary below; no secrets printed):" >&2
    printf '%s\n' "$PREFLIGHT_JSON" >&2
    exit 1
fi

if [ "$MODE_APPLY" -eq 1 ]; then
    # 1. AzCopy install (idempotent, 0700 temp dir + trap cleanup).
    AZ_TMP_DIR=""
    cleanup_az_tmp() {
        if [ -n "$AZ_TMP_DIR" ]; then
            case "$AZ_TMP_DIR" in
                "${TMPDIR:-/tmp}"/doktok-azcopy.*|/tmp/doktok-azcopy.*|/var/folders/*/doktok-azcopy.*)
                    rm -rf -- "$AZ_TMP_DIR" ;;
            esac
        fi
    }
    trap cleanup_az_tmp EXIT

    az_ok=0
    if [ -x "$AZCOPY_BIN" ] && "$AZCOPY_BIN" --version >/dev/null 2>&1; then
        az_ok=1
    fi
    if [ "$az_ok" -ne 1 ]; then
        echo "[cutover] installing AzCopy at $AZCOPY_BIN from $AZCOPY_URL"
        AZ_TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/doktok-azcopy.XXXXXX")"
        chmod 0700 "$AZ_TMP_DIR"
        mkdir -m 0700 "$AZ_TMP_DIR/extract"
        "$CURL_BIN" -fsSL "$AZCOPY_URL" -o "$AZ_TMP_DIR/azcopy.tar.gz"
        tar -xf "$AZ_TMP_DIR/azcopy.tar.gz" -C "$AZ_TMP_DIR/extract"
        az_found="$(find "$AZ_TMP_DIR/extract" -type f -name azcopy -print -quit)"
        if [ -z "$az_found" ]; then
            echo "error: azcopy binary not found inside downloaded tarball" >&2
            exit 1
        fi
        mkdir -p "$(dirname "$AZCOPY_BIN")"
        install -m 0755 "$az_found" "$AZCOPY_BIN"
        if ! "$AZCOPY_BIN" --version >/dev/null 2>&1; then
            echo "error: installed azcopy --version check failed" >&2
            exit 1
        fi
    else
        echo "[cutover] AzCopy already present and executable at $AZCOPY_BIN"
    fi

    # 2. DOKTOK_ARCHIVE_KEY generation (once-only offline print on generation).
    existing_archive_key="$(_env_get "$BACKUP_ENV_FILE" DOKTOK_ARCHIVE_KEY || true)"
    if [ -z "$existing_archive_key" ]; then
        new_archive_key="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
        key_json="$(NEW_K="$new_archive_key" python3 -c 'import json,os; print(json.dumps({"DOKTOK_ARCHIVE_KEY": os.environ["NEW_K"]}))')"
        _env_upsert_json "$BACKUP_ENV_FILE" "$key_json"
        unset key_json
        echo "======================================================================"
        echo "SAVE THIS OFFLINE (DOKTOK_ARCHIVE_KEY): ${new_archive_key}"
        echo "Store in an offline password manager alongside DOKTOK_RESTIC_PASSWORD."
        echo "Recovery instructions: deploy/systemd/README.md (backup.env + Recovery Kit)."
        echo "======================================================================"
        unset new_archive_key
    else
        echo "[cutover] DOKTOK_ARCHIVE_KEY already present in backup.env (not printing value)"
        unset existing_archive_key
    fi

    # 3. Other required keys into backup.env without logging values.
    populate_json="$(_populate_backup_env)"
    if [ -n "$populate_json" ] && [ "$populate_json" != "{}" ]; then
        _env_upsert_json "$BACKUP_ENV_FILE" "$populate_json"
    fi
    chmod 0600 "$BACKUP_ENV_FILE"

    # 4. Retire legacy timers/services + install new systemd units.
    legacy_timers=(
        doktok-azure-sync.timer doktok-backup-diff.timer doktok-backup-full.timer
        doktok-pg-wal-freshness.timer doktok-check-backup.timer doktok-backup-pg-logical.timer
    )
    legacy_services=(
        doktok-azure-sync.service doktok-backup-diff.service doktok-backup-full.service
        doktok-pg-wal-freshness.service doktok-check-backup.service
    )
    for t in "${legacy_timers[@]}"; do
        systemctl disable --now "$t" >/dev/null 2>&1 || true
    done
    for s in "${legacy_services[@]}"; do
        systemctl stop "$s" >/dev/null 2>&1 || true
    done

    BACKUP_ENV_FILE="$BACKUP_ENV_FILE" DOKTOK_BACKUP_ENV_FILE="$BACKUP_ENV_FILE" \
        bash "$INSTALL_SYSTEMD_SCRIPT"

    # 5. Retire pgBackRest WAL archiving (archive_mode=off + DB restart).
    build_compose
    if [ "$RETIRE_WAL" -eq 1 ]; then
        echo "[cutover] setting archive_mode=off and restarting db container"
        "${compose[@]}" exec -T db psql -U doktok -d doktok \
            -c "ALTER SYSTEM SET archive_mode = 'off';"
        if [ -f "$DOTENV_FILE" ]; then
            _env_upsert_json "$DOTENV_FILE" '{"DOKTOK_PG_ARCHIVE_MODE":"off"}'
            chmod 0600 "$DOTENV_FILE" || true
        else
            echo "error: $DOTENV_FILE missing - cannot persist DOKTOK_PG_ARCHIVE_MODE=off across container restarts" >&2
            exit 1
        fi
        # Compose command changes -> container recreated with -c archive_mode=off (overrides command-line on next start).
        "${compose[@]}" up -d --no-deps db
        am_off=0
        for _ in $(seq 1 15); do
            am_val="$("${compose[@]}" exec -T db psql -U doktok -d doktok -At -c "show archive_mode" 2>/dev/null | tr -d '[:space:]' || true)"
            if [ "$am_val" = "off" ]; then am_off=1; break; fi
            sleep 1
        done
        if [ "$am_off" -ne 1 ]; then
            echo "error: archive_mode is '${am_val:-unknown}' (expected off) after db restart - aborting cutover before backups/prune" >&2
            exit 1
        fi
        echo "[cutover] archive_mode=off verified active and persisted. Legacy backups/pg is NOT deleted (use --prune-legacy after verification)."
    else
        echo "[cutover] --keep-pgbackrest-wal set: leaving archive_mode unchanged"
    fi
fi

# Load non-interactively needed env values for child scripts from backup.env (fallback .env)
# for BOTH --apply and --verify-now runs (never echoed). Runs after key population on --apply.
for k in DOKTOK_RESTIC_PASSWORD DOKTOK_AZURE_SAS DOKTOK_AZURE_ACCOUNT DOKTOK_AZURE_CONTAINER \
         DOKTOK_ARCHIVE_KEY DOKTOK_BACKUP_DIR; do
    v="$(_env_get "$BACKUP_ENV_FILE" "$k" || true)"
    if [ -z "$v" ] && [ -f "$DOTENV_FILE" ]; then
        v="$(_env_get "$DOTENV_FILE" "$k" || true)"
    fi
    if [ -n "$v" ]; then
        export "$k=$v"
    fi
    unset v
done
if [ -f "$DOTENV_FILE" ]; then
    export DOKTOK_COMPOSE_ENV_FILE="${DOKTOK_COMPOSE_ENV_FILE:-$DOTENV_FILE}"
fi
if [ -z "${DOKTOK_SECRETS_KEY:-}" ] && [ -f "$DOTENV_FILE" ]; then
    sk="$(_env_get "$DOTENV_FILE" DOKTOK_SECRETS_KEY || true)"
    [ -n "$sk" ] && export DOKTOK_SECRETS_KEY="$sk"
    unset sk
fi

build_compose

run_verify_pipeline() {
    echo "[cutover] running local backup"
    bash "$BACKUP_LOCAL_SCRIPT" || { echo "error: backup-local.sh failed - stopping cutover" >&2; exit 1; }
    echo "[cutover] running azure daily backup"
    bash "$AZURE_DAILY_SCRIPT" || { echo "error: azure-daily-backup.sh failed - stopping cutover" >&2; exit 1; }
    echo "[cutover] running isolated restore verification"
    bash "$VERIFY_RESTORE_SCRIPT" --sample-hashes 20 \
        || { echo "error: verify-backup-restore.sh failed - stopping cutover" >&2; exit 1; }
}

run_verify_pipeline

if [ "${MODE_APPLY:-0}" -eq 1 ]; then
    if [ -f "$DOTENV_FILE" ]; then
        _env_upsert_json "$DOTENV_FILE" '{"DOKTOK_DRP_ALLOW_ADMIN_JWT":"true"}'
        chmod 0600 "$DOTENV_FILE" || true
        build_compose
        echo "[cutover] recreating backend so DRP operator flag and new API endpoints are live"
        "${compose[@]}" up -d --no-deps backend
    else
        echo "warn: $DOTENV_FILE not found - set DOKTOK_DRP_ALLOW_ADMIN_JWT=true in backend env for UI admin controls" >&2
    fi
fi

if [ "$PRUNE_LEGACY" -eq 1 ]; then
    # Load env from backup.env for manual --verify-now invocations that skipped step 3 exports.
    if [ -z "${DOKTOK_RESTIC_PASSWORD:-}" ]; then
        export DOKTOK_RESTIC_PASSWORD="$(_env_get "$BACKUP_ENV_FILE" DOKTOK_RESTIC_PASSWORD || true)"
    fi
    if [ -z "${DOKTOK_RESTIC_PASSWORD:-}" ] && [ -f "$DOTENV_FILE" ]; then
        export DOKTOK_RESTIC_PASSWORD="$(_env_get "$DOTENV_FILE" DOKTOK_RESTIC_PASSWORD || true)"
    fi
    export RESTIC_PASSWORD="${DOKTOK_RESTIC_PASSWORD:-}"
    bd="${DOKTOK_BACKUP_DIR:-$(_env_get "$BACKUP_ENV_FILE" DOKTOK_BACKUP_DIR || true)}"
    [ -n "$bd" ] || bd="/var/lib/doktok/backups"

    pg_restic_dir="${bd}/pg-restic"
    if [ ! -d "$pg_restic_dir" ] || [ -z "$(ls -A "$pg_restic_dir" 2>/dev/null)" ]; then
        echo "error: $pg_restic_dir missing or empty - refusing to prune legacy" >&2
        exit 1
    fi
    pg_repo_c="${DOKTOK_PG_RESTIC_REPO:-/backups/pg-restic}"
    if ! "${compose[@]}" run --rm -T -e RESTIC_PASSWORD backup-runner \
        restic -r "$pg_repo_c" cat config >/dev/null 2>&1; then
        echo "error: restic cat config failed on local pg-restic repo - refusing to prune legacy" >&2
        exit 1
    fi

    if [ -n "$STATUS_DIR_OVERRIDE" ]; then
        st_dir="$STATUS_DIR_OVERRIDE"
    else
        st_dir="${bd}/status"
    fi
    python3 "${SCRIPT_DIR}/restore_points_index.py" --status-dir "$st_dir" || true
    if ! python3 - "$st_dir/restore-points.json" <<'EOF'
import json, sys
try:
    data = json.loads(open(sys.argv[1], encoding="utf-8").read())
except Exception:
    sys.exit(1)
az = data.get("azure")
if not isinstance(az, list) or not any(
    isinstance(x, dict) and str(x.get("manifest_blob", "")).startswith("db/manifest-") for x in az
):
    sys.exit(1)
EOF
    then
        echo "error: no Azure db/manifest-* verified via restore-points.json - refusing to prune legacy" >&2
        exit 1
    fi

    systemctl disable --now doktok-pg-wal-freshness.timer || true

    if [ "${CONFIRM_PRUNE_LEGACY:-}" != "pg" ]; then
        echo "prune-legacy safety check: CONFIRM_PRUNE_LEGACY=pg is NOT set - nothing deleted." >&2
        echo "To actually delete ${bd}/pg after verification passes, run:" >&2
        echo "sudo BACKUP_ENV_FILE=${BACKUP_ENV_FILE} ENV_FILE=${DOTENV_FILE} CONFIRM_PRUNE_LEGACY=pg $0 --apply --prune-legacy" >&2
        exit 4
    fi

    python3 - "$bd" <<'EOF'
import os, shutil, sys
bd = os.path.realpath(sys.argv[1])
target = os.path.realpath(os.path.join(bd, "pg"))
raw_target = os.path.join(bd, "pg")
if target != raw_target or os.path.basename(target) != "pg" or target == "/" or os.path.islink(raw_target):
    raise SystemExit(f"refusing unsafe legacy pg path: {target}")
if not os.path.isdir(target):
    print(f"legacy pg dir {target} already absent (idempotent)")
    raise SystemExit(0)
# Keep the mountpoint directory itself (db container bind-mounts <BACKUP_DIR>/pg); delete contents only.
for entry in os.listdir(target):
    child = os.path.join(target, entry)
    if os.path.isdir(child) and not os.path.islink(child):
        shutil.rmtree(child)
    else:
        os.unlink(child)
print(f"removed legacy pgBackRest repo contents in {target} (mountpoint dir kept; pg-restic untouched)")
EOF
fi
