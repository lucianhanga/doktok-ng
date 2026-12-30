"""Non-sensitive caller identity and posture for any authenticated caller (#1223).

Exposes the resolved RBAC role, audit actor identity, and effective tenant no-egress flag so the
UI can render role-appropriate controls and the no-egress indicator without admin-only settings
reads. Mounted without a role guard; only ``tenant: Tenant`` is required.
"""

from __future__ import annotations

from typing import Annotated

from doktok_contracts.ports import AppSettingsRepository
from doktok_core.audit.logger import actor_identity
from doktok_core.config import Settings
from doktok_core.security.roles import Role, role_at_least
from doktok_core.settings.effective import effective_tenant_no_egress
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from doktok_api import drp_support
from doktok_api.dependencies import (
    Tenant,
    caller_is_drp_operator,
    get_app_settings_repository,
    resolve_caller_role,
)

router = APIRouter(prefix="/api/v1/caller", tags=["caller"])

Repo = Annotated[AppSettingsRepository, Depends(get_app_settings_repository)]


class CallerInfo(BaseModel):
    user_id: str | None
    actor_id: str
    role: str
    no_egress: bool
    platform_admin: bool = False
    drp_operator: bool = False
    maintenance: bool = False


@router.get("/info", response_model=CallerInfo)
def get_caller_info(request: Request, tenant: Tenant, repo: Repo) -> CallerInfo:
    settings: Settings = request.app.state.settings
    role = resolve_caller_role(request, tenant)
    return CallerInfo(
        user_id=tenant.user_id,
        actor_id=actor_identity(tenant),
        role=role.value,
        no_egress=effective_tenant_no_egress(repo, tenant.tenant_id, settings),
        platform_admin=bool(tenant.platform_admin and role_at_least(role, Role.ADMIN)),
        drp_operator=caller_is_drp_operator(request, tenant),
        maintenance=drp_support.maintenance_active(settings.backup_dir),
    )
