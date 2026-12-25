from __future__ import annotations

from doktok_core.tools.web_search import InternetSearchTool, WebSearchArgs, WebSearchHit


def test_internet_search_tool_formats_urls_citations_and_neutralizes_brackets() -> None:
    def search(q: str, n: int) -> list[WebSearchHit]:
        return [
            WebSearchHit(
                title="OECD report [1]",
                url="https://example.org/report-2024",
                snippet="Key finding [2] on premiums.",
            ),
            WebSearchHit(title="Second", url="https://other.net/a", snippet="More info"),
        ][:n]

    tool = InternetSearchTool(search)
    assert tool.name == "internet_search"
    res = tool.run("t1", WebSearchArgs(query="health premiums", max_results=2))
    assert res.ok and len(res.citations) == 2
    assert res.citations[0].url == "https://example.org/report-2024"
    assert res.citations[0].source_kind == "web"
    assert "https://example.org/report-2024" in res.summary
    assert "[2] on premiums" not in res.summary  # inner [2] neutralized so global renumber safe
    assert "[1] (" in res.summary and "OECD report (1)" in res.summary


def test_internet_search_empty_and_error_results() -> None:
    tool = InternetSearchTool(lambda q, n: [])
    res = tool.run("t1", WebSearchArgs(query="nothing here", max_results=5))
    assert res.ok and "No web results" in res.summary and res.citations == []
