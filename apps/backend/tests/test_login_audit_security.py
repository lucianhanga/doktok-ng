"""#1212: login audit rows never trust unverified tenant_id/email, sanitize control chars,
and cap failed-login DB write bursts per IP and globally."""

from __future__ import annotations

import os

import pytest
from doktok_api.main import create_app
from doktok_api.routers import auth as auth_router
from doktok_contracts.ports import AuditLogRepository, TenantRegistry
from doktok_contracts.schemas import Tenant, User
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_core.security.inmemory import InMemoryTenantRegistry
from doktok_core.security.passwords import hash_password
from fastapi.testclient import TestClient

JWT_SECRET = "a" * 40  # pragma: allowlist secret
GOOD_PW = "correct-horse-battery"  # pragma: allowlist secret


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _build(*, ip_rate: int = 1000) -> tuple[TestClient, InMemoryAuditLogRepository]:
    reg = InMemoryTenantRegistry()
    reg.create_tenant(Tenant(id="tenant-a", name="Tenant A"))
    reg.create_tenant(Tenant(id="tenantB", name="Tenant B"))
    reg.create_user(
        User(
            id="u-alice",
            tenant_id="tenant-a",
            email="alice@x.com",
            role="editor",
            password_hash=hash_password(GOOD_PW),
        )
    )
    audit = InMemoryAuditLogRepository()
    registry = build_registry()
    registry.register(TenantRegistry, reg)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, audit)  # type: ignore[type-abstract]
    settings = Settings(  # type: ignore[call-arg]
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={"tok-a": "tenant-a"},
        login_rate_per_minute=1000,
        login_ip_rate_per_minute=ip_rate,
        _env_file=None,
    )
    return TestClient(create_app(settings=settings, registry=registry)), audit


def _post(
    client: TestClient, tenant_id: str, email: str, password: str = "wrong-password-xx"
) -> int:
    resp = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": tenant_id, "email": email, "password": password},
    )
    return int(resp.status_code)


def test_unknown_user_cannot_forge_victim_tenant_or_actor() -> None:
    client, audit = _build()
    assert _post(client, "tenantB", "victim@corp.example") == 401
    assert _post(client, "tenantB", "admin") == 401

    assert audit.list_events("tenantB", limit=500) == []
    events = audit.list_events("system", limit=500)
    assert len(events) == 2
    for e in events:
        assert e.tenant_id == "system"
        assert e.event_type == "auth.login_failed"
        assert e.actor == "anonymous"
        assert e.actor not in ("victim@corp.example", "admin")
        assert e.description == "Login failed"
        assert e.metadata["attempted_tenant"] == "tenantB"
    attempted = {e.metadata["attempted_email"] for e in events}
    assert attempted == {"victim@corp.example", "admin"}


def test_unknown_user_in_real_tenant_id_never_lands_in_that_tenant() -> None:
    client, audit = _build()
    assert _post(client, "tenant-a", "nobody@tenant-a.example") == 401
    assert audit.list_events("tenant-a", limit=500) == []
    assert len(audit.list_events("system", limit=500)) == 1


def test_known_user_wrong_password_uses_verified_tenant_and_user_id() -> None:
    client, audit = _build()
    assert _post(client, "tenant-a", "alice@x.com", "bad-password-123") == 401
    failed = [
        e for e in audit.list_events("tenant-a", limit=500) if e.event_type == "auth.login_failed"
    ]
    assert len(failed) == 1
    assert failed[0].tenant_id == "tenant-a"
    assert failed[0].actor == "u-alice"
    assert failed[0].description == "Login failed"
    assert failed[0].metadata["attempted_email"] == "alice@x.com"
    assert audit.list_events("system", limit=500) == []

    # Successful login is never throttled by failed-audit buckets and uses verified ids too.
    assert _post(client, "tenant-a", "alice@x.com", GOOD_PW) == 200
    ok_events = [
        e
        for e in audit.list_events("tenant-a", limit=500)
        if e.event_type == "auth.login_succeeded"
    ]
    assert len(ok_events) == 1 and ok_events[0].actor == "u-alice"


def test_control_characters_stripped_and_lengths_bounded() -> None:
    client, audit = _build()
    evil_tenant = "ten\nant\rB\t"
    evil_email = "ev\nil\r@x.com\x00\x07"
    assert _post(client, evil_tenant, evil_email) == 401
    events = audit.list_events("system", limit=500)
    assert len(events) == 1
    ev = events[0]
    for value in (
        ev.actor,
        ev.description,
        str(ev.metadata["attempted_email"]),
        str(ev.metadata["attempted_tenant"]),
    ):
        assert all(ord(ch) >= 32 and ord(ch) != 127 for ch in value)
    assert ev.metadata["attempted_tenant"] == "tenantB"
    assert "\n" not in ev.metadata["attempted_email"]
    assert len(ev.metadata["attempted_tenant"]) <= 64
    assert len(ev.metadata["attempted_email"]) <= 120

    long_email = "a" * 200 + "@example.com"
    assert _post(client, "x" * 128, long_email) == 401
    # Second write within window from same IP is allowed up to 6; find the long-email row.
    emails = [str(e.metadata["attempted_email"]) for e in audit.list_events("system", limit=500)]
    long_rows = [m for m in emails if m.startswith("aaa")]
    assert len(long_rows) == 1 and len(long_rows[0]) <= 120


def test_burst_of_50_from_same_ip_writes_bounded_audit_rows() -> None:
    client, audit = _build()
    codes = [_post(client, "tenantB", f"attacker{i}@example.com") for i in range(50)]
    assert codes == [401] * 50
    anon_events = audit.list_events("system", limit=500)
    assert 1 <= len(anon_events) <= 6
    assert audit.list_events("tenantB", limit=500) == []


def test_known_user_burst_from_same_ip_writes_bounded_audit_rows() -> None:
    client, audit = _build()
    known_codes = [
        _post(client, "tenant-a", "alice@x.com", f"wrong-password-{i}") for i in range(50)
    ]
    assert known_codes == [401] * 50
    failed_known = [
        e for e in audit.list_events("tenant-a", limit=500) if e.event_type == "auth.login_failed"
    ]
    assert 1 <= len(failed_known) <= 6


def test_throttle_map_size_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(auth_router, "_AUDIT_IP_MAP_MAX_KEYS", 50)
    throttle = auth_router._FailedLoginAuditThrottle()
    for i in range(500):
        throttle.allow(f"10.0.0.{i}", anonymous=True)
    assert len(throttle._by_ip) <= 50  # noqa: SLF001


def test_sanitize_audit_text_strips_all_ascii_controls() -> None:
    from doktok_core.audit.logger import sanitize_audit_text

    raw = "abc\r\n\t\x00\x1f\x7fdef"
    assert sanitize_audit_text(raw, 120) == "abcdef"
    assert sanitize_audit_text("x" * 200, 64) == "x" * 64
