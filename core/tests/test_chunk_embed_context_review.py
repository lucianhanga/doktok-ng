"""Contextual chunk embeddings (#1240) and doc_metadata birthdate-vs-issue-date prompt rules."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from doktok_contracts.schemas import Document, DocumentStatus
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.features.catalog import FEATURE_CATALOG
from doktok_core.features.processors import ChunkEmbedFeature, DocMetadataFeature
from doktok_core.indexing.chunker import FixedWindowChunker
from doktok_core.indexing.inmemory import InMemoryChunkRepository
from doktok_provider_ollama.metadata import _SYSTEM as OLLAMA_METADATA_SYSTEM
from doktok_provider_openai.metadata import _SYSTEM as OPENAI_METADATA_SYSTEM


class _RecordingEmbedder:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.batch_sizes: list[int] = []

    def embed(self, texts: list[str]) -> list[list[float]]:
        self.batch_sizes.append(len(texts))
        self.texts.extend(texts)
        return [[float(len(t))] for t in texts]


class _MemoryFiles:
    def __init__(self, pages: list[str]) -> None:
        self._data = json.dumps({"pages": [{"text": p} for p in pages]}).encode()

    def read_bytes(self, path: str) -> bytes:
        return self._data


def _run_feature(
    doc: Document, pages: list[str], *, batch_size: int = 8
) -> tuple[_RecordingEmbedder, InMemoryChunkRepository]:
    docs = InMemoryDocumentRepository()
    docs.add(doc)
    embedder = _RecordingEmbedder()
    chunks = InMemoryChunkRepository()
    feature = ChunkEmbedFeature(
        docs,
        _MemoryFiles(pages),  # type: ignore[arg-type]
        FixedWindowChunker(),
        embedder,
        chunks,
        batch_size=batch_size,
    )
    feature.process(doc.tenant_id, doc.id)
    return embedder, chunks


def _doc(title: str | None, summary: str | None) -> Document:
    return Document(
        id="doc-ctx-1",
        tenant_id="t-ctx",
        sha256="c" * 64,
        original_filename="scan.jpg",
        title=title,
        summary=summary,
        status=DocumentStatus.ACTIVE,
        storage_path="/docs.active/doc-ctx-1",
        created_at=datetime.now(UTC),
    )


def test_chunk_embed_version_bumped_and_catalog_consistent() -> None:
    assert ChunkEmbedFeature.version == 3
    spec = next(s for s in FEATURE_CATALOG if s.name == ChunkEmbedFeature.name)
    assert spec.version == ChunkEmbedFeature.version
    # Metadata feature must NOT be bumped (would trigger full-corpus LLM re-enrichment).
    assert DocMetadataFeature.version == 2


def test_embed_input_carries_title_and_summary_while_stored_text_unchanged() -> None:
    title = "Deutscher Führerschein von Testperson Beispiel"
    summary = "Ausweisdokument für Testperson Beispiel, ausgestellt in Berlin."
    body = "FUHRERSCHEIN BUNDESREPUBLIK DEUTSCHLAND 1.Beispiel 2.Testperson"
    embedder, repo = _run_feature(_doc(title, summary), [body])

    expected_prefix = f"Title: {title}\nSummary: {summary}\n\n"
    assert embedder.texts == [expected_prefix + body]
    assert [c.text for c in repo.chunks] == [body]
    assert all(t.startswith(expected_prefix) for t in embedder.texts)


def test_embed_input_omits_missing_parts_and_avoids_duplicates() -> None:
    embedder_t, repo_t = _run_feature(_doc("Nur Titel", None), ["Inhalt eins"])
    assert embedder_t.texts == ["Title: Nur Titel\n\nInhalt eins"]
    assert [c.text for c in repo_t.chunks] == ["Inhalt eins"]

    embedder_s, _ = _run_feature(_doc(None, "Nur Zusammenfassung"), ["Inhalt zwei"])
    assert embedder_s.texts == ["Summary: Nur Zusammenfassung\n\nInhalt zwei"]

    # Chunk already starting with the title must not get the title prefix twice.
    embedder_dup, repo_dup = _run_feature(_doc("Nur Titel", None), ["Nur Titel\n\nSteht schon da"])
    assert embedder_dup.texts == ["Nur Titel\n\nSteht schon da"]
    assert [c.text for c in repo_dup.chunks] == ["Nur Titel\n\nSteht schon da"]

    # Chunk already containing the summary must not duplicate the summary line.
    summary = "Bereits enthaltene Kurzfassung."
    body = f"Einleitung. {summary} Weiterer Fließtext."
    embedder_sdup, _ = _run_feature(_doc(None, summary), [body])
    assert embedder_sdup.texts == [body]

    # Neither title nor summary: raw chunk text embedded unchanged.
    embedder_none, _ = _run_feature(_doc(None, None), ["Nackter Chunktext"])
    assert embedder_none.texts == ["Nackter Chunktext"]


def test_contextual_embed_respects_batch_size() -> None:
    pages = [f"Seite {i} " + ("wort " * 300) for i in range(3)]
    embedder, _ = _run_feature(_doc("Titel", "Fassung"), pages, batch_size=2)
    assert all(size <= 2 for size in embedder.batch_sizes)
    assert len(embedder.batch_sizes) > 1
    assert all(t.startswith("Title: Titel\nSummary: Fassung\n\n") for t in embedder.texts)


def test_metadata_prompt_excludes_birthdate_and_requires_issue_date() -> None:
    for prompt in (OLLAMA_METADATA_SYSTEM, OPENAI_METADATA_SYSTEM):
        lowered = prompt.lower()
        assert "birthdate" in lowered or "date of birth" in lowered
        assert "never" in lowered
        assert "issue" in lowered
        assert "ausstellungsdatum" in lowered or "4a" in lowered
        assert "geburtstag" in lowered or "geboren am" in lowered
