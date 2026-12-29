"""Per-user server-side UI preferences (#558, EPIC #523).

A small key/value store so UI preferences (documents-list layout, thumbnail size, chat
mode/reasoning, insights sub-tab, ...) sync across devices instead of living in per-browser
localStorage. Scoped to the caller's principal via :func:`preference_subject`: a logged-in user
(or user-bound API token) gets their ``user_id`` bucket; a non-user DB API token gets its own
``token:<token_id>`` bucket so two machine tokens never share preferences; only operator/platform
callers without a user or specific token id fall back to the ``tenant_id`` bucket (#1202).

Any authenticated caller may read and write THEIR OWN preferences - including a viewer (this is not
a privileged action), so the router carries no role write-guard. The store is opaque: the UI owns
the key vocabulary and value shapes; the backend just persists JSON.
"""

from __future__ import annotations

import json
from typing import Annotated, Any

from doktok_contracts.ports import UserPreferenceRepository
from doktok_contracts.schemas import TenantContext
from fastapi import APIRouter, Depends, HTTPException, Response, status

from doktok_api.dependencies import Tenant, get_user_preference_repository

router = APIRouter(prefix="/api/v1/preferences", tags=["preferences"])

Prefs = Annotated[UserPreferenceRepository, Depends(get_user_preference_repository)]

# #1214: viewer-writable store bounds. Real UI keys are short labels/doktok.* strings and
# values are small UI state; 64 KB fits a 100-favorite list with long descriptions easily.
# 300 keys x <=64 KB (plus <=50 keys / <=256 KB per PUT) bounds storage and response size.
_MAX_KEYS_PER_PUT = 50
_MAX_TOTAL_KEYS = 300
_MAX_KEY_LENGTH = 120
_MAX_VALUE_BYTES = 64 * 1024
_MAX_BATCH_BYTES = 256 * 1024
_MAX_NESTING_DEPTH = 8
_RESERVED_KEY_PREFIX = "__"


def preference_subject(tenant: TenantContext) -> str:
    """The ``user_preferences`` subject for this caller's UI-preference bucket (#1202)."""
    if tenant.user_id is not None:
        return tenant.user_id
    if tenant.token_id and tenant.via != "static":
        return f"token:{tenant.token_id}"
    return tenant.tenant_id


def _json_nesting_depth(value: Any) -> int:
    """Container nesting depth of a JSON value (scalars = 0, {} = 1)."""
    if isinstance(value, dict):
        return 1 + max((_json_nesting_depth(v) for v in value.values()), default=0)
    if isinstance(value, list):
        return 1 + max((_json_nesting_depth(v) for v in value), default=0)
    return 0


def _validate_preferences_update(body: dict[str, Any]) -> None:
    if len(body) > _MAX_KEYS_PER_PUT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"at most {_MAX_KEYS_PER_PUT} keys may be updated per request",
        )
    batch_bytes = len(json.dumps(body, separators=(",", ":")))
    if batch_bytes > _MAX_BATCH_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="preference batch payload is too large",
        )
    for key, value in body.items():
        if not isinstance(key, str) or not key or len(key) > _MAX_KEY_LENGTH:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"preference keys must be 1-{_MAX_KEY_LENGTH} characters",
            )
        if key.startswith(_RESERVED_KEY_PREFIX):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="preference keys starting with '__' are reserved",
            )
        if len(json.dumps(value, separators=(",", ":"))) > _MAX_VALUE_BYTES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"preference value for '{key[:40]}' exceeds the 64 KB limit",
            )
        if _json_nesting_depth(value) > _MAX_NESTING_DEPTH:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"preference value nesting depth exceeds {_MAX_NESTING_DEPTH}",
            )


@router.get("")
def get_preferences(tenant: Tenant, prefs: Prefs) -> dict[str, Any]:
    """All of the caller's stored preferences as a ``{key: value}`` map (reserved keys omitted)."""
    rows = prefs.get_all(tenant.tenant_id, preference_subject(tenant))
    return {k: v for k, v in rows.items() if not k.startswith(_RESERVED_KEY_PREFIX)}


@router.put("")
def set_preferences(body: dict[str, Any], tenant: Tenant, prefs: Prefs) -> dict[str, Any]:
    """Merge the given ``{key: value}`` map into the caller's preferences and return the full set.
    Partial: keys not present in ``body`` are left unchanged (use DELETE to remove one).
    Enforces reserved-key, size, key-count and nesting limits (#1214)."""
    _validate_preferences_update(body)
    subject = preference_subject(tenant)
    existing = prefs.get_all(tenant.tenant_id, subject)
    new_key_count = sum(1 for key in body if key not in existing)
    if len(existing) + new_key_count > _MAX_TOTAL_KEYS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"at most {_MAX_TOTAL_KEYS} preference keys may be stored",
        )
    prefs.set_many(tenant.tenant_id, subject, body)
    return prefs.get_all(tenant.tenant_id, subject)


@router.delete("/{key}", status_code=status.HTTP_204_NO_CONTENT)
def delete_preference(key: str, tenant: Tenant, prefs: Prefs) -> Response:
    """Remove one preference (idempotent)."""
    prefs.delete(tenant.tenant_id, preference_subject(tenant), key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
