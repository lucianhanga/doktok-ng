"""Real-Postgres integration tests for #1202 token-pref scoping and #1204 sessions/password flows.

Uses the shared ``db`` fixture (``test%`` tenants only) against ``DOKTOK_TEST_DATABASE_URL``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from doktok_api.main import create_app
from doktok_contracts.ports import (
    AuditLogRepository,
    ChatThreadRepository,
    TenantRegistry,
    UserPreferenceRepository,
)
from doktok_contracts.schemas import ApiToken, AuditEvent, Tenant, User
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_core.security.auth import hash_token
from doktok_core.security.passwords import hash_password, verify_password
from doktok_storage_postgres import (
    Database,
    PostgresAuditLogRepository,
    PostgresChatThreadRepository,
    PostgresTenantRegistry,
    PostgresUserPreferenceRepository,
)
from fastapi.testclient import TestClient

JWT_SECRET = "pg-1202-1204-jwt-secret-32-bytes"  # pragma: allowlist secret
TENANT = "test-iso-sessions"
ADMIN_PW = "pg-admin-pass-123"  # pragma: allowlist secret
USER_PW = "pg-member-pass-123"  # pragma: allowlist secret
NEW_PW = "pg-member-rotated-456"  # pragma: allowlist secret


def _client(
    db: Database,
) -> tuple[TestClient, PostgresTenantRegistry, PostgresUserPreferenceRepository]:
    pg_reg = PostgresTenantRegistry(db)
    pg_reg.create_tenant(Tenant(id=TENANT, name="ISO Tenant"))
    prefs = PostgresUserPreferenceRepository(db)
    audit_repo = PostgresAuditLogRepository(db)
    registry = build_registry()
    registry.register(TenantRegistry, pg_reg)  # type: ignore[type-abstract]
    registry.register(UserPreferenceRepository, prefs)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, audit_repo)  # type: ignore[type-abstract]
    registry.register(ChatThreadRepository, PostgresChatThreadRepository(db))  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={},
        login_rate_per_minute=1000,
        login_ip_rate_per_minute=1000,
        _env_file=None,  # type: ignore[call-arg]
    )
    return TestClient(create_app(settings=settings, registry=registry)), pg_reg, prefs


def _user(
    reg: PostgresTenantRegistry,
    uid: str,
    email: str,
    role: str = "viewer",
    pw: str = USER_PW,
) -> None:
    reg.create_user(
        User(
            id=uid,
            tenant_id=TENANT,
            email=email,
            role=role,
            password_hash=hash_password(pw),
        )
    )


def _login(client: TestClient, email: str, pw: str) -> dict[str, str]:
    r = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": TENANT, "email": email, "password": pw},
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _api(
    reg: PostgresTenantRegistry, token_id: str, raw: str, user_id: str | None
) -> dict[str, str]:
    reg.create_api_token(
        ApiToken(
            id=token_id,
            tenant_id=TENANT,
            user_id=user_id,
            token_sha256=hash_token(raw),
            token_prefix=raw[:8],
            role="viewer",
        )
    )
    return {"Authorization": f"Bearer {raw}"}


def test_pg_token_scoped_preferences_are_isolated_in_user_preferences_table(
    db: Database,
) -> None:
    client, reg, prefs = _client(db)
    t1 = _api(reg, "pg-tok-1", "pg-machine-token-1", None)
    t2 = _api(reg, "pg-tok-2", "pg-machine-token-2", None)
    _user(reg, "pg-u1", "u1@iso.test")

    assert (
        client.put("/api/v1/preferences", json={"themeMode": "dense"}, headers=t1).status_code
        == 200
    )
    client.put("/api/v1/preferences", json={"themeMode": "wide"}, headers=t2)
    assert client.get("/api/v1/preferences", headers=t1).json() == {"themeMode": "dense"}
    assert prefs.get_all(TENANT, "token:pg-tok-1") == {"themeMode": "dense"}
    assert prefs.get_all(TENANT, "token:pg-tok-2") == {"themeMode": "wide"}

    assert (
        client.put("/api/v1/preferences", json={"__auth_session__": 1}, headers=t1).status_code
        == 400
    )


def test_pg_role_change_and_deactivation_immediate_for_jwt_and_db_api_token(db: Database) -> None:
    client, reg, _ = _client(db)
    _user(reg, "pg-admin", "admin@iso.test", role="admin", pw=ADMIN_PW)
    _user(reg, "pg-member", "m@iso.test", role="viewer")
    admin_h = _login(client, "admin@iso.test", ADMIN_PW)
    member_jwt = _login(client, "m@iso.test", USER_PW)
    member_api = _api(reg, "pg-tok-m", "pg-user-token-m", "pg-member")

    for cred in (member_jwt, member_api):
        assert client.get("/api/v1/admin/users", headers=cred).status_code == 403

    assert (
        client.post(
            "/api/v1/admin/users/pg-member/role", json={"role": "admin"}, headers=admin_h
        ).status_code
        == 200
    )
    for cred in (member_jwt, member_api):
        assert client.get("/api/v1/admin/users", headers=cred).status_code == 200
        assert client.get("/api/v1/caller/info", headers=cred).json()["role"] == "admin"

    assert (
        client.post("/api/v1/admin/users/pg-member/deactivate", headers=admin_h).status_code == 200
    )
    for cred in (member_jwt, member_api):
        assert client.get("/api/v1/auth/me", headers=cred).status_code == 401
        assert client.get("/api/v1/preferences", headers=cred).status_code == 401


def test_pg_admin_revoke_sessions_bumps_version_keeps_password_and_lists_last_active(
    db: Database,
) -> None:
    client, reg, prefs = _client(db)
    _user(reg, "pg-admin", "admin@iso.test", role="admin", pw=ADMIN_PW)
    _user(reg, "pg-target", "t@iso.test", role="viewer")
    _user(reg, "pg-idle", "idle@iso.test", role="viewer")
    admin_h = _login(client, "admin@iso.test", ADMIN_PW)
    target_jwt = _login(client, "t@iso.test", USER_PW)
    hash_before = reg.get_user_by_email(TENANT, "t@iso.test").password_hash  # type: ignore[union-attr]

    # last_active = MAX(occurred_at) per actor over document_activity.
    audit_repo = PostgresAuditLogRepository(db)
    base = datetime(2026, 12, 20, 10, 0, tzinfo=UTC)
    for i, (actor, ts) in enumerate(
        [("pg-target", base), ("pg-target", base + timedelta(hours=3)), ("pg-admin", base)]
    ):
        audit_repo.record(
            AuditEvent(
                id=f"pg-iso-act-{i}",
                tenant_id=TENANT,
                event_type="document.viewed",
                actor=actor,
                actor_kind="user",
                timestamp=ts,
            )
        )

    listed = client.get("/api/v1/admin/users", headers=admin_h).json()
    by_id = {u["id"]: u for u in listed}
    assert datetime.fromisoformat(by_id["pg-target"]["last_active"]) >= base + timedelta(hours=3)
    assert datetime.fromisoformat(by_id["pg-admin"]["last_active"]) >= base
    assert by_id["pg-idle"]["last_active"] is None
    assert by_id["pg-target"]["created_at"] is not None

    version_before = reg.get_token_version(TENANT, "pg-target")
    r = client.post("/api/v1/admin/users/pg-target/revoke-sessions", headers=admin_h)
    assert r.status_code == 200 and r.json()["token_version"] == version_before + 1
    assert prefs.get_all(TENANT, "__auth_session__:pg-target")["token_version"] == {
        "version": version_before + 1
    }
    assert client.get("/api/v1/auth/me", headers=target_jwt).status_code == 401
    stored_after = reg.get_user_by_email(TENANT, "t@iso.test").password_hash  # type: ignore[union-attr]
    assert stored_after == hash_before and verify_password(USER_PW, stored_after)
    assert _login(client, "t@iso.test", USER_PW)


def test_pg_self_change_password_revokes_other_sessions_and_keeps_current_fresh_token(
    db: Database,
) -> None:
    client, reg, _ = _client(db)
    _user(reg, "pg-member", "m@iso.test")
    other_jwt = _login(client, "m@iso.test", USER_PW)
    current_jwt = _login(client, "m@iso.test", USER_PW)

    r = client.post(
        "/api/v1/auth/change-password",
        json={"current_password": USER_PW, "new_password": NEW_PW},
        headers=current_jwt,
    )
    assert r.status_code == 200, r.text
    fresh_h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert client.get("/api/v1/auth/me", headers=fresh_h).status_code == 200
    assert client.get("/api/v1/auth/me", headers=other_jwt).status_code == 401
    assert client.get("/api/v1/auth/me", headers=current_jwt).status_code == 401
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"tenant_id": TENANT, "email": "m@iso.test", "password": USER_PW},
        ).status_code
        == 401
    )
    assert _login(client, "m@iso.test", NEW_PW)


def test_pg_cross_user_chat_thread_returns_404(db: Database) -> None:
    """User B cannot read user A's thread (404 contract behind the UI's silent lastThread clear)."""
    client, reg, _ = _client(db)
    _user(reg, "pg-a", "a@iso.test")
    _user(reg, "pg-b", "b@iso.test")
    ha = _login(client, "a@iso.test", USER_PW)
    hb = _login(client, "b@iso.test", USER_PW)

    thread = PostgresChatThreadRepository(db).create_thread(TENANT, "Private chat", user_id="pg-a")
    tid = thread.id
    assert client.get(f"/api/v1/chat/threads/{tid}/messages", headers=ha).status_code == 200
    assert client.get(f"/api/v1/chat/threads/{tid}/messages", headers=hb).status_code == 404
