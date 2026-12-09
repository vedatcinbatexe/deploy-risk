"""The hand-written migrations produce exactly the models' schema, and go down cleanly."""

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Engine, inspect

from deployrisk.store.db import (
    StoreError,
    current_revision,
    downgrade,
    engine_for,
    head_revision,
    require_current,
    upgrade,
)
from deployrisk.store.models import Base

TABLES = {
    "project", "environment", "run", "snapshot", "snapshot_object", "snapshot_edge", "finding",
    "report", "approval", "deployment_outcome", "api_key", "audit_log", "alembic_version",
}  # fmt: skip


def schema_diff(engine: Engine) -> list[object]:
    with engine.connect() as conn:
        context = MigrationContext.configure(conn, opts={"compare_type": True})
        return list(compare_metadata(context, Base.metadata))


def test_up_down_up(store: Engine) -> None:
    assert current_revision(store) == head_revision() == "0001"
    assert set(inspect(store).get_table_names()) == TABLES
    assert schema_diff(store) == []  # the migration is the models, nothing more or less
    require_current(store)

    downgrade(store, "base")
    assert current_revision(store) is None
    assert set(inspect(store).get_table_names()) == {"alembic_version"}
    with pytest.raises(StoreError, match="run `deployrisk store upgrade`"):
        require_current(store)

    upgrade(store)
    assert schema_diff(store) == []
    assert current_revision(store) == "0001"


@pytest.mark.parametrize("dsn", ["mysql://x/y", "host=localhost dbname=x"])
def test_engine_needs_a_postgres_url(dsn: str) -> None:
    with pytest.raises(StoreError, match="postgresql://"):
        engine_for(dsn)


def test_engine_uses_psycopg3() -> None:
    for dsn in ("postgresql://u:p@h/d", "postgres://u:p@h/d", "postgresql+psycopg://u:p@h/d"):
        assert engine_for(dsn).url.drivername == "postgresql+psycopg"
