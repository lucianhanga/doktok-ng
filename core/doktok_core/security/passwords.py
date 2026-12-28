"""Password hashing for user login (#555, EPIC #523).

Uses stdlib :func:`hashlib.scrypt` - a memory-hard KDF - so the app takes on no new dependency
(bcrypt/argon2 are not installed). Each hash embeds its own parameters and a per-password random
salt, encoded as a single self-describing string::

    scrypt$<n>$<r>$<p>$<salt_b64>$<dk_b64>

``verify_password`` re-derives the key with the *stored* parameters (so raising the cost later does
not invalidate existing hashes) and compares in constant time. The plaintext password is never
stored; only this digest is persisted in ``users.password_hash``.
"""

from __future__ import annotations

import base64
import hashlib
import secrets

# Interactive-login cost. n must be a power of two; N*r*p bounds memory (~128 MiB here) and time
# (~100-300 ms per verification on a modern laptop). F-30 (#642): raised to the OWASP-current
# N=2^17 - the old 2^14 made a leaked hash ~8x cheaper to crack per guess. Verifications are
# semaphore-capped (login_max_concurrent_verifies), so peak memory stays bounded. Stored per-hash,
# so pre-change hashes keep verifying with their own parameters.
_N = 2**17
_R = 8
_P = 1
_DKLEN = 32
_SALT_BYTES = 16
_MAXMEM = 256 * 1024 * 1024  # OpenSSL needs maxmem >= 128*N*r (128 MiB here); headroom above.

# Upper bounds on the cost parameters accepted from a stored digest during verification. Stored
# parameters are honored so pre-existing (e.g. N=2^14) and current (N=2^17) hashes keep verifying,
# but a corrupt/hostile digest must not be able to trigger an unbounded allocation. Also caps the
# password input size so direct callers (outside LoginRequest's max_length) cannot pass megabytes.
_MAX_VERIFY_N = 2**18
_MAX_VERIFY_R = 16
_MAX_VERIFY_P = 8
_MAX_VERIFY_INPUT_CHARS = 1024


# Password length policy (NIST SP 800-63B): a meaningful minimum, a generous maximum, and NO
# composition rules (they push users to predictable patterns). The maximum caps the scrypt work an
# attacker-supplied password can force. Applied at every human set-password path (invite accept,
# admin create/reset). Login only VERIFIES, so it never rejects a pre-existing short password.
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128


def validate_password(password: str) -> None:
    """Raise ``ValueError`` if ``password`` violates the length policy (#555 hardening)."""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise ValueError(f"password must be at most {MAX_PASSWORD_LENGTH} characters")


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text.encode("ascii"))


def hash_password(password: str) -> str:
    """Return a self-describing scrypt digest for ``password`` (see module docstring)."""
    if not password:
        raise ValueError("password must not be empty")
    salt = secrets.token_bytes(_SALT_BYTES)
    dk = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=_N, r=_R, p=_P, dklen=_DKLEN, maxmem=_MAXMEM
    )
    return f"scrypt${_N}${_R}${_P}${_b64(salt)}${_b64(dk)}"


def verify_password(password: str, stored: str | None) -> bool:
    """True iff ``password`` matches the ``stored`` digest. Constant-time; never raises on bad args.

    A user with no password set (``stored`` is ``None``/empty) cannot log in with a password - this
    returns ``False`` rather than treating an empty stored hash as a match.
    """
    if not stored or not password or len(password) > _MAX_VERIFY_INPUT_CHARS:
        return False
    try:
        scheme, n_s, r_s, p_s, salt_b64, dk_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        n, r, p = int(n_s), int(r_s), int(p_s)
        if (
            n < 2
            or n > _MAX_VERIFY_N
            or (n & (n - 1)) != 0
            or r < 1
            or r > _MAX_VERIFY_R
            or p < 1
            or p > _MAX_VERIFY_P
            or 128 * n * r > _MAXMEM
        ):
            return False
        salt = _unb64(salt_b64)
        expected = _unb64(dk_b64)
        if not (1 <= len(salt) <= 64) or not (16 <= len(expected) <= 64):
            return False
        candidate = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            dklen=len(expected),
            maxmem=_MAXMEM,
        )
    except (ValueError, TypeError):
        return False
    return secrets.compare_digest(candidate, expected)
