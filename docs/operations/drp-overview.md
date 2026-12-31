# Disaster recovery (DRP) and restore drills — in plain language

**DRP** stands for *Disaster Recovery Plan*: how we get DokTok back if the server disk dies, the machine is lost, or files and data are accidentally deleted or corrupted.

A backup alone is not enough — you only know a backup works when you have **successfully restored it**. That is what the restore drill does.

## What gets backed up, and where

| Where | How often | What is saved | What it protects against |
| --- | --- | --- | --- |
| **Local** (on the server itself) | Every **4 hours** | Database dump plus document files (originals and searchable PDFs, with thumbnails) in restic repositories | Deleted/corrupted files or data, recent rollback, very fast restore on the same server |
| **Azure offsite** (separate from your machine) | Once a **day** | Document files as individual **versioned** objects, plus one **encrypted database archive** with a checksum manifest and recovery kit | Losing or damaging the whole server/disk, and unwanted overwrites (older object versions are kept for a retention period) |

Thumbnails are **not** backed up to Azure because they are cheap to regenerate from the documents.

### Secrets you need to restore

A backup you cannot decrypt is not a backup. Keep these in an offline password manager, not only on the server:

- **`DOKTOK_ARCHIVE_KEY`** — passphrase that decrypts the Azure database archive.
- **Azure SAS token (read + list is enough for recovery)** — temporary permission slip that lets a recovery machine read the backup container without changing or deleting anything in it.
- **`DOKTOK_SECRETS_KEY`** (from `.env` on the server) — needed if you also want to boot DokTok from a restored database, so encrypted settings inside the database remain readable.

For a complete new-server replacement (booting DokTok permanently on a new host), see the **[full new-host secrets checklist](recovery-another-machine.md#secrets-checklist-for-a-new-host-that-will-run-doktok-full-server-replacement)** — or pull the daily encrypted **Recovery Kit** from Azure with just `DOKTOK_ARCHIVE_KEY` and a read-only SAS (it packs both `.env` and `backup.env`).

## What a restore drill is

Think of a **fire drill for backups**. Instead of touching your real data, DokTok:

1. Starts a **separate, throwaway database container** with a fresh random password (nothing is exposed to your network).
2. Restores the **latest local backup** and/or the **daily Azure backup** into it.
3. **Checks the result**: restored table row counts against the backup manifest, and sample file hashes against the real files.
4. **Deletes the temporary database container and scratch files when finished** — pass or fail.

Your **live database is never restored into**, and your **live files are never modified** (read-only access only for hash comparison).

### How drills run

- **On demand (you trigger it):** in the app open **Admin → DRP** and press **Run drill** (`all`, `local`, or `azure`). It is limited to **one run every 10 minutes** so it cannot pile up on the server. The page shows "running" while the systemd service restores, then tells you **passed** or **failed**.
- **Automatic weekly drill:** a systemd timer (`doktok-restore-drill.timer`) runs it every **Sunday around 03:00**.
- **Where results are recorded:** the DRP status card (for example `Protected` or `Last restore drill failed`), the tamper-evident DRP event log shown in Admin → DRP, and the audit log (`drill_completed` / `backup_failed`).

If a drill fails, the failure reason is recorded in `drill.json` and in the systemd journal — see the troubleshooting commands in the full runbook.

## Want to go further?

- **Try restoring onto another machine yourself:** [Recovery HOWTO on a different machine](recovery-another-machine.md) — step-by-step, non-destructive, works on a Mac or a fresh Linux box.
- **Full technical details, timers, retention and legacy notes:** [Backup & recovery runbook](backup-and-recovery.md) and [systemd README](../../deploy/systemd/README.md).
