"""Integration tests run against the docker-compose databases.

    make up && make seed && make test-integration

They are skipped automatically when the databases are not reachable, unless
DEPLOYRISK_REQUIRE_DB=1 (set in CI): then an unreachable database is a failure,
so a broken stack can't turn the run green by skipping.
"""

from __future__ import annotations

import os
import shlex
import shutil
from collections.abc import Iterator
from typing import NoReturn

import psycopg
import pytest

from deployrisk.connectors.postgres import connect_readonly
from deployrisk.connectors.shadow import ShadowConfig

RO = "deployrisk_ro:deployrisk_ro"
TEST_DSN = os.environ.get("DEPLOYRISK_TEST_DSN", f"postgresql://{RO}@localhost:54321/app")
PROD_DSN = os.environ.get("DEPLOYRISK_PROD_DSN", f"postgresql://{RO}@localhost:54322/app")
BASELINE_DSN = os.environ.get(
    "DEPLOYRISK_BASELINE_DSN", f"postgresql://{RO}@localhost:54322/app_baseline"
)


def _unavailable(message: str) -> NoReturn:
    if os.environ.get("DEPLOYRISK_REQUIRE_DB") == "1":
        pytest.fail(f"{message} and DEPLOYRISK_REQUIRE_DB=1", pytrace=False)
    pytest.skip(message)


def _connect(dsn: str) -> psycopg.Connection[tuple[object, ...]]:
    try:
        return connect_readonly(dsn, connect_timeout=3)
    except psycopg.OperationalError as exc:
        _unavailable(f"database not reachable ({exc.__class__.__name__}); run `make up seed`")


@pytest.fixture(scope="module")
def test_db() -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    with _connect(TEST_DSN) as conn:
        yield conn


@pytest.fixture(scope="module")
def prod_db() -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    with _connect(PROD_DSN) as conn:
        yield conn


@pytest.fixture(scope="module")
def baseline_db() -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    with _connect(BASELINE_DSN) as conn:
        yield conn


# --- shadow -------------------------------------------------------------------------
SHADOW_DSN = os.environ.get(
    "DEPLOYRISK_SHADOW_DSN",
    "postgresql://deployrisk_shadow:deployrisk_shadow@localhost:54323/postgres",
)


@pytest.fixture(scope="module")
def shadow_config() -> ShadowConfig:
    """pg_dump from PATH, or else the one inside the pg-shadow container.

    The container reaches prod as pg-prod:5432 on the compose network, so the
    dump DSN differs from PROD_DSN; ``dump_source_dsn`` gives the right one.
    """
    try:
        psycopg.connect(SHADOW_DSN, connect_timeout=3).close()
    except psycopg.OperationalError as exc:
        _unavailable(f"shadow not reachable ({exc.__class__.__name__}); run `make up`")
    if cmd := os.environ.get("DEPLOYRISK_PG_DUMP"):
        return ShadowConfig(SHADOW_DSN, pg_dump=tuple(shlex.split(cmd)))
    if shutil.which("pg_dump"):
        return ShadowConfig(SHADOW_DSN)
    return ShadowConfig(SHADOW_DSN, pg_dump=DOCKER_PG_DUMP)


DOCKER_PG_DUMP = ("docker", "exec", "-e", "PGPASSWORD", "deployrisk-pg-shadow", "pg_dump")


def dump_source_dsn(config: ShadowConfig) -> str:
    """The prod DSN as seen from wherever pg_dump runs."""
    if tuple(config.pg_dump) == DOCKER_PG_DUMP:
        return os.environ.get(
            "DEPLOYRISK_PROD_DSN_FROM_SHADOW", f"postgresql://{RO}@pg-prod:5432/app"
        )
    return PROD_DSN
