"""Postgres integration tests for #1137 invite, session and concurrency hardening.

Uses the shared ``db`` fixture from ``conftest.py`` (test-prefixed tenants only) and touches ONLY
auth/registry rows (``test-p3-*`` tenants), running against ``DOKTOK_TEST_DATABASE_URL``.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

from doktok_api.main import create_app
from doktok_contracts.ports import AuditLogRepository, TenantRegistry
from doktok_contracts.schemas import Invitation, Tenant, User
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.registry import build_registry
from doktok_core.security.auth import hash_token
from doktok_core.security.passwords import hash_password, verify_password
from doktok_core.security.sessions import issue_access_token
from doktok_storage_postgres import Database, PostgresTenantRegistry
from fastapi import FastAPI
from fastapi.testclient import TestClient

JWT_SECRET = "postgres-p3-test-jwt-secret-32-bytes"  # pragma: allowlist secret
ADMIN_TOKEN = "p3-postgres-admin-token"  # pragma: allowlist secret
PW = "initial-password-123"  # pragma: allowlist secret
NEW_PW = "rotated-password-456"  # pragma: allowlist secret


def _app_for(pg_reg: PostgresTenantRegistry) -> tuple[FastAPI, TestClient]:
    registry = build_registry()
    registry.register(TenantRegistry, pg_reg)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    settings = Settings(
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={ADMIN_TOKEN: "test-p3-a"},
        login_rate_per_minute=1000,
        login_ip_rate_per_minute=1000,
        _env_file=None,  # type: ignore[call-arg]
    )
    app = create_app(settings=settings, registry=registry)
    return app, TestClient(app)


def _admin() -> dict[str, str]:
    return {"Authorization": f"Bearer {ADMIN_TOKEN}"}


def test_postgres_deactivate_revokes_pending_invite_and_accept_blocked(db: Database) -> None:
    tid = "test-p3-a"
    pg_reg = PostgresTenantRegistry(db)
    pg_reg.create_tenant(Tenant(id=tid, name="P3 Tenant A"))
    _app, client = _app_for(pg_reg)

    inv = client.post("/api/v1/admin/invitations", json={"email": "inv@x.com"}, headers=_admin())
    assert inv.status_code == 201, inv.text
    raw_token = inv.json()["token"]
    uid = inv.json()["user_id"]

    deact = client.post(f"/api/v1/admin/users/{uid}/deactivate", headers=_admin())
    assert deact.status_code == 200
    assert pg_reg.get_invitation_by_token(hash_token(raw_token)) is None

    # An outstanding invite created after deactivation still cannot activate the account.
    pg_reg.create_invitation(
        Invitation(
            id="test-p3-inv-post-deact",
            tenant_id=tid,
            user_id=uid,
            email="inv@x.com",
            token_sha256=hash_token("late-token"),
            expires_at=datetime.now(UTC) + timedelta(hours=5),
        )
    )
    resp = client.post(
        "/api/v1/auth/accept-invite",
        json={"token": "late-token", "password": NEW_PW},
    )
    assert resp.status_code == 400
    assert (
        pg_reg.accept_invitation(tid, uid, "test-p3-inv-post-deact", hash_password(NEW_PW)) is False
    )
    u = pg_reg.get_user(tid, uid)
    assert u is not None and u.status == "deactivated"


def test_postgres_accept_invitation_rolls_back_claim_when_user_not_invited(db: Database) -> None:
    tid = "test-p3-a"
    pg_reg = PostgresTenantRegistry(db)
    pg_reg.create_tenant(Tenant(id=tid, name="P3 Tenant A"))
    pg_reg.create_user(User(id="u-rollback", tenant_id=tid, email="rb@x.com", status="invited"))
    pg_reg.create_invitation(
        Invitation(
            id="inv-rollback",
            tenant_id=tid,
            user_id="u-rollback",
            email="rb@x.com",
            token_sha256=hash_token("rb-token"),
            expires_at=datetime.now(UTC) + timedelta(hours=2),
        )
    )

    # Simulate a race after the route's pre-check: user flips to deactivated directly in DB while
    # the invitation row itself is still unaccepted and unexpired.
    with db.connection() as conn:
        conn.execute(
            "UPDATE users SET status='deactivated' WHERE tenant_id=%s AND id=%s",
            (tid, "u-rollback"),
        )
    assert pg_reg.accept_invitation(tid, "u-rollback", "inv-rollback", "scrypt$pw") is False

    # The failed user UPDATE must have ROLLED BACK the invitation accepted_at claim.
    inv = pg_reg.get_invitation_by_token(hash_token("rb-token"))
    assert inv is not None and inv.accepted_at is None
    by_email = pg_reg.get_user_by_email(tid, "rb@x.com")
    assert by_email is not None and by_email.password_hash is None

    # Expired invite also fails atomically with no partial claim.
    with db.connection() as conn:
        conn.execute(
            "UPDATE users SET status='invited' WHERE tenant_id=%s AND id=%s", (tid, "u-rollback")
        )
        conn.execute(
            "UPDATE invitations SET expires_at=now() - interval '1 second' WHERE id=%s",
            ("inv-rollback",),
        )
    assert pg_reg.accept_invitation(tid, "u-rollback", "inv-rollback", "scrypt$pw") is False
    inv_after = pg_reg.get_invitation_by_token(hash_token("rb-token"))
    assert inv_after is not None and inv_after.accepted_at is None


def test_postgres_concurrent_accept_exactly_one_claims_and_rolls_back_loser(db: Database) -> None:
    tid = "test-p3-a"
    pg_reg = PostgresTenantRegistry(db)
    pg_reg.create_tenant(Tenant(id=tid, name="P3 Tenant A"))
    pg_reg.create_user(User(id="u-race", tenant_id=tid, email="race@x.com", status="invited"))
    pg_reg.create_invitation(
        Invitation(
            id="inv-race",
            tenant_id=tid,
            user_id="u-race",
            email="race@x.com",
            token_sha256=hash_token("race-token"),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )

    def claim(pw: str) -> tuple[bool, str]:
        return pg_reg.accept_invitation(tid, "u-race", "inv-race", hash_password(pw)), pw

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ["winner-a-password", "winner-b-password"]))

    assert sorted(ok for ok, _pw in results) == [False, True]
    winner_pw = next(pw for ok, pw in results if ok)
    by_email = pg_reg.get_user_by_email(tid, "race@x.com")
    assert by_email is not None and by_email.password_hash is not None
    assert verify_password(winner_pw, by_email.password_hash)
    # Only the winner bumped token_version once.
    assert pg_reg.get_token_version(tid, "u-race") == 1


def test_postgres_password_reset_invalidates_jwts_and_preserves_user_prefs(db: Database) -> None:
    tid = "test-p3-a"
    pg_reg = PostgresTenantRegistry(db)
    pg_reg.create_tenant(Tenant(id=tid, name="P3 Tenant A"))
    pg_reg.create_user(
        User(
            id="u-pw",
            tenant_id=tid,
            email="pw@x.com",
            password_hash=hash_password(PW),
            role="viewer",
        )
    )
    _app, client = _app_for(pg_reg)

    login = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": tid, "email": "pw@x.com", "password": PW},
    )
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    legacy = issue_access_token(tenant_id=tid, user_id="u-pw", secret=JWT_SECRET, ttl_seconds=3600)

    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code
        == 200
    )
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {legacy}"}).status_code
        == 200
    )

    # Store a normal user preference to ensure the internal token_version row never mixes in.
    with db.connection() as conn:
        conn.execute(
            "INSERT INTO user_preferences (tenant_id, subject, key, value) "
            "VALUES (%s, 'u-pw', 'ui.layout', '1'::jsonb)",
            (tid,),
        )

    reset = client.post(
        "/api/v1/admin/users/u-pw/password",
        json={"password": NEW_PW},
        headers=_admin(),
    )
    assert reset.status_code == 204
    assert pg_reg.get_token_version(tid, "u-pw") == 1
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code
        == 401
    )
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {legacy}"}).status_code
        == 401
    )

    new_login = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": tid, "email": "pw@x.com", "password": NEW_PW},
    )
    assert new_login.status_code == 200
    new_tok = new_login.json()["access_token"]
    assert (
        client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_tok}"}).status_code
        == 200
    )

    # User's own preference bucket has ONLY their preference (internal version row hidden).
    with db.connection() as conn:
        rows = conn.execute(
            "SELECT key, value FROM user_preferences WHERE tenant_id=%s AND subject='u-pw'",
            (tid,),
        ).fetchall()
    assert len(rows) == 1 and rows[0][0] == "ui.layout"
