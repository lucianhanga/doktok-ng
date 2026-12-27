"""Guards for the generated Chat architecture diagrams and self-contained HTML guide.

Pure stdlib tests so they run in every test environment without extra deps.
"""

from __future__ import annotations

import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
HTML_FILE = REPO_ROOT / "docs" / "architecture" / "chat-with-documents.html"
DIAGRAMS = [
    "chat-architecture-overview.svg",
    "chat-pipelines-comparison.svg",
    "chat-retrieval-and-memory.svg",
    "chat-streaming-sequence.svg",
    "chat-simple-autocascade.svg",
]


def test_chat_docs_are_up_to_date() -> None:
    proc = subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / "build_chat_docs.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_svgs_are_valid_xml_and_have_viewbox() -> None:
    for name in DIAGRAMS:
        p = REPO_ROOT / "docs" / "architecture" / "diagrams" / name
        root = ET.fromstring(p.read_text(encoding="utf-8"))
        assert root.tag.endswith("svg")
        vb = root.attrib.get("viewBox", "").split()
        assert len(vb) == 4 and float(vb[2]) >= 1000


def test_html_is_fully_self_contained_and_offline() -> None:
    html = HTML_FILE.read_text(encoding="utf-8")
    for forbidden in (
        "<script src=",
        'src="http://',
        "src='http://",
        'href="http://',
        "href='http://",
        "@import",
        "url(http",
        "fetch(",
        "XMLHttpRequest",
        "new WebSocket(",
    ):
        assert forbidden not in html, f"External/network dependency found: {forbidden}"

    # Inline SVG diagrams embedded directly in the document.
    assert html.count("<svg ") >= 4
    for required_id in (
        'id="flow-svg-box"',
        'id="stage-detail"',
        'id="term-body"',
        'id="sim-memory-table"',
        'id="scenario-result"',
        'id="sse-table"',
        'id="tools-table"',
        'id="env-table"',
    ):
        assert required_id in html
