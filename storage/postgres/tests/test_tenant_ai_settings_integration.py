"""Integration tests for the Postgres tenant_ai_settings store (epic #708, T1; test* tenants)."""

from __future__ import annotations

from doktok_contracts.schemas import AiPurposeSettings, Tenant, TenantAiSettings
from doktok_storage_postgres import Database, PostgresAppSettingsRepository, PostgresTenantRegistry


def test_tenant_ai_settings_round_trip_and_delete(db: Database) -> None:
    PostgresTenantRegistry(db).create_tenant(Tenant(id="test-tai", name="TAI"))
    repo = PostgresAppSettingsRepository(db)
    assert repo.get_tenant_ai_settings("test-tai") is None

    override = TenantAiSettings(
        pipeline=AiPurposeSettings(provider="openai", model="test-openai-model", num_ctx=8192),
        no_egress=False,
    )
    repo.set_tenant_ai_settings("test-tai", override)
    loaded = repo.get_tenant_ai_settings("test-tai")
    assert loaded is not None
    assert loaded.pipeline is not None and loaded.pipeline.model == "test-openai-model"
    assert loaded.no_egress is False
    assert loaded.rag is None  # partial: unset purposes stay unset

    # Replace wholesale: the pipeline override disappears when not re-sent.
    repo.set_tenant_ai_settings("test-tai", TenantAiSettings(no_egress=True))
    loaded = repo.get_tenant_ai_settings("test-tai")
    assert loaded is not None and loaded.pipeline is None and loaded.no_egress is True

    # Tenant isolation + delete.
    assert repo.get_tenant_ai_settings("test-other") is None
    repo.delete_tenant_ai_settings("test-tai")
    assert repo.get_tenant_ai_settings("test-tai") is None


def test_tenant_openai_key_round_trip_encrypted_and_deleted(db: Database) -> None:
    PostgresTenantRegistry(db).create_tenant(Tenant(id="test-tak", name="TAK"))
    repo = PostgresAppSettingsRepository(db, secrets_key="test-master-key")
    assert repo.get_tenant_openai_api_key("test-tak") == ""

    repo.set_tenant_openai_api_key("test-tak", "sk-tenant-secret")
    assert repo.get_tenant_openai_api_key("test-tak") == "sk-tenant-secret"
    # Encrypted at rest (APP-8): the raw app_settings value is not the plaintext key.
    with db.connection() as conn:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key=%s", ("tenant:test-tak:openai_api_key",)
        ).fetchone()
    assert row is not None and "sk-tenant-secret" not in str(row[0])

    # Tenant isolation + resetting the override drops the key too.
    assert repo.get_tenant_openai_api_key("test-other") == ""
    repo.delete_tenant_ai_settings("test-tak")
    assert repo.get_tenant_openai_api_key("test-tak") == ""


def test_static_token_tenant_without_tenants_row_can_save_ai_override(db: Database) -> None:
    tenant_id = "test-static-ai-1208"
    with db.connection() as conn:
        assert conn.execute("SELECT 1 FROM tenants WHERE id=%s", (tenant_id,)).fetchone() is None

    repo = PostgresAppSettingsRepository(db)
    override = TenantAiSettings(
        pipeline=AiPurposeSettings(provider="openai", model="test-openai-model", num_ctx=8192),
        no_egress=False,
    )
    repo.set_tenant_ai_settings(tenant_id, override)
    loaded = repo.get_tenant_ai_settings(tenant_id)
    assert loaded is not None and loaded.pipeline is not None
    assert loaded.pipeline.model == "test-openai-model" and loaded.no_egress is False

    # Second save for an already-provisioned tenant updates the override without touching name.
    repo.set_tenant_ai_settings(tenant_id, TenantAiSettings(no_egress=True))
    loaded2 = repo.get_tenant_ai_settings(tenant_id)
    assert loaded2 is not None and loaded2.no_egress is True and loaded2.pipeline is None
    tenant_row = PostgresTenantRegistry(db).get_tenant(tenant_id)
    assert tenant_row is not None and tenant_row.id == tenant_id
