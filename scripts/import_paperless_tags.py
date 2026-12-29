"""Import Paperless-ngx tags JSON into DokTok NG tags + document links (#1103, #1105).

Input format (produced by the Paperless export script for #1272): a list of objects with keys
``"tag name"``, ``"tag color"`` (hex), ``"tag description"`` and ``"documents"`` (archive filenames
like ``0001234.pdf``).

Matching & safety rules:
- Tags are matched case/whitespace-insensitively via ``normalize_tag_name`` to existing active tags
  (idempotent re-runs reuse tags instead of duplicating them or failing on duplicates).
- Colors are Paperless hex mapped to the nearest token in ``TAG_PALETTE`` (WCAG-safe per theme).
- Documents match ``documents.original_filename`` among ``status='active'`` rows ONLY when a
  filename maps to exactly ONE active document (ambiguous/inactive/missing files are reported, never
  guessed). Links use ``PostgresTagRepository.link`` (``ON CONFLICT DO NOTHING``) and DB caps apply.
- Dry-run by default; ``--apply`` persists tags/links and writes audit rows (one TAG_CREATED per new
  tag and one DOCUMENT_TAGGED summary per tag).
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from doktok_contracts.schemas import AuditEventType, Tag
from doktok_core.audit.logger import record_activity
from doktok_core.tags import TAG_PALETTE, normalize_tag_name
from doktok_storage_postgres import Database, PostgresTagRepository
from doktok_storage_postgres.db import migrate as run_migrate
from psycopg.errors import IntegrityError

_HEX = {
    "slate": "#64748b",
    "gray": "#6b7280",
    "red": "#dc2626",
    "orange": "#ea580c",
    "amber": "#d97706",
    "green": "#16a34a",
    "teal": "#0d9488",
    "blue": "#2563eb",
    "violet": "#7c3aed",
    "pink": "#db2777",
}


def _srgb_lin(v: int) -> float:
    c = v / 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _rgb(hex_color: str) -> tuple[int, int, int]:
    h = (hex_color or "").strip().lstrip("#")
    if len(h) != 6:
        return (0x64, 0x74, 0x8B)
    try:
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except ValueError:
        return (0x64, 0x74, 0x8B)


def nearest_palette_token(hex_color: str) -> str:
    rgb = _rgb(hex_color)
    light = sum(_srgb_lin(v) for v in rgb) / 3.0
    best_token = "slate"
    best_dist = math.inf
    for tok in TAG_PALETTE:
        trgb = _rgb(_HEX.get(tok, _HEX["slate"]))
        tlight = sum(_srgb_lin(v) for v in trgb) / 3.0
        dist = (
            sum((a - b) ** 2 for a, b in zip(rgb, trgb, strict=True))
            + 12000.0 * (light - tlight) ** 2
        )
        if dist < best_dist:
            best_dist = dist
            best_token = tok
    return best_token


def run_import(
    data: list[dict[str, Any]],
    db: Database,
    tenant_id: str,
    *,
    apply: bool = False,
    sha_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    tag_repo = PostgresTagRepository(db)
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT id, original_filename, status, sha256 FROM documents WHERE tenant_id=%s",
            (tenant_id,),
        ).fetchall()

    active_by_fn: dict[str, list[str]] = defaultdict(list)
    active_by_sha: dict[str, list[str]] = defaultdict(list)
    all_filenames: set[str] = set()
    for doc_id, fn, status, sha in rows:
        if fn:
            all_filenames.add(str(fn))
        if status == "active":
            if fn:
                active_by_fn[str(fn)].append(str(doc_id))
            if sha:
                active_by_sha[str(sha)].append(str(doc_id))

    ordered = sorted(
        data,
        key=lambda it: (-len(it.get("documents") or []), str(it.get("tag name") or "").casefold()),
    )

    created_tags = 0
    reused_tags = 0
    skipped_tags: list[dict[str, str]] = []
    planned_pairs = 0
    ambiguous_links = 0
    missing_links = 0
    missing_filenames: set[str] = set()
    inactive_only_links = 0
    sha_fallback_links = 0
    linked_doc_ids: set[str] = set()
    matched_tag_results: list[dict[str, Any]] = []

    audit_repo = None
    if apply:
        from doktok_storage_postgres import PostgresAuditLogRepository

        audit_repo = PostgresAuditLogRepository(db)

    for item in ordered:
        raw_name = str(item.get("tag name") or "").strip()
        name = " ".join(raw_name.split())
        norm = normalize_tag_name(name)
        description = str(item.get("tag description") or "").strip()
        color = nearest_palette_token(str(item.get("tag color") or ""))
        hex_color = str(item.get("tag color") or "")
        doc_list = [str(f) for f in (item.get("documents") or [])]

        tag_doc_ids: list[str] = []
        seen_local: set[str] = set()
        for fn in doc_list:
            ids = active_by_fn.get(fn, [])
            if len(ids) == 1:
                if ids[0] not in seen_local:
                    seen_local.add(ids[0])
                    tag_doc_ids.append(ids[0])
                continue
            if len(ids) > 1:
                ambiguous_links += 1
                continue
            # Optional SHA256 fallback for docs renamed on ingest.
            sids = active_by_sha.get(sha_map[fn], []) if sha_map and fn in sha_map else []
            if len(sids) == 1:
                sha_fallback_links += 1
                if sids[0] not in seen_local:
                    seen_local.add(sids[0])
                    tag_doc_ids.append(sids[0])
            elif fn in all_filenames:
                inactive_only_links += 1
            else:
                missing_links += 1
                missing_filenames.add(fn)

        planned_pairs += len(tag_doc_ids)
        matched_tag_results.append(
            {
                "name": name,
                "norm": norm,
                "description": description,
                "color": color,
                "hex": hex_color,
                "doc_ids": tag_doc_ids,
            }
        )

        if not apply:
            continue

        tag_id: str | None = None
        existing = tag_repo.find_by_normalized(tenant_id, norm) if norm else None
        if existing is not None:
            tag_id = existing.id
            reused_tags += 1
        else:
            candidate = Tag(
                id=uuid.uuid4().hex,
                tenant_id=tenant_id,
                name=name,
                normalized=norm,
                description=description,
                color=color,
                created_at=datetime.now(UTC),
            )
            try:
                tag_repo.create_tag(candidate)
                tag_id = candidate.id
                created_tags += 1
                if audit_repo is not None:
                    record_activity(
                        audit_repo,
                        tenant_id,
                        AuditEventType.TAG_CREATED,
                        actor="paperless-import",
                        actor_kind="system",
                        description=f"Tag '{candidate.name}' created (Paperless import)",
                        details={
                            "tag_id": tag_id,
                            "source": "paperless-ngx",
                            "original_color": hex_color,
                        },
                    )
            except IntegrityError as exc:
                skipped_tags.append({"tag": name, "reason": str(exc).splitlines()[0][:160]})
                continue

        assert tag_id is not None
        for doc_id in tag_doc_ids:
            tag_repo.link(tenant_id, doc_id, tag_id)
        linked_doc_ids.update(tag_doc_ids)
        if audit_repo is not None and tag_doc_ids:
            record_activity(
                audit_repo,
                tenant_id,
                AuditEventType.DOCUMENT_TAGGED,
                actor="paperless-import",
                actor_kind="system",
                description=(
                    f"Paperless import: tagged {len(tag_doc_ids)} document(s) with '{name}'"
                ),
                details={
                    "tag_ids": [tag_id],
                    "document_count": len(tag_doc_ids),
                    "source": "paperless-ngx",
                },
            )

    return {
        "dry_run": not apply,
        "tenant_id": tenant_id,
        "input_tags": len(ordered),
        "created_tags": created_tags,
        "reused_tags": reused_tags,
        "skipped_tags": skipped_tags,
        "planned_links": planned_pairs,
        "unique_documents_matched": len({d for r in matched_tag_results for d in r["doc_ids"]}),
        "linked_documents": len(linked_doc_ids),
        "ambiguous_links_skipped": ambiguous_links,
        "missing_links": missing_links,
        "inactive_only_links": inactive_only_links,
        "sha_fallback_links": sha_fallback_links,
        "missing_filenames": sorted(missing_filenames),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import Paperless-ngx tags JSON into DokTok NG.")
    parser.add_argument(
        "json_path", nargs="?", help="Path to paperless-tags.json (or --json-stdin)"
    )
    parser.add_argument("--json-stdin", action="store_true")
    parser.add_argument(
        "--dsn", default=None, help="Database DSN (defaults to DOKTOK_DATABASE_URL settings)"
    )
    parser.add_argument("--tenant", default="dev")
    parser.add_argument("--apply", action="store_true", help="Persist changes (default: dry-run)")
    parser.add_argument(
        "--sha-map",
        default=None,
        help="Optional JSON file {filename: sha256} for renamed-doc fallback",
    )
    args = parser.parse_args(argv)

    raw_text = (
        sys.stdin.read()
        if args.json_stdin
        else Path(str(args.json_path)).read_text(encoding="utf-8")
    )
    data = json.loads(raw_text)

    dsn = args.dsn
    if not dsn:
        from doktok_core.config import get_settings

        dsn = get_settings().database_url
    db = Database(dsn)
    run_migrate(db)
    try:
        sha_map = (
            json.loads(Path(args.sha_map).read_text(encoding="utf-8")) if args.sha_map else None
        )
        summary = run_import(data, db, args.tenant, apply=args.apply, sha_map=sha_map)
    finally:
        db.close()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
