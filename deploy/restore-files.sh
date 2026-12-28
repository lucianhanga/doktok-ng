#!/usr/bin/env bash
#
# Restore the files_root tree from the local restic repository (M12). DESTRUCTIVE if the target is a
# live files_root - restore into staging or an empty dir, then swap.
#
# Usage:  ./deploy/restore-files.sh <target-dir> [snapshot-id]   (snapshot defaults to latest)
set -euo pipefail
cd "$(dirname "$0")/.."
source deploy/lib.sh

require restic
: "${DOKTOK_RESTIC_PASSWORD:?set DOKTOK_RESTIC_PASSWORD}"
export RESTIC_REPOSITORY="$FILES_REPO"
export RESTIC_PASSWORD="$DOKTOK_RESTIC_PASSWORD"
trap 'err "files restore FAILED"' ERR

target="${1:?usage: restore-files.sh <target-dir> [snapshot-id]}"
snapshot="${2:-latest}"
case "$target" in
    ""|"/"|".") err "unsafe target '$target'"; exit 2 ;;
esac

# Mockable probes (tests override via PATH shims or function override after sourcing helpers).
_src_size_bytes() {
    local kb
    kb="$(du -sk "$1" 2>/dev/null | awk '{print $1}')"
    case "${kb:-0}" in ''|*[!0-9]*) kb=0 ;; esac
    printf '%s\n' "$(( kb * 1024 ))"
}

_avail_bytes() {
    local avail_kb
    avail_kb="$(df -P "$1" 2>/dev/null | tail -1 | awk '{print $4}')"
    case "${avail_kb:-0}" in ''|*[!0-9]*) avail_kb=0 ;; esac
    printf '%s\n' "$(( avail_kb * 1024 ))"
}

_is_mountpoint() {
    if command -v mountpoint >/dev/null 2>&1; then
        mountpoint -q "$1"
    else
        python3 -c 'import os, sys; raise SystemExit(0 if os.path.ismount(sys.argv[1]) else 1)' "$1"
    fi
}

parent_dir="$(dirname "$target")"
mkdir -p "$parent_dir"

# restic recreates the snapshot's absolute path under --target (a snapshot of /x/y restores into
# <target>/x/y), so restore into a scratch dir SIBLING of target (same filesystem -> atomic rename)
# first and then swap it into place. Live target is never pre-wiped (#1228).
scratch="$(mktemp -d "${target}.scratch.XXXXXX")"
old_target="${target}.old.$$"
cleanup() {
    local rc=$?
    trap - EXIT ERR
    if [ -n "${scratch:-}" ] && [ -d "$scratch" ]; then
        rm -rf "$scratch"
    fi
    exit "$rc"
}
trap cleanup EXIT

# The tree's location comes from the snapshot's own recorded path (#827): a repo rebuilt by
# azure-fetch, or a FILES_ROOT that moved since the snapshot, still restores. restic always
# records paths; single-root snapshots are the repo's invariant (backup-files.sh).
snap_root="$(restic snapshots "$snapshot" --json | sed -n 's/.*"paths":\["\([^"]*\)"\].*/\1/p')"
[ -n "$snap_root" ] || { err "cannot read the recorded path of snapshot $snapshot"; exit 1; }
echo "restoring snapshot $snapshot (path $snap_root) -> $target"
restic restore "$snapshot" --target "$scratch"
src_tree="$scratch$snap_root"
[ -d "$src_tree" ] || { err "restored tree missing at $src_tree"; exit 1; }

# Pre-flight disk space check BEFORE touching live target (need source size x 1.1 margin).
size_bytes="$(_src_size_bytes "$src_tree")"
need_bytes="$(( size_bytes * 11 / 10 ))"
avail_bytes="$(_avail_bytes "$parent_dir")"
if [ "$avail_bytes" -lt "$need_bytes" ]; then
    err "insufficient disk space on $parent_dir: available ${avail_bytes}B < required ${need_bytes}B (target untouched)"
    exit 1
fi

if [ ! -L "$target" ] && { [ ! -e "$target" ] || { [ -d "$target" ] && ! _is_mountpoint "$target"; }; }; then
    # Non-mountpoint directory (or absent target): atomic same-filesystem rename swap.
    moved_old=0
    if [ -e "$target" ]; then
        [ ! -e "$old_target" ] || { err "stale old target exists: $old_target"; exit 1; }
        mv -f "$target" "$old_target"
        moved_old=1
    fi
    if mv "$src_tree" "$target"; then
        if [ "$moved_old" = "1" ]; then
            rm -rf "$old_target"
        fi
    else
        rc=$?
        err "swap rename failed (rc=${rc}); restoring prior target"
        if [ "$moved_old" = "1" ] && [ ! -e "$target" ]; then
            mv -f "$old_target" "$target" || err "CRITICAL: manual restore needed from $old_target"
        fi
        exit 1
    fi
else
    # Mountpoint root (cannot rename mount itself): rsync updates in place and only removes
    # extraneous entries as it writes - never wipe live target before copying (#1228).
    mkdir -p "$target"
    if command -v rsync >/dev/null 2>&1; then
        rsync -a --delete "$src_tree/" "$target/"
    else
        # Fallback without pre-delete: overwrite/add from complete scratch (never pre-wipe).
        cp -a "$scratch$snap_root/." "$target/"
    fi
fi

# Staging copy-back (dev-on-macOS workaround, #745; see backup-files.sh): when the files_root was
# staged through a container-local dir, a restore into the live files_root must be synced back to
# the real tree at DOKTOK_FILES_STAGE_SRC. Restores into other targets (test dirs) stay untouched.
if [ -n "${DOKTOK_FILES_STAGE_SRC:-}" ] && [ "$target" = "$FILES_ROOT" ]; then
    echo "syncing restored tree -> $DOKTOK_FILES_STAGE_SRC (virtiofs O_NOATIME workaround)"
    find "$DOKTOK_FILES_STAGE_SRC" -mindepth 1 -delete
    cp -a "$target/." "$DOKTOK_FILES_STAGE_SRC/"
fi
ok "files_root restored from snapshot $snapshot to $target"
