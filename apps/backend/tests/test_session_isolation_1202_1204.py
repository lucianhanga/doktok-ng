"""Unit tests for #1202 prefs/live role, and #1204 session/password endpoints."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest
from doktok_api.main import create_app
from doktok_api.ratelimit import RateLimiter
from doktok_contracts.ports import AuditLogRepository, TenantRegistry, UserPreferenceRepository
from doktok_contracts.schemas import ApiToken, AuditEventType, Invitation, Tenant, User
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.preferences.inmemory import InMemoryUserPreferenceRepository
from doktok_core.registry import build_registry
from doktok_core.security.auth import hash_token
from doktok_core.security.inmemory import InMemoryTenantRegistry
from doktok_core.security.passwords import hash_password, verify_password
from fastapi import FastAPI
from fastapi.testclient import TestClient

JWT_SECRET = "unit-1202-1204-jwt-secret-32bytes"  # pragma: allowlist secret
ADMIN_PW = "admin-password-123"  # pragma: allowlist secret
USER_PW = "member-password-123"  # pragma: allowlist secret


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_") and key not in (
            "DOKTOK_DATABASE_URL",
            "DOKTOK_TEST_DATABASE_URL",
        ):
            monkeypatch.delenv(key, raising=False)


def _seed_reg() -> InMemoryTenantRegistry:
    reg = InMemoryTenantRegistry()
    reg.create_tenant(Tenant(id="tenant-a", name="Tenant A"))
    reg.create_tenant(Tenant(id="tenant-b", name="Tenant B"))
    reg.create_user(
        User(
            id="u-admin",
            tenant_id="tenant-a",
            email="admin@a.test",
            role="admin",
            password_hash=hash_password(ADMIN_PW),
        )
    )
    reg.create_user(
        User(
            id="u-ed",
            tenant_id="tenant-a",
            email="ed@a.test",
            role="editor",
            password_hash=hash_password(USER_PW),
        )
    )
    reg.create_user(
        User(
            id="u-vw",
            tenant_id="tenant-a",
            email="vw@a.test",
            role="viewer",
            password_hash=hash_password(USER_PW),
        )
    )
    reg.create_user(
        User(
            id="u-other",
            tenant_id="tenant-b",
            email="other@b.test",
            role="viewer",
            password_hash=hash_password(USER_PW),
        )
    )
    return reg


def _env() -> tuple[
    TestClient,
    InMemoryTenantRegistry,
    InMemoryUserPreferenceRepository,
    InMemoryAuditLogRepository,
    FastAPI,
]:  # noqa: E501
    reg = _seed_reg()
    prefs = InMemoryUserPreferenceRepository()
    audit = InMemoryAuditLogRepository()
    registry = build_registry()
    registry.register(TenantRegistry, reg)  # type: ignore[type-abstract]
    registry.register(UserPreferenceRepository, prefs)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, audit)  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={"static-op": "tenant-a"},
        _env_file=None,  # type: ignore[call-arg]
    )
    app = create_app(settings=settings, registry=registry)
    return TestClient(app), reg, prefs, audit, app


def _auth(raw: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {raw}"}


def _login(client: TestClient, email: str, password: str) -> dict[str, str]:
    r = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": "tenant-a", "email": email, "password": password},
    )
    assert r.status_code == 200, r.text
    return _auth(r.json()["access_token"])


def _add_api_token(
    reg: InMemoryTenantRegistry, token_id: str, raw: str, user_id: str | None
) -> None:
    reg.create_api_token(
        ApiToken(
            id=token_id,
            tenant_id="tenant-a",
            user_id=user_id,
            token_sha256=hash_token(raw),
            token_prefix=raw[:8],
            role="viewer",
        )
    )


# --- #1202 preferences principal scoping ---


def test_two_userless_db_api_tokens_get_separate_preference_buckets() -> None:
    client, reg, prefs, _, _ = _env()
    _add_api_token(reg, "tok-id-1", "machine-token-one", None)
    _add_api_token(reg, "tok-id-2", "machine-token-two", None)

    r1 = client.put(
        "/api/v1/preferences", json={"layout": "list"}, headers=_auth("machine-token-one")
    )
    assert r1.status_code == 200
    assert client.get("/api/v1/preferences", headers=_auth("machine-token-two")).json() == {}
    client.put("/api/v1/preferences", json={"layout": "grid"}, headers=_auth("machine-token-two"))

    assert client.get("/api/v1/preferences", headers=_auth("machine-token-one")).json() == {
        "layout": "list"
    }
    assert prefs.get_all("tenant-a", "token:tok-id-1") == {"layout": "list"}
    assert prefs.get_all("tenant-a", "token:tok-id-2") == {"layout": "grid"}
    assert prefs.get_all("tenant-a", "tenant-a") == {}


def test_user_bound_token_and_jwt_share_user_bucket_static_token_uses_tenant() -> None:
    client, reg, prefs, _, _ = _env()
    _add_api_token(reg, "tok-u1", "user-bound-token", "u-vw")
    client.put("/api/v1/preferences", json={"a": 1}, headers=_auth("user-bound-token"))
    assert client.get(
        "/api/v1/preferences", headers=_login(client, "vw@a.test", USER_PW)
    ).json() == {"a": 1}
    client.put("/api/v1/preferences", json={"op": True}, headers=_auth("static-op"))
    assert prefs.get_all("tenant-a", "tenant-a") == {"op": True}


def test_reserved_keys_rejected_on_token_and_user_buckets_and_never_leak_in_get() -> None:
    client, reg, prefs, _, _ = _env()
    _add_api_token(reg, "tok-1", "machine-tok", None)
    for key in ("__auth_session__:u-vw", "__auth_session__", "__internal"):
        r = client.put("/api/v1/preferences", json={key: 99}, headers=_auth("machine-tok"))
        assert r.status_code == 400
    prefs.set_many("tenant-a", "token:tok-1", {"__hidden": "server-only", "ok": 1})
    assert client.get("/api/v1/preferences", headers=_auth("machine-tok")).json() == {"ok": 1}


# --- #1202 live role & status on JWT and user-bound API tokens ---


def test_role_change_and_deactivation_apply_next_request_for_jwt_and_user_api_token() -> None:
    client, reg, _, _, _ = _env()
    _add_api_token(reg, "tok-vw", "vw-machine-token", "u-vw")
    admin_h = _login(client, "admin@a.test", ADMIN_PW)
    vw_jwt = _login(client, "vw@a.test", USER_PW)
    vw_api = _auth("vw-machine-token")

    for cred in (vw_jwt, vw_api):
        assert client.get("/api/v1/caller/info", headers=cred).json()["role"] == "viewer"
        assert client.get("/api/v1/admin/users", headers=cred).status_code == 403

    r = client.post("/api/v1/admin/users/u-vw/role", json={"role": "admin"}, headers=admin_h)
    assert r.status_code == 200
    for cred in (vw_jwt, vw_api):
        assert client.get("/api/v1/caller/info", headers=cred).json()["role"] == "admin"
        assert client.get("/api/v1/admin/users", headers=cred).status_code == 200

    assert client.post("/api/v1/admin/users/u-vw/deactivate", headers=admin_h).status_code == 200
    for cred in (vw_jwt, vw_api):
        assert client.get("/api/v1/caller/info", headers=cred).status_code == 401
        assert client.get("/api/v1/preferences", headers=cred).status_code == 401


# --- #1204 admin revoke-sessions ---


def test_revoke_sessions_rbac_and_cross_tenant_guard() -> None:
    client, reg, _, _, _ = _env()
    for cred in (
        _login(client, "vw@a.test", USER_PW),
        _login(client, "ed@a.test", USER_PW),
    ):
        assert (
            client.post("/api/v1/admin/users/u-admin/revoke-sessions", headers=cred).status_code
            == 403
        )
    admin_h = _login(client, "admin@a.test", ADMIN_PW)
    assert (
        client.post("/api/v1/admin/users/u-other/revoke-sessions", headers=admin_h).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/admin/users/{reg.users['u-other'].id}/password",
            json={"password": "whatever-pass-12"},  # pragma: allowlist secret
            headers=admin_h,
        ).status_code
        == 404
    )


def test_revoke_sessions_bumps_token_version_preserves_password_and_invitations() -> None:
    client, reg, _, audit, _ = _env()
    admin_h = _login(client, "admin@a.test", ADMIN_PW)
    old_jwt = _login(client, "vw@a.test", USER_PW)
    assert client.get("/api/v1/auth/me", headers=old_jwt).status_code == 200
    hash_before = reg.get_user_by_email("tenant-a", "vw@a.test").password_hash  # type: ignore[union-attr]
    version_before = reg.get_token_version("tenant-a", "u-vw")

    reg.create_invitation(
        Invitation(
            id="inv-keep",
            tenant_id="tenant-a",
            user_id="u-vw",
            email="vw@a.test",
            token_sha256=hash_token("keep-inv-token"),
            expires_at=datetime.now(UTC) + timedelta(days=1),
        )
    )

    r = client.post("/api/v1/admin/users/u-vw/revoke-sessions", headers=admin_h)
    assert r.status_code == 200, r.text
    assert r.json()["token_version"] == version_before + 1
    assert reg.get_token_version("tenant-a", "u-vw") == version_before + 1
    assert client.get("/api/v1/auth/me", headers=old_jwt).status_code == 401
    assert reg.get_user_by_email("tenant-a", "vw@a.test").password_hash == hash_before  # type: ignore[union-attr]
    kept = reg.get_invitation_by_token(hash_token("keep-inv-token"))
    assert kept is not None and kept.id == "inv-keep" and kept.accepted_at is None

    fresh_login = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": "tenant-a", "email": "vw@a.test", "password": USER_PW},
    )
    assert fresh_login.status_code == 200
    assert (
        client.get("/api/v1/auth/me", headers=_auth(fresh_login.json()["access_token"])).status_code
        == 200
    )

    events = audit.list_events("tenant-a")
    revoked = [e for e in events if e.event_type == AuditEventType.USER_SESSIONS_REVOKED.value]
    assert len(revoked) == 1
    assert revoked[0].metadata["user_id"] == "u-vw"
    assert USER_PW not in str(revoked[0].model_dump())


def test_revoke_sessions_optional_api_token_revocation_only_for_target_user() -> None:
    client, reg, _, _, _ = _env()
    _add_api_token(reg, "t-vw", "vw-api-secret", "u-vw")
    _add_api_token(reg, "t-ed", "ed-api-secret", "u-ed")
    _add_api_token(reg, "t-tenant", "tenant-api-secret", None)
    admin_h = _login(client, "admin@a.test", ADMIN_PW)

    assert (
        client.post("/api/v1/admin/users/u-vw/revoke-sessions", headers=admin_h).status_code == 200
    )
    assert client.get("/api/v1/preferences", headers=_auth("vw-api-secret")).status_code == 200

    r = client.post(
        "/api/v1/admin/users/u-vw/revoke-sessions",
        json={"revoke_api_tokens": True},
        headers=admin_h,
    )
    assert r.status_code == 200 and r.json()["revoked_api_tokens"] == 1
    assert client.get("/api/v1/preferences", headers=_auth("vw-api-secret")).status_code == 401
    assert client.get("/api/v1/preferences", headers=_auth("ed-api-secret")).status_code == 200
    assert client.get("/api/v1/preferences", headers=_auth("tenant-api-secret")).status_code == 200


# --- #1204 self-service change-password ---


def test_change_password_requires_user_identity() -> None:
    client, _, _, _, _ = _env()
    assert (
        client.post(
            "/api/v1/auth/change-password",
            json={"current_password": "x", "new_password": "new-password-123"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/auth/change-password",
            json={"current_password": "x", "new_password": "new-password-123"},
            headers=_auth("static-op"),
        ).status_code
        == 403
    )


def test_change_password_rejects_wrong_current_password_and_weak_new_password() -> None:
    client, reg, _, _, _ = _env()
    jwt = _login(client, "vw@a.test", USER_PW)
    before_version = reg.get_token_version("tenant-a", "u-vw")

    bad = client.post(
        "/api/v1/auth/change-password",
        json={
            "current_password": "wrong-current-pw",  # pragma: allowlist secret
            "new_password": "new-password-456",  # pragma: allowlist secret
        },
        headers=jwt,
    )
    assert bad.status_code == 400
    assert "current password" in bad.json()["detail"]
    assert client.get("/api/v1/auth/me", headers=jwt).status_code == 200
    assert reg.get_token_version("tenant-a", "u-vw") == before_version

    weak = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": USER_PW, "new_password": "short"},  # pragma: allowlist secret
        headers=jwt,
    )
    assert weak.status_code == 422


def test_change_password_rotates_password_revokes_other_jwt_and_returns_fresh_jwt() -> None:
    client, reg, _, audit, _ = _env()
    other_session_jwt = _login(client, "vw@a.test", USER_PW)
    old_jwt = _login(client, "vw@a.test", USER_PW)
    new_pw = "my-brand-new-pass-789"  # pragma: allowlist secret

    r = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": USER_PW, "new_password": new_pw},
        headers=old_jwt,
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["token_type"] == "bearer" and body["user"]["id"] == "u-vw"
    fresh_h = _auth(body["access_token"])
    assert body["access_token"] != old_jwt["Authorization"][7:]
    assert client.get("/api/v1/auth/me", headers=fresh_h).status_code == 200
    assert client.get("/api/v1/preferences", headers=fresh_h).status_code == 200
    assert client.get("/api/v1/auth/me", headers=other_session_jwt).status_code == 401
    assert client.get("/api/v1/auth/me", headers=old_jwt).status_code == 401

    assert (
        client.post(
            "/api/v1/auth/login",
            json={"tenant_id": "tenant-a", "email": "vw@a.test", "password": USER_PW},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"tenant_id": "tenant-a", "email": "vw@a.test", "password": new_pw},
        ).status_code
        == 200
    )
    stored_hash = reg.get_user_by_email("tenant-a", "vw@a.test").password_hash  # type: ignore[union-attr]
    assert verify_password(new_pw, stored_hash) and not verify_password(USER_PW, stored_hash)
    events = audit.list_events("tenant-a")
    changed = [e for e in events if e.event_type == AuditEventType.USER_PASSWORD_CHANGED.value]
    assert len(changed) == 1 and changed[0].metadata["user_id"] == "u-vw"
    assert new_pw not in str(changed[0].model_dump())
    assert USER_PW not in str(changed[0].model_dump())


def test_change_password_rate_limited_per_user() -> None:
    client, _, _, _, app = _env()
    app.state.change_pw_user_limiter = RateLimiter(3)
    jwt = _login(client, "vw@a.test", USER_PW)
    statuses = []
    for _ in range(4):
        r = client.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": "wrong-pw",  # pragma: allowlist secret
                "new_password": "new-password-456",  # pragma: allowlist secret
            },
            headers=jwt,
        )
        statuses.append(r.status_code)
    assert statuses[:3] == [400, 400, 400]
    assert statuses[3] == 429
