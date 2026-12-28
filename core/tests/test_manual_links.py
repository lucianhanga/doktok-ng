"""Manual vehicle-to-person link helpers and InMemory KG behavior (#1156)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path

from doktok_contracts.errors import DuplicateActiveDocumentError
from doktok_contracts.schemas import Document, DocumentEntity, DocumentStatus, EntityType
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.entities.inmemory import InMemoryEntityRepository
from doktok_core.extraction.service import ExtractionResult
from doktok_core.ingestion.extract_stage import ExtractStage
from doktok_core.ingestion.layout import FilesystemLayout
from doktok_core.knowledge_graph.inmemory import InMemoryKnowledgeGraphRepository
from doktok_core.knowledge_graph.manual_links import (
    MANUAL_DOC_PREDICATES,
    normalize_plate_display,
    plate_alias_keys,
    plate_alias_variants,
)
from doktok_core.knowledge_graph.predicates import ALLOWED_PREDICATES, PREDICATE_TYPE_PAIRS
from doktok_core.knowledge_graph.resolve import KG_NODE_TYPES
from doktok_core.knowledge_graph.retrieval import DefaultGraphRetriever
from doktok_storage_filesystem import LocalFileStorage


def test_vehicle_entity_in_kg_node_types_and_manual_predicates_curated() -> None:
    assert "VEHICLE" in KG_NODE_TYPES
    assert MANUAL_DOC_PREDICATES == {"OWNS": "owns", "USES": "uses"}
    assert "OWNS" not in PREDICATE_TYPE_PAIRS and "OWNS" not in ALLOWED_PREDICATES
    assert "USES" not in PREDICATE_TYPE_PAIRS and "USES" not in ALLOWED_PREDICATES


def test_normalize_plate_display() -> None:
    assert normalize_plate_display("m-dh2008e") == "M DH 2008 E"
    assert normalize_plate_display("  M   DH2008E ") == "M DH 2008 E"
    assert normalize_plate_display("MDH2008E") == "MDH 2008 E"


def test_plate_alias_variants_cover_spacing_hyphen_and_no_e_forms() -> None:
    variants = plate_alias_variants("M DH 2008 E")
    for expected in (
        "M DH 2008 E",
        "M DH 2008E",
        "M DH2008 E",
        "M DH2008E",
        "MDH2008E",
        "M-DH2008E",
        "M-DH 2008 E",
        "M DH 2008",
        "MDH2008",
    ):
        assert expected in variants, (expected, variants)
    assert len(variants) == len(set(variants))
    keys = plate_alias_keys("M DH 2008 E")
    assert "m dh2008e" in keys and "mdh2008e" in keys


def test_inmemory_manual_link_lifecycle_and_survival() -> None:
    kg = InMemoryKnowledgeGraphRepository()
    link = kg.create_manual_doc_link(
        "t1",
        "d1",
        person_label="Lucian Hanga",
        plate="M-DH2008E",
        vehicle_label="BMW i4",
        predicate="owns",
    )
    assert link.predicate == "OWNS" and link.predicate_label == "owns"
    assert link.plate == "M DH 2008 E" and link.vehicle_label == "BMW i4 · M DH 2008 E"
    again = kg.create_manual_doc_link(
        "t1",
        "d1",
        person_label="Lucian Hanga",
        plate="M DH2008E",
        predicate="OWNS",
    )
    assert again.id == link.id
    assert len(kg.list_manual_doc_links("t1", "d1")) == 1
    assert kg.list_manual_doc_links("t2", "d1") == []

    rel = kg.relations_for_document("t1", "d1")
    assert {e.entity_type for e in rel.entities} == {"PERSON", "VEHICLE"}

    kg.replace_mentions_for_document("t1", "d1", [])
    kg.replace_edges_for_document("t1", "d1", [], [])
    assert len(kg.list_manual_doc_links("t1", "d1")) == 1

    retriever = DefaultGraphRetriever(kg)
    out = retriever.retrieve("t1", "Which car has plate MDH2008E?")
    assert any(t.predicate == "OWNS" for t in out.triples)

    assert kg.delete_manual_doc_link("t1", "d1", link.id) is True
    assert kg.delete_manual_doc_link("t1", "d1", link.id) is False
    assert kg.list_manual_doc_links("t1", "d1") == []
    assert kg.edge_count("t1") == 0


def test_inmemory_entity_repo_preserves_manual_rows() -> None:
    ents = InMemoryEntityRepository()
    auto = DocumentEntity(
        id=uuid.uuid4().hex,
        tenant_id="t1",
        document_id="d1",
        version_id="v1",
        entity_text="x",
        entity_type=EntityType.PERSON,
        normalized_value="x",
    )
    manual = DocumentEntity(
        id=uuid.uuid4().hex,
        tenant_id="t1",
        document_id="d1",
        version_id="v1",
        entity_text="M DH 2008 E",
        entity_type=EntityType.VEHICLE,
        normalized_value="m dh 2008 e",
        metadata={"origin": "manual", "manual_link_id": "l1"},
    )
    ents.add_entities([auto, manual])
    ents.delete_for_document("t1", "d1")
    assert [e.id for e in ents.entities] == [manual.id]
    ents.add_entities([auto])
    ents.delete_for_document_types("t1", "d1", ["VEHICLE", "PERSON"])
    assert [e.id for e in ents.entities] == [manual.id]


def test_extract_stage_inplace_duplicate_fails_without_deleting(tmp_path: Path) -> None:
    files_root = str(tmp_path / "files")
    layout = FilesystemLayout(files_root, "t1")
    layout.ensure()
    src = layout.in_process / "job1" / "source.pdf"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"%PDF-1.4 duplicate")

    now = datetime.now(UTC)
    other = Document(
        id="d3",
        tenant_id="t1",
        sha256="d" * 64,
        original_filename="d3.pdf",
        status=DocumentStatus.ACTIVE,
        created_at=now,
    )
    repo2 = InMemoryDocumentRepository()
    repo2.add(other)
    d2 = Document(
        id="d2",
        tenant_id="t1",
        sha256="c" * 64,
        original_filename="d.pdf",
        status=DocumentStatus.ACTIVE,
        created_at=now,
    )
    repo2.add(d2)
    assert repo2.prepare_reextract(
        "t1",
        "d2",
        sha256="d" * 64,
        detected_mime="application/pdf",
        staged_source=str(src),
        size_bytes=17,
    )

    def extractor(t: str, m: str, p: str) -> tuple[ExtractionResult, bytes | None]:
        return ExtractionResult(
            content_md="body", pages=["body"], extraction_method="pdf_text", page_count=1
        ), None

    ExtractStage(repo2, LocalFileStorage(), files_root, extractor).process("t1", "d2")
    doc = repo2.get("t1", "d2")
    assert doc is not None and doc.status is DocumentStatus.FAILED
    assert doc.metadata.get("error_code") == "duplicate_active_sha"


def test_inmemory_prepare_reextract_clears_errors_and_preserves_custom_metadata() -> None:
    assert issubclass(DuplicateActiveDocumentError, Exception)
    repo = InMemoryDocumentRepository()
    doc = Document(
        id="d1",
        tenant_id="t1",
        sha256="a" * 64,
        original_filename="d.pdf",
        title="Keep title",
        status=DocumentStatus.FAILED,
        metadata={"custom": 42, "error_code": "boom", "staged_source": "/old"},
        created_at=datetime.now(UTC),
    )
    repo.add(doc)
    assert repo.prepare_reextract(
        "t1", "d1", sha256="b" * 64, detected_mime=None, staged_source="/new", size_bytes=10
    )
    updated = repo.get("t1", "d1")
    assert updated is not None and updated.status is DocumentStatus.PROCESSING
    assert updated.title == "Keep title" and updated.metadata["custom"] == 42
    assert "error_code" not in updated.metadata and updated.metadata["staged_source"] == "/new"
