"""Text-contract tests for the shipped Caddy edge config (#616, security audit F-04).

The Caddyfile is not executable in unit tests, so we assert the security-relevant properties of
its content directly. Regression being pinned: an unconditional ``header_up Authorization``
silently DISCARDED a logged-in user's JWT and replaced it with the static tenant token, nullifying
per-user RBAC (and now the ADR-0025 platform flag) through the only documented prod path. The
injection must fire only when the client sent no Authorization header of its own.
"""

from __future__ import annotations

from pathlib import Path

CADDYFILE = Path(__file__).resolve().parents[2] / "ui" / "Caddyfile"


def _lines() -> list[str]:
    return CADDYFILE.read_text(encoding="utf-8").splitlines()


def test_token_injection_is_conditional_on_missing_client_authorization() -> None:
    lines = _lines()
    # A named matcher selects requests WITHOUT an Authorization header...
    assert any("not header Authorization" in line for line in lines), (
        "no matcher for missing client Authorization"
    )
    # ...and the static token is injected ONLY via upstream reverse_proxy header_up, never a
    # response-header `header` directive (#1130 — `header @inject >Authorization` leaked the token
    # into HTTP responses instead of injecting upstream).
    text = CADDYFILE.read_text(encoding="utf-8")
    assert 'header_up Authorization "Bearer {env.DOKTOK_API_TOKEN}"' in text
    assert "header_up Authorization" in text
    assert "header @inject >Authorization" not in text
    for line in lines:
        st = line.strip()
        assert not st.startswith("header ") or "Authorization" not in st, (
            f"response-header Authorization manipulation forbidden: {st}"
        )
    assert "handle @inject" in text and "reverse_proxy" in text


def test_token_injection_is_gated_on_a_configured_token() -> None:
    # E-01 (audit v2): with DOKTOK_API_TOKEN empty the edge injects NO Authorization header, so
    # anonymous requests reach the API unauthenticated instead of running as the platform owner.
    text = CADDYFILE.read_text(encoding="utf-8")
    assert "expression `{env.DOKTOK_API_TOKEN} != ''`" in text


def test_no_unconditional_authorization_overwrite_remains() -> None:
    for line in _lines():
        stripped = line.strip()
        assert not stripped.startswith("request_header Authorization"), (
            f"unconditional request overwrite outside reverse_proxy block: {stripped}"
        )


def test_spa_fallback_and_tls_options_are_kept() -> None:
    text = CADDYFILE.read_text(encoding="utf-8")
    # The SPA client-side routing fallback still works...
    assert "try_files {path} /index.html" in text
    # HTTP and HTTPS share one handler snippet so token-injection policy is never forked (#1111).
    assert "(doktok_edge)" in text and text.count("import doktok_edge") == 2
    # Explicit LAN self-signed HTTPS on :443 using mounted certs (no ACME dependency on LAN IPs).
    assert "https://:443" in text
    assert "tls {$DOKTOK_TLS_CERT_FILE:/etc/caddy/certs/server.crt}" in text
    assert "{$DOKTOK_TLS_KEY_FILE:/etc/caddy/certs/server.key}" in text
    # Only the PUBLIC root CA is downloadable, never the private keys under /etc/caddy/certs.
    assert "handle /doktok-root-ca.crt" in text
    assert "rewrite /rootCA.crt" in text
    assert "root * /srv" in text


def test_compose_mounts_tls_cert_dir_read_only() -> None:
    compose = (Path(__file__).resolve().parents[3] / "docker-compose.prod.yml").read_text(
        encoding="utf-8"
    )
    assert ":/etc/caddy/certs:ro" in compose


def test_service_worker_and_manifest_revalidate_and_spa_headers_apply() -> None:
    text = CADDYFILE.read_text(encoding="utf-8")
    # /sw.js and /manifest.webmanifest are not under /assets/*, so try_files serves them directly
    # with no-cache (not immutable) and never falls back to index.html because files exist.
    assert "@immutableAssets path /assets/*" in text
    assert "@revalidateHtml not path /assets/*" in text
    assert 'header @revalidateHtml Cache-Control "no-cache"' in text
