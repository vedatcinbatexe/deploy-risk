"""dump_schema's subprocess handling, with a fake pg_dump."""

import sys

import pytest

from deployrisk.connectors.postgres_catalog import CatalogOptions
from deployrisk.connectors.shadow import ShadowConfig, ShadowError, dump_schema

DSN = "postgresql://ro:s3cret@db.example:5432/app"


def fake(script: str) -> tuple[str, ...]:
    return (sys.executable, "-c", script)


def test_arguments_and_password_via_environment() -> None:
    config = ShadowConfig(
        "postgresql://x@y/postgres",
        pg_dump=fake("import os, sys; print(os.environ['PGPASSWORD'], *sys.argv[1:], sep='\\n')"),
        catalog=CatalogOptions(["loyalty", "reporting"]),
    )
    out = dump_schema(config, DSN).splitlines()
    assert out[0] == "s3cret"
    assert "--schema-only" in out
    assert "--no-owner" in out
    assert out[out.index("--schema") + 1] == "loyalty"
    dbname = next(a for a in out if a.startswith("--dbname="))
    assert "s3cret" not in dbname  # never on the command line
    assert "host=db.example" in dbname


def test_failure_redacts_the_password() -> None:
    config = ShadowConfig(
        "x", pg_dump=fake("import sys; sys.stderr.write('auth failed for s3cret'); sys.exit(1)")
    )
    with pytest.raises(ShadowError, match=r"auth failed for \*\*\*") as info:
        dump_schema(config, DSN)
    assert "s3cret" not in str(info.value)


def test_missing_binary_and_timeout() -> None:
    with pytest.raises(ShadowError, match="pg_dump not found"):
        dump_schema(ShadowConfig("x", pg_dump=("/nonexistent/pg_dump",)), DSN)
    slow = ShadowConfig("x", pg_dump=fake("import time; time.sleep(5)"), dump_timeout_s=0.2)
    with pytest.raises(ShadowError, match="timed out"):
        dump_schema(slow, DSN)


def test_dsn_without_password(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PGPASSWORD", raising=False)
    config = ShadowConfig("x", pg_dump=fake("import os; print(os.environ.get('PGPASSWORD'))"))
    assert dump_schema(config, "postgresql://ro@db/app").strip() == "None"
