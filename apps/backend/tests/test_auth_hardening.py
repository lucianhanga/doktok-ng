"""Login-endpoint hardening (CISO M2/M5/S2/S3/S4): throttling, password policy, config, audit."""

import os

import pytest
from doktok_api.main import create_app
from doktok_contracts.ports import AuditLogRepository, TenantRegistry
from doktok_contracts.schemas import Tenant, User
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_core.security.inmemory import InMemoryTenantRegistry
from doktok_core.security.passwords import hash_password
from fastapi.testclient import TestClient

JWT_SECRET = "a" * 40  # >= 32 bytes, no weak-secret warning  # pragma: allowlist secret
GOOD_PW = "correct-horse-battery"  # pragma: allowlist secret (>= 12)


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _build(
    *, jwt_secret: str = JWT_SECRET, login_rate: int = 5, ip_rate: int = 20, env: str = "test"
) -> tuple[TestClient, InMemoryAuditLogRepository]:
    reg = InMemoryTenantRegistry()
    reg.create_tenant(Tenant(id="tenant-a", name="Tenant A"))
    reg.create_user(
        User(
            id="u1",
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
    settings = Settings(
        env=env,
        auth_jwt_secret=jwt_secret,
        tenant_tokens={"tok-a": "tenant-a"},
        login_rate_per_minute=login_rate,
        login_ip_rate_per_minute=ip_rate,
        _env_file=None,  # type: ignore[call-arg]
    )
    return TestClient(create_app(settings=settings, registry=registry)), audit


def _client(
    *, jwt_secret: str = JWT_SECRET, login_rate: int = 5, ip_rate: int = 20, env: str = "test"
) -> TestClient:
    return _build(jwt_secret=jwt_secret, login_rate=login_rate, ip_rate=ip_rate, env=env)[0]


def _login(client: TestClient, email: str, password: str) -> int:
    resp = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": "tenant-a", "email": email, "password": password},
    )
    return int(resp.status_code)


def test_auth_config_reports_login_enabled() -> None:
    assert _client().get("/api/v1/auth/config").json() == {"login_enabled": True}
    assert _client(jwt_secret="").get("/api/v1/auth/config").json() == {"login_enabled": False}


def test_login_succeeds_with_good_password() -> None:
    assert _login(_client(), "alice@x.com", GOOD_PW) == 200


def test_login_throttles_by_account() -> None:
    client = _client(login_rate=3, ip_rate=100)  # account bucket is the tighter one
    # Burn the per-account bucket with wrong passwords, then even a correct one is 429.
    codes = [_login(client, "alice@x.com", "wrong-password-xx") for _ in range(3)]
    assert codes == [401, 401, 401]
    assert _login(client, "alice@x.com", GOOD_PW) == 429


def test_login_throttle_is_per_account_not_global() -> None:
    client = _client(login_rate=2, ip_rate=100)
    for _ in range(2):
        _login(client, "alice@x.com", "wrong-password-xx")
    assert _login(client, "alice@x.com", GOOD_PW) == 429  # alice throttled
    # A different account is unaffected (its own bucket) - returns 401, not 429.
    assert _login(client, "someone-else@x.com", "wrong-password-xx") == 401


def test_login_throttles_by_ip() -> None:
    client = _client(login_rate=100, ip_rate=3)  # ip bucket is the tighter one
    seen = {_login(client, f"user{i}@x.com", "wrong-password-xx") for i in range(3)}
    # After 3 attempts from the same IP, the next (any account) is 429.
    assert _login(client, "another@x.com", "wrong-password-xx") == 429
    assert seen == {401}


def test_login_records_audit_events() -> None:
    client, audit = _build()
    assert _login(client, "alice@x.com", "wrong-password-xx") == 401
    assert _login(client, "alice@x.com", GOOD_PW) == 200
    events = audit.list_events("tenant-a")
    types = {e.event_type for e in events}
    assert "auth.login_failed" in types
    assert "auth.login_succeeded" in types
    # The password is never recorded in the audit metadata.
    assert all("password" not in e.metadata for e in events)


def test_password_policy_rejects_short_passwords() -> None:
    client = _client()
    # accept-invite enforces the policy (an unknown token still validates the password first).
    resp = client.post(
        "/api/v1/auth/accept-invite",
        json={"token": "whatever", "password": "short"},  # pragma: allowlist secret
    )
    assert resp.status_code == 422
    assert "at least 12" in resp.json()["detail"]


def test_login_rejects_absurd_field_lengths() -> None:
    # F-06(a): unbounded email/tenant strings were used directly as limiter bucket keys.
    client = _client()
    resp = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": "tenant-a", "email": "x" * 400, "password": "pw-123456789"},
    )
    assert resp.status_code == 422
    resp = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": "y" * 200, "email": "a@b.co", "password": "pw-123456789"},
    )
    assert resp.status_code == 422


def test_login_acct_bucket_keys_do_not_embed_the_email() -> None:
    # Build the app directly so its state is reachable with types (TestClient.app is the ASGI
    # transport wrapper, not the FastAPI app).
    reg = InMemoryTenantRegistry()
    reg.create_tenant(Tenant(id="tenant-a", name="Tenant A"))
    reg.create_user(
        User(
            id="u1",
            tenant_id="tenant-a",
            email="alice@x.com",
            role="editor",
            password_hash=hash_password(GOOD_PW),
        )
    )
    registry = build_registry()
    registry.register(TenantRegistry, reg)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={"tok-a": "tenant-a"},
        login_rate_per_minute=5,
        login_ip_rate_per_minute=20,
        _env_file=None,  # type: ignore[call-arg]
    )
    app = create_app(settings=settings, registry=registry)
    client = TestClient(app)
    _login(client, "alice@x.com", "wrong-password-1")
    limiter = app.state.login_acct_limiter
    assert limiter._buckets, "expected the failed login to register a bucket"  # noqa: SLF001
    assert all("alice@x.com" not in key for key in limiter._buckets)  # noqa: SLF001


def _build_tp(*, ip_rate: int) -> TestClient:
    """A client for a deployment behind a trusted proxy (XFF honored)."""
    reg = InMemoryTenantRegistry()
    reg.create_tenant(Tenant(id="tenant-a", name="Tenant A"))
    reg.create_user(
        User(
            id="u1",
            tenant_id="tenant-a",
            email="alice@x.com",
            role="editor",
            password_hash=hash_password(GOOD_PW),
        )
    )
    registry = build_registry()
    registry.register(TenantRegistry, reg)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={"tok-a": "tenant-a"},
        login_rate_per_minute=1000,  # isolate the per-IP bucket for these tests
        login_ip_rate_per_minute=ip_rate,
        trusted_proxy=True,
        _env_file=None,  # type: ignore[call-arg]
    )
    return TestClient(create_app(settings=settings, registry=registry))


def _login_xff(client: TestClient, xff: str) -> int:
    resp = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": "tenant-a", "email": "alice@x.com", "password": "wrong-password-1"},
        headers={"X-Forwarded-For": xff},
    )
    return int(resp.status_code)


def test_xff_spoofing_does_not_dodge_the_per_ip_bucket() -> None:
    # F-10: behind an APPENDING proxy the leftmost XFF elements are client-controlled; the bucket
    # must key on the rightmost (proxy-appended) element, so rotating the left part cannot dodge it.
    client = _build_tp(ip_rate=3)
    for i in range(3):
        assert _login_xff(client, f"10.0.0.{i}, 192.168.1.7") == 401
    # The fourth attempt spoofs yet another leftmost value; the rightmost is unchanged -> throttled.
    assert _login_xff(client, "10.9.9.9, 192.168.1.7") == 429


def test_single_xff_value_is_honored() -> None:
    # The shipped-Caddy shape: one element = the real client IP (Caddy overwrites inbound XFF).
    client = _build_tp(ip_rate=2)
    assert _login_xff(client, "203.0.113.9") == 401
    assert _login_xff(client, "203.0.113.9") == 401
    assert _login_xff(client, "203.0.113.9") == 429


# ---------------------------------------------------------------------------
# F-35 (#647): a weak JWT secret disables login OUTSIDE local/dev/test
# ---------------------------------------------------------------------------


def test_weak_jwt_secret_disables_login_in_production() -> None:
    # A short HS256 secret is offline-crackable from a single captured token; outside local-first
    # dev/test the deployment must fail closed (login disabled) rather than sign with it.
    client = _client(jwt_secret="short-secret-16b", env="production")
    assert client.get("/api/v1/auth/config").json() == {"login_enabled": False}
    assert _login(client, "alice@x.com", GOOD_PW) == 503


def test_weak_jwt_secret_still_works_in_local_dev() -> None:
    # Local-first dev boxes are exempt (never wedge a developer).
    client = _client(jwt_secret="short-secret-16b", env="local")
    assert client.get("/api/v1/auth/config").json() == {"login_enabled": True}
    assert _login(client, "alice@x.com", GOOD_PW) == 200


def test_strong_jwt_secret_works_in_production() -> None:
    client = _client(jwt_secret=JWT_SECRET, env="production")
    assert _login(client, "alice@x.com", GOOD_PW) == 200
