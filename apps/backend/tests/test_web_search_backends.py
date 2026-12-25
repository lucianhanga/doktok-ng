from __future__ import annotations

from typing import Any

import httpx
import pytest
from doktok_api.web_search import build_web_searcher
from doktok_core.config import Settings


def _settings(**kw: Any) -> Settings:
    return Settings(env="test", _env_file=None, **kw)  # type: ignore[call-arg]


def test_tavily_selected_with_key() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == "https://api.tavily.com/search"
        return httpx.Response(
            200,
            json={"results": [{"title": "T1", "url": "https://a.org/x", "content": "Body 1"}]},
        )

    s = _settings(tavily_api_key="tvly-123")
    fn = build_web_searcher(s, no_egress=False, transport=httpx.MockTransport(handler))
    assert fn is not None
    hits = fn("query", 5)
    assert len(hits) == 1 and hits[0].url == "https://a.org/x" and hits[0].title == "T1"


def test_brave_selected_with_key_and_token_header() -> None:
    seen_headers: dict[str, str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen_headers.update(dict(req.headers))
        return httpx.Response(
            200,
            json={
                "web": {
                    "results": [{"title": "B1", "url": "https://b.org/y", "description": "Desc"}]
                },
            },
        )

    s = _settings(brave_search_api_key="brv-xyz")
    fn = build_web_searcher(s, no_egress=False, transport=httpx.MockTransport(handler))
    assert fn is not None
    hits = fn("query", 5)
    assert len(hits) == 1 and hits[0].snippet == "Desc"
    assert seen_headers.get("x-subscription-token") == "brv-xyz"


_DDG_HTML = """
<html><body>
<div class="result">
  <a class="result__a"
     href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fa">Example <b>Title</b></a>
  <a class="result__snippet" href="#">Snippet <b>text</b> here</a>
</div>
<div class="result">
  <a class="result__a" href="https://direct.example.net/doc">Direct Link</a>
  <div class="result__snippet">Second snippet</div>
</div>
</body></html>
"""


def test_duckduckgo_keyless_fallback_parses_and_decodes_urls() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert "api_key" not in str(req.url) and "uddg" not in str(req.url.query)
        return httpx.Response(200, text=_DDG_HTML)

    fn = build_web_searcher(_settings(), no_egress=False, transport=httpx.MockTransport(handler))
    assert fn is not None
    hits = fn("test query", 5)
    assert len(hits) == 2
    assert hits[0].url == "https://example.org/a"
    assert hits[0].title == "Example Title"
    assert "Snippet text here" in hits[0].snippet
    assert hits[1].url == "https://direct.example.net/doc"


def test_no_egress_and_off_disable_web_search() -> None:
    assert build_web_searcher(_settings(), no_egress=True) is None
    assert build_web_searcher(_settings(web_search_provider="off"), no_egress=False) is None


@pytest.mark.parametrize("bad_url", ["javascript:alert(1)", "ftp://x.org/a"])
def test_non_http_urls_filtered(bad_url: str) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"results": [{"title": "bad", "url": bad_url, "content": "x"}]}
        )

    fn = build_web_searcher(
        _settings(tavily_api_key="k"), no_egress=False, transport=httpx.MockTransport(handler)
    )
    assert fn is not None and fn("q", 3) == []
