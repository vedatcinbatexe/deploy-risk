"""`deployrisk store …` and `analyze --store`."""

from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from typer.testing import CliRunner

from deployrisk.cli.main import app
from deployrisk.store import models as m
from deployrisk.store.db import transaction
from tests.store.test_runs import project_file

runner = CliRunner()


def test_analyze_records_runs(store: Engine, store_dsn: str, tmp_path: Path,
                              demo_repo: Path) -> None:  # fmt: skip
    config = project_file(tmp_path, demo_repo)
    args = ["analyze", "-c", str(config), "--store", store_dsn, "--fail-on", "never"]
    ok = runner.invoke(app, [*args, "--release-ref", "release/142-flawed"])
    assert ok.exit_code == 0, ok.output
    assert "Stored as run 1 in the app store." in ok.output
    bad = runner.invoke(app, [*args, "--release-ref", "no/such/ref"])
    assert bad.exit_code == 2
    assert "Stored as run" not in bad.output  # the failure is recorded, quietly

    listing = runner.invoke(app, ["store", "runs", "--store", store_dsn])
    assert listing.exit_code == 0, listing.output
    lines = listing.stdout.splitlines()
    assert lines[0].split() == ["run", "when", "(UTC)", "project", "status", "risk", "score",
                                "findings", "release"]  # fmt: skip
    assert lines[1].split()[3:6] == ["loyalty", "failed", "-"]
    assert lines[2].split()[3:7] == ["loyalty", "succeeded", "BLOCKER", "100"]
    assert lines[2].endswith("release/142-flawed")
    with transaction(store) as s:
        failed = s.get_one(m.Run, 2)
        assert failed.error is not None
        assert failed.error.startswith("git:")
        assert failed.triggered_by == "cli"
        assert failed.request["release_ref"] == "no/such/ref"
    empty = runner.invoke(app, ["store", "runs", "--store", store_dsn, "--project", "nope"])
    assert empty.stdout == "No runs yet.\n"


def test_store_errors(store: Engine, store_dsn: str, tmp_path: Path, demo_repo: Path) -> None:
    config = project_file(tmp_path, demo_repo)
    args = ["analyze", "-c", str(config), "--release-ref", "release/142"]
    wrong = runner.invoke(app, [*args, "--store", "mysql://x"])
    assert (wrong.exit_code, "must be a postgresql:// URL" in wrong.output) == (2, True)
    dsn = store_dsn.replace("deployrisk:deployrisk@", "deployrisk:wrong-secret@")
    unreachable = runner.invoke(app, [*args, "--store", dsn])
    assert unreachable.exit_code == 2
    assert "cannot use the app store" in unreachable.output
    assert "wrong-secret" not in unreachable.output
    for cmd in (["store", "runs"], ["store", "upgrade"], ["store", "downgrade", "--to", "base"]):
        result = runner.invoke(app, [*cmd, "--store", dsn])
        assert result.exit_code == 2, cmd
        assert "wrong-secret" not in result.output
    assert runner.invoke(app, ["store", "runs", "--store", "mysql://x"]).exit_code == 2


def test_upgrade_downgrade_commands(store: Engine, store_dsn: str, tmp_path: Path,
                                    demo_repo: Path) -> None:  # fmt: skip
    down = runner.invoke(app, ["store", "downgrade", "--store", store_dsn, "--to", "base"])
    assert (down.exit_code, down.stdout) == (0, "Store schema at base.\n")
    # an old schema is refused before any analysis runs
    config = project_file(tmp_path, demo_repo)
    stale = runner.invoke(app, ["analyze", "-c", str(config), "--release-ref", "release/142",
                                "--store", store_dsn])  # fmt: skip
    assert stale.exit_code == 2
    assert "run `deployrisk store upgrade`" in stale.output
    assert runner.invoke(app, ["store", "runs", "--store", store_dsn]).exit_code == 2
    up = runner.invoke(app, ["store", "upgrade", "--store", store_dsn])
    assert up.exit_code == 0
    assert up.stdout.startswith("Store schema at 0001 (")
    assert "password=***" in up.stdout
    with transaction(store) as s:
        assert list(s.scalars(select(m.Run))) == []


def test_github_records_the_pull_request(
    store: Engine, store_dsn: str, actions_env: Path, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.delenv("GITHUB_TOKEN")
    out = tmp_path / "r"
    args = ["github", "-c", str(actions_env), "--out-dir", str(out), "--store", store_dsn]
    result = runner.invoke(app, args)
    assert result.exit_code == 1  # the flawed release fails the check
    with transaction(store) as s:
        run = s.get_one(m.Run, 1)
        assert (run.status, run.triggered_by) == ("succeeded", "github:acme/loyalty-web#42")
