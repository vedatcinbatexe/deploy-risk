from typer.testing import CliRunner

from deployrisk import __version__
from deployrisk.cli.main import app

runner = CliRunner()


def test_version_prints_package_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == __version__


def test_ping_unreachable_database_exits_2_and_hides_password() -> None:
    dsn = "postgresql://someone:s3cret@127.0.0.1:1/nope?connect_timeout=1"
    result = runner.invoke(app, ["ping", "--dsn", dsn])
    assert result.exit_code == 2
    assert "s3cret" not in result.output
    assert "password=***" in result.output
