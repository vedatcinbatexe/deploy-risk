"""A migrated scratch store per module, emptied before each test."""

from __future__ import annotations

import os
from collections.abc import Iterator

import psycopg
import pytest
from sqlalchemy import Engine, text

from deployrisk.store.db import engine_for
from deployrisk.store.models import Base
from deployrisk.store.testing import scratch_store
from tests.integrations.test_github_cli import actions_env  # noqa: F401  (a fixture)


@pytest.fixture(scope="module")
def store_dsn() -> Iterator[str]:
    try:
        with scratch_store() as dsn:
            yield dsn
    except psycopg.OperationalError as exc:
        message = f"app-db not reachable ({type(exc).__name__}); run `make up`"
        if os.environ.get("DEPLOYRISK_REQUIRE_DB") == "1":
            pytest.fail(f"{message} and DEPLOYRISK_REQUIRE_DB=1", pytrace=False)
        pytest.skip(message)


@pytest.fixture
def store(store_dsn: str) -> Iterator[Engine]:
    engine = engine_for(store_dsn)
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    yield engine
    engine.dispose()
