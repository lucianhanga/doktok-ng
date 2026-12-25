"""Hosted multilingual cross-encoder reranker (Cohere v2 /rerank API) — pure httpx, no torch."""

from __future__ import annotations

import logging
from typing import Any

import httpx
from doktok_contracts.schemas import SearchHit

logger = logging.getLogger("doktok.rag.rerank")

_MAX_DOCS = 100
_MAX_DOC_CHARS = 1500


class CohereReranker:
    """Cross-encoder reranker calling Cohere's HTTP v2 ``/rerank`` endpoint.

    Sets ``rerank_score`` (calibrated relevance score in [0, 1]) on returned hits without
    mutating ``score`` (the retrieval RRF score). On any network/HTTP/parse failure it falls
    back to the input RRF order for the requested ``top_k``.
    """

    def __init__(
        self,
        model: str,
        api_key: str,
        *,
        base_url: str = "https://api.cohere.com/v2",
        timeout: float = 20.0,
    ) -> None:
        self._model = model
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout

    def rerank(self, query: str, hits: list[SearchHit], *, top_k: int) -> list[SearchHit]:
        if not hits or top_k <= 0:
            return []
        pool = hits[:_MAX_DOCS]
        payload: dict[str, Any] = {
            "model": self._model,
            "query": query,
            "documents": [(h.text or h.snippet)[:_MAX_DOC_CHARS] for h in pool],
            "top_n": min(top_k, len(pool)),
            "return_documents": False,
        }
        try:
            resp = httpx.post(
                f"{self._base_url}/rerank",
                json=payload,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                timeout=self._timeout,
            )
            resp.raise_for_status()
            results = resp.json().get("results", [])
        except (httpx.HTTPError, ValueError, AttributeError) as exc:
            logger.warning("Cohere rerank failed (%s); using RRF order", type(exc).__name__)
            return hits[:top_k]

        ordered: list[SearchHit] = []
        used: set[int] = set()
        for item in results if isinstance(results, list) else []:
            if not isinstance(item, dict):
                continue
            idx = item.get("index")
            if not isinstance(idx, int) or idx < 0 or idx >= len(pool) or idx in used:
                continue
            used.add(idx)
            score = item.get("relevance_score")
            rs = float(score) if isinstance(score, (int, float)) else None
            ordered.append(pool[idx].model_copy(update={"rerank_score": rs}))
            if len(ordered) >= top_k:
                break
        if len(ordered) < top_k:
            for i, h in enumerate(pool):
                if i not in used:
                    ordered.append(h)
                    if len(ordered) >= top_k:
                        break
        return ordered[:top_k]
