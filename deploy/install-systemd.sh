#!/usr/bin/env bash
#
# Install the DokTok backup + DRP-freshness systemd timers on the host (M12 #377). Idempotent:
# copies the unit files from deploy/systemd/, reloads systemd, and enables --now the timers. Run as
# root on the deployment box (the units need Docker access in compose mode and write the root-owned
# status sentinels). Expects /etc/doktok/backup.env to exist (see deploy/systemd/README.md).
# Renders PathExists= in every installed .path unit from DOKTOK_BACKUP_DIR in backup.env because
# systemd .path units cannot interpolate EnvironmentFile.
#
# Overrides (for tests / cutover): BACKUP_ENV_FILE (or DOKTOK_BACKUP_ENV_FILE), SYSTEMD_UNIT_DIR.
#   sudo DOKTOK_REPO=/opt/doktok ./deploy/install-systemd.sh
set -euo pipefail
cd "$(dirname "$0")/.."

env_file="${BACKUP_ENV_FILE:-${DOKTOK_BACKUP_ENV_FILE:-/etc/doktok/backup.env}}"
unit_dir="${SYSTEMD_UNIT_DIR:-/etc/systemd/system}"

backup_dir="$(
    python3 - "$env_file" "${DOKTOK_BACKUP_DIR:-}" <<'EOF'
import sys
from pathlib import Path

def parse(p: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        lines = p.read_text(encoding="utf-8").splitlines()
    except OSError:
        return out
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        out[k.strip()] = v
    return out

vals = parse(Path(sys.argv[1]))
print(sys.argv[2] or vals.get("DOKTOK_BACKUP_DIR") or "/var/lib/doktok/backups")
EOF
)"
export DOKTOK_BACKUP_DIR="$backup_dir"
source deploy/lib.sh

if [ "$(id -u)" -ne 0 ] && [ -z "${SYSTEMD_UNIT_DIR:-}" ]; then
    err "run as root (the units need Docker + write the root-owned status dir)"
    exit 1
fi

[ -f "$env_file" ] || {
    err "missing ${env_file} - create it first (see deploy/systemd/README.md)"
    exit 1
}

mkdir -p "$unit_dir"

# Retire legacy timers that conflict with Azure Blob Versioning or stamp pgBackRest WAL state into
# pg.json (which local 4-hourly pg_dump restic snapshots no longer use).
legacy_units=(
    doktok-azure-sync.service doktok-azure-sync.timer
    doktok-backup-diff.service doktok-backup-diff.timer
    doktok-backup-full.service doktok-backup-full.timer
    doktok-pg-wal-freshness.service doktok-pg-wal-freshness.timer
    doktok-check-backup.service doktok-check-backup.timer
)
for u in "${legacy_units[@]}"; do
    case "$u" in
        *.timer)
            systemctl disable --now "$u" 2>/dev/null || true
            ;;
        *)
            systemctl stop "$u" 2>/dev/null || true
            ;;
    esac
done

units=(
    doktok-local-backup.service doktok-local-backup.timer
    doktok-azure-backup.service doktok-azure-backup.timer
    doktok-backup-pg-logical.service doktok-backup-pg-logical.timer
    doktok-restore-drill.service doktok-restore-drill.timer
    doktok-restore-drill-ondemand.service doktok-restore-drill-ondemand.path
    doktok-restore-import-ondemand.service doktok-restore-import-ondemand.path
    doktok-backup-ondemand.service doktok-backup-ondemand.path
    doktok-refresh-points.service doktok-refresh-points.path
    doktok-recovery-ondemand.service doktok-recovery-ondemand.path
)
for u in "${units[@]}"; do
    src="deploy/systemd/${u}"
    dst="${unit_dir}/${u}"
    if [[ "$u" == *.path ]]; then
        python3 - "$src" "$dst" "$backup_dir" <<'EOF'
import sys
from pathlib import Path

src, dst, backup_dir = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3].rstrip("/")
lines = src.read_text(encoding="utf-8").splitlines()
out: list[str] = []
found = False
for line in lines:
    if line.startswith("PathExists="):
        req_name = line.split("=", 1)[1].strip().rsplit("/", 1)[-1]
        out.append(f"PathExists={backup_dir}/status/requests/{req_name}")
        found = True
    else:
        out.append(line)
if not found:
    raise SystemExit(f"no PathExists= line found in {src}")
dst.write_text("\n".join(out) + "\n", encoding="utf-8")
EOF
        chmod 0644 "$dst"
    else
        install -m 0644 "$src" "$dst"
    fi
    ok "installed ${u}"
done

systemctl daemon-reload
# Timers + the on-demand .path get enabled --now; the drill/ondemand .service units are triggered by
# their timer/path, so they are installed but not enabled directly.
for t in \
    doktok-local-backup.timer doktok-azure-backup.timer \
    doktok-backup-pg-logical.timer \
    doktok-restore-drill.timer doktok-restore-drill-ondemand.path \
    doktok-restore-import-ondemand.path \
    doktok-backup-ondemand.path doktok-refresh-points.path doktok-recovery-ondemand.path; do
    systemctl enable --now "$t"
    ok "enabled ${t}"
done

# Provision the backend-writable request inbox for uid 10001 (M4: Docker auto-creates bind-mount
# dirs as root:root 0755, which breaks POST /drp/drill and portable restore request files).
ensure_status_requests_dir
ok "provisioned ${STATUS_DIR}/requests for backend uid 10001"

warn "timers installed; verify with: systemctl list-timers 'doktok-*'"
