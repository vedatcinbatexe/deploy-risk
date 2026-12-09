"""`deployrisk github` as GitHub Actions runs it, against a fake GitHub API."""

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from deployrisk.cli.main import app
from deployrisk.connectors.git import GitRepo
from deployrisk.integrations.github import MARKER
from tests.integrations.fake_github import fake_github
from tests.sql_files import DEMO

runner = CliRunner()


@pytest.fixture
def actions_env(tmp_path: Path, demo_repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A pull_request event for release/142-flawed, as the Actions runner provides it."""
    repo = GitRepo(demo_repo)
    event = tmp_path / "event.json"
    event.write_text(json.dumps({
        "pull_request": {"number": 42, "base": {"sha": repo.resolve("env/prod")},
                         "head": {"sha": repo.resolve("release/142-flawed")}},
        "repository": {"full_name": "acme/loyalty-web"},
    }), encoding="utf-8")  # fmt: skip
    for name, value in {
        "GITHUB_EVENT_PATH": str(event), "GITHUB_OUTPUT": str(tmp_path / "output"),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"), "GITHUB_TOKEN": "t0ken",
        "GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "acme/loyalty-web",
        "GITHUB_RUN_ID": "9",
    }.items():  # fmt: skip
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("DEPLOYRISK_GITHUB_TOKEN", raising=False)
    config = tmp_path / "deployrisk.yml"
    config.write_text(yaml.safe_dump({
        "repo": str(demo_repo),
        "database": {"schemas": ["loyalty", "reporting"]},
        "config": {"env_specific": ["DATABASE_URL"]},
        "tests": {"db": ["db/tests/*.sql"]},  # changed by the PR, but not a patch
        "environments": {
            "test": {"git_ref": "env/test", "config": str(DEMO / "config" / "test.env")},
            "prod": {"git_ref": "env/prod", "config": str(DEMO / "config" / "prod.env")},
        },
    }), encoding="utf-8")  # fmt: skip
    return config


def test_pull_request_run(
    actions_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "reports"
    with fake_github() as api:
        monkeypatch.setenv("GITHUB_API_URL", api.url)
        args = ["github", "-c", str(actions_env), "--out-dir", str(out), "--patch-root", "db"]
        first = runner.invoke(app, args)
        second = runner.invoke(app, args)
        assert len(api.comments) == 1  # one sticky comment, updated by the second run
        body = api.comments[0]["body"]
    assert first.exit_code == second.exit_code == 1  # BLOCKER (MISSING_MODULE, CONFIG_MISSING)
    assert "PR comment created" in first.output
    assert "PR comment updated" in second.output
    assert body.startswith(f"{MARKER}\n# DeployRisk: `")  # the PR head SHA
    assert "❌ **fail** · fail on `blocker`, warn on `high`" in body
    assert "No SQL patch changed under db: analyzing code only." in first.output
    # annotations point at repo files
    assert "::error file=src/lib/points.ts,line=1,title=BLOCKER MISSING_MODULE::" in first.stdout
    outputs = dict(line.split("=", 1) for line in (tmp_path / "output").read_text().splitlines())
    assert (outputs["level"], outputs["verdict"], outputs["score"]) == ("BLOCKER", "fail", "100")
    assert {Path(outputs[k]).name for k in ("report-md", "report-json", "report-junit")} == {
        "report.md", "report.json", "report.xml"
    }  # fmt: skip
    assert "# DeployRisk:" in (tmp_path / "summary").read_text()


def test_thresholds_and_no_comment(actions_env: Path, tmp_path: Path,
                                   monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    monkeypatch.delenv("GITHUB_TOKEN")
    args = ["github", "-c", str(actions_env), "--out-dir", str(tmp_path / "r")]
    never = runner.invoke(app, [*args, "--fail-on", "never", "--warn-on", "blocker"])
    assert never.exit_code == 0
    assert "::warning::No GITHUB_TOKEN" in never.output
    assert "warn: risk BLOCKER" in never.output
    off = runner.invoke(app, [*args, "--no-comment", "--release-ref", "release/142",
                              "--fail-on", "high", "--warn-on", "never"])  # fmt: skip
    assert off.exit_code == 1  # good release: HIGH ≥ high
    assert "GITHUB_TOKEN" not in off.output


def test_comment_failure_does_not_hide_the_result(
    actions_env: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with fake_github() as api:
        api.fail_with = 403
        monkeypatch.setenv("GITHUB_API_URL", api.url)
        result = runner.invoke(app, ["github", "-c", str(actions_env), "--out-dir",
                                     str(tmp_path / "r"), "--fail-on", "never"])  # fmt: skip
    assert result.exit_code == 0
    assert "::warning::The PR comment failed: GitHub API GET" in result.output
    assert "t0ken" not in result.output


def test_outside_a_pull_request(actions_env: Path, tmp_path: Path,
                                monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    monkeypatch.delenv("GITHUB_EVENT_PATH")
    result = runner.invoke(app, ["github", "-c", str(actions_env), "--out-dir", str(tmp_path / "r"),
                                 "--release-ref", "release/142", "--patch-root", "db"])  # fmt: skip
    assert result.exit_code == 0  # HIGH < blocker
    assert "PR comment" not in result.output


def test_two_changed_patches_is_an_error(actions_env: Path, tmp_path: Path) -> None:
    result = runner.invoke(app, ["github", "-c", str(actions_env), "--out-dir", str(tmp_path / "r"),
                                 "--patch-root", "src/lib", "--patch-root", "src/app"])  # fmt: skip
    assert result.exit_code == 2
    assert "several SQL patches" in result.output
