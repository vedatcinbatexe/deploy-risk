"""PostgreSQL connector.

DeployRisk only ever *reads* customer environments. Every connection opened
here is forced into read-only mode at the session level, whatever privileges
the role has.
"""

from __future__ import annotations

from dataclasses import dataclass

import psycopg
from psycopg.conninfo import conninfo_to_dict

type PgConnection = psycopg.Connection[tuple[object, ...]]

_REDACTED = "***"  # shown instead of a password


@dataclass(frozen=True)
class ServerInfo:
    """What we learn about a target database when connecting."""

    server_version: str
    database: str
    current_user: str
    session_read_only: bool
    role_can_write: bool


def connect_readonly(dsn: str, *, connect_timeout: int = 10) -> PgConnection:
    """Open a connection whose session is read-only.

    `default_transaction_read_only` is set through the startup options, so it
    applies before any statement runs.
    """
    conn = psycopg.connect(
        dsn,
        connect_timeout=connect_timeout,
        options="-c default_transaction_read_only=on",
        application_name="deployrisk",
    )
    conn.read_only = True
    return conn


_ROLE_CAN_WRITE_SQL = """
SELECT
    r.rolsuper
    OR EXISTS (
        SELECT 1
        FROM information_schema.table_privileges p
        WHERE p.grantee = current_user
          AND p.privilege_type IN ('INSERT', 'UPDATE', 'DELETE', 'TRUNCATE')
    )
    OR pg_has_role(current_user, 'pg_write_all_data', 'MEMBER')
FROM pg_roles r
WHERE r.rolname = current_user
"""


def server_info(conn: PgConnection) -> ServerInfo:
    """Collect basic facts about the server and the connected role."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT current_setting('server_version'), current_database(), current_user, "
            "current_setting('transaction_read_only')"
        )
        row = cur.fetchone()
        if row is None:  # pragma: no cover - a scalar SELECT always returns one row
            raise RuntimeError("server_info query returned no row")
        version, database, user, ro = row

        cur.execute(_ROLE_CAN_WRITE_SQL)
        write_row = cur.fetchone()
        can_write = bool(write_row[0]) if write_row else False

    return ServerInfo(
        server_version=str(version),
        database=str(database),
        current_user=str(user),
        session_read_only=(ro == "on"),
        role_can_write=can_write,
    )


def redact_dsn(dsn: str) -> str:
    """Return a DSN safe to print: the password is never shown."""
    try:
        parts = conninfo_to_dict(dsn)
    except psycopg.ProgrammingError:
        return "<invalid dsn>"
    if "password" in parts:
        parts["password"] = _REDACTED
    keys = ("user", "password", "host", "port", "dbname")
    return " ".join(f"{k}={parts[k]}" for k in keys if parts.get(k) is not None)
