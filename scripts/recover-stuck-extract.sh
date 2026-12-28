#!/usr/bin/env bash
#
# Recover documents stuck in 'processing'/'failed' because their staged source
# (in.process/<job_id>/source.<ext>) vanished: a worker crash inside the staged-intake
# handoff window left the ingestion job non-terminal, and stale-job recovery moved the
# file back to ingest/ and deleted the workdir while the document still referenced it.
# Every extract attempt then failed with "no such file".
#
# The bytes survive: the re-queued file was deduped against the still-processing twin
# and parked under duplicates/<job_id>/. This script, for each stuck document:
#   1. finds the surviving copy (duplicates/ or ingest/), verified by sha256;
#   2. restores it to the recorded staged_source path;
#   3. resets the document to 'processing' (if terminally failed) and resets the
#      'extract' feature row to pending - the reconciler re-runs extract within a minute.
#
# Runs against the production containers on the box (h-iot-serv, lh@192.168.1.10):
#   ssh lh@192.168.1.10 'bash -s' < scripts/recover-stuck-extract.sh          # dry-run
#   ssh lh@192.168.1.10 'bash -s -- --apply' < scripts/recover-stuck-extract.sh
# DB access goes through doktok-prod-db; file operations through doktok-prod-worker
# (the doktok-files volume is mounted rw there; the backend mounts it read-only).
#
# Security (#1132): filenames/paths come from DB rows (attacker-controlled upload names).
# Every container command receives them as positional argv to `sh -s -- ...` via heredoc
# (never spliced into `sh -c`), and SQL binds tenant/doc_id via psql `:'var'` quoting.
#
# Config (env): DOKTOK_TENANT (default dev), FILES_ROOT_IN_CONTAINER (default /data/files)
set -euo pipefail

TENANT="${DOKTOK_TENANT:-dev}"
FILES_ROOT="${FILES_ROOT_IN_CONTAINER:-/data/files}"
DB="${DOKTOK_DB_CONTAINER:-doktok-prod-db}"
WORKER="${DOKTOK_WORKER_CONTAINER:-doktok-prod-worker}"
APPLY=0
[ "${1:-}" = "--apply" ] && APPLY=1

if [[ ! "$TENANT" =~ ^[A-Za-z0-9_-]{1,64}$ ]]; then
    printf 'invalid DOKTOK_TENANT (must match ^[A-Za-z0-9_-]{1,64}$): %q\n' "$TENANT" >&2
    exit 2
fi
if [ -z "$FILES_ROOT" ] || [[ "$FILES_ROOT" == *$'\n'* ]]; then
    printf 'invalid FILES_ROOT_IN_CONTAINER\n' >&2
    exit 2
fi

PSQL=(docker exec "$DB" psql -U doktok -d doktok -v ON_ERROR_STOP=1 -tA -v "tenant=$TENANT")

say() { printf '%s\n' "$*"; }
worker_sh() { docker exec -i "$WORKER" bash -s -- "$@"; }

# Read-only probes run even in dry-run, but ALWAYS via `sh -s --` positional argv (never sh -c).
# Heredocs live in function bodies (never lexically inside $(...), which breaks bash 3.2 parsers on
# case-pattern `)` tokens in heredoc text).
probe_staged() {
    worker_sh "$FILES_ROOT" "$TENANT" "$1" <<'EOF'
root="$1"; tenant="$2"; staged="$3"
case "$staged" in
    "$root/$tenant/"*) ;;
    *) exit 0 ;;
esac
if [ -f "$staged" ]; then printf 'yes'; fi
EOF
}

find_candidate() {
    worker_sh "$FILES_ROOT" "$TENANT" "$1" "$2" "$3" <<'EOF'
root="$1"; tenant="$2"; doc_id="$3"; filename="$4"; sha="$5"
base="$root/$tenant"
{
    if [ -d "$base/docs.active/$doc_id" ]; then
        find "$base/docs.active/$doc_id" -maxdepth 1 -type f -name 'original.*' -print0 2>/dev/null
    fi
    if [ -d "$base/duplicates" ]; then
        find "$base/duplicates" -type f -name "$filename" -print0 2>/dev/null
    fi
    if [ -d "$base/ingest" ]; then
        find "$base/ingest" -type f -name "$filename" -print0 2>/dev/null
    fi
} | while IFS= read -r -d '' f; do
    got="$(sha256sum "$f" 2>/dev/null | cut -d' ' -f1 || true)"
    if [ -z "$sha" ] || [ "$got" = "$sha" ]; then
        printf '%s\0' "$f"
        break
    fi
    printf '  ignore %s (sha256 mismatch)\n' "$f" >&2
done
EOF
}

apply_candidate() {
    worker_sh "$1" "$2" "$FILES_ROOT" "$TENANT" <<'EOF'
set -eu
src="$1"; dst="$2"; root="$3"; tenant="$4"
case "$src" in "$root/$tenant/"*) ;; *) exit 1 ;; esac
case "$dst" in "$root/$tenant/"*) ;; *) exit 1 ;; esac
mkdir -p "$(dirname "$dst")"
cp -n "$src" "$dst"
EOF
}

tmp_rows="$(mktemp "${TMPDIR:-/tmp}/doktok-recover-rows.XXXXXX")"
trap 'rm -f "$tmp_rows"' EXIT

say "== stuck documents (tenant=$TENANT, staged_source recorded) =="
rows_json="$("${PSQL[@]}" -c "
  SELECT json_build_object(
             'id', id::text,
             'staged', coalesce(metadata->>'staged_source', ''),
             'filename', original_filename,
             'sha', coalesce(sha256, ''),
             'status', status
         )::text
  FROM documents
  WHERE tenant_id = :'tenant'
    AND status IN ('processing','failed')
    AND metadata ? 'staged_source'
  ORDER BY created_at")"

# Decode JSON rows into NUL-delimited records so ANY character in a filename (' | $ ` newline)
# survives without field-splitting or shell evaluation. Never pass NUL through bash variables.
if [ -n "$rows_json" ]; then
    printf '%s\n' "$rows_json" | python3 -c '
import json, sys
keys = ("id", "staged", "filename", "sha", "status")
out = sys.stdout.buffer
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    row = json.loads(line)
    vals = [str(row.get(k) or "") for k in keys]
    if any("\x00" in v for v in vals):
        sys.exit("NUL byte in database row")
    out.write("\x00".join(vals).encode("utf-8") + b"\x00")
' > "$tmp_rows"
fi

recovered=0; skipped=0; processed=0
while
    IFS= read -r -d '' doc_id &&
    IFS= read -r -d '' staged &&
    IFS= read -r -d '' filename &&
    IFS= read -r -d '' sha &&
    IFS= read -r -d '' status
do
    processed=$((processed + 1))
    say "document $doc_id (status=$status)"
    say "  staged: $staged"

    if [[ ! "$doc_id" =~ ^[A-Za-z0-9_-]{1,64}$ ]]; then
        say "  SKIP: unexpected document id format"
        skipped=$((skipped + 1)); continue
    fi
    if [ -z "$staged" ]; then
        say "  SKIP: no staged_source path recorded"
        skipped=$((skipped + 1)); continue
    fi
    case "$staged" in
        "$FILES_ROOT/$TENANT/"*) ;;
        *) say "  SKIP: staged_source outside tenant files root"
           skipped=$((skipped + 1)); continue ;;
    esac

    staged_present="$(probe_staged "$staged")"
    if [ "$staged_present" = "yes" ]; then
        say "  OK: staged source already present (extract will retry on its own)"
        continue
    fi

    # Surviving copy, most likely first: (a) a previous extract attempt moved the source into
    # the document's own docs.active/<id>/original.* before dying pre-activation; (b) a deduped
    # re-ingest parked it in duplicates/; (c) it still sits unprocessed in ingest/.
    # Verify by content hash before restoring. All paths/names travel as positional argv ($1..$5).
    cand_file="${tmp_rows}.cand"
    find_candidate "$doc_id" "$filename" "$sha" >"$cand_file"
    candidate=""
    if [ -s "$cand_file" ]; then
        IFS= read -r -d '' candidate < "$cand_file" || candidate=""
    fi
    rm -f "$cand_file"

    if [ -z "$candidate" ]; then
        say "  SKIP: no surviving copy under docs.active/$doc_id/, duplicates/ or ingest/."
        say "        Restore from the restic files backup or re-upload."
        skipped=$((skipped + 1)); continue
    fi

    say "  restore: found verified surviving copy -> staged path"
    if [ "$APPLY" = 1 ]; then
        apply_candidate "$candidate" "$staged"
        # ExtractStage only runs on 'processing' documents; a terminally failed one must
        # be re-opened, and the extract feature row reset so claim_next picks it up.
        "${PSQL[@]}" -v "doc_id=$doc_id" -c \
            "UPDATE documents SET status='processing' WHERE tenant_id=:'tenant' AND id=:'doc_id' AND status='failed'" >/dev/null
        "${PSQL[@]}" -v "doc_id=$doc_id" -c \
            "UPDATE document_features SET status='pending', attempts=0, last_error=NULL, next_attempt_at=NULL, updated_at=now() WHERE tenant_id=:'tenant' AND document_id=:'doc_id' AND feature='extract'" >/dev/null
    else
        say "  [dry-run] would copy verified candidate and reset document/feature status"
    fi
    recovered=$((recovered + 1))
done < "$tmp_rows"

if [ "$processed" -eq 0 ]; then
    say "none found - nothing to do"
    exit 0
fi

say "== done: $recovered restored, $skipped skipped =="
if [ "$APPLY" = 1 ] && [ "$recovered" -gt 0 ]; then
    say "the worker reconciler re-runs extract within ~60s; watch:"
    say "  docker logs -f $WORKER"
    say "once active, the parked duplicates/<job>/ copy and its DUPLICATE document row"
    say "can be deleted (they reference the recovered document via duplicate_of)."
else
    say "re-run with --apply to perform the recovery."
fi
