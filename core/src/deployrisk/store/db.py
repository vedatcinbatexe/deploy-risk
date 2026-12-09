"""Connecting to the app store and migrating it."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

MIGRATIONS = Path(__file__).parent / "migrations"


class StoreError(RuntimeError):
    """The store can't be used; the message is safe to print (no DSN secrets)."""


def engine_for(dsn: str) -> Engine:
    """A ``postgresql://`` DSN (libpq style, as everywhere else) → an engine on psycopg 3."""
    url = dsn
    for prefix in ("postgresql://", "postgres://"):
        if dsn.startswith(prefix):
            url = "postgresql+psycopg://" + dsn[len(prefix) :]
            break
    if not url.startswith("postgresql+psycopg://"):
        raise StoreError("the store DSN must be a postgresql:// URL")
    return create_engine(url, pool_pre_ping=True)


def sessions(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine, expire_on_commit=False)


@contextmanager
def transaction(engine: Engine) -> Iterator[Session]:
    with sessions(engine).begin() as session:
        yield session


def _config(engine: Engine) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS))
    config.attributes["engine"] = engine
    return config


def upgrade(engine: Engine, revision: str = "head") -> None:
    command.upgrade(_config(engine), revision)


def downgrade(engine: Engine, revision: str = "base") -> None:
    command.downgrade(_config(engine), revision)


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def head_revision() -> str | None:
    return ScriptDirectory(str(MIGRATIONS)).get_current_head()


def require_current(engine: Engine) -> None:
    """Refuse to write into a store whose schema isn't the one this version expects."""
    current, head = current_revision(engine), head_revision()
    if current != head:
        raise StoreError(
            f"the store schema is at {current or 'no revision'}, this DeployRisk needs {head}: "
            "run `deployrisk store upgrade`"
        )
