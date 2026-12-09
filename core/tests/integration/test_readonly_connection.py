import psycopg
import pytest
from typer.testing import CliRunner

from deployrisk.cli.main import app
from deployrisk.connectors.postgres import PgConnection, server_info
from tests.integration.conftest import TEST_DSN

pytestmark = pytest.mark.integration


def test_readonly_role_is_detected_as_safe(test_db: PgConnection) -> None:
    info = server_info(test_db)
    assert info.current_user == "deployrisk_ro"
    assert info.session_read_only
    assert not info.role_can_write
    assert info.server_version.startswith("16")


def test_writes_are_rejected(test_db: PgConnection) -> None:
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction), test_db.cursor() as cur:
        cur.execute("CREATE TABLE should_not_exist (x int)")


@pytest.mark.usefixtures("test_db")  # skips when the database is down
def test_cli_ping_reports_read_only_session() -> None:
    result = CliRunner().invoke(app, ["ping", "--dsn", TEST_DSN])
    assert result.exit_code == 0, result.output
    assert "session        : read-only" in result.output
    assert "write privileges" not in result.output
    assert "deployrisk_ro" in result.output
    assert ":deployrisk_ro@" not in result.output  # password never echoed
