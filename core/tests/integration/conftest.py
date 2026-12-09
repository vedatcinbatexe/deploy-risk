"""Integration tests run against the docker-compose databases.

    make up && make seed && make test-integration

They are skipped automatically when the databases are not reachable.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import psycopg
import pytest

from deployrisk.connectors.postgres import connect_readonly

RO = "deployrisk_ro:deployrisk_ro"
TEST_DSN = os.environ.get("DEPLOYRISK_TEST_DSN", f"postgresql://{RO}@localhost:54321/app")
PROD_DSN = os.environ.get("DEPLOYRISK_PROD_DSN", f"postgresql://{RO}@localhost:54322/app")
BASELINE_DSN = os.environ.get(
    "DEPLOYRISK_BASELINE_DSN", f"postgresql://{RO}@localhost:54322/app_baseline"
)


def _connect(dsn: str) -> psycopg.Connection[tuple[object, ...]]:
    try:
        return connect_readonly(dsn, connect_timeout=3)
    except psycopg.OperationalError as exc:
        pytest.skip(f"database not reachable ({exc.__class__.__name__}); run `make up seed`")


@pytest.fixture
def test_db() -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    with _connect(TEST_DSN) as conn:
        yield conn


@pytest.fixture
def prod_db() -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    with _connect(PROD_DSN) as conn:
        yield conn


@pytest.fixture
def baseline_db() -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    with _connect(BASELINE_DSN) as conn:
        yield conn
