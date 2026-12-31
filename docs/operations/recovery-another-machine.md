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

## Secrets checklist for a NEW host that will RUN DokTok (full server replacement)

The **recovery test below** only needs `DOKTOK_ARCHIVE_KEY` + a read-only SAS. If you want the new host to **actually run DokTok** as the replacement server (web app, logins, ongoing daily backups), there are **three groups** of secrets:

### A. Must be IDENTICAL to the old host (copy exact value from offline vault or old `.env` / `backup.env`)

| Secret | Set in (on new host) | Why it must match the old host |
| --- | --- | --- |
| **`DOKTOK_SECRETS_KEY`** | `.env` | Encrypts secrets stored **inside the database settings** — on prod your **OpenAI API key** is stored encrypted in DB settings (not in `.env`). With a different key, saved API keys/passwords cannot be decrypted and must be re-entered manually. Backend recovery preview checks `secrets_key_fingerprint` from the backup manifest and warns on mismatch. |
| **`DOKTOK_ARCHIVE_KEY`** | `/etc/doktok/backup.env` (and shell during restore) | Decrypts Azure daily DB archives (`db/pg-*.pgdump.zst.enc`), the Recovery Kit, and daily backup exports. Also used to encrypt the new host's daily DB archives. |
| **`DOKTOK_RESTIC_PASSWORD`** | `/etc/doktok/backup.env` | Required for **any local restic backup/restore** (without it local backup scripts refuse to run). Keep the old value — also lets you restore snapshots copied from the old host's local restic repo. |
| **`DOKTOK_PGBACKREST_CIPHER_PASS`** | `.env` | Legacy pgBackRest pass — still **required by `docker-compose.prod.yml` interpolation** (`:?set ...`) so `docker compose` parses without error. Copy from old `.env`. Keep `DOKTOK_PG_ARCHIVE_MODE=off` in `.env` (WAL archiving was retired at cutover — do not re-enable). |

### B. Required or used by DokTok, but CAN be freshly generated on the new host

| Secret | Set in (on new host) | Copy from old host vs generate new |
| --- | --- | --- |
| **`DOKTOK_DB_PASSWORD`** | `.env` | Password of Postgres role `doktok` in the new container (compose builds `DOKTOK_DATABASE_URL` from it). **Can be fresh** on a brand-new Postgres volume (`pg_restore` restores data, not role passwords). Use `python3 -c 'import secrets; print(secrets.token_urlsafe(24))'`. |
| **`DOKTOK_AUTH_JWT_SECRET`** | `.env` | Signs user login session tokens (use **≥32 random bytes**, e.g. `secrets.token_urlsafe(32)`). **Fresh generate** is fine — users simply log in once on the new host. Copy old value only to keep existing browser sessions alive. |
| **`DOKTOK_TENANT_TOKENS`** | `.env` | JSON map of static API tokens, e.g. `{"<token-string>": "<tenant-id>"}` (**compose requires this**). **Copy from old `.env`** if scanner/scripts/other tools log in with static tokens; otherwise generate new tokens and update those clients. |
| **`DOKTOK_API_TOKEN`** | `.env` (optional) | Optional operator/injection token. Only set if you used it before (copy or re-mint). |
| **`DOKTOK_OPENAI_API_KEY`** | `.env` (optional fallback) | **Not set on prod** because the OpenAI key lives encrypted in DB settings. Leave blank when `DOKTOK_SECRETS_KEY` matches old host — your key comes back with the DB. Set in `.env` only as fallback if key wasn't in DB. |

### C. Azure tokens — TWO different SAS use cases (do not mix them up!)

| Use | Where it lives on new host | SAS permissions needed |
| --- | --- | --- |
| **One-time restore / recovery test** on laptop or new host shell | Shell env `DOKTOK_AZURE_SAS` | **`Read` + `List` (`rl`) only** — cannot change backups. |
| **Ongoing daily backups running on the new host** | `/etc/doktok/backup.env` (`DOKTOK_AZURE_SAS`) | Needs **upload permissions** like prod's backup SAS (`Read, List, Add, Create, Write` — same permissions as `DOKTOK_AZURE_SAS` in prod `backup.env`). If you leave a read-only SAS in `backup.env`, the daily Azure sync will fail with `401/403`! |
| Non-secret account/container names | `/etc/doktok/backup.env` (`DOKTOK_AZURE_ACCOUNT`, `DOKTOK_AZURE_CONTAINER`) | Not secret — same storage account & container (or a new container if you keep prod backups separate — note below). |

> **Important if the old host is still running:** don't point two production stacks at the same backup container/folder with active write timers — pause/disable backup timers on the old host before promoting a new host to do daily Azure backups (or give the new host its own Azure container + account SAS scoped to it).
> **Non-secret host setting on new host:** `.env` `DOKTOK_SITE_ADDRESS` / `DOKTOK_TLS_CERT_DIR` — update if IP or domain changes (current self-signed TLS cert is for the old host's IP/hostname).

### Ready-to-adapt secret templates for the new host

`.env` (keep `.env` owned by your deploy user — e.g. `cloudadmin:cloudadmin` — **not root**, mode `0600`):

```bash
# .env secrets — fill from offline vault / Recovery Kit
DOKTOK_SECRETS_KEY=<exact-DOKTOK_SECRETS_KEY-from-old-env>
DOKTOK_DB_PASSWORD=<fresh-or-copied-DB-password>
DOKTOK_PGBACKREST_CIPHER_PASS=<exact-PGBACKREST_CIPHER_PASS-from-old-env>
DOKTOK_AUTH_JWT_SECRET=<32-byte-random-or-copied-JWT-secret>
DOKTOK_TENANT_TOKENS='{"<token-string>": "<tenant-id>"}'
DOKTOK_PG_ARCHIVE_MODE=off
DOKTOK_AZURE_CONTAINER="doktok-backups"
```

`/etc/doktok/backup.env` (mode `0600`, readable by root/backup user):

```bash
DOKTOK_ARCHIVE_KEY=<exact-DOKTOK_ARCHIVE_KEY>
DOKTOK_RESTIC_PASSWORD=<exact-DOKTOK_RESTIC_PASSWORD>
DOKTOK_AZURE_ACCOUNT=<azure-account-name>
DOKTOK_AZURE_CONTAINER="doktok-backups"
DOKTOK_AZURE_SAS=<upload-capable-SAS-for-daily-backups>
DOKTOK_BACKUP_DIR="/var/lib/doktok/backups"
```

On the new host run Replace every `<...>` value with the real value first, then run `chmod 600 .env` (and `sudo chmod 600 /etc/doktok/backup.env`) and keep `.env` owned by the deploy user (`sudo chown cloudadmin:cloudadmin .env` if your deploy user is `cloudadmin`).

### Shortcut: download the daily encrypted **Recovery Kit** straight from Azure (gives you both `.env` and `backup.env`)

You don't have to hand-collect every secret on the old server: the daily Azure backup **already uploads an encrypted Recovery Kit** at `kit/kit-<timestamp>.tar.gz.enc`. It contains **two files — `env/doktok.env` (the server's `.env`) and `env/backup.env` (`/etc/doktok/backup.env`)** — encrypted with **`DOKTOK_ARCHIVE_KEY`** (AES-256-CBC, PBKDF2 200k + zstd).

With just your **`rl` read-only SAS** and **`DOKTOK_ARCHIVE_KEY`** (and Step 1 env vars set, including `DOKTOK_AZURE_ACCOUNT` / `DOKTOK_AZURE_CONTAINER`), run this on the new machine to fetch the latest kit and write both files into `./recovered-secrets/` (folder `0700`, files `0600`, encrypted download deleted afterwards, nothing printed):

```bash
python3 - <<'PY'
import importlib.util, io, os, subprocess, tarfile
from pathlib import Path

# Load azure_blob_io.py from this repo without importing project packages:
spec = importlib.util.spec_from_file_location("azure_blob_io", "deploy/azure_blob_io.py")
bio = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bio)

sas = os.environ["DOKTOK_AZURE_SAS"]
account = os.environ["DOKTOK_AZURE_ACCOUNT"]
container = os.environ.get("DOKTOK_AZURE_CONTAINER") or "doktok-backups"

out_dir = Path("recovered-secrets")
out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
os.chmod(out_dir, 0o700)

names = sorted(b["name"] for b in bio.list_blobs("kit/kit-", sas, account=account, container=container))
names = [n for n in names if n.endswith(".tar.gz.enc")]
if not names:
    raise SystemExit("No Recovery Kit found under kit/kit-*.tar.gz.enc in this container")

kit_file = out_dir / "latest-kit.tar.gz.enc"
bio.download_stream_to_file(names[-1], sas, str(kit_file), account=account, container=container)
try:
    env = dict(os.environ, ARCHIVE_PASS=os.environ["DOKTOK_ARCHIVE_KEY"])
    with open(kit_file, "rb") as fh:
        p1 = subprocess.Popen(
            ["openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "200000",
             "-pass", "env:ARCHIVE_PASS"],
            stdin=fh, stdout=subprocess.PIPE, env=env,
        )
        p2 = subprocess.Popen(["zstd", "-dc"], stdin=p1.stdout, stdout=subprocess.PIPE)
        p1.stdout.close()
        raw_tar, _ = p2.communicate()
    if p1.wait() != 0 or p2.returncode != 0:
        raise SystemExit("Decrypt failed — check DOKTOK_ARCHIVE_KEY")
    with tarfile.open(fileobj=io.BytesIO(raw_tar), mode="r:") as tf:
        for m in tf.getmembers():
            if m.name in ("env/doktok.env", "env/backup.env") and m.isfile():
                dest = out_dir / Path(m.name).name
                dest.write_bytes(tf.extractfile(m).read())
                dest.chmod(0o600)
finally:
    kit_file.unlink(missing_ok=True)

print("Recovery kit", names[-1], "unpacked into:", out_dir.resolve())
for f in sorted(out_dir.iterdir()):
    print(" -", f.name, f"({f.stat().st_size} bytes, mode 0600)")
PY
```

Then on the new host:
1. Copy values from `./recovered-secrets/doktok.env` into the new host's `.env` (the `DOKTOK_SECRETS_KEY`, `DOKTOK_DB_PASSWORD`, `DOKTOK_PGBACKREST_CIPHER_PASS`, `DOKTOK_AUTH_JWT_SECRET`, `DOKTOK_TENANT_TOKENS`, `DOKTOK_PG_ARCHIVE_MODE=off` values are already there).
2. Copy `./recovered-secrets/backup.env` to `/etc/doktok/backup.env` (`chmod 600`) — its `DOKTOK_AZURE_SAS` has upload permissions for ongoing daily backups **as of when the kit was uploaded**. If that SAS has expired by the time you recover, replace that line with a fresh upload-capable SAS (see below). Confirm `DOKTOK_BACKUP_DIR` matches your new host's backup path.
3. **Securely delete** `./recovered-secrets/` from the temporary recovery folder once you've placed the secrets safely (`rm -rf ./recovered-secrets`), and **never** commit them to git or paste them in chat/tickets.

### What if the Azure SAS has expired?

**First, relax about encryption:** `DOKTOK_ARCHIVE_KEY`, `DOKTOK_RESTIC_PASSWORD` and `DOKTOK_SECRETS_KEY` are **passphrases/keys — they never expire** (unless you rotate them yourself). Only the **Azure SAS token** has an expiry date. An expired SAS never prevents decrypting data you already downloaded.

What to do depends on which step fails:

1. **You cannot even download the Recovery Kit or DB archive from Azure** (Azure returns `HTTP 403` / `AuthenticationFailed` — signature expired):
   - Log in to the **Azure Portal** with permission on the storage account (your Entra ID user with a `Storage Blob Data ...` role, or the **Storage Account Key**) — **you do not need the old SAS to mint a new SAS**.
   - Go to **Storage account → Containers → your backup container → Shared access signature** and generate a **new SAS**:
     - For downloading the kit and running the recovery steps above: **`Read` + `List` (`rl`)**.
     - For the new server's ongoing `/etc/doktok/backup.env`: **`Read, List, Add, Create, Write`** (upload-capable).
2. **You already unpacked the Recovery Kit (with a fresh SAS), but `DOKTOK_AZURE_SAS` *inside* the kit's `backup.env` is old/expired:**
   - Keep **everything else** from the unpacked `backup.env` and `doktok.env` (all passwords, `DOKTOK_SECRETS_KEY`, `DOKTOK_ARCHIVE_KEY`, `DOKTOK_RESTIC_PASSWORD`, etc. are still valid).
   - **Only replace the `DOKTOK_AZURE_SAS=` line** in the new host's `/etc/doktok/backup.env` (and `.env` if present there) with your **fresh upload-capable SAS**. Done — ongoing backups and restore scripts will authenticate again.
3. **No one can log in to Azure Portal / Azure account at all AND every SAS expired:**
   - Then nobody can read the Azure blobs — Azure requires a valid SAS or account credential. This is why you should keep an offline break-glass Azure credential in your password manager (either a **Storage Account Key** — never expires unless you rotate it, though it grants full storage access so store it offline only — or a second Entra/RBAC admin on the subscription). Also note SAS expiry dates in your password manager next to the SAS so you replace them before they expire.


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
- Using the **secrets from the new-host checklist above** — most importantly the **exact same `DOKTOK_SECRETS_KEY`** from production `.env` (and/or the unpacked `env/doktok.env` from the encrypted Recovery Kit), otherwise secrets stored encrypted in the database (such as saved OpenAI keys or Azure credentials) cannot be decrypted there.
- Allowing DokTok to run forward database migrations on first startup (make sure you boot a DokTok version **equal to or newer** than the backup's code version; the manifest records `git_commit` and `migration_head`).

Alternative single-file option: `Admin → DRP` also offers a **portable encrypted export** (`.tgz.enc`, DB + files in one passphrase-protected file) and a preview/import flow. Its cross-machine restore is **destructive to the target stack** and also requires carrying the same `DOKTOK_SECRETS_KEY` to that machine — do not run it on a stack whose current data you want to keep. For testing on your Mac, the non-destructive steps above are the right tool.

## Troubleshooting

| Symptom | Likely cause & fix |
| --- | --- |
| `zstd: command not found` | Install `zstd` (`brew install zstd` on Mac, `sudo apt-get install zstd` on Debian/Ubuntu) and re-run Step 4. |
| `openssl: Unknown option: -pbkdf2` | Old openssl on PATH. On Mac run `brew install openssl@3` and use `/opt/homebrew/opt/openssl@3/bin/openssl` (or prepend it to `PATH` in a wrapper if needed — check `which openssl`). |
| `Azure HTTP 401` or `403` on list/download | SAS lacks `Read`/`List` or has expired. Generate a fresh SAS in Azure Portal (old SAS not needed for that) — `rl` for recovery, upload-capable for ongoing backups on new host. See "What if the Azure SAS has expired?". |
| `ValueError` / `no manifest found` | Wrong `DOKTOK_AZURE_ACCOUNT` or `DOKTOK_AZURE_CONTAINER` name — check them in `/etc/doktok/backup.env` on prod. |
| `DOKTOK_ARCHIVE_KEY ... is required` or decrypt `bad decrypt` | Wrong or stale `DOKTOK_ARCHIVE_KEY` passphrase. Copy the exact current value from prod `backup.env` or your offline vault. |
| `safety guard: pass --confirm-restore-to ...` | `--confirm-restore-to` must exactly match `--pg-container`. |
| `The database does not exist` during restore | Step 3 `CREATE DATABASE` was skipped — run Step 3 on a fresh container. |
| Docker disk full on Mac | Docker Desktop → Settings → Resources → increase disk size, or remove old containers/images (`docker system df`). |
