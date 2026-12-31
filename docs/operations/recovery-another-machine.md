# Recovery HOWTO on a different machine (cross-machine test)

This guide shows how to **recover production backups onto a completely different machine** — for example **your Mac development machine** or a fresh Linux box — to prove your backups really work.

**Safety first — why this is safe to run:**
- It restores into a **brand-new, throwaway Postgres container** (`doktok-recovery-test-pg`) with **no network port published**.
- It **never connects to or writes into** your live production database, and it **never touches** any local dev database on the machine you are testing on.
- It uses **only Python 3 (stdlib), `openssl`, `zstd` and Docker** — **no `root`/`sudo`, no `systemd`, and no `azcopy` required** (so it works the same on macOS and Linux).
- It needs only a **read + list Azure SAS** (it cannot delete or overwrite any backup).

Time and space to expect:
- **Database only:** ~350 MB compressed archive download; about **1–5 minutes** on a normal connection and ~8 GB free Docker disk.
- **Sample files (25 files):** a few seconds, negligible disk.
- **All files:** about **12 GB** download from Azure — plan **≥ 20 GB free disk** and several minutes on fast internet. Downloads are **resumable** (re-running skips files already downloaded with the right size).

---

## 0. Before you start: what you need

On the machine you are recovering **to**:

- **Docker** installed and running (Docker Desktop on Mac is fine).
- **Python 3** (`python3 --version`).
- **`openssl`** that supports `-pbkdf2` (built-in OpenSSL/LibreSSL on current macOS works — verified on macOS with OpenSSL 4).
- **`zstd`** binary (`brew install zstd` on macOS if missing; on Debian/Ubuntu `sudo apt-get install -y zstd`).
- A checkout of **DokTok NG** at a commit that includes `deploy/restore-azure-objects.py` (current `main`):

```bash
# Fresh clone on a new machine:
git clone https://github.com/lucianhanga/doktok-ng.git
cd doktok-ng

# OR, on your Mac using the existing checkout:
cd /Users/lucian.hanga/private/lgit/doktok-ng
git pull --ff-only origin main
```

### Credentials you need (have them at hand)

| What | Where to find it | Used for |
| --- | --- | --- |
| **Azure storage account name** (`DOKTOK_AZURE_ACCOUNT`) | Server: `/etc/doktok/backup.env` (not secret) | Locating your backup storage |
| **Azure container name** (`DOKTOK_AZURE_CONTAINER`, normally `doktok-backups`) | Server: `/etc/doktok/backup.env` (not secret) | Locating the backup container |
| **`DOKTOK_ARCHIVE_KEY`** | Offline password manager, or `/etc/doktok/backup.env` on prod | Decrypting the daily DB archive |
| **Azure read + list SAS token** | Generate a fresh temporary one in Azure Portal (below), or copy `DOKTOK_AZURE_SAS` from `backup.env` | Reading `manifest`, `db/` and `objects/` from Azure |

#### Recommended: create a temporary **read-only SAS** in Azure Portal (2 minutes)

Using a read-only SAS on a non-prod machine is safer than using the server's upload SAS, because it **cannot modify or delete any backup** and **expires on its own**:

1. Open Azure Portal → **Storage accounts** → your DokTok storage account.
2. Left menu → **Containers** → click the backup container (e.g. `doktok-backups`).
3. Left menu (under Settings) → **Shared access signature**.
4. Under **Permissions**, tick **only `Read` and `List`** (leave Add, Create, Write, Delete, Set Immutability **unticked**).
5. Set **Expiry** to 2–3 days from now (Start time can stay at default now-minus-15-minutes). Keep **Allowed IP addresses** blank unless you have a fixed public IP.
6. Click **Generate SAS and connection string** and copy the **`SAS token`** value (`sv=...&sig=...`).

The scripts accept the SAS token **with or without** a leading `?`.

---

## Step 1. Load secrets into your shell (not saved in shell history)

Run these in `bash` or `zsh` (tested in macOS `zsh`):

```bash
export DOKTOK_AZURE_ACCOUNT="YOUR_ACCOUNT_NAME"
export DOKTOK_AZURE_CONTAINER="doktok-backups"

printf "Paste Azure SAS token: "
read -rs DOKTOK_AZURE_SAS
echo
export DOKTOK_AZURE_SAS

printf "Paste DOKTOK_ARCHIVE_KEY: "
read -rs DOKTOK_ARCHIVE_KEY
echo
export DOKTOK_ARCHIVE_KEY
```

(`read -rs` hides what you paste and avoids putting the secret on the command line.)

## Step 2. Inspect the latest Azure backup manifest (no restore yet)

Lists the latest daily DB manifest and verifies your SAS and network access work:

```bash
python3 deploy/restore-backup.py azure \
  | python3 -c 'import json,sys; d=json.load(sys.stdin)["manifest_data"]; print("manifest date:", d.get("created_at")); print("archive bytes:", d.get("pg_archive_bytes")); print("tables in manifest:", len(d.get("table_counts", {})))'
```

You should see the latest daily backup date, archive size (~350 MB), and number of tables (tens of tables).

## Step 3. Start an isolated scratch Postgres container

Uses the public `pgvector/pgvector:pg17` image (same Postgres 17 + pgvector base as production). The container gets a random password via environment and **no `-p` host port mapping**:

```bash
export PG_CONTAINER="doktok-recovery-test-pg"
export PG_DB="doktok_restore"

# Remove only our own earlier test container if one was left behind:
docker rm -fv "$PG_CONTAINER" >/dev/null 2>&1 || true

PG_PASS="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
export POSTGRES_PASSWORD="$PG_PASS"
docker run -d --name "$PG_CONTAINER" \
  -e POSTGRES_USER=postgres \
  -e POSTGRES_PASSWORD \
  -e POSTGRES_DB=postgres \
  pgvector/pgvector:pg17 >/dev/null
unset POSTGRES_PASSWORD PG_PASS

# Wait until Postgres is ready:
until docker exec "$PG_CONTAINER" pg_isready -U postgres >/dev/null 2>&1; do sleep 1; done

# Create the empty target database for the restore:
docker exec "$PG_CONTAINER" psql -U postgres -d postgres -v ON_ERROR_STOP=1 \
  -c "CREATE DATABASE $PG_DB" >/dev/null
echo "Scratch Postgres ready in container: $PG_CONTAINER (database: $PG_DB)"
```

## Step 4. Restore the latest Azure database archive into it

Downloads the latest `db/pg-*.pgdump.zst.enc` (you can also pass `--date YYYY-MM-DD` or `--manifest-id <exact-ts>` to pick a specific day), verifies SHA-256 and byte size against the manifest, decrypts with `DOKTOK_ARCHIVE_KEY`, decompresses with `zstd`, and streams `pg_restore` **only into the scratch container**:

```bash
python3 deploy/restore-backup.py azure \
  --pg-container "$PG_CONTAINER" \
  --pg-db "$PG_DB" \
  --pg-user postgres \
  --confirm-restore-to "$PG_CONTAINER" \
  --scratch-dir /tmp/doktok-recovery-scratch \
  > /tmp/doktok-azure-restore-result.json && echo "DB restore finished OK"
```

> Safety note: `restore-backup.py` refuses to run without `--confirm-restore-to` matching the exact target container name, and refuses `doktok-prod-db` unless explicitly forced. Never point it at a container holding data you want to keep.

## Step 5. Verify restored table row counts match the backup manifest

This checks every table listed in the backup manifest against actual `SELECT count(*)` results in your restored database:

```bash
python3 - "$PG_CONTAINER" "$PG_DB" <<'PY'
import json, subprocess, sys

ctr, db = sys.argv[1], sys.argv[2]
with open("/tmp/doktok-azure-restore-result.json") as fh:
    manifest = json.load(fh)["manifest_data"]
counts = manifest.get("table_counts", {})
mismatches = []
for table, expected in sorted(counts.items()):
    out = subprocess.run(
        ["docker", "exec", ctr, "psql", "-U", "postgres", "-d", db, "-Atc",
         f'SELECT count(*) FROM "{table}"'],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    got = int(out)
    status = "OK" if got == int(expected) else "MISMATCH"
    if status != "OK":
        mismatches.append((table, expected, got))
    print(f"{table:32} restored={got:<10} manifest={expected}  {status}")

if mismatches:
    raise SystemExit(f"Row-count mismatches: {mismatches}")
print(f"\nALL {len(counts)} MANIFEST TABLE COUNTS MATCH")
PY
```

## Step 6. Recover files from Azure (`objects/`)

Azure stores files under `objects/<folder>/docs.active/...` (for production that folder is `dev`). `deploy/restore-azure-objects.py` downloads them without AzCopy and writes them so `<dest>` has the exact layout of `/data/files` (`<dest>/dev/docs.active/...`).

### Option A — Quick sample check (recommended for a fast test, ~25 files)

```bash
python3 deploy/restore-azure-objects.py --sample 25 --dest /tmp/doktok-recovered-files
```

### Option B — Full files recovery (all documents, ~12 GB, resumable)

```bash
python3 deploy/restore-azure-objects.py --all --dest /tmp/doktok-recovered-files
```

You can also add `--tenant dev` to only download one folder. Re-running skips files that already exist with the right size.

### Verify restored files against database records (after full restore, or on sampled files)

Checks that real file contents exist on disk for document `storage_path`s from the restored DB and have non-zero bytes:

```bash
python3 - "$PG_CONTAINER" "$PG_DB" /tmp/doktok-recovered-files <<'PY'
import subprocess, sys
from pathlib import Path

ctr, db, root = sys.argv[1], sys.argv[2], Path(sys.argv[3])
paths = subprocess.run(
    ["docker", "exec", ctr, "psql", "-U", "postgres", "-d", db, "-Atc",
     "SELECT storage_path FROM documents WHERE storage_path IS NOT NULL ORDER BY random() LIMIT 15"],
    capture_output=True, text=True, check=True,
).stdout.splitlines()

checked = 0
for sp in paths:
    rel = sp.removeprefix("/data/files/")
    folder = root / rel
    files = sorted(p for p in folder.rglob("*") if p.is_file()) if folder.is_dir() else ([folder] if folder.is_file() else [])
    non_empty = [p for p in files if p.stat().st_size > 0]
    if non_empty:
        checked += 1
        print(f"OK   {rel} -> {len(non_empty)} file(s), e.g. {non_empty[0].name} ({non_empty[0].stat().st_size} B)")
    else:
        print(f"MISS {rel} (expected if you only downloaded a --sample of files)")

print(f"\nVerified {checked} document folder(s) present on disk")
PY
```

## Step 7. Look around in the restored database (optional but reassuring)

Open `psql` inside the scratch container:

```bash
docker exec -it "$PG_CONTAINER" psql -U postgres -d "$PG_DB"
```

A few handy queries:

```sql
SELECT status, count(*) FROM documents GROUP BY status;
SELECT title, document_date, created_at FROM documents ORDER BY created_at DESC LIMIT 15;
SELECT title FROM documents WHERE title ILIKE '%Führerschein%' OR title ILIKE '%passport%';
SELECT count(*) FROM chat_messages;
\q
```

## Step 8. Clean up everything when done

Removes the scratch Postgres container and its data volume, temporary scratch files, and unsets the secrets from your shell:

```bash
docker rm -fv "$PG_CONTAINER"
rm -rf /tmp/doktok-recovery-scratch /tmp/doktok-azure-restore-result.json /tmp/doktok-azure-manifest.json
# Only remove restored files once you are sure you no longer want them (for full recovery you may keep them):
# rm -rf /tmp/doktok-recovered-files
unset DOKTOK_AZURE_SAS DOKTOK_ARCHIVE_KEY
```

Your temporary read-only SAS in Azure will also expire automatically on the date you chose in Step 0.

---

## What if I want to boot the full DokTok app from this recovery?

The steps above prove **database + file recovery** on a different machine without any risk. Booting the full web app from that recovered data additionally requires:

- Pointing a **separate, isolated DokTok instance** (its own database and `/data/files` volume — never your existing dev DB) at the restored database and the restored files (`/tmp/doktok-recovered-files` mounted at `/data/files`).
- Setting the **same `DOKTOK_SECRETS_KEY`** on that new instance as in production `.env`, otherwise secrets stored encrypted in the database (such as saved OpenAI keys or Azure credentials) cannot be decrypted there.
- Allowing DokTok to run forward database migrations on first startup (make sure you boot a DokTok version **equal to or newer** than the backup's code version; the manifest records `git_commit` and `migration_head`).

Alternative single-file option: `Admin → DRP` also offers a **portable encrypted export** (`.tgz.enc`, DB + files in one passphrase-protected file) and a preview/import flow. Its cross-machine restore is **destructive to the target stack** and also requires carrying the same `DOKTOK_SECRETS_KEY` to that machine — do not run it on a stack whose current data you want to keep. For testing on your Mac, the non-destructive steps above are the right tool.

## Troubleshooting

| Symptom | Likely cause & fix |
| --- | --- |
| `zstd: command not found` | Install `zstd` (`brew install zstd` on Mac, `sudo apt-get install zstd` on Debian/Ubuntu) and re-run Step 4. |
| `openssl: Unknown option: -pbkdf2` | Old openssl on PATH. On Mac run `brew install openssl@3` and use `/opt/homebrew/opt/openssl@3/bin/openssl` (or prepend it to `PATH` in a wrapper if needed — check `which openssl`). |
| `Azure HTTP 401` or `403` on list/download | SAS lacks `Read`/`List` or has expired. Re-generate a fresh `rl` SAS for the container (not the account-only service scope mismatch). |
| `ValueError` / `no manifest found` | Wrong `DOKTOK_AZURE_ACCOUNT` or `DOKTOK_AZURE_CONTAINER` name — check them in `/etc/doktok/backup.env` on prod. |
| `DOKTOK_ARCHIVE_KEY ... is required` or decrypt `bad decrypt` | Wrong or stale `DOKTOK_ARCHIVE_KEY` passphrase. Copy the exact current value from prod `backup.env` or your offline vault. |
| `safety guard: pass --confirm-restore-to ...` | `--confirm-restore-to` must exactly match `--pg-container`. |
| `The database does not exist` during restore | Step 3 `CREATE DATABASE` was skipped — run Step 3 on a fresh container. |
| Docker disk full on Mac | Docker Desktop → Settings → Resources → increase disk size, or remove old containers/images (`docker system df`). |
