# LAN SMB drop folder for scanners (ScanSnap iX1600)

Ticket #1189. A LAN-only SMB share lets a network scanner (ScanSnap iX1600 or any SMB-capable
scanner/copier) and LAN users drop scans straight into DokTok NG without using the web UI. Files are
delivered into the existing folder-based ingestion pipeline (ADR-0004), so content-based MIME
detection, SHA-256 dedup, local OCR, quarantine and `document.received` activity records all apply.

## Architecture and flow

Two `docker-compose.prod.yml` services provide the feature:

- `drop-samba` — self-contained `debian:bookworm-slim` + `samba` image built from
  `deploy/drop-samba/`. Runs foreground `smbd -F --no-process-group`, shares `/drop` as
  `\\<host>\doktok-drop` on TCP **445 only**, and forces every created file/directory to
  `doktokdrop` (`uid:gid = 20001:20001`, `0664` files / `0775` directories). Machine SID and password
  database persist in the `doktok-samba-state` volume (`/var/lib/samba`).
- `drop-bridge` — runs `python -m doktok_worker.drop_bridge` on the existing worker image as the
  non-root `doktok` user (`uid 10001`) plus supplementary group `20001` (`group_add: ["20001"]`). It
  bridges stable files into the DokTok `doktok-files` volume and needs no database credentials.

```mermaid
flowchart LR
    S[ScanSnap iX1600 / LAN client] -->|SMB3 over TCP 445| SAMBA[drop-samba\n\\host\doktok-drop]
    SAMBA --> D[/Host bind /srv/doktok-drop\n/drop/]
    D --> B[drop-bridge\nStabilityTracker + guards\nuid 10001 + gid 20001]
    B -->|/drop/*.pdf etc.| I[/doktok-files volume\n{tenant}/ingest/]
    B -->|/drop/enhanced/ files| IE[/{tenant}/ingest.enhanced/]
    B -->|bad extension / oversize| R[/_rejected/]
    I --> W[worker\nMIME check + SHA256 dedup + OCR + index]
    IE --> W
```

1. Scanner or LAN user writes a file into `/drop` (or `/drop/enhanced/` for the heavier Enhanced
   re-OCR pipeline). Temp/lock files (`.part`, `.tmp`, `.crdownload`, `.download`, dotfiles, `~$*`)
   are ignored while the producer is writing. `veto files` on the share also hides/rejects dotfiles
   and `.part`/`.tmp` names over SMB (`delete veto files = no`).
2. `drop-bridge` polls `/drop` root and `/drop/enhanced` (non-recursively — subdirectories and
   `_rejected/` are never scanned). Symlinks are unlinked without ever being followed; FIFOs,
   sockets, devices and directories are skipped.
3. Only files with an allowed document extension (`.pdf`, common image types, `.txt`/`.md`/`.csv`,
   Office `.doc/.docx/.xls/.xlsx/.ppt/.pptx`, OpenDocument `.odt/.ods/.odp`, `.rtf`) and size at or
   below `DOKTOK_DROP_MAX_FILE_MB` (default 200 MB) are eligible. Anything else is atomically moved
   into `/drop/_rejected/` with a rate-limited warning log. Pipeline MIME-by-content checks still
   validate the actual bytes after bridging.
4. A file must stay unchanged (size + mtime) for `DOKTOK_DROP_STABLE_SECONDS` (default 8 s, tracked
   by the shared `StabilityTracker`), and at least `DOKTOK_DROP_MIN_FREE_MB` (default 1024 MB) plus
   the file size must remain free on the target filesystem.
5. Bridge opens the source with `O_NOFOLLOW | O_NONBLOCK`, verifies regular-file identity via
   `fstat`, copies in 1 MiB chunks into a hidden `.drop-<uuid>.part` file inside the target
   `ingest/` directory, `fsync`s it and atomically `os.replace`s it into place (appending a short
   random suffix like `-a1b2c3d4` before the extension if a file of that name already exists).
   Cross-filesystem `os.replace` is never used.
6. Before unlinking the source, bridge re-checks `(st_dev, st_ino, st_size, st_mtime_ns)` on the
   open fd and a fresh `lstat`. If they still match, the source is unlinked and the filename is gone
   from the SMB share. If the scanner modified or replaced the source mid-copy, the staged target is
   deleted and the source is left for the next poll. The worker then ingests the file normally.

Because the file is moved out of `/drop` once ingested, it disappears from the scanner's network
folder view shortly after each successful scan session.

## Configuration (`.env` / `.env.production`)

All variables are optional except the username/password pair when password mode is enabled:

| Variable | Default | Meaning |
| --- | --- | --- |
| `DOKTOK_SMB_BIND_IP` | `0.0.0.0` (compose); `192.168.1.81` recommended in `.env.production.example` | Host IP address on which TCP 445 is published. Set to the box's LAN interface IP so the share is not bound to other interfaces. |
| `DOKTOK_DROP_HOST_DIR` | `/srv/doktok-drop` | Host directory bind-mounted at `/drop`. Created by Docker as root if missing; the Samba entrypoint `chown`/`chmod`s it (and `enhanced/`, `_rejected/`) to `20001:20001` / `0775` on start. |
| `DOKTOK_DROP_FILES_ROOT` | unset (falls back to `DOKTOK_FILES_ROOT`, then `/data/files`) | Optional bridge override for the DokTok files root; compose sets `DOKTOK_FILES_ROOT: /data/files` for `drop-bridge`. |
| `DOKTOK_DROP_GUEST` | `true` | `true` = passwordless guest mode (`guest ok = yes`). `false` = password mode (`guest ok = no`, `valid users = <user>`). |
| `DOKTOK_DROP_SMB_USER` | empty (required for password mode) | SMB username; must match `^[a-zA-Z0-9._-]{1,32}$`. |
| `DOKTOK_DROP_SMB_PASSWORD` | empty (required for password mode) | SMB password: 1–128 characters, no CR/LF newlines (never written into `smb.conf`). |
| `DOKTOK_DROP_TENANT_ID` | `dev` | Tenant that receives the files (`FilesystemLayout` validates it). **Must be a tenant watched by the worker** (i.e. a value in `DOKTOK_TENANT_TOKENS`), or files will sit in `ingest/` unprocessed. |
| `DOKTOK_DROP_STABLE_SECONDS` | `8` | Unchanged duration (seconds) before bridge publishes a file. |
| `DOKTOK_DROP_POLL_SECONDS` | `3` | Poll interval (seconds) between bridge scans. |
| `DOKTOK_DROP_MAX_FILE_MB` | `200` | Max file size in MB; larger files go to `_rejected/`. |
| `DOKTOK_DROP_MIN_FREE_MB` | `1024` | Minimum free disk margin (MB) that must remain on the target after copying. |
| `DOKTOK_DROP_SAMBA_MEM_LIMIT` | `256m` | Container memory limit for `drop-samba`. |
| `DOKTOK_DROP_BRIDGE_MEM_LIMIT` | `128m` | Container memory limit for `drop-bridge`. |

### Guest vs password mode

- **Guest mode (default)** (`DOKTOK_DROP_GUEST=true`): no credentials on the scanner. `map to guest =
  Bad User` maps an unknown username to the guest account. If a scanner's SMB profile refuses a
  completely blank username/password, enter an unused username such as `guestuser` with any
  non-secret placeholder password — since that username does not exist in Samba it still maps to
  guest. Do not enter an existing Samba username with a wrong password (that fails as a bad
  password). Guest mode gives write access to the drop folder to anyone on allowed LAN subnets.
- **Password mode** (`DOKTOK_DROP_GUEST=false`): set both `DOKTOK_DROP_SMB_USER` and
  `DOKTOK_DROP_SMB_PASSWORD`. Entrypoint creates the Samba user with `smbpasswd -a -s` and sets
  `guest ok = no` and `valid users = <user>` on the share. Anonymous guest connections and wrong
  passwords are rejected. Disk ownership still maps to fixed `20001:20001` via `force user` /
  `force group`.

Both modes enforce `server min protocol = SMB2_10`, `ntlm auth = ntlmv2-only` (no NTLMv1),
`security = user`, `load printers = no`, `disable spoolss = yes`, and `hosts allow` restricted to
private LAN ranges (`192.168.0.0/16`, `10.0.0.0/8`, `172.16.0.0/12`, `127.0.0.1`) with
`hosts deny = 0.0.0.0/0`. In Samba, explicit `hosts allow` entries take precedence over `hosts deny`
for those listed networks (verified with `testparm -s`).

## Production rollout (on the prod box, manually)

Run from `/opt/doktok` (where `docker-compose.prod.yml` and `.env.production` live). Never use
`systemd` units for these services — they are Compose services.

1. Edit `.env.production` (keep `chmod 600 .env.production`):

   ```dotenv
   # Recommended: bind SMB only on the box's LAN IP (prod default documented: 192.168.1.81)
   DOKTOK_SMB_BIND_IP=192.168.1.81
   DOKTOK_DROP_HOST_DIR=/srv/doktok-drop

   # Guest mode (simplest on trusted home/office LAN)
   DOKTOK_DROP_GUEST=true

   # Or password mode:
   # DOKTOK_DROP_GUEST=false
   # DOKTOK_DROP_SMB_USER=scanner
   # DOKTOK_DROP_SMB_PASSWORD=<your-strong-SMB-password>

   # Tenant watched by the worker — check DOKTOK_TENANT_TOKENS values!
   # If your only tenant is "default", set this to "default" instead of "dev".
   DOKTOK_DROP_TENANT_ID=dev
   DOKTOK_DROP_STABLE_SECONDS=8
   DOKTOK_DROP_POLL_SECONDS=3
   DOKTOK_DROP_MAX_FILE_MB=200
   DOKTOK_DROP_MIN_FREE_MB=1024
   ```

   Also confirm `DOKTOK_TENANT_TOKENS` includes that tenant id (for example
   `{"<long-random-token>":"dev"}`). If the box already ingests into tenant `default`, set
   `DOKTOK_DROP_TENANT_ID=default` so you do not have to create a new tenant.

2. Ensure the host drop directory exists (the container also creates it on start):

   ```bash
   sudo mkdir -p /srv/doktok-drop
   ```

3. Build `drop-samba` locally and start the two services. `drop-samba` is intentionally not published
   to GHCR (`compose pull` skips it and `up` builds it if its image is absent). `drop-bridge` uses the
   worker image:

   ```bash
   # Compose reads secrets for interpolation from --env-file .env.production.
   # If your box runs GHCR images (deploy.yml sets DOKTOK_IMAGE_REGISTRY), export it here too:
   # export DOKTOK_IMAGE_REGISTRY=ghcr.io/lucianhanga/

   docker compose -f docker-compose.prod.yml --env-file .env.production build drop-samba
   docker compose -f docker-compose.prod.yml --env-file .env.production up -d drop-samba drop-bridge
   docker compose -f docker-compose.prod.yml --env-file .env.production ps drop-samba drop-bridge
   ```

   Note: if `DOKTOK_IMAGE_REGISTRY` is not set and the worker image has only been pulled under a GHCR
   name, export `DOKTOK_IMAGE_REGISTRY=ghcr.io/lucianhanga/` (matching your running `worker` service)
   before `up -d` so `drop-bridge` reuses that exact image instead of rebuilding it.

4. Verify from the box (TCP 445 listening on the LAN IP; config valid):

   ```bash
   sudo ss -ltnp | grep ':445 '
   docker exec doktok-prod-drop-samba testparm -s
   docker exec doktok-prod-drop-samba smbstatus -p
   ```

5. If the host firewall is enabled, allow inbound TCP 445 only from your LAN subnet to
   `192.168.1.81` (Samba `hosts allow` is a second layer of defense, not a firewall replacement).

## ScanSnap iX1600 profile setup (ScanSnap Home)

Configure a dedicated profile (e.g. name it **DokTok Drop**) in ScanSnap Home on a computer paired
with the iX1600, then sync the profile to the scanner so it appears as a button/panel shortcut:

1. Open **ScanSnap Home** → select the profile list / **Add new profile** (or duplicate an existing
   scan profile).
2. **Destination / Save location**: choose **Network folder (SMB)** (also shown as *Shared folder
   (SMB)* or *Save to network folder* depending on ScanSnap Home version). Enter the UNC path:
   - Path: `\\192.168.1.81\doktok-drop` (or `\\192.168.1.81\doktok-drop\enhanced` if you specifically
     want the Enhanced re-OCR folder — normally use the share root).
   - Authentication: in **guest mode**, enable anonymous/guest connection if offered, or leave
     username/password blank (if ScanSnap Home requires a username field, use a non-existent name
     like `guestuser` and a placeholder string as described above). In **password mode**, enter the
     exact `DOKTOK_DROP_SMB_USER` and `DOKTOK_DROP_SMB_PASSWORD` from `.env.production`.
   - If ScanSnap Home offers a connection test, run it and confirm it succeeds before saving.
3. **File format**: **PDF**. Choose ordinary/single PDF (not "PDF (split per page)" or any page-split
   option). Set **Page splitting / Split into separate files** to **Off** / **Save all pages in one
   file** so one multi-page ADF session produces **one multi-page PDF**, not one document per page.
   (Feed the whole stack of pages into the ADF in one session.)
4. **PDF type / OCR option**: normal (image) PDF or searchable PDF both work. DokTok runs its own
   local OCR (PaddleOCR/RapidOCR) on scanned pages, so ScanSnap's built-in searchable-PDF text
   recognition is optional — a normal (image-only) PDF is slightly faster to scan and avoids a weak
   embedded text layer, while searchable PDF also ingests cleanly.
5. **Filename format**: choose custom filename format and set `yyyyMMdd_hhmmss` (some ScanSnap Home
   versions format tokens with brackets, e.g. `[yyyyMMdd]_[hhmmss]`). This yields names like
   `20261228_184512.pdf` — unique per scan batch and sortable by time. Avoid characters Windows/SMB
   forbids (`\ / : * ? " < > |`). Do not rely on a trailing fixed counter if you rescan within the
   same second; collisions are also handled safely by bridge suffixing.
6. Save the profile and **sync/apply** it to the scanner if prompted. Select the profile on the
   scanner (or start the scan from the panel shortcut), place the multi-page stack in the ADF and
   scan. Within roughly `DOKTOK_DROP_STABLE_SECONDS` + `DOKTOK_DROP_POLL_SECONDS` (~11 s) after the
   file finishes writing, the PDF leaves `/drop` and appears in DokTok for tenant
   `DOKTOK_DROP_TENANT_ID`.

LAN users can also copy files directly from macOS Finder (`⌘K` → `smb://192.168.1.81/doktok-drop`)
or Windows Explorer (`\\192.168.1.81\doktok-drop`). Copying into `enhanced/` routes to
`ingest.enhanced/` for the heavier OCR pass.

## Troubleshooting

- **Bridge logs** (JSON by default; each bridged file logs filename, tenant and target):
  ```bash
  docker logs -f doktok-prod-drop-bridge
  docker logs -f doktok-prod-drop-samba
  ```
- **Rejected files**: check `/srv/doktok-drop/_rejected` on the host (or `_rejected` via the SMB
  share). Files land here for disallowed extensions or exceeding `DOKTOK_DROP_MAX_FILE_MB`. Rename
  to a supported extension or reduce size and move back to `/drop` if appropriate. Files that bridge
  into `ingest/` but fail content-MIME validation go through the normal worker quarantine path, not
  `_rejected/`.
- **Files stay in `/drop` without moving**:
  - Confirm the file is not a dotfile/lock/temp name and has an allowed extension.
  - Confirm `DOKTOK_DROP_TENANT_ID` is valid (`^[A-Za-z0-9_-]{1,64}$`) and present in
    `DOKTOK_TENANT_TOKENS` (worker only watches configured tenants).
  - Check free disk space on `/srv/doktok-drop` and the `doktok-files` Docker volume (`df -h`); bridge
    pauses all publishing while free space is below `DOKTOK_DROP_MIN_FREE_MB` + file size.
  - Check bridge logs for TOCTOU/permission warnings (`docker logs doktok-prod-drop-bridge`).
- **Scanner cannot connect to SMB share**:
  - Verify `DOKTOK_SMB_BIND_IP` matches the scanner-reachable LAN IP and port 445 is open on host
    firewall: `sudo ss -ltnp | grep 445`.
  - Check Samba active sessions/users: `docker exec doktok-prod-drop-samba smbstatus`.
  - Re-check effective share config: `docker exec doktok-prod-drop-samba testparm -s`.
  - Confirm scanner profile uses SMB (not legacy NetBIOS name lookup on UDP 137 — give the scanner
    the explicit IP `192.168.1.81`, since UDP 137/138 are not published).
  - In password mode, check username regex and password (no newlines, ≤128 chars) and recreate
    `drop-samba` after changing `.env.production`:
    `docker compose -f docker-compose.prod.yml --env-file .env.production up -d --force-recreate drop-samba`.
- **Ownership looks wrong after first start**: restart `drop-samba`; entrypoint always `chown`s and
  `chmod 0775` `/drop`, `/drop/enhanced` and `/drop/_rejected` to `20001:20001` on every start.

## Backup note

`/srv/doktok-drop` is **transient transit**, not document storage, and is deliberately **outside the
backup scope** (it is a host bind mount, not part of the `doktok-files` volume backed up by the
normal backup jobs). Once `drop-bridge` moves a file into `{files_root}/{tenant}/ingest/`, it lives on
the `doktok-files` volume and is covered by normal DokTok backups and ingestion persistence. Files
left in `_rejected/` on the host drop folder are not backed up — retrieve anything you want to keep.
