"""P3 security regression tests (#1137, #1141): scrypt bounds, sessions, in-memory registry."""

from __future__ import annotations

import base64
import hashlib
import time
from datetime import UTC, datetime, timedelta

import pytest
from doktok_contracts.schemas import Invitation, Tenant, User
from doktok_core.config import Settings
from doktok_core.security.auth import hash_token
from doktok_core.security.inmemory import InMemoryTenantRegistry
from doktok_core.security.passwords import hash_password, verify_password
from doktok_core.security.sessions import (
    decode_access_token,
    issue_access_token,
    session_token_version,
)

JWT_SECRET = "test-only-secret-key-at-least-32-bytes"  # pragma: allowlist secret
PW = "correct-horse-battery"  # pragma: allowlist secret


def _make_hash_with_params(password: str, n: int, r: int, p: int) -> str:
    salt = b"0123456789abcdef"
    dk = hashlib.scrypt(
        password.encode(), salt=salt, n=n, r=r, p=p, dklen=32, maxmem=256 * 1024 * 1024
    )
    salt_b64 = base64.urlsafe_b64encode(salt).decode("ascii")
    dk_b64 = base64.urlsafe_b64encode(dk).decode("ascii")
    return f"scrypt${n}${r}${p}${salt_b64}${dk_b64}"


def test_login_default_concurrency_cap_is_two() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    assert settings.login_max_concurrent_verifies == 2


def test_scrypt_legitimate_verify_benchmark_and_stored_param_compat() -> None:
    current = hash_password(PW)
    legacy = _make_hash_with_params(PW, 2**14, 8, 1)
    start = time.perf_counter()
    assert verify_password(PW, current) is True
    current_ms = (time.perf_counter() - start) * 1000
    assert verify_password(PW, legacy) is True  # pre-change N=2^14 hashes keep verifying
    assert not verify_password("wrong-password", current)
    # Sanity bound: interactive verification must remain well under 2s even on slow CI.
    assert current_ms < 2000


@pytest.mark.parametrize(
    "stored",
    [
        "scrypt$1073741824$8$1$c2FsdA==$" + "A" * 43,  # N=2^30 (128 GiB) rejected pre-scrypt
        "scrypt$1000$8$1$c2FsdA==$" + "A" * 43,  # not a power of two
        "scrypt$131072$0$1$c2FsdA==$" + "A" * 43,  # r=0
        "scrypt$131072$8$0$c2FsdA==$" + "A" * 43,  # p=0
        "scrypt$131072$4096$1$c2FsdA==$" + "A" * 43,  # r exceeds bound / maxmem
        "scrypt$131072$8$1024$c2FsdA==$" + "A" * 43,  # p exceeds bound
    ],
)
def test_verify_password_rejects_hostile_digest_parameters_fast(stored: str) -> None:
    start = time.perf_counter()
    assert verify_password(PW, stored) is False
    assert time.perf_counter() - start < 0.5  # no 128 MiB+ allocation or KDF run


def test_verify_password_bounds_absurd_password_input_length() -> None:
    stored = hash_password(PW)
    assert verify_password("x" * 5000, stored) is False


def test_session_token_version_roundtrip_and_legacy_default() -> None:
    tok = issue_access_token(
        tenant_id="t1", user_id="u1", secret=JWT_SECRET, ttl_seconds=60, token_version=4
    )
    res = decode_access_token(tok, secret=JWT_SECRET)
    assert res is not None and res.token_version == 4

    legacy = issue_access_token(tenant_id="t1", user_id="u1", secret=JWT_SECRET, ttl_seconds=60)
    legacy_res = decode_access_token(legacy, secret=JWT_SECRET)
    assert legacy_res is not None and legacy_res.token_version is None


def test_session_token_version_helper_falls_back_for_minimal_registry() -> None:
    class Minimal:
        pass

    assert session_token_version(Minimal(), "t1", "u1") == 0  # type: ignore[arg-type]


def _invited_registry() -> tuple[InMemoryTenantRegistry, str]:
    reg = InMemoryTenantRegistry()
    reg.create_tenant(Tenant(id="t1", name="T1"))
    reg.create_user(User(id="u1", tenant_id="t1", email="u1@x.com", status="invited"))
    raw = "invite-plaintext-token"  # pragma: allowlist secret
    reg.create_invitation(
        Invitation(
            id="inv1",
            tenant_id="t1",
            user_id="u1",
            email="u1@x.com",
            token_sha256=hash_token(raw),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )
    return reg, raw


def test_inmemory_set_user_status_deactivation_revokes_unaccepted_invites() -> None:
    reg, raw = _invited_registry()
    reg.set_user_status("t1", "u1", "deactivated")
    assert reg.get_invitation_by_token(hash_token(raw)) is None
    assert reg.accept_invitation("t1", "u1", "inv1", "scrypt$new") is False
    user = reg.get_user("t1", "u1")
    assert user is not None and user.status == "deactivated"


def test_inmemory_accept_invitation_rejects_deactivated_user_even_with_live_invite() -> None:
    # Outstanding invite created AFTER deactivation (or left by a custom path): claim must still
    # fail and leave user status/password untouched.
    reg, _raw = _invited_registry()
    reg.set_user_status("t1", "u1", "deactivated")
    reg.create_invitation(
        Invitation(
            id="inv2",
            tenant_id="t1",
            user_id="u1",
            email="u1@x.com",
            token_sha256=hash_token("second-token"),  # pragma: allowlist secret
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )
    assert reg.accept_invitation("t1", "u1", "inv2", "scrypt$attacker") is False
    assert reg.invitations["inv2"].accepted_at is None
    user = reg.get_user("t1", "u1")
    assert user is not None and user.status == "deactivated" and user.password_hash is None


def test_inmemory_accept_invitation_enforces_expiry_and_tenant_user_binding() -> None:
    reg, _raw = _invited_registry()
    reg.invitations["inv1"] = reg.invitations["inv1"].model_copy(
        update={"expires_at": datetime.now(UTC) - timedelta(seconds=1)}
    )
    assert reg.accept_invitation("t1", "u1", "inv1", "scrypt$new") is False
    assert reg.invitations["inv1"].accepted_at is None

    # Expiry boundary in the future works, wrong user/tenant does not.
    reg.invitations["inv1"] = reg.invitations["inv1"].model_copy(
        update={"expires_at": datetime.now(UTC) + timedelta(minutes=5)}
    )
    assert reg.accept_invitation("t2", "u1", "inv1", "scrypt$new") is False
    assert reg.accept_invitation("t1", "u2", "inv1", "scrypt$new") is False


def test_inmemory_password_change_bumps_token_version_status_change_does_not() -> None:
    reg, _raw = _invited_registry()
    assert reg.get_token_version("t1", "u1") == 0
    assert session_token_version(reg, "t1", "u1") == 0
    reg.set_user_password("t1", "u1", hash_password(PW))
    assert reg.get_token_version("t1", "u1") == 1
    reg.set_user_status("t1", "u1", "deactivated")
    reg.set_user_status("t1", "u1", "active")
    # Lifecycle state itself is checked live; status flip does not rotate password version.
    assert reg.get_token_version("t1", "u1") == 1
