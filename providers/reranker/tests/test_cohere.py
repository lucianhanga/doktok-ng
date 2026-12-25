from __future__ import annotations

from typing import Any

import httpx
import pytest
from doktok_contracts.schemas import SearchHit
from doktok_provider_reranker import CohereReranker


def _hit(cid: str) -> SearchHit:
    return SearchHit(
        document_id="d1", chunk_id=cid, snippet=f"snip {cid}", text=f"body {cid}", score=0.01
    )


def test_cohere_reranker_maps_scores(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class Resp:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, Any]:
            return {
                "results": [
                    {"index": 1, "relevance_score": 0.91},
                    {"index": 0, "relevance_score": 0.42},
                ]
            }

    def fake_post(url: str, *, json: Any = None, headers: Any = None, timeout: Any = None) -> Resp:
        captured.update(url=url, body=json, headers=headers, timeout=timeout)
        return Resp()

    monkeypatch.setattr("httpx.post", fake_post)
    r = CohereReranker("rerank-v3.5", "secret-key", timeout=15.0)
    out = r.rerank("q", [_hit("a"), _hit("b"), _hit("c")], top_k=2)
    assert [h.chunk_id for h in out] == ["b", "a"]
    assert out[0].rerank_score == 0.91 and out[1].rerank_score == 0.42
    assert captured["url"] == "https://api.cohere.com/v2/rerank"
    assert captured["body"]["top_n"] == 2 and captured["body"]["model"] == "rerank-v3.5"
    assert captured["headers"]["Authorization"] == "Bearer secret-key"


def test_cohere_reranker_falls_back_on_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(url: str, **kwargs: Any) -> None:
        raise httpx.ConnectTimeout("timeout")

    monkeypatch.setattr("httpx.post", boom)
    hits = [_hit("a"), _hit("b")]
    out = CohereReranker("rerank-v3.5", "k").rerank("q", hits, top_k=2)
    assert [h.chunk_id for h in out] == ["a", "b"]
    assert all(h.rerank_score is None for h in out)
