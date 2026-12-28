"""Egress gating of the AI test/probe endpoints (#622, security audit F-07).

test-openai opens TLS to api.openai.com; test-ollama/warmup-ollama probe a caller-supplied URL.
Under no-egress those connections violate the deployment's guarantee (and made these endpoints a
blind SSRF into the host's network). The gate: probes that would leave the host are refused with
422 while the effective no-egress posture is on; loopback probes keep working.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from doktok_api.main import create_app
from doktok_api.routers import settings as settings_mod
from doktok_contracts.ports import AppSettingsRepository, AuditLogRepository, TenantRegistry
from doktok_contracts.schemas import ApiToken, Tenant, User
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_core.security.auth import hash_token
from doktok_core.security.inmemory import InMemoryTenantRegistry
from doktok_core.settings.inmemory import InMemoryAppSettingsRepository
from fastapi.testclient import TestClient

_REAL_WARMUP = settings_mod._warmup_ollama

ADMIN = {"Authorization": "Bearer tok-admin"}  # tenant admin (NOT platform admin)
PLATFORM = {"Authorization": "Bearer tok-plat"}  # static host token (platform admin)


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """The probes must never touch the network in tests; the gating happens before them anyway."""
    monkeypatch.setattr(
        settings_mod, "_probe_ollama", lambda url: (True, "reachable - 1 model(s) installed", ["m"])
    )
    monkeypatch.setattr(settings_mod, "_warmup_ollama", lambda url, model: (True, "loaded"))
    monkeypatch.setattr(
        settings_mod,
        "_probe_openai",
        lambda key, base_url="https://api.openai.com/v1": (True, "valid"),
    )


def _make_client(tmp_path: Path, *, no_egress: bool, locked: bool = False) -> TestClient:
    mem = InMemoryTenantRegistry()
    mem.create_tenant(Tenant(id="t", name="T"))
    mem.create_user(User(id="u", tenant_id="t", email="a@t.example", role="admin"))
    mem.create_api_token(
        ApiToken(id="tok-admin", tenant_id="t", user_id="u", token_sha256=hash_token("tok-admin"))
    )
    registry = build_registry()
    registry.register(TenantRegistry, mem)  # type: ignore[type-abstract]
    registry.register(AppSettingsRepository, InMemoryAppSettingsRepository())  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test",
        tenant_tokens={"tok-plat": "t"},
        files_root=str(tmp_path),
        no_egress=no_egress,
        no_egress_lock=locked,
        _env_file=None,
    )
    return TestClient(create_app(settings=settings, registry=registry))


def test_test_openai_is_refused_under_no_egress(tmp_path: Path) -> None:
    client = _make_client(tmp_path, no_egress=True)
    resp = client.post("/api/v1/settings/ai/test-openai", headers=ADMIN, json={"api_key": "k"})
    assert resp.status_code == 422


def test_test_openai_is_refused_even_when_host_locked(tmp_path: Path) -> None:
    client = _make_client(tmp_path, no_egress=True, locked=True)
    resp = client.post("/api/v1/settings/ai/test-openai", headers=ADMIN, json={"api_key": "k"})
    assert resp.status_code == 422


def test_tenant_admin_is_forbidden_on_ollama_probes(tmp_path: Path) -> None:
    # #1213: tenant admin user tokens are no longer platform admins - SSRF probes are 403.
    client = _make_client(tmp_path, no_egress=False)
    for path in ("/api/v1/settings/ai/test-ollama", "/api/v1/settings/ai/warmup-ollama"):
        resp = client.post(
            path,
            headers=ADMIN,
            json={"url": "http://127.0.0.1:11434", "model": "m"},
        )
        assert resp.status_code == 403
    client_egress = _make_client(tmp_path, no_egress=True)
    resp = client_egress.post(
        "/api/v1/settings/ai/test-ollama",
        headers=ADMIN,
        json={"url": "http://127.0.0.1:11434"},
    )
    assert resp.status_code == 403


def test_platform_admin_cannot_probe_metadata_or_unspecified_even_without_no_egress(
    tmp_path: Path,
) -> None:
    client = _make_client(tmp_path, no_egress=False)
    for url in (
        "http://169.254.169.254/latest/meta-data",
        "http://[fe80::1]:11434",
        "http://0.0.0.0:11434",
        "http://[::]:11434",
    ):
        for path in ("/api/v1/settings/ai/test-ollama", "/api/v1/settings/ai/warmup-ollama"):
            resp = client.post(path, headers=PLATFORM, json={"url": url, "model": "m"})
            assert resp.status_code == 422, (path, url)


def test_warmup_never_reflects_upstream_error_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    captured: dict[str, object] = {}

    class _Resp:
        status_code = 404
        text = '{"error": "REFLECTED_INTERNAL_DETAIL_123"}'

        def json(self) -> dict[str, str]:
            return {"error": "REFLECTED_INTERNAL_DETAIL_123"}

    def _fake_post(url: str, **kwargs: object) -> _Resp:
        captured["url"] = url
        captured["timeout"] = kwargs.get("timeout")
        return _Resp()

    monkeypatch.setattr(httpx, "post", _fake_post)
    monkeypatch.setattr(settings_mod, "_warmup_ollama", _REAL_WARMUP)

    # Also reproduce the ticket scenario: loopback URL under no_egress=True.
    client = _make_client(tmp_path, no_egress=True)
    resp = client.post(
        "/api/v1/settings/ai/warmup-ollama",
        headers=PLATFORM,
        json={"url": "http://127.0.0.1:11434", "model": "missing-model"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is False
    assert "REFLECTED_INTERNAL_DETAIL_123" not in resp.text
    assert "404" in body["detail"]
    timeout = captured["timeout"]
    assert isinstance(timeout, httpx.Timeout) and timeout.read == 20.0


def test_test_ollama_remote_url_is_refused_under_no_egress(tmp_path: Path) -> None:
    client = _make_client(tmp_path, no_egress=True)
    for url in ("http://169.254.169.254/", "http://192.168.1.10:11434", "http://10.0.0.1:11434"):
        resp = client.post("/api/v1/settings/ai/test-ollama", headers=PLATFORM, json={"url": url})
        assert resp.status_code == 422, url


def test_warmup_ollama_remote_url_is_refused_under_no_egress(tmp_path: Path) -> None:
    client = _make_client(tmp_path, no_egress=True)
    resp = client.post(
        "/api/v1/settings/ai/warmup-ollama",
        headers=PLATFORM,
        json={"url": "http://192.168.1.10:11434", "model": "m"},
    )
    assert resp.status_code == 422


def test_loopback_probes_keep_working_under_no_egress(tmp_path: Path) -> None:
    client = _make_client(tmp_path, no_egress=True)
    resp = client.post(
        "/api/v1/settings/ai/test-ollama", headers=PLATFORM, json={"url": "http://localhost:11434"}
    )
    assert resp.status_code == 200
    resp = client.post(
        "/api/v1/settings/ai/warmup-ollama",
        headers=PLATFORM,
        json={"url": "http://127.0.0.1:11434", "model": "m"},
    )
    assert resp.status_code == 200


def test_remote_urls_are_allowed_when_egress_is_permitted(tmp_path: Path) -> None:
    client = _make_client(tmp_path, no_egress=False)
    resp = client.post(
        "/api/v1/settings/ai/test-ollama",
        headers=PLATFORM,
        json={"url": "http://192.168.1.10:11434"},
    )
    assert resp.status_code == 200
    resp = client.post("/api/v1/settings/ai/test-openai", headers=ADMIN, json={"api_key": "k"})
    assert resp.status_code == 200
