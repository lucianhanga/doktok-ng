#!/usr/bin/env bash
#
# Alert if any backup leg is stale or its last run failed (M12 DEVOPS-D1). Reads the per-leg
# sentinels written by the backup scripts. Exits non-zero if anything needs attention - wire it to
# a systemd timer + OnFailure notification, and/or scrape it. Thresholds are ~3x the RPO target.
set -euo pipefail
cd "$(dirname "$0")/.."
source deploy/lib.sh

# leg -> max allowed age in seconds before it is "stale" (case helper = bash 3.2 portable).
max_for_leg() {
    case "$1" in
        files) printf '2700' ;;
        pg) printf '300' ;;
        offsite) printf '7200' ;;
        drill) printf '3024000' ;;
        *) printf '300' ;;
    esac
}
# Base backups run hourly diff / weekly full - max age default 3h (must NOT be masked by WAL stamps).
PG_BASE_MAX_AGE="${DOKTOK_PG_BASE_MAX_AGE_S:-10800}"

epoch_of() { # ISO-8601 Z -> epoch (handle both BSD/macOS and GNU date)
    date -u -j -f "%Y-%m-%dT%H:%M:%SZ" "$1" +%s 2>/dev/null || date -u -d "$1" +%s
}

json_str() { sed -n -E 's/.*"'"$2"'":[[:space:]]*"([^"]*)".*/\1/p' "$1" | head -1; }
json_bool() { sed -n -E 's/.*"'"$2"'":[[:space:]]*(true|false).*/\1/p' "$1" | head -1; }

now="$(date -u +%s)"
problems=0
for leg in files pg offsite drill; do
    f="${STATUS_DIR}/${leg}.json"
    if [ ! -f "$f" ]; then
        warn "${leg}: no status reported yet"
        problems=$((problems + 1))
        continue
    fi
    leg_ok="$(json_bool "$f" ok)"
    ts="$(json_str "$f" last_run_at)"
    age=$((now - $(epoch_of "$ts")))
    if [ "$leg_ok" != "true" ]; then
        err "${leg}: last run FAILED (${ts})"
        problems=$((problems + 1))
    elif [ "$age" -gt "$(max_for_leg "$leg")" ]; then
        err "${leg}: STALE - ${age}s old (max $(max_for_leg "$leg")s)"
        problems=$((problems + 1))
    else
        ok "${leg}: fresh (${age}s old)"
    fi
done

# M3: pg WAL freshness must not hide a failed or overdue pg base backup.
pg_f="${STATUS_DIR}/pg.json"
if [ -f "$pg_f" ]; then
    base_ok="$(json_bool "$pg_f" base_backup_ok)"
    if [ "$base_ok" = "false" ]; then
        err "pg base backup: last base backup FAILED or reported error"
        problems=$((problems + 1))
    fi
fi
pg_base_f="${STATUS_DIR}/pg_base.json"
if [ -f "$pg_base_f" ]; then
    b_ok="$(json_bool "$pg_base_f" ok)"
    b_ts="$(json_str "$pg_base_f" last_run_at)"
    b_age=""
    if [ -n "$b_ts" ]; then b_age=$((now - $(epoch_of "$b_ts"))); fi
    if [ "$b_ok" != "true" ]; then
        err "pg base backup: unhealthy ($b_ts)"
        problems=$((problems + 1))
    elif [ -n "$b_age" ] && [ "$b_age" -gt "$PG_BASE_MAX_AGE" ]; then
        err "pg base backup: STALE - ${b_age}s old (max ${PG_BASE_MAX_AGE}s)"
        problems=$((problems + 1))
    else
        ok "pg base backup: fresh (${b_age:-?}s old)"
    fi
fi

if [ "$problems" -eq 0 ]; then
    ok "all backup legs healthy"
else
    err "${problems} backup leg(s) need attention"
    exit 1
fi
