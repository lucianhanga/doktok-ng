"""Security regression tests for #1137 (auth/session) and #1141 item 3 (tracker scoping)."""

from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from doktok_api import dependencies as deps
from doktok_api.main import create_app
from doktok_api.routers import auth as auth_mod
from doktok_contracts.ports import AuditLogRepository, LongTermMemoryService, TenantRegistry
from doktok_contracts.schemas import Invitation, Tenant, User
from doktok_core.audit.inmemory import InMemoryAuditLogRepository
from doktok_core.config import Settings
from doktok_core.memory.inmemory_store import InMemoryLongTermMemoryStore
from doktok_core.memory.service import Mem0LongTermMemoryService, MemoryStatusTracker
from doktok_core.registry import build_registry
from doktok_core.security.auth import hash_token
from doktok_core.security.inmemory import InMemoryTenantRegistry
from doktok_core.security.passwords import hash_password, verify_password
from doktok_core.security.sessions import issue_access_token
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

JWT_SECRET = "test-only-jwt-secret-key-32-bytes-long"  # pragma: allowlist secret
PW = "correct-horse-battery"  # pragma: allowlist secret
NEW_PW = "brand-new-password-9"  # pragma: allowlist secret
ADMIN_TOKEN = "admin-static-token"  # pragma: allowlist secret


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("DOKTOK_"):
            monkeypatch.delenv(key, raising=False)


def _build(
    *,
    msvc: Any = None,
    max_verifies: int = 2,
    ip_rate: int = 1000,
    acct_rate: int = 1000,
) -> tuple[FastAPI, TestClient, InMemoryTenantRegistry]:
    reg = InMemoryTenantRegistry()
    for tid in ("tenant-a", "tenant-b"):
        reg.create_tenant(Tenant(id=tid, name=tid))
    reg.create_user(
        User(
            id="u1",
            tenant_id="tenant-a",
            email="alice@x.com",
            role="viewer",
            password_hash=hash_password(PW),
        )
    )
    reg.create_user(
        User(
            id="u2",
            tenant_id="tenant-a",
            email="bob@x.com",
            role="viewer",
            password_hash=hash_password(PW),
        )
    )
    reg.create_user(User(id="admin1", tenant_id="tenant-a", email="adm@x.com", role="admin"))
    registry = build_registry()
    registry.register(TenantRegistry, reg)  # type: ignore[type-abstract]
    registry.register(AuditLogRepository, InMemoryAuditLogRepository())  # type: ignore[type-abstract]
    if msvc is not None:
        registry.register(LongTermMemoryService, msvc)
    settings = Settings(
        env="test",
        auth_jwt_secret=JWT_SECRET,
        tenant_tokens={ADMIN_TOKEN: "tenant-a"},
        login_rate_per_minute=acct_rate,
        login_ip_rate_per_minute=ip_rate,
        login_max_concurrent_verifies=max_verifies,
        _env_file=None,  # type: ignore[call-arg]
    )
    app = create_app(settings=settings, registry=registry)
    return app, TestClient(app), reg


def _bearer(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


def _jwt(user_id: str, tenant_id: str = "tenant-a") -> str:
    return issue_access_token(
        tenant_id=tenant_id, user_id=user_id, secret=JWT_SECRET, ttl_seconds=3600
    )


def _req(app: FastAPI, token: str) -> Request:
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/v1/chat/memories/status",
        "raw_path": b"/api/v1/chat/memories/status",
        "query_string": b"",
        "headers": [(b"authorization", f"Bearer {token}".encode("latin-1"))],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
        "app": app,
    }
    return Request(scope)


# --- #1137.1 Invite deactivation bypass -------------------------------------------------------


def test_deactivated_invited_user_cannot_accept_via_outstanding_invite() -> None:
    client, reg, app = _build_app()
    _ = app
    admin = _bearer(ADMIN_TOKEN)
    invited = client.post(
        "/api/v1/admin/invitations", json={"email": "new@x.com", "role": "editor"}, headers=admin
    )
    assert invited.status_code == 201
    inv_token = invited.json()["token"]
    uid = invited.json()["user_id"]

    deact = client.post(f"/api/v1/admin/users/{uid}/deactivate", headers=admin)
    assert deact.status_code == 200
    assert reg.get_invitation_by_token(hash_token(inv_token)) is None

    # Even if an outstanding invite row exists (e.g. created concurrently / not yet purged),
    # accept-invite refuses because the user is no longer status='invited'.
    reg.create_invitation(
        Invitation(
            id="inv-outstanding",
            tenant_id="tenant-a",
            user_id=uid,
            email="new@x.com",
            token_sha256=hash_token("outstanding-token"),  # pragma: allowlist secret
            expires_at=datetime.now(UTC) + timedelta(hours=24),
        )
    )
    resp = client.post(
        "/api/v1/auth/accept-invite",
        json={"token": "outstanding-token", "password": NEW_PW},
    )
    assert resp.status_code == 400
    u = reg.get_user("tenant-a", uid)
    assert u is not None and u.status == "deactivated" and u.password_hash is None


def _build_app() -> tuple[TestClient, InMemoryTenantRegistry, FastAPI]:
    app, client, reg = _build()
    return client, reg, app


def test_accept_invite_rejects_expired_invite_direct_and_via_route() -> None:
    client, reg, _app = _build_app()
    reg.create_user(User(id="uexp", tenant_id="tenant-a", email="exp@x.com", status="invited"))
    reg.create_invitation(
        Invitation(
            id="inv-exp",
            tenant_id="tenant-a",
            user_id="uexp",
            email="exp@x.com",
            token_sha256=hash_token("exp-token"),  # pragma: allowlist secret
            expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
    )
    assert (
        client.post(
            "/api/v1/auth/accept-invite",
            json={"token": "exp-token", "password": NEW_PW},
        ).status_code
        == 400
    )
    assert not reg.accept_invitation("tenant-a", "uexp", "inv-exp", hash_password(NEW_PW))
    assert reg.invitations["inv-exp"].accepted_at is None


# --- #1137.2 Login scrypt memory DoS -----------------------------------------------------------


def test_login_password_over_256_rejected_before_scrypt_or_throttle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, client, _reg = _build()
    calls: list[str] = []
    real_verify = verify_password

    def spy(password: str, stored: str | None) -> bool:
        calls.append(password)
        return real_verify(password, stored)

    monkeypatch.setattr(auth_mod, "verify_password", spy)
    limiter = app.state.login_ip_limiter
    before_buckets = dict(limiter._buckets)  # noqa: SLF001

    resp = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": "tenant-a", "email": "alice@x.com", "password": "x" * 257},
    )
    assert resp.status_code == 422
    assert calls == []
    assert dict(limiter._buckets) == before_buckets  # noqa: SLF001

    # Exactly 256 chars is allowed through to verification (fails auth, not schema).
    ok = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": "tenant-a", "email": "alice@x.com", "password": "y" * 256},
    )
    assert ok.status_code == 401
    assert calls == ["y" * 256]


def test_login_non_blocking_semaphore_returns_429_instead_of_pinning_thread() -> None:
    app, client, _reg = _build()
    sem = threading.BoundedSemaphore(2)
    app.state.login_verify_semaphore = sem
    assert sem.acquire(blocking=False)
    assert sem.acquire(blocking=False)

    start = time.perf_counter()
    resp = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": "tenant-a", "email": "alice@x.com", "password": PW},
    )
    elapsed = time.perf_counter() - start
    assert resp.status_code == 429
    assert resp.headers.get("Retry-After") == "1"
    assert elapsed < 1.0  # did NOT block waiting for a permit

    # Releasing permits restores normal logins and permits are fully released afterwards.
    sem.release()
    sem.release()
    ok = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": "tenant-a", "email": "alice@x.com", "password": PW},
    )
    assert ok.status_code == 200
    assert sem.acquire(blocking=False) and sem.acquire(blocking=False)  # no permit leak
    sem.release()
    sem.release()


def test_per_ip_throttle_enforced_before_semaphore_and_decoy_scrypt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, client, _reg = _build(ip_rate=2)
    calls: list[str] = []

    def fake_verify(password: str, stored: str | None) -> bool:
        calls.append(password)
        return True

    monkeypatch.setattr(auth_mod, "verify_password", fake_verify)
    codes = [
        client.post(
            "/api/v1/auth/login",
            json={"tenant_id": "tenant-a", "email": f"u{i}@x.com", "password": "wrong-pw"},
        ).status_code
        for i in range(2)
    ]
    assert codes == [401, 401]
    # Exhaust the semaphore too: IP throttle must fire first (limiter 429 + its Retry-After),
    # and no further decoy scrypt verification may run.
    sem = app.state.login_verify_semaphore
    assert sem.acquire(blocking=False)
    assert sem.acquire(blocking=False)
    calls.clear()
    throttled = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": "tenant-a", "email": "third@x.com", "password": "wrong-pw"},
    )
    assert throttled.status_code == 429
    assert "Retry-After" in throttled.headers
    assert "too many login attempts" in throttled.json()["detail"]
    assert calls == []
    sem.release()
    sem.release()


def test_login_semaphore_permit_released_on_failed_verification() -> None:
    app, client, _reg = _build()
    bad = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": "tenant-a", "email": "alice@x.com", "password": "wrong-pw"},
    )
    assert bad.status_code == 401
    sem = app.state.login_verify_semaphore
    assert sem.acquire(blocking=False)
    assert sem.acquire(blocking=False)  # 2 permits still free -> none leaked
    sem.release()
    sem.release()


def test_concurrent_logins_never_exceed_memory_safe_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    app, _client, _reg = _build(max_verifies=2)
    client = TestClient(app)
    lock = threading.Lock()
    active = 0
    peak = 0

    def slow_verify(password: str, stored: str | None) -> bool:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            time.sleep(0.05)  # widen window so uncapped overlap would be observed
            return verify_password(password, stored)
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(auth_mod, "verify_password", slow_verify)

    def attempt(i: int) -> int:
        email = "alice@x.com" if i % 2 == 0 else f"unknown{i}@x.com"
        return int(
            client.post(
                "/api/v1/auth/login",
                json={"tenant_id": "tenant-a", "email": email, "password": PW},
            ).status_code
        )

    with ThreadPoolExecutor(max_workers=10) as pool:
        codes = list(pool.map(attempt, range(12)))

    assert peak <= 2, f"peak concurrent scrypt verifications was {peak}, expected <= 2"
    assert set(codes) <= {200, 401, 429}
    assert 401 in codes  # some verifications ran under the cap; overflow got 429, never hung
    # A sequential login after the burst runs without contention and succeeds.
    seq = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": "tenant-a", "email": "alice@x.com", "password": PW},
    )
    assert seq.status_code == 200


# --- #1137.3 Session invalidation on password reset -------------------------------------------


def test_password_reset_revokes_existing_and_legacy_jwts() -> None:
    _app, client, _reg = _build()
    token = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": "tenant-a", "email": "alice@x.com", "password": PW},
    ).json()["access_token"]
    legacy_no_tv = _jwt("u1")

    assert client.get("/api/v1/auth/me", headers=_bearer(token)).status_code == 200
    assert client.get("/api/v1/auth/me", headers=_bearer(legacy_no_tv)).status_code == 200

    reset = client.post(
        "/api/v1/admin/users/u1/password",
        json={"password": NEW_PW},
        headers=_bearer(ADMIN_TOKEN),
    )
    assert reset.status_code == 204

    # Old login JWT and pre-upgrade (no tv claim) JWT both revoked immediately.
    assert client.get("/api/v1/auth/me", headers=_bearer(token)).status_code == 401
    assert client.get("/api/v1/auth/me", headers=_bearer(legacy_no_tv)).status_code == 401

    # Old password fails login; new password mints a working JWT at the new token_version.
    assert (
        client.post(
            "/api/v1/auth/login",
            json={"tenant_id": "tenant-a", "email": "alice@x.com", "password": PW},
        ).status_code
        == 401
    )
    new_login = client.post(
        "/api/v1/auth/login",
        json={"tenant_id": "tenant-a", "email": "alice@x.com", "password": NEW_PW},
    )
    assert new_login.status_code == 200
    new_token = new_login.json()["access_token"]
    assert client.get("/api/v1/auth/me", headers=_bearer(new_token)).status_code == 200


# --- #1141.3 Tracker principal scoping ---------------------------------------------------------


class _HashEmbedder:
    def embed(self, texts: list[str]) -> list[list[float]]:
        return [[1.0] + [0.0] * 31 for _ in texts]


class _LearnLLM:
    def complete(self, prompt: str) -> str:
        return '{"memory": [{"text": "Viviana wurde am 14.03.2019 eingebürgert"}]}'


def test_memory_tracker_status_errors_stats_and_suppression_are_principal_scoped() -> None:
    msvc = Mem0LongTermMemoryService(
        store=InMemoryLongTermMemoryStore(),
        llm_factory=_LearnLLM,
        embedder=_HashEmbedder(),
        tracker=MemoryStatusTracker(),
    )
    app, client, reg = _build(msvc=msvc)
    reg.create_user(User(id="u3", tenant_id="tenant-b", email="c@x.com", role="viewer"))
    t_u1, t_u2, t_u3 = _jwt("u1"), _jwt("u2"), _jwt("u3", "tenant-b")

    # Record errors/stats into each principal's tracker via DI dependency.
    deps.get_memory_status_tracker(_req(app, t_u1)).record_success(7)
    deps.get_memory_status_tracker(_req(app, t_u1)).record_error("tenant-a-u1 private DB error")
    deps.get_memory_status_tracker(_req(app, t_u3)).record_error("tenant-b-u3 private LLM error")

    s1 = client.get("/api/v1/chat/memories/status", headers=_bearer(t_u1)).json()
    s2 = client.get("/api/v1/chat/memories/status", headers=_bearer(t_u2)).json()
    s3 = client.get("/api/v1/chat/memories/status", headers=_bearer(t_u3)).json()

    assert s1["last_error"] == "tenant-a-u1 private DB error" and s1["total_saved"] == 7
    assert s2["last_error"] is None and s2["total_saved"] == 0  # same tenant, other user: no leak
    assert s3["last_error"] == "tenant-b-u3 private LLM error" and s3["total_saved"] == 0

    # Suppression isolation: u2 suppresses Q&A turn T -> u1's DI service learning is NOT blocked.
    q = "Wann hat Viviana die deutsche Staatsbürgerschaft erhalten?"
    a = "Viviana erhielt die deutsche Staatsbürgerschaft am 14.03.2019."
    body = {"question": q, "answer": a}
    forget_u2 = client.post("/api/v1/chat/memories/forget-turn", json=body, headers=_bearer(t_u2))
    assert forget_u2.status_code == 200

    req_u1 = _req(app, t_u1)
    svc_u1 = deps.get_long_term_memory_service(req_u1)
    assert isinstance(svc_u1, Mem0LongTermMemoryService)
    learned = svc_u1.learn_from_turn("tenant-a", "u1", q, a)
    assert len(learned) >= 1, "u2's turn suppression leaked into u1's learning"
    # Unified tracker: svc.tracker and get_memory_status_tracker share the same principal state.
    assert (
        svc_u1.tracker.snapshot()["total_saved"]
        == deps.get_memory_status_tracker(req_u1).snapshot()["total_saved"]
    )

    # u1's own suppression DOES block u1's subsequent DI learning.
    assert (
        client.post(
            "/api/v1/chat/memories/forget-turn", json=body, headers=_bearer(t_u1)
        ).status_code
        == 200
    )
    svc_u1_again = deps.get_long_term_memory_service(req_u1)
    assert isinstance(svc_u1_again, Mem0LongTermMemoryService)
    assert svc_u1_again.learn_from_turn("tenant-a", "u1", q, a) == []
