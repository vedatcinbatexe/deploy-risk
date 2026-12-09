"""Alembic environment: the engine comes from ``deployrisk.store.db`` (no alembic.ini)."""

from alembic import context

from deployrisk.store.models import Base

engine = context.config.attributes["engine"]
with engine.begin() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata,
                      compare_type=True, transaction_per_migration=True)  # fmt: skip
    context.run_migrations()
