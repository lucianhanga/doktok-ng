"""Path-safe tenant id validation shared by provisioning, layout and maintenance scripts."""

from __future__ import annotations

import re

# A tenant id becomes a filesystem path segment, so it must be path-safe: no separators, no ``..``.
TENANT_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
_TENANT_ID_RE = re.compile(TENANT_ID_PATTERN)


class InvalidTenantId(ValueError):
    """Raised when a caller-supplied tenant id is not path-safe."""


def validate_tenant_id(tenant_id: str) -> str:
    if not _TENANT_ID_RE.match(tenant_id):
        raise InvalidTenantId(
            f"invalid tenant id {tenant_id!r}: must match {TENANT_ID_PATTERN} "
            "(letters, digits, '-', '_'; no path separators)"
        )
    return tenant_id
