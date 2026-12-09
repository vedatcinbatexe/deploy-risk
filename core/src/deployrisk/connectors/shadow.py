"""The shadow database: prod's schema + the patch, applied for real (ARCHITECTURE §3.2).

1. ``pg_dump --schema-only`` of prod, using the read-only role. No data is copied.
2. A fresh, uniquely named database on the shadow server (a server DeployRisk
   owns, never the customer's). The dump is replayed statement by statement.
3. The patch is applied in one transaction, **each statement in its own
   savepoint**: a failing statement is rolled back and recorded, and the next
   one still runs.
4. The result is read with the same catalog reader as test and prod, and the
   database is dropped.

The shadow server's major version must equal prod's; otherwise the result
wouldn't say anything about prod.
"""

from __future__ import annotations

import os
import re
import subprocess
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from deployrisk.connectors.postgres import PgConnection, redact_dsn
from deployrisk.connectors.postgres_catalog import CatalogOptions, snapshot_database
from deployrisk.connectors.sql_patch import Patch, PatchStatement, parse_patch_text
from deployrisk.engine.model import Snapshot
from deployrisk.sql.statements import Action

DB_PREFIX: Final = "deployrisk_shadow_"
_CONCURRENTLY: Final = re.compile(r"\bconcurrently\b\s*", re.IGNORECASE)
_SESSION_SETTINGS: Final = ("statement_timeout", "lock_timeout")


class ShadowError(RuntimeError):
    """The shadow could not be built (not a problem with the patch itself)."""


class Status(StrEnum):
    APPLIED = "applied"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class StatementError:
    sqlstate: str  # e.g. "42P01" undefined_table
    message: str
    line: int  # 1-based line in the patch file, best effort
    detail: str = ""
    hint: str = ""


@dataclass(frozen=True, slots=True)
class AppliedStatement:
    statement: PatchStatement
    status: Status
    error: StatementError | None = None
    note: str = ""  # why it was skipped or rewritten


@dataclass(frozen=True, slots=True)
class ShadowResult:
    snapshot: Snapshot
    statements: tuple[AppliedStatement, ...]
    server_version: str
    restore_errors: tuple[str, ...] = ()  # dump statements that didn't replay

    @property
    def failed(self) -> tuple[AppliedStatement, ...]:
        return tuple(s for s in self.statements if s.status is Status.FAILED)


@dataclass(frozen=True, slots=True)
class ShadowConfig:
    """How to reach the shadow server and how to run pg_dump.

    ``admin_dsn`` must be able to CREATE and DROP databases on the shadow
    server. ``pg_dump`` is the command prefix; the source DSN (without its
    password, which goes through ``PGPASSWORD``) is appended. To use the
    pg_dump inside a container: ``("docker", "exec", "-e", "PGPASSWORD", "pg-shadow",
    "pg_dump")``.
    """

    admin_dsn: str
    pg_dump: Sequence[str] = ("pg_dump",)
    catalog: CatalogOptions = field(default_factory=CatalogOptions)
    statement_timeout: str = "60s"
    lock_timeout: str = "10s"
    dump_timeout_s: float = 300.0


# ---------------------------------------------------------------------------------------
def build_shadow(
    config: ShadowConfig,
    *,
    source_dsn: str,
    source_conn: PgConnection,
    patch: Patch,
    environment: str = "shadow",
) -> ShadowResult:
    """Copy the source's schema into a new shadow database, apply the patch, snapshot it."""
    source_major = _major(source_conn)
    dump = dump_schema(config, source_dsn)
    with _admin(config) as admin:
        shadow_major = _major(admin)
        if shadow_major != source_major:
            raise ShadowError(
                f"shadow server is PostgreSQL {shadow_major}, source is {source_major}; "
                "they must match"
            )
        version = str(admin.info.server_version)
        with _temporary_database(config, admin) as dsn:
            restore_errors = _restore(dsn, dump)
            applied = _apply(dsn, patch, config)
            with psycopg.connect(dsn, autocommit=True) as conn:
                snapshot = snapshot_database(
                    conn, environment=environment, ref=patch.source, options=config.catalog
                )
    return ShadowResult(snapshot, tuple(applied), version, tuple(restore_errors))


def dump_schema(config: ShadowConfig, source_dsn: str) -> str:
    """``pg_dump --schema-only`` of the source, as SQL text."""
    params = conninfo_to_dict(source_dsn)
    password = params.pop("password", None)
    args = [
        *config.pg_dump,
        "--schema-only",
        "--no-owner",
        "--no-privileges",
        "--no-publications",
        "--no-subscriptions",
        "--no-security-labels",
        "--no-tablespaces",
    ]
    for schema in config.catalog.schemas or ():
        args += ["--schema", schema]
    args.append(f"--dbname={make_conninfo('', **params)}")
    env = {**os.environ, "PGPASSWORD": str(password)} if password else dict(os.environ)
    try:
        done = subprocess.run(  # noqa: S603 - argv list, no shell
            args, env=env, capture_output=True, text=True, timeout=config.dump_timeout_s,
            check=False,
        )  # fmt: skip
    except FileNotFoundError as exc:
        missing = config.pg_dump[0]
        raise ShadowError(f"pg_dump not found ({missing}); install postgresql-client") from exc
    except subprocess.TimeoutExpired as exc:
        raise ShadowError(f"pg_dump timed out after {config.dump_timeout_s}s") from exc
    if done.returncode != 0:
        stderr = done.stderr.strip()
        if password:
            stderr = stderr.replace(str(password), "***")
        raise ShadowError(f"pg_dump of {redact_dsn(source_dsn)} failed: {stderr}")
    return done.stdout


# ---------------------------------------------------------------------------------------
def _major(conn: PgConnection) -> int:
    return conn.info.server_version // 10000


@contextmanager
def _admin(config: ShadowConfig) -> Iterator[PgConnection]:
    try:
        conn = psycopg.connect(config.admin_dsn, autocommit=True, connect_timeout=10)
    except psycopg.OperationalError as exc:
        where = redact_dsn(config.admin_dsn)
        raise ShadowError(f"can't reach the shadow server {where}") from exc
    with conn:
        yield conn


@contextmanager
def _temporary_database(config: ShadowConfig, admin: PgConnection) -> Iterator[str]:
    name = DB_PREFIX + uuid.uuid4().hex[:12]
    admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    try:
        yield make_conninfo(config.admin_dsn, dbname=name)
    finally:
        drop = sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)")
        admin.execute(drop.format(sql.Identifier(name)))


def _restore(dsn: str, dump: str) -> list[str]:
    """Replay the dump. Errors are collected, not raised: one odd object shouldn't stop the run."""
    errors: list[str] = []
    with psycopg.connect(dsn, autocommit=True) as conn:
        for item in parse_patch_text("dump.sql", dump).statements():
            stmt = item.statement
            if stmt.action is Action.META:  # \restrict, \connect … (psql only)
                continue
            try:
                conn.execute(stmt.text.encode())
            except psycopg.Error as exc:
                errors.append(f"line {stmt.line}: {_message(exc)}")
    return errors


def _apply(dsn: str, patch: Patch, config: ShadowConfig) -> list[AppliedStatement]:
    out: list[AppliedStatement] = []
    with psycopg.connect(dsn) as conn:  # one transaction, a savepoint per statement
        for setting in _SESSION_SETTINGS:
            value = getattr(config, setting)
            conn.execute(sql.SQL("SET {} = {}").format(sql.Identifier(setting), sql.Literal(value)))
        for item in patch.statements():
            out.append(_apply_one(conn, item))
        conn.commit()
    return out


def _apply_one(conn: PgConnection, item: PatchStatement) -> AppliedStatement:
    stmt = item.statement
    if stmt.action is Action.META:
        return AppliedStatement(item, Status.SKIPPED, note="psql meta-command, not SQL")
    if stmt.action is Action.TRANSACTION:
        note = "transaction control is managed by DeployRisk"
        return AppliedStatement(item, Status.SKIPPED, note=note)
    text, note = stmt.text, ""
    if stmt.is_ddl and _CONCURRENTLY.search(text):
        # CONCURRENTLY can't run in a transaction; on an empty shadow it means the same without it
        text, note = _CONCURRENTLY.sub("", text, count=1), "applied without CONCURRENTLY"
    try:
        with conn.transaction():  # a savepoint inside the outer transaction
            conn.execute(text.encode())
    except psycopg.Error as exc:
        return AppliedStatement(item, Status.FAILED, _error(exc, stmt.text, stmt.line), note)
    return AppliedStatement(item, Status.APPLIED, note=note)


def _error(exc: psycopg.Error, text: str, first_line: int) -> StatementError:
    diag = exc.diag
    line = first_line
    position = diag.statement_position
    if position and position.isdigit():
        line += text[: int(position) - 1].count("\n")
    return StatementError(
        sqlstate=diag.sqlstate or "",
        message=_message(exc),
        line=line,
        detail=diag.message_detail or "",
        hint=diag.message_hint or "",
    )


def _message(exc: psycopg.Error) -> str:
    return exc.diag.message_primary or str(exc).strip().splitlines()[0]
