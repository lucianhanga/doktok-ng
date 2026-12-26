#!/usr/bin/env python3
"""Deterministic generator for the DRP backup visuals and self-contained HTML guide.

Generates (pure Python stdlib, zero third-party imports):
  - docs/operations/diagrams/backup-pipeline-overview.svg
  - docs/operations/diagrams/restic-internals.svg
  - docs/operations/diagrams/drp-secrets-and-restore.svg
  - docs/operations/backup-architecture.html  (single self-contained file, inline CSS/JS/SVG)

Usage:
  python3 scripts/build_backup_docs.py          # regenerate all outputs
  python3 scripts/build_backup_docs.py --check  # verify committed files match generator output
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DIAGRAM_DIR = REPO_ROOT / "docs" / "operations" / "diagrams"
HTML_PATH = REPO_ROOT / "docs" / "operations" / "backup-architecture.html"

C = {
    "bg": "#0b1220",
    "panel": "#131c2e",
    "card": "#1a263d",
    "card_alt": "#162136",
    "stroke": "#2c3c5c",
    "ink": "#e6edf7",
    "muted": "#a3b3cc",
    "dim": "#7c8fae",
    "cyan": "#22d3ee",
    "blue": "#60a5fa",
    "green": "#34d399",
    "gold": "#fbbf24",
    "red": "#f87171",
    "violet": "#a78bfa",
}


def esc(s: object) -> str:
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def svg_open(w: int, h: int, title: str, prefix: str) -> list[str]:
    markers = {
        "slate": "#94a3b8",
        "cyan": C["cyan"],
        "blue": C["blue"],
        "green": C["green"],
        "gold": C["gold"],
        "red": C["red"],
        "violet": C["violet"],
    }
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" '
        f'role="img" aria-label="{esc(title)}" font-family="system-ui, -apple-system, Segoe UI, Roboto, sans-serif">',
        f"<title>{esc(title)}</title>",
        "<defs>",
    ]
    for name, col in markers.items():
        out.append(
            f'<marker id="{prefix}-arr-{name}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
            f'<path d="M 0 1 L 10 5 L 0 9 z" fill="{col}"/></marker>'
        )
    out.append(
        f'<linearGradient id="{prefix}-sheen" x1="0" y1="0" x2="1" y2="0">'
        f'<stop offset="0%" stop-color="{C["cyan"]}" stop-opacity="0"/>'
        f'<stop offset="50%" stop-color="{C["cyan"]}" stop-opacity="0.18"/>'
        f'<stop offset="100%" stop-color="{C["cyan"]}" stop-opacity="0"/></linearGradient>'
    )
    out.append("</defs>")
    out.append(f'<rect x="0" y="0" width="{w}" height="{h}" rx="16" fill="{C["bg"]}"/>')
    return out


def box(
    out: list[str],
    x: float,
    y: float,
    w: float,
    h: float,
    title: str,
    lines: list[str] | tuple[str, ...],
    accent: str = C["cyan"],
    fill: str | None = None,
    gid: str | None = None,
    badge: str | None = None,
) -> None:
    fill_v = fill or C["card"]
    open_tag = f'<g id="{gid}">' if gid else "<g>"
    out.append(open_tag)
    out.append(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="11" fill="{fill_v}" stroke="{accent}" stroke-opacity="0.55" stroke-width="1.4"/>'
    )
    out.append(f'<rect x="{x}" y="{y + 10}" width="4" height="{h - 20}" rx="2" fill="{accent}"/>')
    out.append(
        f'<text x="{x + 16}" y="{y + 25}" fill="{C["ink"]}" font-size="14" font-weight="700">{esc(title)}</text>'
    )
    for i, line in enumerate(lines):
        out.append(
            f'<text x="{x + 16}" y="{y + 47 + i * 17}" fill="{C["muted"]}" font-size="12.2">{esc(line)}</text>'
        )
    if badge:
        bw = max(70, len(badge) * 6.6 + 16)
        out.append(
            f'<rect x="{x + w - bw - 10}" y="{y + 10}" width="{bw}" height="22" rx="11" fill="{accent}" fill-opacity="0.16" stroke="{accent}" stroke-width="1"/>'
        )
        out.append(
            f'<text x="{x + w - bw / 2 - 10}" y="{y + 25}" text-anchor="middle" fill="{accent}" font-size="11" font-weight="700">{esc(badge)}</text>'
        )
    out.append("</g>")


def zone(out: list[str], x: float, y: float, w: float, h: float, label: str, color: str) -> None:
    out.append(
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" fill="{C["panel"]}" stroke="{color}" stroke-opacity="0.3" stroke-dasharray="6 5"/>'
    )
    out.append(
        f'<text x="{x + 14}" y="{y + 22}" fill="{color}" font-size="12" font-weight="700">{esc(label)}</text>'
    )


def path_arrow(
    out: list[str],
    pid: str,
    d: str,
    color: str,
    label: str | None = None,
    lx: float | None = None,
    ly: float | None = None,
    anim_dur: str = "4s",
    packets: int = 2,
    dashed: bool = False,
) -> None:
    dash = ' stroke-dasharray="5 4"' if dashed else ""
    out.append(
        f'<path id="{pid}" d="{d}" fill="none" stroke="{color}" stroke-opacity="0.55" stroke-width="2"{dash}/>'
    )
    dur_s = float(anim_dur.rstrip("s"))
    for i in range(packets):
        begin = f"{-(i * dur_s / max(1, packets)):.2f}s"
        out.append(
            f'<circle r="4.2" fill="{color}"><animateMotion dur="{anim_dur}" repeatCount="indefinite" begin="{begin}" rotate="auto"><mpath href="#{pid}"/></animateMotion></circle>'
        )
    if label and lx is not None and ly is not None:
        out.append(
            f'<text x="{lx}" y="{ly}" text-anchor="middle" fill="{C["ink"]}" font-size="11.5" font-weight="600">{esc(label)}</text>'
        )


def label_chip(out: list[str], cx: float, cy: float, lines: list[str], color: str) -> None:
    w = max(len(x) for x in lines) * 6.2 + 14
    h = len(lines) * 14 + 8
    x = cx - w / 2
    y = cy - h / 2
    out.append(
        f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h}" rx="6" fill="{C["panel"]}" stroke="{color}" stroke-opacity="0.6"/>'
    )
    for i, line in enumerate(lines):
        out.append(
            f'<text x="{cx}" y="{y + 15 + i * 14}" text-anchor="middle" fill="{C["ink"]}" font-size="10.5" font-weight="600">{esc(line)}</text>'
        )


def heading(out: list[str], text: str, sub: str) -> None:
    out.append(
        f'<text x="32" y="40" fill="{C["ink"]}" font-size="21" font-weight="800">{esc(text)}</text>'
    )
    out.append(f'<text x="32" y="63" fill="{C["muted"]}" font-size="13">{esc(sub)}</text>')


def build_pipeline_svg() -> str:
    o = svg_open(1200, 860, "DokTok NG backup & encryption pipeline (local + Azure)", "bp")
    heading(
        o,
        "End-to-end backup & encryption — local first, encrypted offsite",
        "pgBackRest for consistent Postgres PITR · restic for deduplicated encrypted snapshots · Azure Blob receives ciphertext only",
    )

    zone(o, 24, 84, 248, 420, "LIVE SYSTEM (.81)", C["blue"])
    box(
        o,
        40,
        118,
        216,
        128,
        "PostgreSQL 17 + pgvector",
        ["DB ~0.9 GB · pgdata volume", "Continuous WAL archiving", "archive_timeout ~60s"],
        C["blue"],
    )
    box(
        o,
        40,
        268,
        216,
        110,
        "Document files",
        [
            "doktok-files volume",
            "Originals + OCR searchable PDFs",
            "Compact searchable overlay PDFs",
        ],
        C["blue"],
    )
    box(
        o,
        40,
        396,
        216,
        92,
        "Secrets on server",
        ["/etc/doktok/backup.env", "Mode 0600 root · never in repo"],
        C["gold"],
    )

    zone(o, 306, 84, 348, 420, "LOCAL REPOSITORIES ($DOKTOK_BACKUP_DIR)", C["green"])
    box(
        o,
        322,
        118,
        316,
        136,
        "pgBackRest repo — backups/pg",
        [
            "AES-256-CBC (passphrase: CIPHER_PASS)",
            "Weekly full · hourly diff · WAL archive",
            "Fresh clean full = ~0.5 GB",
        ],
        C["green"],
        badge="PITR",
    )
    box(
        o,
        322,
        268,
        316,
        130,
        "restic repo — backups/files",
        [
            "Client-side AES-256-CTR + Poly1305",
            "Master key wrapped by scrypt(password)",
            "Dedup snapshots · forget --prune",
        ],
        C["cyan"],
        badge="restic",
    )
    box(
        o,
        322,
        412,
        316,
        78,
        "status/ sentinels + history.jsonl",
        ["Freshness JSON for DRP panel · NOT secrets"],
        "#94a3b8",
    )

    zone(o, 730, 84, 446, 420, "AZURE BLOB STORAGE — CIPHERTEXT ONLY", C["violet"])
    box(
        o,
        746,
        112,
        414,
        62,
        "Account: doktokng  (Hot tier)",
        ["Container: doktok-backups"],
        C["violet"],
    )
    box(
        o,
        746,
        180,
        414,
        118,
        "Prefix files/ — Azure restic repo",
        [
            "azure:doktok-backups:/files",
            "Backs up live files tree (dedup + restic AES)",
            "Hourly sync timer · incremental dedup",
        ],
        C["cyan"],
        badge="Encrypted",
    )
    box(
        o,
        746,
        312,
        414,
        118,
        "Prefix pg/ — Azure restic repo",
        [
            "azure:doktok-backups:/pg",
            "Restic repo wrapping local pgBackRest repo",
            "Outer restic AES + inner pgBackRest AES-CBC",
        ],
        C["green"],
        badge="Encrypted",
    )

    path_arrow(o, "bp-pg-base", "M 256 160 L 318 160", C["green"], anim_dur="2.6s")
    path_arrow(o, "bp-pg-wal", "M 256 206 L 318 206", C["green"], anim_dur="3.2s")
    label_chip(o, 288, 135, ["base + WAL"], C["green"])
    path_arrow(o, "bp-files-local", "M 256 320 L 318 320", C["cyan"], anim_dur="2.5s")
    path_arrow(
        o, "bp-azure-pg", "M 638 210 C 688 210, 690 370, 742 370", C["green"], anim_dur="3.4s"
    )
    path_arrow(
        o, "bp-azure-files", "M 638 325 C 686 325, 692 238, 742 238", C["cyan"], anim_dur="3.4s"
    )
    label_chip(o, 692, 270, ["azure-sync.sh"], C["violet"])

    # SAS badges
    box(
        o,
        40,
        532,
        548,
        108,
        "Two-SAS ransomware split (HTTPS only, expiring)",
        [
            "Sync SAS (rwcl — NO delete): every upload; cannot erase offsite history.",
            "Prune SAS (rwcld — delete): forget/prune + lock cleanup only; host-only.",
        ],
        C["red"],
        badge="Anti-ransomware",
    )
    box(
        o,
        612,
        532,
        564,
        108,
        "Offsite retention & protection",
        [
            "restic forget --prune: keep-daily 7 · keep-weekly 4 · keep-monthly 12 · keep-yearly 1.",
            "Azure Blob versioning + soft-delete carry deletion protection (no WORM block).",
        ],
        C["violet"],
    )

    heading_bottom = [
        (
            o,
            f'<text x="32" y="678" fill="{C["ink"]}" font-size="16" font-weight="700">Restore entry points (require off-box passwords — see diagram 3)</text>',
        ),
    ]
    for item in heading_bottom:
        o.append(item[1])
    box(
        o,
        40,
        698,
        270,
        128,
        "Local restore",
        [
            "deploy/restore.sh <files_target> [PITR]",
            "Fastest when box + local repo intact",
            "Needs RESTIC + CIPHER passwords",
        ],
        C["green"],
    )
    box(
        o,
        330,
        698,
        290,
        128,
        "Offsite restore (new machine)",
        [
            "deploy/azure-fetch.sh → restore.sh",
            "Pulls from Azure into staging dir",
            "Needs RESTIC pass + SAS + Portal login",
        ],
        C["cyan"],
    )
    box(
        o,
        640,
        698,
        260,
        128,
        "Portable export / import",
        [
            "UI one-file export (encrypted)",
            "Cross-instance / device-to-device",
            "Independent of restic/pg repos",
        ],
        C["blue"],
    )
    box(
        o,
        920,
        698,
        256,
        128,
        "No-risk restore drill",
        [
            "deploy/restore-drill.sh (weekly)",
            "PITR proof + row counts to temp",
            "Never overwrites live data",
        ],
        C["gold"],
    )

    o.append("</svg>")
    return "\n".join(o)


def build_restic_svg() -> str:
    o = svg_open(
        1200, 820, "Inside restic — deduplication, snapshots, and client-side encryption", "ri"
    )
    heading(
        o,
        "Inside restic — snapshots, deduplication & client-side encryption",
        "Deduplication happens BEFORE encryption · only new ciphertext packs are uploaded to Azure · password unlocks master key locally",
    )

    zone(o, 24, 84, 340, 456, "1 · INPUT FILES → CHUNKS", C["blue"])
    box(
        o,
        40,
        118,
        308,
        84,
        "Snapshot A · 3 documents",
        ["report-A.pdf · report-B.pdf · scan-C.jpg"],
        C["blue"],
    )
    box(
        o,
        40,
        214,
        308,
        84,
        "Snapshot B (later) · B edited",
        ["Only part of report-B.pdf changed"],
        C["blue"],
    )

    chunk_cols = [C["cyan"], C["green"], C["gold"], C["violet"], C["blue"]]
    chunk_names = ["c1", "c2*", "c3", "c4", "c5"]
    for i, (nm, col) in enumerate(zip(chunk_names, chunk_cols, strict=True)):
        cx = 44 + i * 60
        o.append(
            f'<rect x="{cx}" y="326" width="50" height="42" rx="7" fill="{col}" fill-opacity="0.22" stroke="{col}" stroke-width="1.6"/>'
        )
        o.append(
            f'<text x="{cx + 25}" y="352" text-anchor="middle" fill="{C["ink"]}" font-size="13" font-weight="700">{nm}</text>'
        )
        o.append(
            f'<text x="{cx + 25}" y="386" text-anchor="middle" fill="{C["muted"]}" font-size="10.5">{"reused" if i != 2 else "changed"}</text>'
        )
    o.append(
        f'<text x="54" y="322" fill="{C["muted"]}" font-size="11.5">Chunk IDs (hash of plaintext):</text>'
    )

    box(
        o,
        40,
        408,
        308,
        114,
        "Deduplication rule",
        [
            "Chunk c1,c3,c4 identical → hash matches",
            "existing index → stored once, skipped",
            "Only changed chunk is packed/uploaded",
        ],
        C["cyan"],
    )

    zone(o, 400, 84, 360, 456, "2 · SNAPSHOT TREE → PACK POOL", C["green"])
    box(o, 416, 118, 148, 74, "Snapshot A tree", ["points to c1..c5"], C["green"])
    box(o, 592, 118, 152, 74, "Snapshot B tree", ["reuses 4/5 chunks"], C["green"])
    path_arrow(o, "ri-t1-p", "M 490 192 L 490 306", C["green"], packets=1, anim_dur="3s")
    path_arrow(o, "ri-t2-p", "M 668 192 L 668 306", C["green"], packets=1, anim_dur="3s")

    box(
        o,
        416,
        310,
        328,
        96,
        "Encrypted pack pool",
        ["Packs hold ciphertext chunks, deduplicated", "Uploaded once to Azure files/data/ prefix"],
        C["cyan"],
        badge="Only new bytes",
    )
    box(
        o,
        416,
        426,
        328,
        100,
        "Snapshot manifest (snapshots/<id>)",
        [
            "Tiny JSON (also encrypted) → root tree hash",
            "Points at chunk IDs → immutable version",
            "Forget/prune drops tree refs, then free packs",
        ],
        C["green"],
    )
    path_arrow(o, "ri-p1", "M 342 348 L 412 348", C["cyan"], anim_dur="2.8s")
    path_arrow(o, "ri-t1-p", "M 490 192 L 490 306", C["green"], packets=1, anim_dur="3s")
    path_arrow(o, "ri-t2-p", "M 668 192 L 668 306", C["green"], packets=1, anim_dur="3s")
    path_arrow(o, "ri-p2", "M 580 358 L 580 422", C["green"], anim_dur="2.6s")

    zone(o, 796, 84, 380, 456, "3 · ENCRYPTION STACK (CLIENT-SIDE)", C["gold"])
    box(
        o,
        812,
        114,
        348,
        92,
        "Raw chunk plaintext",
        ["Readable only inside DokTok host RAM"],
        "#94a3b8",
    )
    box(
        o,
        812,
        232,
        348,
        104,
        "AES-256-CTR + Poly1305 MAC",
        [
            "Symmetric authenticated encryption per chunk",
            "Random nonce per encryption → fresh ciphertext",
            "Tamper detection on decrypt/read",
        ],
        C["green"],
    )
    box(
        o,
        812,
        362,
        348,
        80,
        "HTTPS transport → Azure Blob",
        ["Only ciphertext bytes cross network"],
        C["blue"],
    )
    box(
        o,
        812,
        458,
        348,
        70,
        "Azure stores ciphertext only",
        ["Storage admin sees noise without password"],
        C["violet"],
        badge="Zero knowledge",
    )
    path_arrow(o, "ri-e1", "M 986 206 L 986 228", C["green"], anim_dur="2s", packets=1)
    path_arrow(o, "ri-e2", "M 986 336 L 986 358", C["green"], anim_dur="2s", packets=1)
    path_arrow(o, "ri-e3", "M 986 442 L 986 456", C["green"], anim_dur="2s", packets=1)

    zone(
        o, 24, 562, 1152, 238, "4 · WHERE THE MASTER KEY LIVES (SCRYPT PASSWORD WRAPPING)", C["red"]
    )
    box(
        o,
        40,
        598,
        320,
        178,
        "Your password (DOKTOK_RESTIC_PASSWORD)",
        [
            "Chosen secret — NEVER stored in repo/Azure",
            "Lives on server in /etc/doktok/backup.env (0600)",
            "MUST also be saved off-box (password manager)",
        ],
        C["red"],
    )
    box(
        o,
        404,
        598,
        344,
        178,
        "scrypt KDF (salt, N, r, p)",
        [
            "Memory-hard key derivation from password",
            "Slows brute-force guesses deliberately",
            "Derives wrapping key on your machine",
        ],
        C["gold"],
    )
    box(
        o,
        792,
        598,
        368,
        178,
        "keys/<keyid> blob in Azure",
        [
            "Holds master key encrypted by wrapping key",
            "Raw fields: kdf=scrypt, salt, N/r/p, data",
            "Wrong password → stays locked",
        ],
        C["cyan"],
    )
    path_arrow(o, "ri-k1", "M 360 687 L 400 687", C["gold"], anim_dur="3s", packets=2)
    path_arrow(o, "ri-k2", "M 748 687 L 788 687", C["gold"], anim_dur="3s", packets=2)

    o.append("</svg>")
    return "\n".join(o)


def build_drp_svg() -> str:
    o = svg_open(1200, 840, "DRP secrets map and disaster recovery sequence", "dr")
    heading(
        o,
        "DRP secrets & restore map — what you must keep off the server",
        "Ciphertext in Azure is worthless without off-box passphrases · SAS tokens are replaceable via Azure Portal, passwords are NOT",
    )

    zone(o, 24, 84, 370, 430, "SECRETS ON SERVER (.81)", C["gold"])
    box(
        o,
        40,
        114,
        338,
        136,
        "/etc/doktok/backup.env",
        [
            "Mode 0600 · root:root (root only)",
            "DOKTOK_RESTIC_PASSWORD + CIPHER_PASS",
            "Azure account/container + SAS tokens",
        ],
        C["gold"],
    )
    box(
        o,
        40,
        266,
        338,
        118,
        "Repo .env (0600 cloudadmin)",
        ["DOKTOK_SECRETS_KEY → decrypts stored API keys", "DOKTOK_DB_PASSWORD → Postgres password"],
        C["blue"],
    )
    box(
        o,
        40,
        400,
        338,
        100,
        "Rule: never put secrets in backups",
        [
            "A backup that contains its own key is circular",
            "Keep them OUT of backup repos & git commits",
        ],
        C["red"],
    )

    zone(o, 436, 84, 340, 430, "OFF-BOX DRP VAULT (YOU)", C["green"])
    box(
        o,
        452,
        114,
        308,
        186,
        "1 · Password manager",
        [
            "Primary off-box store — synced off machine",
            "Store: RESTIC_PASSWORD + CIPHER_PASS",
            "Store: SECRETS_KEY + DB_PASSWORD",
            "Note account doktokng / container name",
        ],
        C["green"],
        badge="Essential",
    )
    box(
        o,
        452,
        314,
        308,
        120,
        "2 · Offline / 2nd physical copy",
        ["Encrypted USB (KeePass) or paper in safe", "Different location from mini PC"],
        C["cyan"],
    )
    box(
        o,
        452,
        448,
        308,
        56,
        "Test access before disaster strikes",
        ["Check you can read note WITHOUT .81"],
        C["gold"],
    )

    zone(o, 818, 84, 358, 430, "AZURE BLOB (CIPHERTEXT ONLY)", C["violet"])
    box(
        o,
        834,
        114,
        326,
        128,
        "Container doktok-backups",
        [
            "Account doktokng · files/ + pg/ prefixes (encrypted)",
            "An Azure admin sees ciphertext packs only",
        ],
        C["violet"],
        badge="Encrypted",
    )
    box(
        o,
        834,
        258,
        326,
        116,
        "SAS tokens — replaceable at restore",
        [
            "Expire 2027-12-27 (current tokens)",
            "Portal login (Entra) → mint fresh Read+List SAS",
            "You do NOT need old SAS for DRP",
        ],
        C["cyan"],
    )
    box(
        o,
        834,
        390,
        326,
        110,
        "If passwords are lost:",
        ["scrypt cannot be reversed", "Ciphertext cannot be brute-forced realistically"],
        C["red"],
        badge="Fatal",
    )

    path_arrow(o, "dr-copy", "M 378 175 L 448 175", C["green"], anim_dur="3s", packets=1)
    path_arrow(o, "dr-cloud", "M 776 175 L 834 175", C["violet"], anim_dur="3s")

    zone(
        o,
        24,
        538,
        1152,
        282,
        "DISASTER RECOVERY SEQUENCE — WHEN .81 IS GONE (INTERACTIVE STEPPER IN HTML)",
        C["cyan"],
    )
    steps = [
        (
            "1 · New machine",
            ["Install Docker, clone repo", "and fill .env secrets", "from your off-box vault"],
            C["blue"],
        ),
        (
            "2 · Fresh SAS",
            ["Azure Portal → container", "doktok-backups → mint", "fresh Read+List SAS"],
            C["cyan"],
        ),
        (
            "3 · Fetch offsite",
            [
                "azure-fetch.sh pulls latest",
                "files + pg snapshots into",
                "staging (RESTIC password)",
            ],
            C["violet"],
        ),
        (
            "4 · Restore data",
            [
                "restore.sh <files_target>",
                "Postgres stopped · pg17→pg17",
                "uses CIPHER + RESTIC pass",
            ],
            C["green"],
        ),
        ("5 · Reconcile", ["Start compose stack", "then run:", "doktok-worker repair"], C["gold"]),
    ]
    for i, (t, lines, col) in enumerate(steps):
        bx = 40 + i * 224
        box(o, bx, 586, 212, 190, t, lines, col, gid=f"dr-step-{i + 1}")
    for i in range(4):
        x0 = 252 + i * 224
        path_arrow(
            o, f"dr-sarr-{i}", f"M {x0} 681 L {x0 + 8} 681", C["cyan"], anim_dur="2s", packets=1
        )
    o.append(
        f'<text x="40" y="800" fill="{C["muted"]}" font-size="12">Forward-only rule: restore a backup made with equal or newer schema; PostgreSQL major version must match (pg17 → pg17).</text>'
    )

    o.append("</svg>")
    return "\n".join(o)


HTML_TEMPLATE = r"""<!doctype html>
<html lang="en" data-theme="dark">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>DokTok NG — Backup &amp; DRP Visual Guide</title>
<style>
:root {
  color-scheme: dark;
  --bg: #0f1522; --panel: #172033; --panel-2: #1d2940; --border: #2b3954; --border-strong: #3c5074;
  --ink: #e8eef8; --muted: #9fb0cb; --accent: #38bdf8; --green: #34d399; --gold: #fbbf24; --red: #f87171; --violet: #a78bfa;
  --code-bg: #0b1220;
}
html[data-theme="light"] {
  color-scheme: light;
  --bg: #f4f7fb; --panel: #ffffff; --panel-2: #eef3fa; --border: #d5deec; --border-strong: #b7c6de;
  --ink: #162033; --muted: #4b5b76; --accent: #0284c7; --green: #0f9f6e; --gold: #b7791f; --red: #dc2626; --violet: #7c3aed;
  --code-bg: #f0f4fa;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--ink); font: 15px/1.55 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
code { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; background: var(--code-bg); padding: 1px 5px; border-radius: 4px; font-size: .9em; }
.topbar { position: sticky; top: 0; z-index: 20; background: var(--panel); border-bottom: 1px solid var(--border-strong); padding: 10px 22px; display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.topbar h1 { font-size: 16px; margin: 0; margin-right: auto; }
.btn { border: 1px solid var(--border-strong); background: var(--panel-2); color: var(--ink); border-radius: 7px; padding: 7px 12px; font-size: 13px; cursor: pointer; min-height: 38px; }
.btn:hover { border-color: var(--accent); }
.btn.active { border-color: var(--accent); background: color-mix(in srgb, var(--accent) 15%, transparent); color: var(--accent); font-weight: 650; }
.btn.primary { background: var(--accent); border-color: var(--accent); color: #07111f; font-weight: 700; }
.seg { display: inline-flex; border: 1px solid var(--border); border-radius: 7px; overflow: hidden; }
.seg .btn { border: 0; border-right: 1px solid var(--border); border-radius: 0; }
.seg .btn:last-child { border-right: 0; }
.wrap { max-width: 1240px; margin: 0 auto; padding: 20px 22px 60px; }
.hero { background: var(--panel); border: 1px solid var(--border); border-radius: 14px; padding: 20px 24px; margin-bottom: 22px; }
.hero h2 { margin: 0 0 8px; font-size: 21px; }
.hero p { color: var(--muted); margin: 6px 0; }
.kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 12px; margin-top: 14px; }
.kpi { background: var(--panel-2); border: 1px solid var(--border); border-left: 4px solid var(--accent); border-radius: 9px; padding: 10px 14px; }
.kpi strong { display: block; font-size: 18px; }
.kpi span { color: var(--muted); font-size: 12.5px; }
.card { background: var(--panel); border: 1px solid var(--border); border-radius: 14px; padding: 20px 22px; margin-bottom: 24px; scroll-margin-top: 70px; }
.card h2 { margin: 0 0 6px; font-size: 20px; }
.card .sub { color: var(--muted); margin: 0 0 14px; font-size: 14px; }
.diagram-scroll { overflow-x: auto; border-radius: 14px; border: 1px solid var(--border); background: #0b1220; }
.diagram-scroll svg { display: block; width: 100%; height: auto; min-width: 880px; }
.two { display: grid; grid-template-columns: repeat(auto-fit, minmax(330px, 1fr)); gap: 16px; margin-top: 16px; }
.widget { background: var(--panel-2); border: 1px solid var(--border); border-radius: 11px; padding: 16px; }
.widget h3 { margin: 0 0 8px; font-size: 15px; }
.widget p { color: var(--muted); font-size: 13px; margin: 6px 0; }
.chunks { display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0; }
.chunk { border: 1.6px solid var(--border-strong); background: var(--panel); border-radius: 8px; padding: 8px 12px; font-family: ui-monospace, monospace; font-size: 13px; transition: all .25s; position: relative; }
.chunk small { display: block; font-family: system-ui, sans-serif; font-size: 10.5px; color: var(--muted); }
.chunk.reused { border-color: var(--green); box-shadow: 0 0 0 2px color-mix(in srgb, var(--green) 25%, transparent); }
.chunk.newchunk { border-color: var(--gold); background: color-mix(in srgb, var(--gold) 18%, var(--panel)); transform: translateY(-4px); }
.chunk.dimmed { opacity: .4; }
.status { margin-top: 10px; padding: 10px 12px; border-radius: 8px; font-size: 13px; background: var(--panel); border: 1px solid var(--border); }
.status.ok { border-color: var(--green); color: var(--green); }
.status.err { border-color: var(--red); color: var(--red); }
.status.warn { border-color: var(--gold); color: var(--gold); }
.row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 10px 0; }
input[type="password"] { background: var(--code-bg); color: var(--ink); border: 1px solid var(--border-strong); border-radius: 7px; padding: 8px 10px; font-size: 14px; min-width: 230px; }
.progress { height: 5px; background: var(--code-bg); border-radius: 3px; overflow: hidden; margin: 8px 0; }
.progress > span { display: block; height: 100%; width: 0%; background: var(--gold); transition: width .15s linear; }
.lockicon { font-size: 34px; line-height: 1; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { border-bottom: 1px solid var(--border); padding: 9px 10px; text-align: left; vertical-align: top; }
th { color: var(--muted); font-weight: 650; background: var(--panel-2); }
.step-chips { display: flex; gap: 8px; flex-wrap: wrap; margin: 12px 0; }
.step-chips button { min-width: 44px; }
.cmdbox { background: var(--code-bg); border: 1px solid var(--border-strong); border-radius: 9px; padding: 12px 14px; font-family: ui-monospace, monospace; font-size: 13px; white-space: pre-wrap; overflow-x: auto; margin: 10px 0; }
.callout { border-left: 4px solid var(--red); background: color-mix(in srgb, var(--red) 10%, var(--panel-2)); padding: 10px 14px; border-radius: 8px; margin: 12px 0; font-size: 13.5px; }
.callout.green { border-left-color: var(--green); background: color-mix(in srgb, var(--green) 10%, var(--panel-2)); }
footer { color: var(--muted); font-size: 12px; text-align: center; margin-top: 30px; }
</style>
</head>
<body>
<header class="topbar">
  <h1>DokTok NG · Backup &amp; DRP Visual Guide</h1>
  <div class="seg" role="group" aria-label="Animation playback">
    <button class="btn" id="btn-play" type="button">Pause</button>
    <button class="btn" id="btn-step" type="button" title="Advance animation clock 1 second">+1s</button>
  </div>
  <div class="seg" role="group" aria-label="Animation speed">
    <button class="btn" data-speed="0.5" type="button">0.5×</button>
    <button class="btn active" data-speed="1" type="button">1×</button>
    <button class="btn" data-speed="2" type="button">2×</button>
  </div>
  <a class="btn" href="backup-and-recovery.md">Markdown runbook</a>
  <button class="btn" id="btn-theme" type="button">Light theme</button>
</header>

<div class="wrap">
  <section class="hero">
    <h2>Backups are local-first, deduplicated, and encrypted before they leave the server.</h2>
    <p>This guide is 100% offline and self-contained (inline CSS, JavaScript and SVG — no network calls). It covers how restic + pgBackRest protect DokTok, how encryption works, and what you must store off the server so a total hardware loss does not lock you out of your own backups.</p>
    <div class="kpis">
      <div class="kpi"><strong>~60 s</strong><span>Postgres WAL archive RPO (continuous archive_command)</span></div>
      <div class="kpi"><strong>Hourly / weekly</strong><span>Local diff (hourly timer) · full (weekly 03:00 timer)</span></div>
      <div class="kpi"><strong>Hourly Azure</strong><span>doktok-azure-sync.timer → container doktok-backups</span></div>
      <div class="kpi"><strong>AES-256 encrypted</strong><span>Client-side before upload — Azure holds ciphertext only</span></div>
    </div>
  </section>

  <section class="card" id="pipeline">
    <h2>1 · End-to-end pipeline — local repositories → Azure Blob</h2>
    <p class="sub">Moving dots are data flows. Local backups are written first so recovery works without internet; the hourly Azure sync then ships encrypted restic snapshots offsite. Download standalone SVG: <a href="diagrams/backup-pipeline-overview.svg">backup-pipeline-overview.svg</a></p>
    <div class="diagram-scroll">__SVG_PIPELINE__</div>
    <div class="two">
      <div class="widget">
        <h3>Why two backup engines?</h3>
        <p><strong>pgBackRest</strong> understands Postgres internals: it runs online full/differential base backups and continuously archives WAL segments (~60s), enabling point-in-time recovery (PITR) to a consistent transaction boundary. Its repo is AES-256-CBC encrypted.</p>
        <p><strong>restic</strong> is a general-purpose encrypted snapshot engine for files. For Azure, restic stores your document tree directly in <code>files/</code>, and stores the local pgBackRest repo folder in <code>pg/</code> — so the <code>pg</code> leg in Azure has two encryption layers (restic outside, pgBackRest inside).</p>
      </div>
      <div class="widget">
        <h3>Why does sync never delete your offsite backups?</h3>
        <p><strong>Two SAS tokens</strong> split capabilities (ransomware defense): the hourly sync SAS has permissions <code>rwcl</code> (read, write, create, list — <strong>no delete</strong>). Even if malware or an attacker runs code on the server, it can add snapshots but cannot wipe your existing Azure history.</p>
        <p>Retention runs only inside the final prune step using the host-only <code>rwcld</code> SAS (with delete): <code>keep-daily 7 · keep-weekly 4 · keep-monthly 12 · keep-yearly 1</code> and lock cleanup. This is also why restic's harmless lock-delete retries under the sync SAS are normal by design.</p>
      </div>
    </div>
  </section>

  <section class="card" id="restic">
    <h2>2 · How restic deduplicates and encrypts</h2>
    <p class="sub">restic is an open-source, cross-platform snapshot backup engine. Deduplicate first → encrypt second → upload only new pack blobs. Standalone SVG: <a href="diagrams/restic-internals.svg">restic-internals.svg</a></p>
    <div class="diagram-scroll">__SVG_RESTIC__</div>
    <div class="two">
      <div class="widget" id="dedup-demo">
        <h3>Interactive: dedup &amp; upload simulator</h3>
        <p>Snapshot 1 stores 5 chunks. Then 1 page in a document changes (chunk <code>c2</code>). Run Snapshot 2 to see what restic actually uploads:</p>
        <div class="muted" style="font-size:12px;color:var(--muted)">Snapshot 2 chunks:</div>
        <div class="chunks" id="s2-chunks">
          <div class="chunk" data-i="0">c1<small>unchanged</small></div>
          <div class="chunk" data-i="1">c2*<small>changed</small></div>
          <div class="chunk" data-i="2">c3<small>unchanged</small></div>
          <div class="chunk" data-i="3">c4<small>unchanged</small></div>
          <div class="chunk" data-i="4">c5<small>unchanged</small></div>
        </div>
        <div class="row">
          <button class="btn primary" id="btn-dedup-run" type="button">Run Snapshot 2</button>
          <button class="btn" id="btn-dedup-reset" type="button">Reset</button>
        </div>
        <div class="status" id="dedup-status">Press “Run Snapshot 2” — only chunks whose hash is not already in the repo get packed and encrypted.</div>
      </div>
      <div class="widget" id="unlock-demo">
        <h3>Interactive: password → scrypt → master key (demo)</h3>
        <p>Demo password is <code>demo-1234</code>. Try right or wrong password to see why losing it makes backup decryption impossible. <strong>Never type your real password here.</strong></p>
        <div class="row">
          <input type="password" id="demo-pw" placeholder="Type demo password…" autocomplete="off" aria-label="Demo password" />
          <button class="btn primary" id="btn-unlock" type="button">Unlock key blob</button>
        </div>
        <div class="progress"><span id="unlock-bar"></span></div>
        <div class="row" style="align-items:center;gap:12px">
          <div class="lockicon" id="lock-icon">🔒</div>
          <div class="status" id="unlock-status" style="flex:1;margin:0">Key blob holds encrypted master key (<code>kdf: scrypt</code>, <code>salt</code>, <code>data</code>).</div>
        </div>
      </div>
    </div>
  </section>

  <section class="card" id="drp">
    <h2>3 · DRP secrets — what must exist off the server</h2>
    <p class="sub">If the mini PC is lost, stolen, or its disk dies, Azure backups are only recoverable if you saved the passphrases outside the machine. Standalone SVG: <a href="diagrams/drp-secrets-and-restore.svg">drp-secrets-and-restore.svg</a></p>
    <div class="callout"><strong>Irreplaceable secrets:</strong> <code>DOKTOK_RESTIC_PASSWORD</code> and <code>DOKTOK_PGBACKREST_CIPHER_PASS</code> cannot be regenerated from Azure. If lost, encrypted backups are permanently unrecoverable. Azure SAS tokens <strong>can</strong> be replaced at any time by logging into Azure Portal with your Microsoft/Entra account.</div>
    <div class="diagram-scroll">__SVG_DRP__</div>

    <h3 style="margin-top:18px">Interactive restore stepper (new machine after server loss)</h3>
    <div class="step-chips" id="step-chips"></div>
    <div class="row">
      <button class="btn" id="btn-prev" type="button">← Previous step</button>
      <button class="btn primary" id="btn-next" type="button">Next step →</button>
      <button class="btn" id="btn-copy" type="button">Copy command</button>
    </div>
    <div class="widget">
      <h3 id="step-title">Step 1</h3>
      <div class="cmdbox" id="step-cmd"></div>
      <div id="step-secrets" style="margin:8px 0"></div>
      <p id="step-why" style="font-size:13.5px;color:var(--ink)"></p>
    </div>

    <h3 style="margin-top:20px">Secrets quick reference</h3>
    <div style="overflow-x:auto">
      <table>
        <thead><tr><th>Secret</th><th>Where on server</th><th>Protects / needed for</th><th>If lost</th></tr></thead>
        <tbody>
          <tr><td><code>DOKTOK_RESTIC_PASSWORD</code></td><td><code>/etc/doktok/backup.env</code> (0600 root)</td><td>All restic master keys (local + Azure <code>files</code>/<code>pg</code>)</td><td style="color:var(--red)"><strong>Unrecoverable</strong> backups</td></tr>
          <tr><td><code>DOKTOK_PGBACKREST_CIPHER_PASS</code></td><td><code>/etc/doktok/backup.env</code> (0600 root)</td><td>pgBackRest AES-256-CBC database backup blobs</td><td style="color:var(--red)"><strong>Unrecoverable</strong> DB base backup</td></tr>
          <tr><td><code>DOKTOK_SECRETS_KEY</code></td><td>repo <code>.env</code> (0600)</td><td>API keys / encrypted settings in DB backup</td><td style="color:var(--gold)">Re-enter API keys in Settings</td></tr>
          <tr><td><code>DOKTOK_DB_PASSWORD</code></td><td>repo <code>.env</code> (0600)</td><td>Postgres user password for DB access</td><td>Resettable with DB admin access</td></tr>
          <tr><td><code>DOKTOK_AZURE_SAS</code> / <code>_PRUNE</code></td><td><code>/etc/doktok/backup.env</code> + repo <code>.env</code></td><td>Azure sync/prune API authorization (HTTPS-only, expiring)</td><td style="color:var(--green)">Mint new SAS in Azure Portal</td></tr>
        </tbody>
      </table>
    </div>

    <div class="callout green"><strong>3-step off-box backup of your secrets (do today):</strong> ① Run <code>sudo less /etc/doktok/backup.env</code> and <code>less .env</code> over SSH to view them. ② Copy the 4 passwords/keys into a password-manager secure note (plus Azure account <code>doktokng</code> and container <code>doktok-backups</code> as a reference note). ③ Keep a second offline copy (encrypted USB / printed sheet in a safe) in a <strong>different physical location</strong>. Never store them inside the backup repos they unlock.</div>
  </section>
  <footer>Generated by <code>python3 scripts/build_backup_docs.py</code> · Self-contained offline HTML · Companion runbook: <a href="backup-and-recovery.md">backup-and-recovery.md</a></footer>
</div>

<script>
(function () {
  "use strict";
  // SMIL clock controller: pause native clocks and advance deterministically.
  const svgs = Array.from(document.querySelectorAll(".diagram-scroll svg"));
  let t = 0;
  let playing = true;
  let speed = 1;
  svgs.forEach((s) => { if (s.pauseAnimations) s.pauseAnimations(); });

  const btnPlay = document.getElementById("btn-play");
  btnPlay.addEventListener("click", () => {
    playing = !playing;
    btnPlay.textContent = playing ? "Pause" : "Play";
  });
  document.getElementById("btn-step").addEventListener("click", () => {
    t += 1;
    svgs.forEach((s) => { if (s.setCurrentTime) s.setCurrentTime(t); });
  });
  document.querySelectorAll("[data-speed]").forEach((b) => {
    b.addEventListener("click", () => {
      speed = Number(b.dataset.speed);
      document.querySelectorAll("[data-speed]").forEach((x) => x.classList.toggle("active", x === b));
    });
  });
  let last = performance.now();
  function tick(now) {
    const dt = (now - last) / 1000;
    last = now;
    if (playing) {
      t += dt * speed;
      svgs.forEach((s) => { if (s.setCurrentTime) s.setCurrentTime(t); });
    }
    requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);

  // Theme toggle
  const btnTheme = document.getElementById("btn-theme");
  btnTheme.addEventListener("click", () => {
    const html = document.documentElement;
    const light = html.dataset.theme !== "light";
    html.dataset.theme = light ? "light" : "dark";
    btnTheme.textContent = light ? "Dark theme" : "Light theme";
  });

  // Dedup simulator
  const chunks = Array.from(document.querySelectorAll("#s2-chunks .chunk"));
  const statusEl = document.getElementById("dedup-status");
  let timers = [];
  function clearTimers() { timers.forEach(clearTimeout); timers = []; }
  document.getElementById("btn-dedup-reset").addEventListener("click", () => {
    clearTimers();
    chunks.forEach((c) => c.classList.remove("reused", "newchunk", "dimmed"));
    statusEl.className = "status";
    statusEl.textContent = "Reset — ready to run Snapshot 2.";
  });
  document.getElementById("btn-dedup-run").addEventListener("click", () => {
    clearTimers();
    chunks.forEach((c) => c.classList.remove("reused", "newchunk", "dimmed"));
    let reused = 0;
    chunks.forEach((c, i) => {
      timers.push(setTimeout(() => {
        chunks.forEach((x, j) => { if (j !== i && !x.classList.contains("reused") && !x.classList.contains("newchunk")) x.classList.add("dimmed"); });
        c.classList.remove("dimmed");
        if (i === 1) {
          c.classList.add("newchunk");
          statusEl.className = "status warn";
          statusEl.textContent = "Chunk c2* hash NOT in repo → compressed, encrypted (AES-256), packed into upload queue…";
        } else {
          c.classList.add("reused");
          reused += 1;
          statusEl.className = "status";
          statusEl.textContent = `Chunk ${c.firstChild.textContent} hash already in repo → skipped (0 bytes uploaded). Reused so far: ${reused}`;
        }
      }, 500 * i + 120));
    });
    timers.push(setTimeout(() => {
      chunks.forEach((c) => c.classList.remove("dimmed"));
      statusEl.className = "status ok";
      statusEl.textContent = "Snapshot 2 committed: 4/5 chunks reused (0 bytes), 1 new encrypted chunk packed & uploaded. A new snapshot pointer is written (tiny encrypted JSON).";
    }, 500 * chunks.length + 300));
  });

  // Key unlock demo (pure local simulation, no real secret ever touched)
  const bar = document.getElementById("unlock-bar");
  const uStatus = document.getElementById("unlock-status");
  const lockIcon = document.getElementById("lock-icon");
  document.getElementById("btn-unlock").addEventListener("click", () => {
    const val = document.getElementById("demo-pw").value;
    bar.style.width = "0%";
    uStatus.className = "status warn";
    lockIcon.textContent = "⏳";
    uStatus.textContent = "Running memory-hard scrypt KDF (simulated) → attempting AES master-key unwrap…";
    let pct = 0;
    const iv = setInterval(() => {
      pct = Math.min(100, pct + 20);
      bar.style.width = pct + "%";
      if (pct >= 100) {
        clearInterval(iv);
        if (val === "demo-1234") {
          lockIcon.textContent = "🔓";
          uStatus.className = "status ok";
          uStatus.textContent = "Unwrapped master key! Now the repo master key can decrypt every AES-256 pack blob.";
        } else {
          lockIcon.textContent = "🔒";
          uStatus.className = "status err";
          uStatus.textContent = "Key unwrap failed (authentication check mismatch) → master key stays encrypted → backups unreadable. Off-box password is essential!";
        }
      }
    }, 90);
  });

  // Restore stepper
  const steps = [
    {
      title: "Step 1 of 5 — Prepare replacement machine",
      cmd: "install Docker + git\nclone https://github.com/lucianhanga/doktok-ng.git\ncd doktok-ng\n# create .env and /etc/doktok/backup.env from your OFF-BOX password manager note",
      secrets: ["DOKTOK_RESTIC_PASSWORD", "DOKTOK_PGBACKREST_CIPHER_PASS", "DOKTOK_SECRETS_KEY", "DOKTOK_DB_PASSWORD"],
      why: "All four passwords/keys come from your password manager / offline copy — they cannot be recovered from Azure. Never clone secrets from an untrusted source."
    },
    {
      title: "Step 2 of 5 — Mint a fresh read-only Azure SAS",
      cmd: "# Azure Portal (login with your Entra/Microsoft account)\n# Storage accounts → doktokng → Containers → doktok-backups → Shared access signature\n# Permissions: Read + List (Read enough for restic fetch) · HTTPS only · expiry e.g. 7 days",
      secrets: ["Azure account name (doktokng)", "Container (doktok-backups)", "Fresh SAS (Read+List)"],
      why: "Old sync/prune SAS tokens expire (current ones 2027-12-27). Because you own the Azure account, you can always mint a fresh read-only SAS in Portal during disaster recovery."
    },
    {
      title: "Step 3 of 5 — Fetch encrypted offsite repos into staging",
      cmd: "export DOKTOK_AZURE_ACCOUNT=doktokng\nexport DOKTOK_AZURE_CONTAINER=doktok-backups\nexport DOKTOK_AZURE_SAS='<fresh-read-list-sas>'\nexport DOKTOK_RESTIC_PASSWORD='<from-password-manager>'\n./deploy/azure-fetch.sh /var/lib/doktok/azure-staging",
      secrets: ["DOKTOK_RESTIC_PASSWORD"],
      why: "azure-fetch.sh downloads and decrypts both Azure restic repos (files + pg) into a staging folder and validates snapshots before handing off to restore.sh. Raw bytes downloaded are ciphertext."
    },
    {
      title: "Step 4 of 5 — Restore Postgres (PITR) and files",
      cmd: "export DOKTOK_BACKUP_DIR=/var/lib/doktok/azure-staging\nexport DOKTOK_PGBACKREST_CIPHER_PASS='<from-password-manager>'\nexport DOKTOK_RESTIC_PASSWORD='<from-password-manager>'\n# Keep Postgres STOPPED during data-dir restore; PostgreSQL major must be 17\n./deploy/restore.sh /var/lib/doktok/files",
      secrets: ["DOKTOK_PGBACKREST_CIPHER_PASS", "DOKTOK_RESTIC_PASSWORD"],
      why: "restore.sh restores Postgres (optionally at a point-in-time arg) and restores the files snapshot at or after the DB restore point. Encryption layers (restic outside + pgBackRest inside) are unlocked by the two passphrases."
    },
    {
      title: "Step 5 of 5 — Start stack and reconcile DB ↔ files",
      cmd: "docker compose -f docker-compose.prod.yml --env-file .env up -d\ndocker compose -f docker-compose.prod.yml --env-file .env exec worker doktok-worker repair\n# Verify document counts + test login + open a document preview",
      secrets: ["DOKTOK_SECRETS_KEY (in .env to decrypt stored API keys)"],
      why: "repair reconciles DB registry and files on disk (orphan/gap cleanup) after restore. Once healthy, run a fresh full local backup so local timers resume from a clean baseline."
    }
  ];
  let cur = 0;
  const chipsWrap = document.getElementById("step-chips");
  steps.forEach((_, i) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "btn";
    b.textContent = String(i + 1);
    b.addEventListener("click", () => { cur = i; renderStep(); });
    chipsWrap.appendChild(b);
  });
  function renderStep() {
    const s = steps[cur];
    document.getElementById("step-title").textContent = s.title;
    document.getElementById("step-cmd").textContent = s.cmd;
    document.getElementById("step-secrets").innerHTML = "<span style='font-size:12px;color:var(--muted)'>Secrets needed: </span>" + s.secrets.map((x) => `<code>${x}</code>`).join(" ");
    document.getElementById("step-why").textContent = s.why;
    Array.from(chipsWrap.children).forEach((b, i) => b.classList.toggle("active", i === cur));
    document.getElementById("btn-prev").disabled = cur === 0;
    document.getElementById("btn-next").disabled = cur === steps.length - 1;
    // Highlight matching box in inline DRP SVG
    const inlineSvg = document.querySelector("#drp .diagram-scroll svg");
    if (inlineSvg) {
      for (let i = 1; i <= 5; i++) {
        const g = inlineSvg.querySelector(`#dr-step-${i} rect`);
        if (g) {
          g.setAttribute("stroke-width", i - 1 === cur ? "3.5" : "1.4");
          g.setAttribute("stroke-opacity", i - 1 === cur ? "1" : "0.35");
        }
      }
    }
  }
  document.getElementById("btn-prev").addEventListener("click", () => { if (cur > 0) { cur--; renderStep(); } });
  document.getElementById("btn-next").addEventListener("click", () => { if (cur < steps.length - 1) { cur++; renderStep(); } });
  document.getElementById("btn-copy").addEventListener("click", () => {
    const text = document.getElementById("step-cmd").textContent || "";
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).catch(() => {});
    }
    document.getElementById("btn-copy").textContent = "Copied!";
    setTimeout(() => { document.getElementById("btn-copy").textContent = "Copy command"; }, 1200);
  });
  renderStep();
})();
</script>
</body>
</html>
"""


def build_html(svg1: str, svg2: str, svg3: str) -> str:
    return (
        HTML_TEMPLATE.replace("__SVG_PIPELINE__", svg1)
        .replace("__SVG_RESTIC__", svg2)
        .replace("__SVG_DRP__", svg3)
    )


def artifacts() -> dict[Path, str]:
    s1 = build_pipeline_svg()
    s2 = build_restic_svg()
    s3 = build_drp_svg()
    return {
        DIAGRAM_DIR / "backup-pipeline-overview.svg": s1,
        DIAGRAM_DIR / "restic-internals.svg": s2,
        DIAGRAM_DIR / "drp-secrets-and-restore.svg": s3,
        HTML_PATH: build_html(s1, s2, s3),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="Fail if committed files differ from generator output"
    )
    args = parser.parse_args(argv)

    arts = artifacts()
    mismatches: list[Path] = []
    for path, content in arts.items():
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != content:
                mismatches.append(path)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")

    if mismatches:
        for p in mismatches:
            print(f"OUT OF DATE: {p.relative_to(REPO_ROOT)}", file=sys.stderr)
        print("Run: python3 scripts/build_backup_docs.py", file=sys.stderr)
        return 1
    mode = "checked" if args.check else "generated"
    print(f"{mode} {len(arts)} backup doc artifacts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
