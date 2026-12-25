"""Internet search tool for Agentic chat (#963) — pure logic with injected search fetcher."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlparse

from doktok_contracts.schemas import Citation
from pydantic import BaseModel, Field

from doktok_core.tools.base import ToolResult


@dataclass(frozen=True)
class WebSearchHit:
    title: str
    url: str
    snippet: str


class WebSearchArgs(BaseModel):
    query: str = Field(description="The internet search query.")
    max_results: int = Field(default=5, ge=1, le=8, description="Maximum results to return.")


def _clean(text: str) -> str:
    return re.sub(r"\[(\d+)\]", r"(\1)", " ".join((text or "").split()))


class InternetSearchTool:
    name = "internet_search"
    description = (
        "Search the public internet for current facts, news, definitions or external data not in "
        "the user's documents. Results include URLs and domain names; cite them with their given "
        "bracket numbers like document sources."
    )
    args_model: type[BaseModel] = WebSearchArgs

    def __init__(self, search_fn: Callable[[str, int], list[WebSearchHit]]) -> None:
        self._search = search_fn

    def run(self, tenant_id: str, args: WebSearchArgs) -> ToolResult:
        del tenant_id  # search fetcher is tenant-bound at construction by composition
        try:
            hits = self._search(args.query.strip(), min(max(1, args.max_results), 8))
        except Exception as exc:  # noqa: BLE001 - report error class only (never URLs/keys)
            return ToolResult(
                tool=self.name,
                summary=f"Internet search failed ({type(exc).__name__}).",
                ok=False,
            )
        if not hits:
            return ToolResult(tool=self.name, summary=f"No web results found for '{args.query}'.")
        lines: list[str] = []
        citations: list[Citation] = []
        for i, h in enumerate(hits):
            url = h.url.strip()
            domain = urlparse(url).netloc or h.url
            title = _clean(h.title)
            snip = _clean(h.snippet)[:700]
            lines.append(f"[{i + 1}] ({domain}) {title} — {url}\n    {snip}")
            h_id = hashlib.sha1(url.encode("utf-8")).hexdigest()
            citations.append(
                Citation(
                    index=i + 1,
                    document_id=f"web:{h_id[:16]}",
                    chunk_id=f"web-{h_id[:12]}",
                    original_filename=domain,
                    title=title,
                    snippet=snip[:240],
                    source_kind="web",
                    url=url,
                )
            )
        return ToolResult(
            tool=self.name,
            summary="\n".join(lines),
            data={"count": len(citations), "urls": [c.url for c in citations]},
            citations=citations,
        )
