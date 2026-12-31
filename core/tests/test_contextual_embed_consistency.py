"""Consistency tests: inline chunk_embed v2 ledger and eval contextual v3."""

from __future__ import annotations

import importlib.util
import os
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from doktok_contracts.media import ExtractedMetadata
from doktok_contracts.schemas import AiPurposeSettings, AiSettings, FeatureStatus, JobStatus
from doktok_core.config import Settings
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.features.inmemory import InMemoryFeatureRepository
from doktok_core.features.processors import ChunkEmbedFeature, DocMetadataFeature
from doktok_core.features.reconciler import FeatureReconciler
from doktok_core.indexing.chunker import FixedWindowChunker
from doktok_core.indexing.inmemory import InMemoryChunkRepository
from doktok_core.ingestion.inmemory import InMemoryIngestionJobRepository
from doktok_core.ingestion.layout import FilesystemLayout
from doktok_core.ingestion.pipeline import IngestionServices, process_file
from doktok_core.security.policy import DefaultSecurityPolicy
from doktok_modalities_files import DirectTextExtractor, PyMuPdfTextExtractor
from doktok_storage_filesystem import LocalFileStorage, QuarantineService, Sha256HashService

TENANT = "t-context"
ROOT = Path(__file__).resolve().parents[2]


def _load_rag_eval() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "_rag_eval_under_test", ROOT / "scripts" / "_rag_eval.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FixedMimeDetector:
    def detect(self, path: str) -> str:  # noqa: ARG002
        return "text/plain"


class _RecordingEmbedder:
    model = "fake-embed"

    def __init__(self) -> None:
        self.inputs: list[str] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.inputs.extend(texts)
        return [[0.1, 0.2, 0.3] for _ in texts]


class _FailingEmbedder:
    model = "fake-embed"

    def embed(self, texts: list[str]) -> list[list[float]]:  # noqa: ARG002
        raise RuntimeError("embed boom")


class _StaticMetadataExtractor:
    def extract(self, text: str) -> ExtractedMetadata:  # noqa: ARG002
        return ExtractedMetadata(
            title="Fuehrerschein von Mira Beispiel",
            document_date="2025-05-12",
            location=None,
            summary="Fuehrerschein fuer Mira Beispiel, ausgestellt in Muenchen.",
        )


def _ingest_inline(
    tmp_path: Path,
    *,
    embedder: _RecordingEmbedder,
    feature_repo: InMemoryFeatureRepository,
    chunk_repo: InMemoryChunkRepository,
) -> tuple[IngestionServices, str]:
    layout = FilesystemLayout(tmp_path, TENANT)
    layout.ensure()
    chunker = FixedWindowChunker(max_chars=1200, overlap=200)
    services = IngestionServices(
        tenant_id=TENANT,
        job_repo=InMemoryIngestionJobRepository(),
        document_repo=InMemoryDocumentRepository(),
        file_storage=LocalFileStorage(),
        hash_service=Sha256HashService(),
        mime_detector=_FixedMimeDetector(),
        security_policy=DefaultSecurityPolicy(max_file_mb=10),
        quarantine_service=QuarantineService(layout),
        text_extractor=DirectTextExtractor(),
        pdf_extractor=PyMuPdfTextExtractor(),
        layout=layout,
        chunker=chunker,
        embedding_provider=embedder,
        chunk_repo=chunk_repo,
        feature_repo=feature_repo,
    )
    body = "Kartennummer 7 und OCR Textblock fuer die Pruefung. " * 120
    source = layout.ingest / "card.txt"
    source.write_text(body, encoding="utf-8")
    job = process_file(services, str(source))
    assert job.status is JobStatus.ACTIVE and job.document_id is not None
    feature_repo.active[TENANT] = [job.document_id]
    return services, job.document_id


def test_non_staged_inline_records_chunk_embed_v2_then_reconciler_records_contextual_v3(
    tmp_path: Path,
) -> None:
    embedder = _RecordingEmbedder()
    feature_repo = InMemoryFeatureRepository()
    chunk_repo = InMemoryChunkRepository()
    services, doc_id = _ingest_inline(
        tmp_path, embedder=embedder, feature_repo=feature_repo, chunk_repo=chunk_repo
    )

    assert ChunkEmbedFeature.version == 3
    assert embedder.inputs and all(not text.startswith("Title:") for text in embedder.inputs)
    rows = {r.feature: r for r in feature_repo.list_for_document(TENANT, doc_id)}
    assert rows["chunk_embed"].status is FeatureStatus.DONE
    assert rows["chunk_embed"].feature_version == 2
    assert rows["extract"].feature_version == 1
    assert "doc_metadata" not in rows

    assert services.chunker is not None and services.embedding_provider is not None
    embedder.inputs.clear()
    meta_proc = DocMetadataFeature(
        services.document_repo, services.file_storage, lambda _t: _StaticMetadataExtractor()
    )
    chunk_proc = ChunkEmbedFeature(
        services.document_repo,
        services.file_storage,
        services.chunker,
        services.embedding_provider,
        chunk_repo,
    )
    reconciler = FeatureReconciler(
        feature_repo,
        [meta_proc, chunk_proc],
        [TENANT],
        clock=lambda: datetime.now(UTC),
        document_repo=services.document_repo,
    )
    for _ in range(3):
        reconciler.reconcile()

    rows = {r.feature: r for r in feature_repo.list_for_document(TENANT, doc_id)}
    assert rows["doc_metadata"].status is FeatureStatus.DONE
    assert rows["doc_metadata"].feature_version == DocMetadataFeature.version
    assert rows["chunk_embed"].status is FeatureStatus.DONE
    assert rows["chunk_embed"].feature_version == 3
    assert embedder.inputs and all(text.startswith("Title: ") for text in embedder.inputs)
    assert embedder.inputs[0].startswith("Title: Fuehrerschein von Mira Beispiel\nSummary: ")
    stored_texts = [c.text for c in chunk_repo.chunks if c.document_id == doc_id]
    assert stored_texts and all(not text.startswith("Title:") for text in stored_texts)


def test_rag_eval_contextual_helper_embeds_with_metadata_and_records_v3(tmp_path: Path) -> None:
    rag_eval = _load_rag_eval()
    embedder = _RecordingEmbedder()
    feature_repo = InMemoryFeatureRepository()
    chunk_repo = InMemoryChunkRepository()
    services, doc_id = _ingest_inline(
        tmp_path, embedder=embedder, feature_repo=feature_repo, chunk_repo=chunk_repo
    )
    assert services.chunker is not None

    embedder.inputs.clear()
    rag_eval._embed_contextual_documents(
        TENANT,
        [doc_id],
        document_repo=services.document_repo,
        file_storage=services.file_storage,
        chunker=services.chunker,
        embedding_provider=embedder,
        chunk_repo=chunk_repo,
        metadata_extractor=_StaticMetadataExtractor(),
        feature_repo=feature_repo,
        batch_size=2,
    )

    doc = services.document_repo.get(TENANT, doc_id)
    assert doc is not None and doc.title == "Fuehrerschein von Mira Beispiel"
    assert doc.summary == "Fuehrerschein fuer Mira Beispiel, ausgestellt in Muenchen."
    assert embedder.inputs and all(
        "Title: " in text and "Summary: " in text for text in embedder.inputs
    )
    stored_texts = [c.text for c in chunk_repo.chunks if c.document_id == doc_id]
    assert stored_texts and all(not text.startswith("Title:") for text in stored_texts)

    rows = {r.feature: r for r in feature_repo.list_for_document(TENANT, doc_id)}
    assert rows["chunk_embed"].status is FeatureStatus.DONE
    assert rows["chunk_embed"].feature_version == 3
    assert rows["doc_metadata"].status is FeatureStatus.DONE
    assert rows["doc_metadata"].feature_version == DocMetadataFeature.version
    assert feature_repo.ensure_for_active(TENANT, [("chunk_embed", ChunkEmbedFeature.version)]) == 0


def test_rag_eval_contextual_helper_does_not_stamp_v3_when_embedding_fails(tmp_path: Path) -> None:
    rag_eval = _load_rag_eval()
    feature_repo = InMemoryFeatureRepository()
    chunk_repo = InMemoryChunkRepository()
    services, doc_id = _ingest_inline(
        tmp_path,
        embedder=_RecordingEmbedder(),
        feature_repo=feature_repo,
        chunk_repo=chunk_repo,
    )
    assert services.chunker is not None

    with pytest.raises(RuntimeError, match="embed boom"):
        rag_eval._embed_contextual_documents(
            TENANT,
            [doc_id],
            document_repo=services.document_repo,
            file_storage=services.file_storage,
            chunker=services.chunker,
            embedding_provider=_FailingEmbedder(),
            chunk_repo=chunk_repo,
            metadata_extractor=_StaticMetadataExtractor(),
            feature_repo=feature_repo,
        )

    rows = {r.feature: r for r in feature_repo.list_for_document(TENANT, doc_id)}
    assert rows["chunk_embed"].feature_version == 2
    feature_repo.ensure_for_active(TENANT, [("chunk_embed", ChunkEmbedFeature.version)])
    rows = {r.feature: r for r in feature_repo.list_for_document(TENANT, doc_id)}
    assert rows["chunk_embed"].status is FeatureStatus.PENDING


def test_rag_eval_metadata_extractor_builder_follows_pipeline_purpose(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rag_eval = _load_rag_eval()
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    calls: dict[str, Any] = {}

    class _FakeOllamaMeta:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            calls["ollama"] = (args, kwargs)

    class _FakeOpenAiMeta:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            calls["openai"] = (args, kwargs)

    monkeypatch.setattr(rag_eval, "OllamaMetadataExtractor", _FakeOllamaMeta)
    monkeypatch.setattr(rag_eval, "OpenAiMetadataExtractor", _FakeOpenAiMeta)

    ollama_ai = AiSettings(
        pipeline=AiPurposeSettings(
            provider="ollama",
            model="qwen-pipeline-test",
            num_ctx=12345,
            reasoning="off",
            ollama_base_url="http://pipeline-ollama:11434",
        )
    )
    rag_eval._build_metadata_extractor(settings, ollama_ai, "", True)
    args, kwargs = calls["ollama"]
    assert args[:3] == ("qwen-pipeline-test", "qwen-pipeline-test", "http://pipeline-ollama:11434")
    assert kwargs["num_ctx"] == 12345

    openai_ai = AiSettings(
        pipeline=AiPurposeSettings(provider="openai", model="gpt-pipeline-test", num_ctx=8192)
    )
    rag_eval._build_metadata_extractor(settings, openai_ai, "unit-test-fake-key", False)
    o_args, o_kwargs = calls["openai"]
    assert o_args[:2] == ("gpt-pipeline-test", "unit-test-fake-key")
    assert o_kwargs["base_url"] == settings.openai_base_url

    with pytest.raises(SystemExit):
        rag_eval._build_metadata_extractor(settings, openai_ai, "unit-test-fake-key", True)
