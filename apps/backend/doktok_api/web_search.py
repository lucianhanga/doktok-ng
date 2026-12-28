"""HTTP backends for Agentic internet search (#966).

Selection (`web_search_provider`):
- 'auto' (default): Tavily if DOKTOK_TAVILY_API_KEY set, else Brave if DOKTOK_BRAVE_SEARCH_API_KEY
  set, else keyless DuckDuckGo HTML endpoint.
- 'tavily' | 'brave' | 'duckduckgo' | 'off': explicit backend or disabled.

Never active when tenant effective no-egress is on. Search errors never echo API keys or URLs
containing credentials back to tool callers (the tool layer reports exception class only).
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from html.parser import HTMLParser
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from doktok_core.config import Settings
from doktok_core.tools.web_search import WebSearchHit

logger = logging.getLogger("doktok.api.web_search")

_DDG_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


class _DDGParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.items: list[dict[str, str]] = []
        self._in_title = False
        self._in_snip = False
        self._title_buf: list[str] = []
        self._snip_buf: list[str] = []
        self._cur_href = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        d = dict(attrs)
        cls = d.get("class") or ""
        if tag == "a" and "result__a" in cls:
            self._in_title = True
            self._title_buf = []
            self._cur_href = d.get("href") or ""
        elif (
            tag in ("a", "div")
            and "result__snippet" in cls
            and self.items
            and not self.items[-1]["snippet"]
        ):
            self._in_snip = True
            self._snip_buf = []

    def handle_endtag(self, tag: str) -> None:
        if self._in_title and tag == "a":
            title = " ".join("".join(self._title_buf).split())
            if title and self._cur_href:
                self.items.append({"title": title, "href": self._cur_href, "snippet": ""})
            self._in_title = False
            self._title_buf = []
        elif self._in_snip and tag in ("a", "div"):
            snip = " ".join("".join(self._snip_buf).split())
            if self.items and snip:
                self.items[-1]["snippet"] = snip
            self._in_snip = False
            self._snip_buf = []

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_buf.append(data)
        if self._in_snip:
            self._snip_buf.append(data)


def _ddg_real_url(href: str) -> str | None:
    h = href.strip()
    if h.startswith("//"):
        h = "https:" + h
    parsed = urlparse(h)
    uddg = parse_qs(parsed.query).get("uddg", [None])[0]
    direct_ok = parsed.scheme in ("http", "https") and "duckduckgo." not in (parsed.netloc or "")
    candidate = uddg or (h if direct_ok else None)
    if candidate and candidate.startswith(("http://", "https://")):
        return candidate
    return None


def _parse_ddg_html(html_text: str, limit: int) -> list[WebSearchHit]:
    parser = _DDGParser()
    parser.feed(html_text)
    out: list[WebSearchHit] = []
    seen: set[str] = set()
    for item in parser.items:
        url = _ddg_real_url(item["href"])
        if not url or url in seen:
            continue
        seen.add(url)
        out.append(WebSearchHit(title=item["title"], url=url, snippet=item["snippet"]))
        if len(out) >= limit:
            break
    return out


_MAX_RESPONSE_BYTES = 2 * 1024 * 1024


def _fetch_bounded(client: httpx.Client, method: str, url: str, **kwargs: Any) -> tuple[bytes, str]:
    """Fetch without redirects, raising on non-2xx and aborting bodies over 2 MiB."""
    with client.stream(method, url, **kwargs) as resp:
        resp.raise_for_status()
        content_length = resp.headers.get("content-length")
        if (
            content_length
            and content_length.isdigit()
            and int(content_length) > _MAX_RESPONSE_BYTES
        ):
            raise ValueError("web search response exceeds size limit")
        chunks: list[bytes] = []
        total = 0
        for chunk in resp.iter_bytes():
            total += len(chunk)
            if total > _MAX_RESPONSE_BYTES:
                raise ValueError("web search response exceeds size limit")
            chunks.append(chunk)
        return b"".join(chunks), resp.charset_encoding or "utf-8"


def build_web_searcher(
    settings: Settings,
    *,
    no_egress: bool,
    transport: Any = None,
) -> Callable[[str, int], list[WebSearchHit]] | None:
    """Build ``(query, limit) -> [WebSearchHit]`` or None when disabled / no-egress."""
    provider = (settings.web_search_provider or "auto").strip().lower()
    if no_egress or provider == "off":
        return None

    timeout = max(3.0, settings.web_search_timeout_seconds)

    def _search(query: str, limit: int) -> list[WebSearchHit]:
        q = query.strip()
        n = max(1, min(limit, max(1, settings.web_search_max_results), 10))
        if not q:
            return []
        if len(q) > 300:
            raise ValueError("web search query exceeds 300 characters")
        with httpx.Client(timeout=timeout, transport=transport, follow_redirects=False) as client:
            chosen = provider
            if chosen == "auto":
                chosen = (
                    "tavily"
                    if settings.tavily_api_key
                    else ("brave" if settings.brave_search_api_key else "duckduckgo")
                )
            if chosen == "tavily" and settings.tavily_api_key:
                body, _enc = _fetch_bounded(
                    client,
                    "POST",
                    "https://api.tavily.com/search",
                    json={"api_key": settings.tavily_api_key, "query": q, "max_results": n},
                )
                parsed = json.loads(body)
                rows = parsed.get("results", []) if isinstance(parsed, dict) else []
                return [
                    WebSearchHit(
                        title=str(r.get("title") or ""),
                        url=str(r.get("url") or ""),
                        snippet=str(r.get("content") or ""),
                    )
                    for r in rows[:n]
                    if str(r.get("url") or "").startswith(("http://", "https://"))
                ]
            if chosen == "brave" and settings.brave_search_api_key:
                body, _enc = _fetch_bounded(
                    client,
                    "GET",
                    "https://api.search.brave.com/res/v1/web/search",
                    params={"q": q, "count": n},
                    headers={
                        "Accept": "application/json",
                        "X-Subscription-Token": settings.brave_search_api_key,
                    },
                )
                parsed = json.loads(body)
                rows = (
                    (parsed.get("web") or {}).get("results", []) if isinstance(parsed, dict) else []
                )
                return [
                    WebSearchHit(
                        title=str(r.get("title") or ""),
                        url=str(r.get("url") or ""),
                        snippet=str(r.get("description") or ""),
                    )
                    for r in rows[:n]
                    if str(r.get("url") or "").startswith(("http://", "https://"))
                ]
            # Keyless fallback (also fallback when explicit tavily/brave key missing).
            body, encoding = _fetch_bounded(
                client,
                "GET",
                "https://html.duckduckgo.com/html/",
                params={"q": q},
                headers={"User-Agent": _DDG_UA},
            )
            return _parse_ddg_html(body.decode(encoding, errors="replace"), n)

    return _search
