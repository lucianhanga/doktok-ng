from __future__ import annotations

import importlib.util
import uuid
from datetime import UTC, datetime
from pathlib import Path

from doktok_contracts.schemas import Document, DocumentStatus
from doktok_core.tags import TAG_PALETTE
from doktok_storage_postgres import Database, PostgresDocumentRepository

_SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "import_paperless_tags.py"
_spec = importlib.util.spec_from_file_location("import_paperless_tags", _SCRIPT)
assert _spec is not None and _spec.loader is not None
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
run_import = _mod.run_import
nearest_palette_token = _mod.nearest_palette_token

TENANT = "test-paperless-import"


def _doc(
    db: Database, doc_id: str, filename: str, status: DocumentStatus = DocumentStatus.ACTIVE
) -> None:
    PostgresDocumentRepository(db).add(
        Document(
            id=doc_id,
            tenant_id=TENANT,
            sha256=(uuid.uuid4().hex + uuid.uuid4().hex)[:64],
            original_filename=filename,
            title=filename,
            status=status,
            created_at=datetime.now(UTC),
        )
    )


def test_nearest_palette_token_all_hex_map_to_palette() -> None:
    assert nearest_palette_token("#2f4abf") in TAG_PALETTE
    assert nearest_palette_token("#2a94a9") in TAG_PALETTE
    assert nearest_palette_token("invalid") in TAG_PALETTE
    for hex_col in ("#ff0000", "#00ff00", "#0000ff", "#ffffff", "#000000", "#FFA500"):
        assert nearest_palette_token(hex_col) in TAG_PALETTE


def test_run_import_dry_run_apply_and_idempotent_rerun(db: Database) -> None:
    _doc(db, "imp-d1", "0000001.pdf")
    _doc(db, "imp-d2", "0000002.pdf")
    _doc(db, "imp-d3", "0000003.pdf", status=DocumentStatus.FAILED)

    data = [
        {
            "tag name": "allianz",
            "tag color": "#564fd3",
            "tag description": "",
            "documents": ["0000001.pdf", "0000002.pdf"],
        },
        {
            "tag name": "PKV",
            "tag color": "#d9696d",
            "tag description": "",
            "documents": ["0000001.pdf", "0000003.pdf", "9999999.pdf"],
        },
    ]

    dry = run_import(data, db, TENANT, apply=False)
    assert dry["dry_run"] is True
    assert dry["planned_links"] == 3  # 2 for allianz + 1 for PKV (failed/missing excluded)
    assert dry["missing_links"] == 1 and dry["missing_filenames"] == ["9999999.pdf"]
    assert dry["inactive_only_links"] == 1
    with db.connection() as conn:
        r0 = conn.execute("SELECT count(*) AS n FROM tags WHERE tenant_id=%s", (TENANT,)).fetchone()
        assert r0 is not None
        n_tags = r0[0]
    assert n_tags == 0

    applied = run_import(data, db, TENANT, apply=True)
    assert applied["created_tags"] == 2 and applied["reused_tags"] == 0
    assert (
        applied["unique_documents_matched"] == 2
    )  # only 0000001.pdf and 0000002.pdf active-linked

    with db.connection() as conn:
        r1 = conn.execute(
            "SELECT count(*) AS n FROM document_tags dt JOIN tags t ON t.id = dt.tag_id "
            "WHERE dt.tenant_id=%s AND t.tenant_id=%s",
            (TENANT, TENANT),
        ).fetchone()
        assert r1 is not None
        links_n = r1[0]
    assert links_n == 3

    rerun = run_import(data, db, TENANT, apply=True)
    assert rerun["created_tags"] == 0 and rerun["reused_tags"] == 2
    with db.connection() as conn:
        r2 = conn.execute(
            "SELECT count(*) AS n FROM document_tags dt JOIN tags t ON t.id = dt.tag_id "
            "WHERE dt.tenant_id=%s AND t.tenant_id=%s",
            (TENANT, TENANT),
        ).fetchone()
        r3 = conn.execute(
            "SELECT count(*) AS n FROM document_activity WHERE tenant_id=%s",
            (TENANT,),
        ).fetchone()
        assert r2 is not None and r3 is not None
        links_after = r2[0]
        audit_n = r3[0]
    assert links_after == 3
    assert audit_n >= 4  # 2 TAG_CREATED + 2 DOCUMENT_TAGGED summaries (no extra creates on rerun)


def test_run_import_skips_ambiguous_filenames(db: Database) -> None:
    # Two active documents sharing original_filename -> ambiguous, must not link either.
    _doc(db, "imp-a1", "0000123.pdf")
    _doc(db, "imp-a2", "0000123.pdf")
    data = [
        {
            "tag name": "ambig",
            "tag color": "#000000",
            "tag description": "",
            "documents": ["0000123.pdf"],
        }
    ]
    res = run_import(data, db, TENANT, apply=True)
    assert res["ambiguous_links_skipped"] == 1
    assert res["unique_documents_matched"] == 0


def test_run_import_sha_map_fallback_matches_renamed_document(db: Database) -> None:
    _doc(db, "imp-renamed", "Human Invoice 2026.pdf")
    sha = "c" * 64
    with db.connection() as conn:
        conn.execute("UPDATE documents SET sha256=%s WHERE id=%s", (sha, "imp-renamed"))
    data = [
        {
            "tag name": "rechnung",
            "tag color": "#564fd3",
            "tag description": "",
            "documents": ["0000777.pdf"],
        }
    ]
    res = run_import(data, db, TENANT, apply=True, sha_map={"0000777.pdf": sha})
    assert res["sha_fallback_links"] == 1 and res["missing_links"] == 0
    with db.connection() as conn:
        rn = conn.execute(
            "SELECT count(*) AS n FROM document_tags WHERE tenant_id=%s AND document_id=%s",
            (TENANT, "imp-renamed"),
        ).fetchone()
        assert rn is not None
        n = rn[0]
    assert n == 1
