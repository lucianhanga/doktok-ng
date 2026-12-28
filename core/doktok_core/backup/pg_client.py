"""Run PostgreSQL client tools without exposing the DB password on process argv (#1140 M9).

``ps`` and ``/proc/<pid>/cmdline`` expose argv to other users on the box (or host root/users),
so a ``postgresql://user:secret@host/db`` DSN passed to ``psql``/``pg_dump``/``pg_restore``
leaks the DB password on every invocation. Instead pass a passwordless DSN on argv and carry
the password in ``PGPASSWORD`` in the child environment (never logged).
"""

from __future__ import annotations

import os
import re
from urllib.parse import quote, unquote, urlsplit, urlunsplit

_KW_PASSWORD_RE = re.compile(r"(?:^|\s)password=('(?:[^']|'')*'|\S+)")


def pg_client_connection(database_url: str) -> tuple[str, dict[str, str]]:
    """Return ``(passwordless_dsn, child_env_with_PGPASSWORD)`` for ``database_url``.

    Supports ``postgresql://``/``postgres://`` URLs (percent-decoded password) and libpq keyword
    conninfo strings containing ``password=...``. DSNs without a password are returned unchanged.
    """
    env = dict(os.environ)
    if database_url.startswith(("postgresql://", "postgres://")):
        parts = urlsplit(database_url)
        if parts.password is None:
            return database_url, env
        password = unquote(parts.password)
        user = quote(unquote(parts.username or ""), safe="")
        host = parts.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port = f":{parts.port}" if parts.port else ""
        netloc = f"{user}@{host}{port}" if user else f"{host}{port}"
        dsn = urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
        if password:
            env["PGPASSWORD"] = password
        return dsn, env

    match = _KW_PASSWORD_RE.search(database_url)
    if match:
        raw = match.group(1)
        password = raw[1:-1].replace("''", "'") if raw.startswith("'") else raw
        cleaned = f"{database_url[: match.start()]} {database_url[match.end() :]}".split()
        if password:
            env["PGPASSWORD"] = password
        return " ".join(cleaned), env
    return database_url, env
