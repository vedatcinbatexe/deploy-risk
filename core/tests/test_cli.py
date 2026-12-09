import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from deployrisk import __version__
from deployrisk.cli.main import app
from deployrisk.engine.findings import FindingCode, Report
from tests.sql_files import DEMO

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


# --- analyze / snapshot without databases ------------------------------------------------
def project_file(tmp_path: Path, repo: Path | None = None, **extra: object) -> Path:
    data: dict[str, object] = {
        "repo": str(repo or tmp_path),
        "database": {"schemas": ["loyalty", "reporting"]},
        "config": {"env_specific": ["DATABASE_URL"]},
        "environments": {
            "test": {"git_ref": "env/test", "config": str(DEMO / "config" / "test.env")},
            "prod": {"git_ref": "env/prod", "config": str(DEMO / "config" / "prod.env")},
        },
        **extra,
    }
    path = tmp_path / "deployrisk.yml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_analyze_code_only(tmp_path: Path, demo_repo: Path) -> None:
    config = project_file(tmp_path, demo_repo, ignore=[
        {"code": "UNRELATED_DRIFT", "reason": "WIP reports, owned by BI"}
    ])  # fmt: skip
    out = tmp_path / "report.json"
    args = ["analyze", "-c", str(config), "--release-ref", "release/142-flawed"]
    result = runner.invoke(app, [*args, "-f", "json", "-o", str(out)])
    assert result.exit_code == 1  # BLOCKER ≥ the default --fail-on blocker
    # without the DB, campaigns.ts and CampaignBadge.tsx can't reach the release: unrelated too
    assert "Risk BLOCKER (score 100/100), 7 findings, 4 ignored →" in result.output
    report = Report.from_json(json.loads(out.read_text(encoding="utf-8")))
    assert {f.code for f in report.findings} >= {FindingCode.MISSING_MODULE,
                                                 FindingCode.CONFIG_MISSING}  # fmt: skip
    assert runner.invoke(app, [*args, "--fail-on", "never"]).exit_code == 0
    good = runner.invoke(app, ["analyze", "-c", str(config), "--release-ref", "release/142"])
    assert good.exit_code == 0  # HIGH < blocker
    assert good.stdout.startswith("# DeployRisk: `release/142`")


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--release-ref", "r"], "cannot read"),  # no deployrisk.yml in the cwd
        (["-c", "{yml}"], "nothing to analyze"),
        (["-c", "{yml}", "--release-ref", "no/such/ref"], "git:"),
        (["-c", "{yml}", "--sql-patch", "patches"], "test db is not configured"),
        (["-c", "{broken}", "--release-ref", "release/142"], "cannot read the test config"),
    ],
)
def test_analyze_errors(tmp_path: Path, args: list[str], message: str, demo_repo: Path,
                        monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DEPLOYRISK_CONFIG", raising=False)
    yml = tmp_path / "x" / "deployrisk.yml"
    yml.parent.mkdir()
    project_file(yml.parent)
    broken = tmp_path / "broken" / "deployrisk.yml"
    broken.parent.mkdir()
    project_file(broken.parent, demo_repo, environments={
        "test": {"git_ref": "env/test", "config": "missing.env"},
        "prod": {"git_ref": "env/prod", "config": "missing.env"},
    })  # fmt: skip
    result = runner.invoke(app, ["analyze", *(a.format(yml=yml, broken=broken) for a in args)])
    assert result.exit_code == 2
    assert message in result.output


def test_snapshot_errors(tmp_path: Path) -> None:
    config = project_file(tmp_path)
    out = str(tmp_path / "s.json")
    result = runner.invoke(app, ["snapshot", "-c", str(config), "--env", "prod", "-o", out])
    assert result.exit_code == 2
    assert "no prod database DSN" in result.output
    config = project_file(tmp_path, environments={
        "test": {"db": "postgresql://ro:s3cret@127.0.0.1:1/app?connect_timeout=1"}
    })  # fmt: skip
    result = runner.invoke(app, ["snapshot", "-c", str(config), "--env", "test", "-o", out])
    assert result.exit_code == 2
    assert "s3cret" not in result.output
    missing = runner.invoke(app, ["snapshot", "-c", str(tmp_path / "no.yml"), "--env", "test",
                                  "-o", out])  # fmt: skip
    assert missing.exit_code == 2
