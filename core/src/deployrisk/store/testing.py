"""A throw-away store database for tests (core's and the API's)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import psycopg
from psycopg import sql

from deployrisk.store.db import engine_for, upgrade

ADMIN_DSN = os.environ.get(
    "DEPLOYRISK_STORE_ADMIN_DSN", "postgresql://deployrisk:deployrisk@localhost:54320/deployrisk"
)


@contextmanager
def scratch_store(admin_dsn: str = ADMIN_DSN, *, migrate: bool = True) -> Iterator[str]:
    """Create a new database next to ``admin_dsn``'s, migrate it, yield its DSN, drop it.
    Raises ``psycopg.OperationalError`` when the server isn't reachable."""
    name = f"deployrisk_t_{uuid4().hex[:12]}"
    with psycopg.connect(admin_dsn, autocommit=True, connect_timeout=3) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    parts = urlsplit(admin_dsn)
    dsn = urlunsplit(parts._replace(path=f"/{name}"))
    engine = engine_for(dsn)
    try:
        if migrate:
            upgrade(engine)
        yield dsn
    finally:
        engine.dispose()
        with psycopg.connect(admin_dsn, autocommit=True) as conn:
            conn.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
            )
