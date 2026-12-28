"""Office-document -> PDF normalization via a local Gotenberg container (M8.x #313).

Gotenberg (https://gotenberg.dev, MIT, Docker-published) wraps headless LibreOffice. It runs locally
in the compose stack, so document content never leaves the host. The converted PDF then flows
through the existing canonical PDF path (extract / render / OCR / preview).

Link/egress hardening (#1134): outbound link fetching is blocked server-side in compose via
Gotenberg `command` flags (`--libreoffice-deny-list=.*`, `--libreoffice-deny-private-ips=true`,
`--libreoffice-deny-public-ips=true`, plus a worker-only internal network). Here we ALSO pass
explicit LibreOffice export options so linked/relative targets are never exported or converted
into live filesystem/web link targets in the resulting PDF.
"""

from __future__ import annotations

from pathlib import Path

import httpx

# Gotenberg LibreOffice form fields (verified against Gotenberg 8.40 routes.go).
SAFE_LIBREOFFICE_OPTIONS: dict[str, str] = {
    "exportLinksRelativeFsys": "false",
    "convertOooTargetToPdfTarget": "false",
    "updateIndexes": "false",
}


class GotenbergNormalizer:
    """``DocumentNormalizer`` converting office formats to PDF via Gotenberg's LibreOffice route."""

    def __init__(self, base_url: str, *, timeout: float = 180.0) -> None:
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout

    def to_pdf(self, path: str, mime: str) -> bytes:
        source = Path(path)
        with source.open("rb") as handle:
            response = httpx.post(
                f"{self._base_url}/forms/libreoffice/convert",
                files={"files": (source.name, handle, mime)},
                data=dict(SAFE_LIBREOFFICE_OPTIONS),
                timeout=self._timeout,
            )
        response.raise_for_status()
        return response.content
