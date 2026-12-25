from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import pytest
from doktok_contracts.ports import DocumentRepository, EntityRepository
from doktok_contracts.schemas import Document, DocumentStatus, RagAnswer
from doktok_core.aggregation.enumeration import run_tool_type_enumeration
from doktok_core.documents.inmemory import InMemoryDocumentRepository
from doktok_core.entities.inmemory import InMemoryEntityRepository
from doktok_core.tools.library import CountArgs, CountDocumentsTool


def _repo() -> InMemoryDocumentRepository:
    r = InMemoryDocumentRepository()
    for i, t in enumerate(
        [
            "Deutscher Reisepass von Daniel Hanga",
            "Deutscher Reisepass von Viviana Cotirlea",
            "Abholschein für einen Reisepass",
        ]
    ):
        r.add(
            Document(
                id=f"d{i}",
                tenant_id="t1",
                sha256=f"{i + 10}" * 32,
                original_filename=f"f{i}.pdf",
                title=t,
                status=DocumentStatus.ACTIVE,
                created_at=datetime.now(UTC),
            )
        )
    return r


def test_count_documents_tool_uses_exact_doc_type_enumerator() -> None:
    repo = _repo()
    ents = InMemoryEntityRepository()

    def enumerator(tid: str, dt: str, ent: str | None) -> RagAnswer | None:
        return run_tool_type_enumeration(tid, dt, ent, documents=repo, entities=ents)

    tool = CountDocumentsTool(
        cast(DocumentRepository, repo), cast(EntityRepository, ents), enumerator=enumerator
    )
    res = tool.run("t1", CountArgs(entity=None, doc_type="passport"))
    assert res.ok and "2" in res.summary and "Abholschein" not in res.summary
    assert len(res.citations) >= 1


def test_chat_router_try_count_uses_new_llm_enumeration(monkeypatch: pytest.MonkeyPatch) -> None:
    from doktok_api.routers import chat as chat_mod

    monkeypatch.setattr(
        chat_mod,
        "_try_llm_enumeration",
        lambda q, r, t: RagAnswer(
            answer="Exact SQL enumeration answer", citations=[], grounded=True
        ),
    )
    ans = chat_mod._try_count("how many passport are registered?", cast(Any, None), "t1")
    assert ans is not None and ans.answer == "Exact SQL enumeration answer"
