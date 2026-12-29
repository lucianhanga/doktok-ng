"""User authentication: password login -> session JWT (#555, EPIC #523).

``POST /auth/login`` verifies an email/password against the tenant/user registry (#554) and, on
success, mints a short-lived HS256 session token (:mod:`doktok_core.security.sessions`). The token
is then presented as a normal ``Authorization: Bearer <jwt>`` header and resolves through the same
seam as opaque API tokens, so every existing endpoint accepts it with no per-route change.

Local-first posture: login is OPT-IN. With no signing secret configured (neither
``DOKTOK_AUTH_JWT_SECRET`` nor ``DOKTOK_SECRETS_KEY``) the endpoint reports 503 and the static
token paths keep working unchanged. Failures are reported with a single generic message so the API
does not disclose whether an email exists.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from datetime import UTC, datetime
from typing import Annotated

from doktok_contracts.ports import AuditLogRepository, TenantRegistry
from doktok_contracts.schemas import AuditEventType, User
from doktok_core.audit.logger import record_activity, sanitize_audit_text
from doktok_core.security.auth import hash_token
from doktok_core.security.passwords import (
    MAX_PASSWORD_LENGTH,
    hash_password,
    validate_password,
    verify_password,
)
from doktok_core.security.sessions import issue_access_token, session_token_version
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from doktok_api.dependencies import (
    AuthenticatedUser,
    effective_jwt_secret,
    get_audit_repository,
    get_tenant_registry,
)
from doktok_api.ratelimit import RateLimiter

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

Registry = Annotated[TenantRegistry, Depends(get_tenant_registry)]
Audit = Annotated[AuditLogRepository, Depends(get_audit_repository)]

# A valid scrypt digest of a random value, verified against when the email is unknown so that the
# "no such user" path does the same work as the "wrong password" path (no user-enumeration timing
# oracle). Computed once at import.
_DECOY_HASH = hash_password("decoy-password-never-matches")

logger = logging.getLogger("doktok.auth")

_INVALID_CREDENTIALS = "invalid email or password"

# #1212: fixed tenant key for audit rows of unauthenticated failed logins where no user row
# matched. Normal tenant audit queries filter by tenant_id and never see these rows.
_SYSTEM_AUDIT_TENANT = "system"
_FAILED_AUDIT_IP_LIMIT = 6  # failed-login audit DB rows per source IP per minute
_ANON_AUDIT_GLOBAL_LIMIT = 60  # anonymous failed-login audit DB rows globally per minute
_AUDIT_WINDOW_SECONDS = 60.0
_AUDIT_IP_MAP_MAX_KEYS = 10_000


class _FailedLoginAuditThrottle:
    """Bounded monotonic-clock token buckets capping failed-login audit DB writes (#1212)."""

    def __init__(
        self,
        *,
        ip_limit: int = _FAILED_AUDIT_IP_LIMIT,
        global_limit: int = _ANON_AUDIT_GLOBAL_LIMIT,
    ) -> None:
        self._ip_limit = ip_limit
        self._global_limit = global_limit
        self._by_ip: dict[str, deque[float]] = {}
        self._global: deque[float] = deque()
        self._lock = threading.Lock()

    def allow(self, ip: str, *, anonymous: bool) -> bool:
        now = time.monotonic()
        cutoff = now - _AUDIT_WINDOW_SECONDS
        with self._lock:
            while self._global and self._global[0] < cutoff:
                self._global.popleft()
            bucket = self._by_ip.get(ip)
            if bucket is None:
                if len(self._by_ip) >= _AUDIT_IP_MAP_MAX_KEYS:
                    self._evict_stale_locked(cutoff)
                bucket = deque()
                self._by_ip[ip] = bucket
            while bucket and bucket[0] < cutoff:
                bucket.popleft()

            if len(bucket) >= self._ip_limit:
                return False
            if anonymous and len(self._global) >= self._global_limit:
                return False
            bucket.append(now)
            self._by_ip[ip] = bucket
            if anonymous:
                self._global.append(now)
            return True

    def _evict_stale_locked(self, cutoff: float) -> None:
        for key, ts in list(self._by_ip.items()):
            while ts and ts[0] < cutoff:
                ts.popleft()
            if not ts:
                del self._by_ip[key]
        while len(self._by_ip) >= _AUDIT_IP_MAP_MAX_KEYS:
            self._by_ip.pop(next(iter(self._by_ip)))


class LoginRequest(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=128)
    # Plain str (not EmailStr) to avoid pulling in the optional email-validator dependency; the
    # email is only a lookup key here, verified against the stored password. Bounded (F-06): the
    # value feeds a rate-limiter bucket key, so it must not be arbitrarily large.
    email: str = Field(min_length=3, max_length=320)
    # Bounded BEFORE hashing (#1137): an oversized password is rejected with 422 at schema
    # validation, never reaching scrypt or the verification semaphore.
    password: str = Field(min_length=1, max_length=256)


class PublicUser(BaseModel):
    """A user's identity as returned to clients - never includes the credential digest."""

    id: str
    tenant_id: str
    email: str
    display_name: str = ""
    role: str = "viewer"


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: PublicUser


def _public_user(user: User) -> PublicUser:
    """Project a registry ``User`` to its client-safe shape (drops the credential digest)."""
    return PublicUser(
        id=user.id,
        tenant_id=user.tenant_id,
        email=user.email,
        display_name=user.display_name,
        role=user.role,
    )


def _require_login_secret(request: Request) -> str:
    secret = effective_jwt_secret(request.app.state.settings)
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="user login is not configured (set DOKTOK_AUTH_JWT_SECRET)",
        )
    return secret


def _client_ip(request: Request) -> str:
    """The client IP for the login throttle. Honors ``X-Forwarded-For`` ONLY behind a trusted proxy
    (``DOKTOK_TRUSTED_PROXY``); otherwise a client could spoof the header to dodge the per-IP limit.

    The RIGHTMOST element is used (#621, F-10): it is the hop appended by the trusted proxy itself.
    The shipped Caddy overwrites inbound XFF (single trustworthy element); behind an appending
    proxy (e.g. nginx ``proxy_add_x_forwarded_for``) the left side is client-controlled and must be
    ignored, or the per-IP bucket is trivially dodged by rotating spoofed values.
    """
    if getattr(request.app.state.settings, "trusted_proxy", False):
        xff = request.headers.get("X-Forwarded-For")
        if xff:
            return xff.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


def _throttle_login(request: Request, tenant_id: str, email: str) -> None:
    """Pre-auth brute-force throttle (CISO M2): per-IP and per-(tenant, email) token buckets, run
    BEFORE any credential work so a throttled attacker gets no timing/enumeration signal. The
    account bucket key is hashed (F-06): a fixed-size key that never embeds the raw email."""
    checks = (
        (getattr(request.app.state, "login_ip_limiter", None), f"ip:{_client_ip(request)}"),
        (
            getattr(request.app.state, "login_acct_limiter", None),
            f"acct:{hash_token(f'{tenant_id}:{email.strip().lower()}')}",
        ),
    )
    for limiter, key in checks:
        if limiter is None:
            continue
        allowed, retry_after = limiter.allow(key)
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="too many login attempts; please wait and try again",
                headers={"Retry-After": str(retry_after)},
            )


def _audit_login(
    audit: AuditLogRepository,
    request: Request,
    email: str,
    *,
    ok: bool,
    user: User | None,
    requested_tenant: str = "",
) -> None:
    """Record a login outcome without trusting any unverified caller-supplied identity (#1212).

    - Success: tenant and actor come from the verified ``user`` row.
    - Failure with a matched user: recorded in ``user.tenant_id`` with ``actor=user.id``.
    - Failure with NO matched user: never touches the caller's ``tenant_id``; recorded under the
      fixed ``"system"`` tenant key with ``actor="anonymous"`` and throttled per IP + globally.
    """
    ip = sanitize_audit_text(_client_ip(request), 64)  # never the password
    if ok and user is not None:
        record_activity(
            audit,
            sanitize_audit_text(user.tenant_id, 64) or _SYSTEM_AUDIT_TENANT,
            AuditEventType.AUTH_LOGIN_SUCCEEDED,
            actor=sanitize_audit_text(user.id, 64) or "user",
            actor_kind="user",
            description="Login succeeded",
            details={"email": sanitize_audit_text(user.email, 120), "ip": ip},
        )
        return

    throttle = getattr(request.app.state, "failed_login_audit_throttle", None)
    if throttle is None:
        throttle = _FailedLoginAuditThrottle()
        request.app.state.failed_login_audit_throttle = throttle
    if not throttle.allow(ip, anonymous=user is None):
        return

    if user is not None:
        safe_uid = sanitize_audit_text(user.id, 64) or "user"
        details: dict[str, object] = {
            "attempted_email": sanitize_audit_text(email, 120),
            "attempted_tenant": sanitize_audit_text(requested_tenant, 64),
            "ip": ip,
        }
        record_activity(
            audit,
            sanitize_audit_text(user.tenant_id, 64) or _SYSTEM_AUDIT_TENANT,
            AuditEventType.AUTH_LOGIN_FAILED,
            actor=safe_uid,
            actor_kind="user",
            description="Login failed",
            details=details,
        )
        return

    record_activity(
        audit,
        _SYSTEM_AUDIT_TENANT,
        AuditEventType.AUTH_LOGIN_FAILED,
        actor="anonymous",
        actor_kind="system",
        description="Login failed",
        details={
            "attempted_email": sanitize_audit_text(email, 120),
            "attempted_tenant": sanitize_audit_text(requested_tenant, 64),
            "ip": ip,
        },
    )


class AuthConfig(BaseModel):
    login_enabled: bool


@router.get("/config", response_model=AuthConfig)
def auth_config(request: Request) -> AuthConfig:
    """Whether password login is available (a signing secret is configured). Unauthenticated, so the
    SPA can decide up front to show the login screen vs. run in proxy-injected/token-free mode."""
    return AuthConfig(login_enabled=bool(effective_jwt_secret(request.app.state.settings)))


@router.post("/login", response_model=LoginResponse)
def login(request: Request, body: LoginRequest, registry: Registry, audit: Audit) -> LoginResponse:
    """Authenticate an email/password and return a session JWT for the tenant/user."""
    secret = _require_login_secret(request)
    _throttle_login(request, body.tenant_id, body.email)  # 429 before any credential work
    user = registry.get_user_by_email(body.tenant_id, body.email)
    # Always run a verification (decoy when the user is unknown or has no password) so the response
    # time does not reveal whether the account exists. Cap concurrent memory-hard verifications so
    # login cannot exhaust the sync worker pool.
    stored = user.password_hash if user else None
    # Non-blocking bounded acquire (#1137): waiting on a blocking semaphore in Starlette's sync
    # threadpool lets a cross-IP login flood pin all 40 sync worker threads. Overflow gets an
    # immediate 429 + Retry-After before any memory-hard scrypt work runs.
    semaphore = request.app.state.login_verify_semaphore
    if not semaphore.acquire(blocking=False):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="login is busy; please retry shortly",
            headers={"Retry-After": "1"},
        )
    try:
        password_ok = verify_password(body.password, stored or _DECOY_HASH)
    finally:
        semaphore.release()
    if user is None or not password_ok or user.status != "active":
        # Only attribute to a tenant when the account actually matched; an inactive/locked user's
        # wrong password is still verified against THAT user's row in user.tenant_id (#1212).
        _audit_login(
            audit,
            request,
            body.email,
            ok=False,
            user=user if user is not None else None,
            requested_tenant=body.tenant_id,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=_INVALID_CREDENTIALS,
            headers={"WWW-Authenticate": "Bearer"},
        )
    settings = request.app.state.settings
    ttl = settings.auth_access_ttl_seconds
    token = issue_access_token(
        tenant_id=user.tenant_id,
        user_id=user.id,
        secret=secret,
        ttl_seconds=ttl,
        token_version=session_token_version(registry, user.tenant_id, user.id),
    )
    _audit_login(audit, request, body.email, ok=True, user=user)
    return LoginResponse(access_token=token, expires_in=ttl, user=_public_user(user))


class AcceptInviteRequest(BaseModel):
    token: str = Field(min_length=1, max_length=256)
    password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)
    display_name: str | None = None


@router.post("/accept-invite", response_model=PublicUser)
def accept_invite(body: AcceptInviteRequest, registry: Registry, audit: Audit) -> PublicUser:
    """Accept a tenant invitation (#557): validate the one-time token, set the password, and
    activate the user. Public (no auth) - the invite token is the credential. A single generic
    error avoids disclosing whether a token exists."""
    try:
        validate_password(body.password)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    invalid = HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST, detail="invalid or expired invitation"
    )
    inv = registry.get_invitation_by_token(hash_token(body.token))
    if inv is None or inv.accepted_at is not None or inv.expires_at <= datetime.now(UTC):
        raise invalid
    user = registry.get_user(inv.tenant_id, inv.user_id)
    if user is None or user.status != "invited":
        # Only a user still in the invited lifecycle state may activate via invite (#1137); a
        # deactivated user whose invitation is still outstanding must never be re-activated.
        raise invalid
    # F-36 (#648): claim + password-set + activation as ONE unit - a concurrent accept that also
    # passed the pre-check loses the conditional claim and gets the same generic error.
    if not registry.accept_invitation(
        inv.tenant_id, inv.user_id, inv.id, hash_password(body.password)
    ):
        raise invalid
    record_activity(
        audit,
        inv.tenant_id,
        AuditEventType.USER_INVITE_ACCEPTED,
        actor=inv.user_id,
        actor_kind="user",
        record_kind="user",
        record_id=inv.user_id,
        description=f'Invitation accepted by "{user.email}"',
        details={"user_id": inv.user_id},
    )
    activated = registry.get_user(inv.tenant_id, inv.user_id)
    assert activated is not None
    return _public_user(activated)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=MAX_PASSWORD_LENGTH)


class ChangePasswordResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: PublicUser


_CHANGE_PW_USER_PER_MIN = 10
_CHANGE_PW_IP_PER_MIN = 20


def _throttle_change_password(request: Request, user_id: str) -> None:
    """Bound online brute-force of current_password from a hijacked session (#1204).

    Token-bucket limiters live on ``app.state`` (lazy-init so unit tests need no main.py setup)
    and run BEFORE any memory-hard scrypt verification. Failures and successes both count.
    """
    limiters = (
        ("change_pw_user_limiter", _CHANGE_PW_USER_PER_MIN, f"user:{user_id}"),
        ("change_pw_ip_limiter", _CHANGE_PW_IP_PER_MIN, f"ip:{_client_ip(request)}"),
    )
    for attr, per_min, key in limiters:
        limiter = getattr(request.app.state, attr, None)
        if limiter is None:
            limiter = RateLimiter(per_min)
            setattr(request.app.state, attr, limiter)
        allowed, retry_after = limiter.allow(key)
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="too many password change attempts; please wait and try again",
                headers={"Retry-After": str(retry_after)},
            )


@router.post("/change-password", response_model=ChangePasswordResponse)
def change_password(
    request: Request,
    body: ChangePasswordRequest,
    caller: AuthenticatedUser,
    registry: Registry,
    audit: Audit,
) -> ChangePasswordResponse:
    """Change the authenticated user's own password and keep THIS session signed in (#1204).

    Verifies ``current_password`` against the stored scrypt digest (400 on mismatch so the SPA's
    global 401 handler never logs the caller out), applies the same length policy as admin resets,
    and bumps ``token_version`` via ``set_user_password`` so all OTHER sessions are revoked. The
    fresh JWT minted at the new ``token_version`` is returned to the current session.
    """
    secret = _require_login_secret(request)
    assert caller.user_id is not None  # guaranteed by require_user
    user = registry.get_user(caller.tenant_id, caller.user_id)
    if user is None or user.status != "active":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="user is not active",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        validate_password(body.new_password)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc
    _throttle_change_password(request, user.id)
    full = registry.get_user_by_email(caller.tenant_id, user.email)
    stored = full.password_hash if full else None
    semaphore = getattr(request.app.state, "login_verify_semaphore", None)
    acquired = False
    if semaphore is not None:
        if not semaphore.acquire(blocking=False):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="password verification is busy; please retry shortly",
                headers={"Retry-After": "1"},
            )
        acquired = True
    try:
        password_ok = verify_password(body.current_password, stored)
    finally:
        if acquired and semaphore is not None:
            semaphore.release()
    if not password_ok:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="current password is incorrect",
        )
    registry.set_user_password(caller.tenant_id, user.id, hash_password(body.new_password))
    version = session_token_version(registry, user.tenant_id, user.id)
    settings = request.app.state.settings
    ttl = settings.auth_access_ttl_seconds
    token = issue_access_token(
        tenant_id=user.tenant_id,
        user_id=user.id,
        secret=secret,
        ttl_seconds=ttl,
        token_version=version,
    )
    record_activity(
        audit,
        user.tenant_id,
        AuditEventType.USER_PASSWORD_CHANGED,
        actor=user.id,
        actor_kind="user",
        record_kind="user",
        record_id=user.id,
        description="Own password changed",
        details={"user_id": user.id},
    )
    updated = registry.get_user(user.tenant_id, user.id) or user
    return ChangePasswordResponse(access_token=token, expires_in=ttl, user=_public_user(updated))


@router.get("/me", response_model=PublicUser)
def me(request: Request, caller: AuthenticatedUser, registry: Registry) -> PublicUser:
    """The caller's identity. Requires a user-scoped credential (session JWT or user API token)."""
    assert caller.user_id is not None  # guaranteed by require_user
    user = registry.get_user(caller.tenant_id, caller.user_id)
    if user is None:
        # A validly-signed token for a user that no longer exists (deleted between calls).
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="user no longer exists",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return _public_user(user)
