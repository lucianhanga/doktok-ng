# System topology and operations architecture

This document is the high-level, human-readable guide to **how DokTok NG runs in production**:
which containers make up the stack, what runs on the host via systemd vs inside Docker containers,
how networks, ports and TLS are wired, how local and Azure backups and restores flow, how the worker
and feature reconciler process queues, and how operators observe health, metrics, logs and audit
history.

Companion architecture and behavior references:

- App-layer boundaries: [ADR-0001 (Modular Monolith and Ports/Adapters)](../adr/ADR-0001-modular-monolith-and-ports-adapters.md),
  [ADR-0007 (Multi-tenancy via shared DB with `tenant_id`)](../adr/ADR-0007-multi-tenancy-shared-db-tenant-id.md) and
  [ADR-0020 (Hybrid deployment topology)](../adr/ADR-0020-hybrid-deployment-topology.md).
- Scanner/mobile/MCP clients: [MCP, mobile and scanner architecture](mcp-mobile-and-scanner.md).
- Day-to-day dev running: [Running locally and restarting after a reboot](../operations/running.md).
- Performance tuning: [Performance & Ollama tuning](../operations/performance-and-ollama.md).
- Fresh server setup: [Deploying DokTok NG to a fresh box runbook](../operations/deploy-fresh-box-runbook.md).
- Backup/recovery deep runbook: [Backup & recovery (DRP runbook)](../operations/backup-and-recovery.md),
  [Recovery HOWTO on a different machine](../operations/recovery-another-machine.md) and
  [systemd README](../../deploy/systemd/README.md).
- Security posture: [Limited-production security & privacy runbook](../operations/security-runbook.md),
  [ADR-0006 (local-first / no-egress)](../adr/ADR-0006-local-first-no-egress-security.md),
  [ADR-0024 (tenant users & RBAC)](../adr/ADR-0024-tenant-user-management-and-rbac.md) and
  [ADR-0025 (platform owner tier)](../adr/ADR-0025-platform-owner-tier.md).
- Machine-checkable behavior contracts:
  [`backup-disaster-recovery`](../../openspec/specs/backup-disaster-recovery/spec.md) and
  [`deployment-and-observability`](../../openspec/specs/deployment-and-observability/spec.md).

> **Rule for operators:** agents never run production deployments, cutover/prune scripts or secret
> rotation on their own. The owner executes production commands (`git pull --ff-only origin main` plus
> targeted `docker compose -f docker-compose.prod.yml up -d --no-deps --build <services>`).

## 1. High-level picture: modular monolith with workers and out-of-band root jobs

DokTok NG follows [ADR-0001](../adr/ADR-0001-modular-monolith-and-ports-adapters.md): one modular
Python codebase (`contracts`, `core`, `storage`, `providers`, `retrieval`, `modalities`) shared by a
FastAPI HTTP backend and a separate long-running worker process, with domain logic behind hexagonal
ports/adapters (import-linter enforced). Tenant data shares one PostgreSQL 17 + pgvector database with
`tenant_id` discriminators and per-tenant folder trees ([ADR-0007](../adr/ADR-0007-multi-tenancy-shared-db-tenant-id.md)),
plus per-principal (`user_id` / `memory_principal`) scoping for personal resources (chats, memory,
favorites, search history, preferences).

For small hardware (a TRIGKEY N95: Intel N95 4 cores, 8 GB RAM, no GPU) production uses the **hybrid
split** of [ADR-0020](../adr/ADR-0020-hybrid-deployment-topology.md):

- **On the box (local-only):** PostgreSQL + pgvector, OCR (PaddleOCR on CPU, RapidOCR alternative),
  embeddings via local Ollama (`qwen3-embedding:0.6b`, 1024 dimensions — fixed so embeddings never
  force a vector re-index when switching LLM providers), and Gotenberg for LibreOffice office→PDF
  conversion. The app bundle/UI is served by Caddy.
- **Remote (opt-in by provider setting):** enrichment (`AiSettings.pipeline`) and RAG chat/rerank
  (`AiSettings.rag`) can use OpenAI with a key stored encrypted in DB settings (encrypted with
  `DOKTOK_SECRETS_KEY`). Because the container model-runtime URL is `http://ollama:11434` (a service
  hostname, not loopback), `docker-compose.prod.yml` explicitly sets `DOKTOK_NO_EGRESS=false`; the
  host firewall (`deploy/firewall-openai-only.example.nft`) is recommended to restrict outbound
  traffic to OpenAI + DNS.

## 2. Production containers (`docker-compose.prod.yml`)

The production compose project is named `doktok-prod`. All long-running services have
`restart: unless-stopped`, memory/CPU limits (ceilings, not reservations, tuned for an 8 GB box) and
bounded JSON container logs (`json-file` driver, `max-size: 10m`, `max-file: 5` — logs survive
restarts without filling the SSD).

| Compose service | Container name | Role | Published host port | Resource / runtime notes |
| --- | --- | --- | --- | --- |
| `db` | `doktok-prod-db` | PostgreSQL 17 + pgvector storage spine (custom image `deploy/docker/db.Dockerfile` bundles pgBackRest for legacy compatibility; active DRP uses `pg_dump` logical dumps) | **None** (container network only) | `deploy.resources` memory `768m` (`DOKTOK_DB_MEM_LIMIT`), cpu `1.0`; healthcheck `pg_isready` every 10 s; `doktok-pgdata` volume; `archive_mode` defaults `on` unless `.env` sets `DOKTOK_PG_ARCHIVE_MODE=off` (set `off` after local-restic cutover) |
| `ollama` | `doktok-prod-ollama` | Local model runtime — in hybrid prod holds the **embedding model only** (`OLLAMA_MAX_LOADED_MODELS=1`, `OLLAMA_NUM_PARALLEL=4`, `OLLAMA_KEEP_ALIVE=60m`) | **None** | Memory `1792m`, cpu `4.0`; healthcheck `ollama ps`; `doktok-ollama` volume persists model weights; one-time `ollama pull qwen3-embedding:0.6b` needed |
| `gotenberg` | `doktok-prod-gotenberg` | Office→PDF converter (LibreOffice headless + Chromium wrapper) | **None** | Digest-pinned `gotenberg/gotenberg:8.40.0@sha256:…`; memory `512m`; attached **only** to the `gotenberg` network (`internal: true`, no NAT egress, shared with `worker` only); LibreOffice/Chromium deny-list flags block private/public IP fetches and disable Chromium routes |
| `backend` | `doktok-prod-backend` | FastAPI HTTP API on container port 8000 + startup migrations (`python -m doktok_api migrate && exec uvicorn …`) and background KG duplicate auto-merge scheduler | **None** (reached via Caddy `backend:8000`) | Runs as uid **10001**; memory `768m`; healthcheck HTTP `http://localhost:8000/health` every 15 s; depends on healthy `db` and `ollama`; mounts `doktok-files`, host backup dir **read-only**, narrow read-write bind for `status/requests/` only, and writable `doktok-exports` staging volume |
| `worker` | `doktok-prod-worker` | Folder ingestion, feature reconciler lanes, projection loop, stale-job recovery, heartbeat | **None** | Runs as uid **10001**; memory `4096m` (`DOKTOK_WORKER_MEM_LIMIT`, sized for GLiNER relations model + OCR pool children), cpu `2.0`; `OCR_CONCURRENCY=2`, `OCR_CPU_THREADS=1`; `stop_grace_period: 60s` for PaddleOCR pool teardown; mounts `doktok-files`; on both default and `gotenberg` networks |
| `drop-samba` | `doktok-prod-drop-samba` | LAN SMB scanner share (`smbd -F`) for ScanSnap and LAN clients, built from `deploy/drop-samba` | **TCP 445** on `${DOKTOK_SMB_BIND_IP:-0.0.0.0}` — set `DOKTOK_SMB_BIND_IP` to the box LAN IP (e.g. `192.168.1.81`) | Memory `256m`; bind mount `${DOKTOK_DROP_HOST_DIR:-/srv/doktok-drop}` at `/drop` (forced uid/gid `20001:20001`); `doktok-samba-state` volume for machine SID / password DB; `stop_grace_period` 15 s |
| `drop-bridge` | `doktok-prod-drop-bridge` | Moves completed scanner files from `/drop` into the target tenant's `ingest` / `ingest.enhanced` folders | **None** | Runs worker image entry `python -m doktok_worker.drop_bridge` as uid 10001 with supplementary group `20001` (`group_add`); **no database URL or app secrets in env**; memory `128m`, cpu `0.25` |
| `caddy` | `doktok-prod-caddy` | Builds and serves the React SPA and reverse-proxies `/api/*`, `/health`, `/ready` to `backend:8000`; terminates TLS | **TCP 80 and 443** (`DOKTOK_HTTP_PORT`, `DOKTOK_HTTPS_PORT`) | Memory `256m`; `doktok-caddy` volume persists issued ACME certs; host cert dir (`DOKTOK_TLS_CERT_DIR`, default `/home/lh/doktok-certs`) mounted read-only at `/etc/caddy/certs`; note this container runs as root (see #840) |

`backup-runner` is **not** a daemon:
- It sits under `profiles: ["tools"]`, so plain `docker compose up -d` never starts it.
- Scheduled/on-demand backup scripts invoke it on demand with `docker compose run --rm … backup-runner`
  (restic is baked into its image via `deploy/docker/backup-runner.Dockerfile`), mounting
  `doktok-files` **read-only** and the host backup directory read-write. The host itself does not need
  `restic` installed — only `python3`, `zstd`, `openssl`, `curl`, `docker compose` and the AzCopy
  binary (default `/opt/doktok/bin/azcopy`).

### First-start volume ownership gotcha

Fresh named volumes start root-owned, while `backend` and `worker` run as uid **10001**. On a brand-new
box the documented one-time fix (`deploy-fresh-box-runbook.md` §5) is:

```bash
$DC exec -u root worker chown -R 10001:10001 /data/files
$DC restart worker backend
```

## 3. Host systemd units vs Docker containers

There are **two distinct schedulers / supervisors** — do not confuse them:

- **Docker Compose (`restart: unless-stopped`)** supervises the 8 long-running application services
  above plus one-off `backup-runner` invocations. Scanner share and bridge are Compose services, never
  systemd units (`drop-folder-scanner.md` explicitly warns against creating systemd units for them).
- **Host systemd (`root`, installed by `sudo ./deploy/install-systemd.sh` from `deploy/systemd/`)**
  runs backups and destructive drills/restores **outside** the backend container. Every unit is a
  `Type=oneshot` service with `User=` unset (root), `WorkingDirectory=/opt/doktok`,
  `EnvironmentFile=/etc/doktok/backup.env` (mode `0600`, root-owned) and IO/CPU/memory niceness so
  backups never starve OCR/ingest.

### Active scheduled timers (enabled by `install-systemd.sh`)

| Timer unit | `OnCalendar` | `Persistent` | Script | Caps / notes |
| --- | --- | --- | --- | --- |
| `doktok-local-backup.timer` | `*-*-* 00,04,08,12,16,20:10:00` (every 4 h at **:10**) | `true` | `deploy/backup-local.sh` | `Nice=10`, idle IO, `CPUQuota=100%`, `MemoryMax=1G`, `TimeoutStartSec=3600`. Runs off the 03:30 Azure slot |
| `doktok-azure-backup.timer` | `*-*-* 03:30:00` (host local timezone, e.g. Europe/Berlin on `cmp-02`) | `true` | `deploy/azure-daily-backup.sh` | `Nice=15`, idle IO, `MemoryMax=512M`, `TimeoutStartSec=7200` (2 h for the initial ~11 GB AzCopy seed) |
| `doktok-restore-drill.timer` | `Sun 03:00` + `RandomizedDelaySec=1800` (up to 30 min random spread) | `true` | `deploy/restore-drill.sh` (active isolated drill for #1347) | `Nice=15`, idle IO, `MemoryMax=2G`; runs the active-backup drill, not the retired pgBackRest stanza drill |

`OnCalendar` uses the **host local timezone** (`timedatectl` on the box to check). `Persistent=true`
catches up a missed run after power loss/reboot.

**Not enabled by `install-systemd.sh` (important):**
- `doktok-backup-pg-logical.timer` (weekly Sun 04:30 logical dump safety net) still has unit files in
  `deploy/systemd/`, and prose in `deploy/systemd/README.md` calls it "retained", **but**
  `deploy/install-systemd.sh` currently lists `doktok-backup-pg-logical.service`/`.timer` in its
  `legacy_units` array to **disable** and neither installs nor enables them. Treat it as opt-in manual
  only; do not assume it runs on a standard cutover box.
- Retired legacy timers are explicitly `disable --now`'d by `install-systemd.sh` and must **never** be
  re-enabled on the new strategy: `doktok-azure-sync.timer`, `doktok-backup-diff.timer`,
  `doktok-backup-full.timer`, `doktok-pg-wal-freshness.timer` (would overwrite `pg.json` from
  pgBackRest with a 3 h staleness model) and `doktok-check-backup.timer`. Their unit files stay in the
  repo marked `DEPRECATED` only for legacy rollback/reference. Also note `pg-wal-freshness.sh` and the
  old pgBackRest `archive_command` in the DB container are legacy plumbing — current pg RPO is the
  4-hour logical dump cadence (24 h offsite), and `DrpConfig` RPO defaults (4 h / 4 h / 24 h) match it.
- `deploy/ollama-autostop.sh` exists as a helper script; there is no `ollama-autostop` timer unit file
  in `deploy/systemd/` (older docs mention it only as an example).

### On-demand `.path` + `.service` pairs (enabled by `install-systemd.sh`)

The backend never executes privileged backup/restore commands directly. It writes a small JSON file
into `<DOKTOK_BACKUP_DIR>/status/requests/` (the **only** writable part of the backup mount inside the
backend container, provisioned by `install-systemd.sh` with ownership for backend uid 10001). A root
systemd `.path` unit watching `PathExists=` starts the matching oneshot service.

Because systemd `.path` units cannot interpolate `EnvironmentFile=`, `install-systemd.sh` rewrites
`PathExists=` on installation from `DOKTOK_BACKUP_DIR` in `/etc/doktok/backup.env` (repo default is
`/var/lib/doktok/backups/status/requests/...`).

| Path unit (request filename) | Triggering API action | Root oneshot service and guardrails |
| --- | --- | --- |
| `doktok-backup-ondemand.path` (`backup.request`) | `POST /api/v1/settings/drp/backup` | `doktok-backup-ondemand.service` runs `consume_backup_request.py`: reads JSON, **unlinks request file first**, validates `leg` in `local`/`azure` (else exit 2 without running anything), runs script via `subprocess.run([...], shell=False)`. `StartLimitIntervalSec=600`, `StartLimitBurst=2` |
| `doktok-restore-drill-ondemand.path` (`drill.request`) | `POST /api/v1/settings/drp/drill` | `doktok-restore-drill-ondemand.service`: `ExecStartPre` `consume_drill_request.py` whitelists `scope`/`date`/`local_snapshot`, unlinks `drill.request` in `finally` and writes `/run/doktok-drill-current.json` (`0600`); `ExecStart` runs under `/usr/bin/flock -n /run/doktok-restore-drill.lock` so weekly and on-demand drills never overlap. `StartLimitIntervalSec=600`, `StartLimitBurst=2` (actual unit file value is **2**, even though older README prose says 1) |
| `doktok-recovery-ondemand.path` (`recovery.request`) | `POST /api/v1/settings/drp/recovery/apply` (point recovery) | `doktok-recovery-ondemand.service`: `validate_recovery_request.py` validates into `/run/doktok-recovery-current.json`, then `recover-point.sh` runs. `StartLimitIntervalSec=3600`, `StartLimitBurst=1` |
| `doktok-restore-import-ondemand.path` (`restore.request`) | `POST /api/v1/settings/backup/restore/{staged_id}/apply` (portable archive import) | `doktok-restore-import-ondemand.service`: extracts `staged_id` from JSON and requires `^[0-9a-f]{32}$` in `ExecStartPre` (malformed id aborts before any destructive step), deletes `restore.request` first, then runs `restore-import.sh` (which owns its own `flock`). `StartLimitIntervalSec=3600`, `StartLimitBurst=1` |
| `doktok-refresh-points.path` (`refresh-points.request`) | `POST /api/v1/settings/drp/restore-points/refresh` | `doktok-refresh-points.service` runs `restore_points_index.py --strict` to atomically rebuild `restore-points.json` (`0644`), refusing non-canonical request paths (`..` etc.) |

**Naming check:** there are **no** `drp-portable-*` systemd units in this repo. Portable archive export
runs in the backend as an async background build (staged into the writable `doktok-exports` volume and
encrypted on download); portable archive **import** apply is what uses `doktok-restore-import-ondemand`.
Point-in-time restore from local snapshots or Azure daily backups uses `doktok-recovery-ondemand`.

## 4. Network, ports, TLS and the edge trust boundary

```text
LAN / phone / scanner clients
   │  HTTP :80 and/or HTTPS :443  (published by Caddy only)
   ▼
┌────────────────────────────────────────────────────────────────────┐
│ caddy (doktok-prod-caddy)                                          │
│  • SPA static files (/srv, index.html fallback, security headers)  │
│  • /api/*, /health, /ready → http://backend:8000                   │
│  • /doktok-root-ca.crt and .pem → public root CA only              │
└───────────────────────┬────────────────────────────────────────────┘
                        │ internal default bridge network (no host port on backend)
                        ▼
                backend:8000 (uid 10001) ──► db:5432 (unpublished)
                        │                 ollama:11434 (unpublished)
                        │                 backend/worker share doktok-files volume
                        ▼
        worker (uid 10001) ──► gotenberg:3000 on dedicated internal-only
                               `gotenberg` bridge network (internal: true, no NAT egress)

Scanner on LAN ── TCP 445 on DOKTOK_SMB_BIND_IP ──► drop-samba (/drop on host bind)
                                                   drop-bridge reads /drop → doktok-files ingest
```

### Plain HTTP vs LAN self-signed HTTPS vs domain HTTPS

The proxy entrypoint (`apps/ui/docker-entrypoint.sh`) builds `/tmp/caddy-runtime/Caddyfile` from
`apps/ui/Caddyfile` and decides TLS from `DOKTOK_SITE_ADDRESS` (default `:80`):

1. **Plain HTTP only (`:80` default, no certs yet):** serves `:80`. When `DOKTOK_TLS_CERT_DIR` (mounted
   read-only at `/etc/caddy/certs`) lacks a non-empty `server.crt` or `server.key`, the entrypoint
   logs a warning and **continues serving HTTP on `:80`** instead of crash-looping (fixed in #1230).
2. **LAN self-signed HTTPS (`:80` + `:443` together):** for a non-domain `DOKTOK_SITE_ADDRESS` (an IP,
   `:80`, `localhost` etc.) with cert and key present, the entrypoint appends an `https://:443` block
   using `tls /etc/caddy/certs/server.crt /etc/caddy/certs/server.key`. Caddy runs with
   `auto_https disable_redirects`, so **HTTP `:80` is never redirected** — phones can download the
   root CA over plain HTTP before trusting it, and existing bookmarks keep working. Generate or renew
   certs on the host with `deploy/generate-selfsigned-certs.sh` (iOS-compatible 397-day leaf, root CA
   reused across re-runs, private keys never leave the cert dir and are never served).
3. **Public domain auto-HTTPS:** setting `DOKTOK_SITE_ADDRESS` to a domain (e.g. `docs.example.com`)
   makes Caddy obtain and renew a Let's Encrypt certificate automatically (stored in the
   `doktok-caddy` volume) and skips the static self-signed `:443` block. HTTP is still not force-
   redirected. Never expose plain `:80` externally on untrusted networks — keep HTTP on a trusted LAN
   or firewall (`../operations/security-runbook.md`).

**Root CA trust on phones:** public endpoints `http://<box>/doktok-root-ca.crt` and
`/doktok-root-ca.pem` serve only `rootCA.crt`. Downloading a CA over HTTP is vulnerable to MITM
substitution, so operators **must compare the root CA SHA-256 fingerprint out of band** (printed by
`generate-selfsigned-certs.sh` / stored in `rootCA.fingerprint.txt`) on the phone before installing
and fully trusting it (see [Install mobile app](../operations/install-mobile-app.md)).

### Reverse-proxy token injection and forwarded client IP

- Caddy routes only `/api/*`, `/health` and `/ready` to the backend. (That also means `/metrics` is
  **not** proxied — see §7.)
- When `DOKTOK_API_TOKEN` is non-empty and a request arrives **without** its own `Authorization`
  header, Caddy injects `Authorization: Bearer <DOKTOK_API_TOKEN>` into the **upstream request**
  header (never a response header). Any bearer/JWT already supplied by a logged-in user passes through
  untouched. `DOKTOK_API_TOKEN` is a **platform-level credential** (ADR-0025): anyone who can reach
  that port anonymously then acts as the platform owner. With password login enabled, leave
  `DOKTOK_API_TOKEN` empty (recommended by the security runbook) and restrict the port to trusted
  LAN/VPN/firewall.
- The backend in prod sets `DOKTOK_TRUSTED_PROXY=true` because Caddy fronts it, so per-IP login
  throttling and audit IP addresses use `X-Forwarded-For` rather than the proxy container IP.

## 5. Local and Azure backup and recovery flow

### Current strategy vs retired legacy

Active production strategy (since 2026-12 cutover, replacing scheduled pgBackRest base/WAL timers and
hourly Azure restic sync):

| Destination | Schedule (host local time) | What is stored | Encryption | Retention / versioning |
| --- | --- | --- | --- | --- |
| Local database snapshots (`<backup_dir>/pg-restic` in `/backups/pg-restic`) | Every 4 h at `:10` (`00,04,08,12,16,20:10`) | `pg_dump` custom format (`--compress=0`) streamed on stdin to `restic backup --stdin` (deduplicated chunks) | restic AES-256-CTR + Poly1305 authenticated encryption (client-side, scrypt-wrapped master key; password from `DOKTOK_RESTIC_PASSWORD` passed by env) | `forget --keep-last 12 --keep-daily 7 --keep-weekly 4 --prune` after success only |
| Local files snapshots (`<backup_dir>/files` in `/backups/files`) | Same 4 h run, separate files leg | Non-empty `/data/files/<tenant>/docs.active` trees — **thumbnails included locally**; `.DS_Store`/`Thumbs.db` excluded; `in.process`, `ingest`, `quarantine`, `duplicates` never snapshotted | Same restic encryption & `DOKTOK_RESTIC_PASSWORD` | Same GFS-lite retention after success |
| Offsite `objects/` (Azure Blob container `doktok-backups`, storage account `doktokng`) | Daily `03:30` | `objects/<tenant>/docs.active/...` synced with AzCopy (`--delete-destination=false`), **thumbnails excluded** (`--exclude-regex '(^|/)thumbnails(/|$)'`) | **Plain blobs** (no client-side encryption — see gap #1364); Azure server-side encryption + HTTPS + account-wide blob versioning | Versioning enabled; keep Hot tier with **no** version-delete rule (AzCopy sync skips unchanged files by size/LMT so versions grow only on real changes); SAS is `rcwl` (no `d` Delete) |
| Offsite `db/` | Daily `03:30` | `db/pg-<TS>.pgdump.zst.enc` (unique timestamped blob, never overwritten) + `db/manifest-<TS>.json` | **Client-side AES-256-CBC** PBKDF2 200,000 iterations + zstd, key `DOKTOK_ARCHIVE_KEY` passed via `ARCHIVE_PASS` env; streamed in 8 MiB blocks with SHA-256/byte checks — **zero local archive staging files** | Server-side Azure Lifecycle rule `db-daily-archives-30d` deletes `db/` base blobs after 30 days |
| Offsite `kit/` (Recovery Kit) | Daily `03:30` (step 2c) | `kit/kit-<TS>.tar.gz.enc` containing `env/doktok.env` (`.env`) and `env/backup.env` (`/etc/doktok/backup.env`) | Packed in memory → zstd → AES-256-CBC with `DOKTOK_ARCHIVE_KEY`; never unencrypted on disk | Lifecycle `recovery-kit-keep-14d` deletes base blobs and versions after 14 days |

Offsite `offsite.json` sentinel rule: `ok` is true **iff** `files_sync_ok` AND `db_archive_ok` are both
true. Recovery Kit success/failure is reported separately as `recovery_kit_ok` (plus a `kit` event in
history) and never flips `offsite.ok`. SAS URLs are never passed on argv: `azure_blob_io.py` takes
`--sas-env DOKTOK_AZURE_SAS`, urlencodes only its own parameters and appends SAS verbatim (preserving
`%2B` in `sig`), and scripts redact SAS values before logging. Azure cleanup is 100% server-side
Lifecycle Management — neither SAS needs Delete (`d`) or version-delete (`x`), and a legacy purge rule
in `deploy/azure-lifecycle-policy.json` removes retired `pg/`, `files/`, `healthcheck/` prefixes after
1 day (apply lifecycle policy merges with any other existing rules; minimum Azure lifecycle age is
1 day and runs ~every 24 h).

### Backup and drill flow diagram

```mermaid
flowchart TD
  subgraph HOST["Host (Linux + systemd, root oneshot units)"]
    TL["doktok-local-backup.timer<br/>4h at :10 local"]
    TA["doktok-azure-backup.timer<br/>daily 03:30 local"]
    TD["doktok-restore-drill.timer<br/>Sun 03:00 + up to 30m random"]
    PL["doktok-*.path units<br/>watch status/requests/*.request"]
  end

  subgraph BE["Backend container (uid 10001, no root exec)"]
    API["/api/v1/settings/drp/*<br/>DrpOperator guard + audit"]
    RO["read-only mount of status sentinels<br/>+ narrow rw mount of status/requests/"]
  end

  LOCK[("Shared non-blocking flock<br/>/run/doktok-backup.lock<br/>exit 0 if held")]
  BL["deploy/backup-local.sh"]
  AZ["deploy/azure-daily-backup.sh"]
  BR["backup-runner container (--rm)<br/>restic + docs.active read-only mount"]
  LPG[("local restic repo pg-restic<br/>(encrypted DB dumps)")]
  LFS[("local restic repo files<br/>(encrypted active docs)")]
  OAZ["objects/[tenant]/docs.active<br/>AzCopy sync, plain versioned blobs"]
  DBA["db/*.pgdump.zst.enc + manifest<br/>AES-256-CBC streamed"]
  KIT["kit/*.tar.gz.enc<br/>encrypted Recovery Kit"]
  DRILL["deploy/restore-drill.sh"]
  SCR["throwaway Postgres container<br/>doktok-drill-pg-[ts]-[pid]<br/>random pw, no host port"]
  TMP["mktemp scratch dirs<br/>removed by EXIT/INT/TERM trap"]
  SENT[("status/*.json sentinels<br/>active-backup.json<br/>history.jsonl hash chain")]

  TL --> LOCK --> BL
  TA --> LOCK --> AZ
  API --> RO --> PL --> LOCK
  BL --> BR --> LPG
  BL --> BR --> LFS
  AZ --> OAZ
  AZ --> DBA
  AZ --> KIT
  TD --> DRILL
  PL --> DRILL
  DRILL --> SCR
  DRILL --> TMP
  LPG -. read snapshot .-> DRILL
  LFS -. sample hashes (ro) .-> DRILL
  DBA -. download + sha256 + decrypt .-> DRILL
  OAZ -. sample object hashes .-> DRILL
  SCR --> SENT
  BL --> SENT
  AZ --> SENT
```

### Restore drills and their guarantees

`deploy/restore-drill.sh` (updated on this branch for #1347, including explicit `export POSTGRES_PASSWORD`
so `docker run -e POSTGRES_PASSWORD` never gets an empty password and `SCRATCH_SETUP_REASON` fast-fail
reporting instead of a slow timeout):

- Restores into a scratch Postgres container named `doktok-drill-pg-<epoch>-<pid>` using the live DB
  image (fallback `pgvector/pgvector:pg17`), random 24-byte password passed via variable name `-e
  POSTGRES_PASSWORD` (keeps password off `docker` CLI argv), **no `-p` host port**, creating
  `drill_local` and/or `drill_azure` DBs for scope `local`, `azure` or `all`.
- **Local checks:** restores DB snapshot via `deploy/restore-backup.py local-pg` (requires
  `--confirm-restore-to <scratch>` and refuses `doktok-prod-db` without explicit `--allow-prod-container`),
  lists files snapshot entries and by default hashes up to **50** evenly spaced files via
  `restic dump` inside one `--rm` runner container and compares SHA-256 against the live volume mounted
  **read-only**. `--with-files` restores full files into scratch and verifies against live.
- **Azure checks:** `restore-backup.py azure` downloads the archive with streaming SHA-256 and byte
  size verification against `db/manifest-*.json` (deleting partial downloads on mismatch and cleaning
  scratch archives in `finally`), decrypts and restores into `drill_azure`, compares manifest
  `table_counts` within **2%** default tolerance (`DOKTOK_DRILL_STRICT_COUNTS=1` for exact) and fails if
  manifest documents > 0 restored as 0, and verifies **50** sampled `objects/` downloads by size/hash
  (or full download with `--with-files`).
- **Maintenance and lock safety:** refuses to run if `status/maintenance.flag` exists or an internal
  non-blocking `.drill-run.lock` is held. (The internal lock is deliberately a *different* lock file
  from the systemd unit's outer `/run/doktok-restore-drill.lock` so two separate file descriptors never
  self-conflict.)
- **Outcome:** writes `status/drill.json` (`ok`, `last_run_at`, `scope`, `drill_local_ok`,
  `drill_azure_ok`, `checked_tables`, `files_checked`, `duration_ms`, `size`) and appends
  `drill_pass`/`drill_fail` to history. Exit/interrupt traps always `docker rm -fv` the exact
  `doktok-drill-pg-*` container and `rm -rf` the `*/doktok-drill.*` work dir.

### Destructive recovery (point recovery and portable import)

Both run **out of band as root** and never inside the backend process:

1. Backend `preview` validates non-destructively and mints an HMAC-bound preview token / checks archive
   integrity; `apply` requires DRP operator + `confirm` + exact phrase (point recovery) and matching
   secrets-key fingerprint, and for portable import also binds apply to the **same operator actor**
   who validated preview.
2. Root script takes a **mandatory pre-restore safety snapshot** via `backup-local.sh` before touching
   live data (aborts if snapshot fails).
3. It sets host `status/maintenance.flag` (outside Postgres, because the DB is about to be rewritten),
   which makes the backend park all non-`GET`/`HEAD`/`OPTIONS` API requests with **503 + `Retry-After:
   30`** while read-only GETs (including `GET /api/v1/settings/backup/restore/status`) keep working.
   Worker is quiesced and backup timers/stopping services are paused.
4. Database restore uses `pg_restore_sql.py` (search-path-safe SQL stream, `--clean --if-exists`) into
   running Postgres followed by forward schema migration + `ANALYZE`; files are staged and swapped
   atomically keeping a prior `.old` tree for rollback.
5. **Fail-safe rollback:** on failure it restores the pre-restore logical dump (after resetting public
   schema so post-migration objects don't survive) and the `.old` files tree. It restarts worker and
   previously active timers and clears maintenance **only if both rollbacks succeed** — otherwise
   worker/timers stay stopped and maintenance stays ON for human intervention (the system never comes
   back half-restored).

### Cross-machine recovery

For non-destructive proof on a Mac or fresh Linux box, [Recovery HOWTO on a different
machine](../operations/recovery-another-machine.md) restores Azure `db/` archives into a brand-new
local container (`doktok-recovery-test-pg`, no published port, random password) and downloads
`objects/` with `deploy/restore-azure-objects.py` (stdlib Python, no AzCopy or root needed), needing
only `DOKTOK_ARCHIVE_KEY` plus a temporary read-only `rl` SAS. Booting a replacement server also
requires the exact original `DOKTOK_SECRETS_KEY` (or unpacking the daily encrypted Recovery Kit,
which contains both `.env` and `backup.env`), PostgreSQL major 17 → 17, forward migrations on first
startup (additive and ordered — never restore newer-schema data under older code) and pause of the old
host's backup timers so two stacks never write the same backup bucket.

## 6. Worker job queues and the feature reconciler

The worker (`apps/worker`, entrypoint `doktok-worker` → `IngestionWorker.run_forever`) is a single
process running **independent daemon threads** over a thread-safe DB pool, so a slow enrichment
backfill cannot starve new ingestion. `DOKTOK_STAGED_INGESTION=true` (production compose default) makes
intake fast and moves OCR into the reconciler's `extract` lane ([ADR-0015](../adr/ADR-0015-staged-ingestion-pipeline.md),
[ADR-0009](../adr/ADR-0009-document-feature-reconciliation.md), [ADR-0004](../adr/ADR-0004-folder-ingestion-with-db-job-state.md)).

| Stream / loop | Trigger / cadence | Work done |
| --- | --- | --- |
| **Ingest thread** (`ingest`) | Polls per-tenant `ingest` every `poll_interval` (default 1 s); stable after `file_stability_seconds` (default 3 s unchanged size+mtime) | Collects stable non-hidden files single-threaded, then processes files in a `ThreadPoolExecutor` sized `min(ingest_concurrency, len(pending))` (`DOKTOK_INGEST_CONCURRENCY=2` in prod compose). With staged ingestion intake hashes/detects MIME/creates document record and hands off quickly; non-staged mode also runs inline extraction |
| **Stale-job & orphan recovery** | At ingest thread startup, then every `recover_interval` (60 s), for jobs older than `stale_job_minutes` (default 10 min) | Re-queues non-terminal jobs stranded in `in.process` back to `ingest` (so they become visible again) and marks documents orphaned *after* staged handoff as failed (`fail_interrupted_processing`) so they are never silently stuck |
| **Feature reconciler lanes** | `ensure_seeded` at startup + lane workers polling (0.1–0.2 s after work, `reconcile_interval` 2 s when idle) | Claims `document_features` rows via SQL `FOR UPDATE SKIP LOCKED` only for features whose prerequisite stages in the DAG are `done` (see [Feature reconciler](#feature-reconciler-lanes-leases-and-retries) below) |
| **Reconcile housekeeping loop** | Between lane work (plus startup recovery of lease-expired `running` rows) | Calls `recover_running()` requeueing only lease-expired `running` rows (safe with overlapping rolling restarts — rows with fresh leases are untouched and rows past `max_attempts` are never resurrected), and runs idempotent tenant-level post-reconcile work (KAG alias folding) on idle cycles throttled every `post_reconcile_interval` (30 s) so cross-document maintenance never competes with active backfill |
| **Projection loop** (`projection`) | Every `projection_interval` (default 5 s) | Drains embedding-projection recompute queue (Insights UMAP/visualizations, [ADR-0016](../adr/ADR-0016-insights-embedding-visualization.md)) on its own thread because UMAP fitting is CPU-heavy |
| **Live settings reloads** | Every `ocr_reload_interval` (15 s) and `ai_reload_interval` (15 s) | Resizes OCR process pool from saved DB `OcrSettings` (falls back to env `DOKTOK_OCR_CONCURRENCY` only when never saved in UI) and rebuilds AI processor clients on AI model/provider/Ollama URL change (`FeatureReconciler.set_processors` swaps processor references atomically — feature names/versions unchanged, in-flight runs keep their instance) |
| **Heartbeat loop** | Every `heartbeat_interval` (15 s) | Stamps worker heartbeat into DB settings store; heartbeat failures are logged and never crash the loop. `/ready?deep=1` flags worker soft-check down after **120 s** without a heartbeat |

**Quiesce (`doktok-worker quiesce --on` / maintenance mode):** when the quiesce flag is on, `run_once`
and `reconcile` return 0 immediately (logging the maintenance transition) while already in-flight
files finish normally. Root restore helpers use this plus container stop before touching data.

### Feature reconciler: lanes, leases and retries

- **Ledger & DAG:** for each tenant (derived from `DOKTOK_TENANT_TOKENS` values) the reconciler ensures
  a row exists for each active document × registered feature `(name, version)` and claims with
  `SKIP-LOCKED` plus per-feature `lane_limits` and shared `lane_group_limits` budgets. Missing
  prerequisites block claiming, so stages run in dependency order (`extract` → thumbnail/embedding/metadata
  → entities/NER/classify/records → entity graph → relation graph, etc. from the processor `dependencies`).
- **Lane budgets (`_reconciler_lanes`):**

| Feature / group | Lane limit in production wiring |
| --- | --- |
| `extract` | `ocr_concurrency` (DB OCR setting if saved, else `DOKTOK_OCR_CONCURRENCY=2` in prod compose) |
| `thumbnail` | `1` |
| `chunk_embed` | `2` |
| `entity_graph` | `1` (deliberately serialized: concurrent graph runs deadlocked on entity upsert/orphan-prune locks) |
| `entities`, `ner`, `relations`, `doc_metadata`, `doc_classify`, `structured_records` | Each lane capped at `llm_cap`, and **all six together** share one `llm` group cap = `llm_max_concurrency` (default 10 when pipeline is on OpenAI, else `reconcile_concurrency`) |
| Total reconcile thread budget | `ocr_concurrency + 1 + 2 + 2 + llm_cap` |

- **Leases & attempt fencing:** claimed rows get `lease_seconds=1800` (30 min, longer than worst-case
  LLM primary+repair timeouts). While a processor runs, a daemon lease-heartbeat thread renews the
  lease every `heartbeat_interval_seconds` (60 s). If the heartbeat finds the claim was lost/reset,
  it sets `lease_lost` and the worker **discards the result** rather than writing stale output.
  Completion also checks `expected_attempts`, ignoring superseded `mark_done` updates, and skips
  marking `done` if the document itself failed or closed mid-stage.
- **Retries & audits:** exceptions are caught per row (`FeatureReconciler` never crashes on one bad
  document), scheduled with exponential backoff `backoff_base_seconds * 2^(attempts - 1)` (base 30 s)
  via `mark_failed` when attempts remain, and audited with `feature.completed` / `feature.failed`
  events (`document.received`, `document.activated`, etc. come from the ingestion pipeline). Rows
  without a registered processor fail cleanly via `_fail_no_processor`.
- **Thumbnails excluded from backup note:** because local restic includes thumbnails and Azure
  excludes them, thumbnail loss after an Azure restore is fully recoverable by re-running the
  `thumbnail` feature processor.

## 7. Health, metrics, logs and audit/history observability

### Health and readiness endpoints

| Endpoint | Auth | Checks and response contract |
| --- | --- | --- |
| `GET /health` | Public (no auth) | Pure process liveness: returns 200 `{status: "ok", service: "doktok-ng-backend", version, environment}`. Never touches DB or outbound services; used by backend container healthcheck and external uptime checks through Caddy. |
| `GET /ready` (shallow) | Public | Checks **database only** with a trivial query; returns 200 `{status: "ready", checks}` or 503 `unavailable` with **static** detail strings (no exception text or internal hostnames leaked). Makes **zero outbound HTTP calls**, so a `/ready` flood cannot pin threads. Cached **5 s**. |
| `GET /ready?deep=1` | Authenticated (`require_tenant` runs **before** cache lookup — #1213 fix for cached deep-response leak) | Probes **hard** deps: database and effective embedding Ollama URL (`/api/tags`, honoring per-purpose override URL — offloaded embeddings don't fail when local Ollama unused). Probes **soft** deps (reported in `checks`, never cause 503): Gotenberg `/health`, worker heartbeat age ≤ **120 s**, and OpenAI `GET /v1/models` (3 s timeout) **only** when `openai` is selected for pipeline or RAG and egress is allowed under key + no-egress policy. Returns 503 only when a hard check fails. Cached **5 s** per level. |

`/health`, `/ready` and `/metrics` are exempt from per-token rate limiting and from the body-size
middleware's non-GET body limits (they are GETs anyway). All non-exempt mutating requests get **503 +
`Retry-After: 30`** while the host maintenance flag exists; after seeing the flag once, filesystem
stat errors fail closed for up to **3600 s** (`_MAINTENANCE_RECENT_SECONDS`), whereas an error on a flag
never seen fails open so a broken path cannot wedge the whole API shut.

### Metrics (`GET /metrics`)

- **Auth and scraping:** requires an **admin** caller (`AdminUser` — static `DOKTOK_TENANT_TOKENS`
  resolve to admin, so host scrapers with a tenant token work; unauthenticated or viewer callers get
  rejected). Rate-limit exempt. Content type `text/plain; version=0.0.4` (Prometheus text).
- **Important proxy caveat:** production Caddy proxies only `/api/*`, `/health` and `/ready`. `/metrics`
  is therefore **not** reachable on public `:80/:443` (through Caddy it hits the SPA fallback). Scrape
  it directly against the backend service (`http://backend:8000/metrics` inside the compose network,
  or via a one-off `docker compose exec`/SSH-local curl against the container port) with an admin token.
- **Exposed series:** `doktok_requests_total{method="...",status="..."}` counter and
  `doktok_request_latency_seconds` summary (`_sum`, `_count`) recorded by middleware after each request;
  plus best-effort gauges `doktok_uptime_seconds`, `doktok_worker_heartbeat_age_seconds`,
  `doktok_backup_status_source_available`, `doktok_backup_{files,pg,offsite,drill}_age_seconds`,
  `doktok_backup_pg_base_backup_age_seconds` and `doktok_backup_pg_base_backup_ok`. Gauge collection is
  wrapped so a DB/repo error never makes `/metrics` raise.

### Status indicators in the UI

- Fixed bottom `StatusBar` (`apps/ui/src/StatusBar.tsx`) polls `/health` and the caller-info endpoint
  showing backend version/environment/status (`Connected` vs `Connecting to backend…` vs error) and a
  red alert `No-egress is off — document data may be sent to external services` whenever the effective
  **tenant** `no_egress` flag is `false` (from caller-info's effective per-tenant posture, not raw env).
- **Admin → DRP** (`#/admin/drp`) renders one advanced layout (no Simple/Advanced switch) with status
  tiles/sheets, restore points (local + Azure source switch), run local/Azure backup, run drill
  (`local`/`azure`/`all`) and point recovery/portable import/export flows; non-operators get a
  read-only panel. Polls status and restore progress (status polling stays live during maintenance).

### Structured logs and container log bounds

- Shared formatter in `core/doktok_core/logging_setup.py`, configured with `DOKTOK_LOG_FORMAT`
  (`json` default in prod compose; `text` for human dev) and `DOKTOK_LOG_LEVEL` (`INFO` default).
- JSON lines carry `ts`, `level`, `logger`, `msg`, optional `request_id` and `tenant_id` (populated from
  context variables per HTTP request) and `exc` for exception tracebacks. The HTTP middleware mints or
  echoes a safe `X-Request-ID` (1–64 chars from alphanumerics, `.`, `_`, `-`, else 32-hex UUID) and
  returns it on the response header so client-visible errors and logs correlate.
- Both JSON and text formatters pass the **final rendered line** through `redact()` (including
  formatted exception tracebacks, which a pre-format log filter could never reach), masking
  `sk-[A-Za-z0-9_-]{6,}` API keys, `Bearer <token>`, DSN userinfo (`postgresql://[REDACTED]@host/…`) and
  JWT-shaped strings — while deliberately **not** masking plain hex UUIDs/SHA-256 hashes so debuggability
  survives.
- Docker `json-file` logs are capped at **10 MB × 5 files** per container (50 MB ceiling each) and
  drop-bridge / SMB logs go to container stdout (`log file = /dev/stdout`, max 200 KB internal Samba
  rotation). `docker compose logs -f backend worker` is the standard live log tail.

### Audit trail vs personal history vs DRP history

DokTok keeps three distinct records — knowing which one is authoritative matters during incidents:

1. **In-database audit trail (`document_activity` table, `/api/v1/audit`):**
   - Controlled `AuditEventType` vocabulary covering document lifecycle (`document.received`,
     `document.activated`, `document.quarantined`, `document.uploaded`, `document.viewed`, …), feature
     runs (`feature.completed`/`feature.failed`), tags/notes/categories, auth login and user lifecycle,
     `settings.changed`, `egress.enabled`/`egress.blocked`, DRP/backup mirror events
     (`backup.completed`, `backup.failed`, `drill.completed`) and portable restore lifecycle
     (`restore.previewed`, `restore.requested`, `restore.completed`, `restore.failed`), plus
     `mcp.tool_called`.
   - Each row carries `tenant_id`, `actor`, `actor_kind` (`user`/`worker`/`system`/…), timestamp, phase,
     severity and JSON `details` (never API keys/SAS tokens).
   - `GET /api/v1/audit` is tenant-scoped and read-only (`limit` 1–500 default 100, `offset`,
     `document_id`, `actor`). **Admins** see all event types; **non-admins (viewer/editor)** are
     server-side restricted to prefixes `document.`, `feature.`, `entity.` even when they pass an
     `actor` filter (so they cannot read login emails/IPs or admin settings history).
     Known minor residual in #841: `document.*` descriptions visible to viewers can embed user emails.
   - The mobile Activity tab and web Activity panel render this feed.
2. **Personal user history (`/api/v1/me/history` and admin `/api/v1/admin/users/{user_id}/history`):**
   - Tracks per-principal user history (searches, chat threads, viewed documents) scoped to
     `(tenant_id, caller.user_id)` — requires a user-backed session (`require_user`), `limit` 1–200
     default 30. Users can delete/clear/restore their own search entries (404 on someone else's
     entry); inspecting another user's history via the `/admin/users/...` endpoints requires `AdminUser`
     and resolves only users within the same tenant.
3. **Host DRP event history (`<DOKTOK_BACKUP_DIR>/status/history.jsonl` + `status/<leg>.json` sentinels):**
   - Lives **outside Postgres** so a database restore can never roll back backup freshness or history.
   - **Sentinels** (`pg.json`, `pg_base.json`, `files.json`, `offsite.json`, `drill.json`) are atomic
     latest-state snapshots feeding DRP badges (`ok`/`stale`/`failed`/`unknown` at >3× RPO),
     `offsite.ok = files_sync_ok && db_archive_ok`, and `/metrics` backup age gauges. `active-backup.json`
     signals a currently running leg.
   - **History** is append-only, file-locked (`flock`) and **hash-chained**: each line has `seq` and
     `prev_sha256` (SHA-256 of previous line), whitelisted fields only (no secrets/raw stderr; `detail`
     escaped and truncated ~200 chars), rotated around `DOKTOK_HISTORY_MAX_LINES` (default 5000) to
     `.1` while continuing `seq` and chaining the new first line to the archived tail.
   - `GET /api/v1/settings/drp/history?limit=&leg=` returns newest-first windows (`limit` 1–500 default
     100; `leg` restricted to `files`, `pg`, `offsite`, `drill`, `prune`, `portable`, `restore` — anything
     else is 422), skips malformed lines, returns `source_available=false` instead of 500 if missing,
     omits chain hash fields from wire events, and reports **`integrity_ok=false`** on any broken
     previous-hash link across the window — which the Admin DRP panel renders as a **red integrity-failure
     banner** ("the log may be tampered or corrupt"; treat as a real incident).
   - **Non-authoritative mirror:** history reads also mirror surfaced terminal events into the DB
     audit feed (`backup.completed` for `success`, `backup.failed` for `failure`/`drill_fail`,
     `drill.completed` for `drill_pass`; `start`/`prune` skipped). Each mirror row gets a deterministic
     ID from `(seq, ts, leg, event)` (re-reads never duplicate) and is tagged `{"source": "drp",
     "authoritative": false}`. **If the Activity tab and DRP history ever disagree, trust DRP history.**

## 8. Known gaps and open tickets in this domain

These are open backlog items — they are **not** part of the implemented OpenSpec behavior specs above
and should become OpenSpec change proposals when scheduled:

- **#1364 — Client-side encryption for ALL Azure backups (security):** `objects/` files are uploaded
  plaintext via AzCopy (`rcwl` SAS can read and overwrite, versioning prevents loss not disclosure).
  Only `db/` archives and `kit/` kits are encrypted client-side today; AES-256-CBC also lacks native
  AEAD (integrity relies on the separate manifest SHA-256 of ciphertext). Target capability:
  `backup-disaster-recovery`.
- **#840 — Supply-chain hardening (security):** worker Dockerfile installs OCR packages unpinned
  outside lockfile (`paddleocr`/`paddlepaddle`/`rapidocr`/`pillow`), GitHub Actions unpinned by SHA,
  `ollama/ollama:latest` and base images tag-only (Gotenberg is already digest-pinned), CI dependency
  audits `continue-on-error: true`, and `caddy` + `backup-runner` containers run as root. Target
  capability: `deployment-and-observability` (mostly build/CI deltas or `skip_specs` for pure pins).
- **#839 — Worker robustness batch (security/reliability):** unbounded Gotenberg office→PDF output
  expansion before `max_pages` check, `BrokenProcessPool` on PaddleOCR pool not caught/rebuilt (one
  dead worker breaks OCR until restart), no per-call OCR subprocess timeout, intake symlink followed
  after `is_file()` (exploitable via drop/intake write access), plus image pixel bomb guard and terminal
  original retention. Target capability: `deployment-and-observability` (with `ingestion-ocr`).
- **#841 — Security hardening lows:** host secret hygiene in legacy tarball/Makefile scripts, mobile
  login password persisted by default and unencrypted AsyncStorage fallback on keystore-less emulators
  (C-01), plain-HTTP assumption / no TLS warning on mobile (C-02; release builds do block arbitrary LAN
  cleartext), viewer-visible `document.*` audit descriptions embedding user emails (NEW-4) and residual
  filename newline/NUL nits. (Note: #841's NEW-1 `/ready?deep=1` pre-auth cached read is already fixed
  by #1213 in current `main.py`, but the umbrella issue remains open.) Target capability per map:
  `users-auth-rbac` / cross-domain items under `deployment-and-observability` and
  `mcp-and-scanner-integrations`.
- **#1175 — Finish `no_egress` embedder/loopback/worker offline enforcement:** embedder HTTP sinks in
  backend do not yet enforce loopback/host checks under `no_egress` the way chat sinks do;
  `no_egress_lock` treats only literal loopback URLs as loopback (so compose `http://ollama:11434`
  fails `DOKTOK_NO_EGRESS=true` startup validation unless special-cased, requiring prod compose to set
  `DOKTOK_NO_EGRESS=false`); worker GLiNER / PaddleOCR loads lack explicit offline-only weight flags
  (`HF_HUB_OFFLINE` etc.). Target capability per map: `admin-and-model-stack` (touches deployment config).
- **#1195 — Deep code review remediation epic (cross-cutting tracker):** umbrella epic remains open;
  many listed backup/mobile children (e.g. #1228, #1229, #1230, #1231, #1232, #1233) are already closed
  and their fixes reflected in code above — verify remaining open child issues individually and propose
  deltas against the owning capability spec (`backup-disaster-recovery`, `deployment-and-observability`,
  `mcp-and-scanner-integrations`, etc.).
- **#1248 — Enhanced OCR profile ignored in staged ingestion:** with `DOKTOK_STAGED_INGESTION=true`
  (prod default), `ingest.enhanced/` drops (including ones bridged from SMB `/drop/enhanced/`) and
  Re-OCR `profile=enhanced` run the standard extract lane's OCR/DPI instead of `enhanced_ocr` even
  though audit/UI say enhanced. Target capability per map: `ingestion-ocr` (directly affects drop-folder
  `enhanced/` expectations).
