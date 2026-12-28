"""Delete all DB rows + files for one tenant. Invoked by clean-tenant.sh (tenant in env).

Tenant id is validated by ``validate_tenant_id`` (strict path-safe allowlist). Tenant-scoped
tables are discovered from ``information_schema`` (base tables in the current schema with a
``tenant_id`` column, minus a reviewed global-only allowlist), ordered children-before-parents
from foreign keys so ~40 tenant tables are wiped instead of a stale 12-table list. Table names
are quoted via ``psycopg.sql.Identifier`` and the tenant id is always a bound ``%s`` parameter.
``app_settings`` keys use exact prefix equality (``left(key, n) = prefix``), not ``LIKE``.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Any

from doktok_core.config import get_settings
from doktok_core.ingestion.layout import FilesystemLayout
from doktok_core.tenants.ids import InvalidTenantId, validate_tenant_id
from doktok_storage_postgres import Database
from psycopg import sql

# Reviewed global tables that must NEVER be wiped by tenant cleanup, even if one ever gained a
# tenant_id column (app_settings is global KV, cleaned separately by exact tenant key prefix).
_GLOBAL_ONLY_TABLES = frozenset({"schema_migrations", "tenants", "app_settings"})

_TENANT_TABLES_SQL = """
    SELECT c.table_schema, c.table_name
    FROM information_schema.columns c
    JOIN information_schema.tables t
      ON t.table_schema = c.table_schema AND t.table_name = c.table_name
    WHERE c.column_name = %s AND t.table_type = %s AND c.table_schema = current_schema()
"""

_FK_EDGES_SQL = """
    SELECT child.relname, parent.relname
    FROM pg_constraint con
    JOIN pg_class child ON child.oid = con.conrelid
    JOIN pg_class parent ON parent.oid = con.confrelid
    JOIN pg_namespace ns ON ns.oid = con.connamespace
    WHERE con.contype = %s AND ns.nspname = current_schema()
"""

_APP_SETTINGS_PREFIX_SQL = "left(key, %s) = %s"


def _children_first(
    tables: list[tuple[str, str]], edges: list[tuple[str, str]]
) -> list[tuple[str, str]]:
    """Order (schema, table) pairs children before parents for foreign-key-safe deletion."""
    by_name = {name: (schema, name) for schema, name in tables}
    names = set(by_name)
    children_of: dict[str, list[str]] = {name: [] for name in names}
    for child, parent in edges:
        if child in names and parent in names and child != parent:
            children_of[parent].append(child)
    ordered: list[tuple[str, str]] = []
    visited: set[str] = set()

    def visit(name: str) -> None:
        if name in visited:
            return
        visited.add(name)
        for child in sorted(children_of[name]):
            visit(child)
        ordered.append(by_name[name])

    for name in sorted(names):
        visit(name)
    return ordered


def _count(conn: Any, query: Any, params: tuple[Any, ...]) -> int:
    row = conn.execute(query, params).fetchone()
    return int(row[0]) if row and row[0] is not None else 0


def main() -> int:
    raw_tenant = os.environ.get("DOKTOK_CLEAN_TENANT", "").strip()
    try:
        tenant = validate_tenant_id(raw_tenant)
    except InvalidTenantId as exc:
        print(str(exc), file=sys.stderr)
        return 2

    settings = get_settings()
    root = Path(settings.files_root).resolve()
    layout = FilesystemLayout(settings.files_root, tenant)
    base_resolved = layout.base.resolve()
    if base_resolved.parent != root or base_resolved == root or layout.base.is_symlink():
        print(f"refusing unsafe tenant files path: {layout.base}", file=sys.stderr)
        return 2

    db = Database(settings.database_url)
    deleted: dict[str, int] = {}
    try:
        with db.connection() as conn, conn.transaction():
            raw_tables = [
                (str(r[0]), str(r[1]))
                for r in conn.execute(_TENANT_TABLES_SQL, ("tenant_id", "BASE TABLE")).fetchall()
                if str(r[1]) not in _GLOBAL_ONLY_TABLES
            ]
            edges = [(str(r[0]), str(r[1])) for r in conn.execute(_FK_EDGES_SQL, ("f",)).fetchall()]
            for schema, table in _children_first(raw_tables, edges):
                ident = sql.Identifier(schema, table)
                count = _count(
                    conn,
                    sql.SQL("SELECT count(*) FROM {} WHERE tenant_id = %s").format(ident),
                    (tenant,),
                )
                conn.execute(
                    sql.SQL("DELETE FROM {} WHERE tenant_id = %s").format(ident), (tenant,)
                )
                deleted[table] = int(count)
            # Tenant-scoped secrets in the global KV store (#719: the tenant's own OpenAI key).
            # Exact prefix comparison avoids LIKE '_' wildcard matching another tenant's keys.
            prefix = f"tenant:{tenant}:"
            params = (len(prefix), prefix)
            key_count = _count(
                conn,
                f"SELECT count(*) FROM app_settings WHERE {_APP_SETTINGS_PREFIX_SQL}",
                params,
            )
            conn.execute(f"DELETE FROM app_settings WHERE {_APP_SETTINGS_PREFIX_SQL}", params)
            deleted["app_settings(tenant-prefix)"] = int(key_count)
    finally:
        db.close()

    nonzero = {t: n for t, n in deleted.items() if n}
    print(f"  database rows deleted: {nonzero or 'none'}")

    existed = layout.base.exists()
    if existed:
        shutil.rmtree(layout.base)
    layout.ensure()
    print(f"  files: {'wiped and folders recreated' if existed else 'created empty folders'}")
    print(f"  storage root: {layout.base}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
