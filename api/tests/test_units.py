"""Credential references, settings, the CLI and the worker loop."""

from __future__ import annotations

import threading
from pathlib import Path

import pytest
from deployrisk.store import models as m
from deployrisk.store.db import downgrade, transaction
from sqlalchemy import Engine, select
from typer.testing import CliRunner

from deployrisk_api import worker
from deployrisk_api.cli import app
from deployrisk_api.secrets import SecretError, resolve
from deployrisk_api.settings import Settings, SettingsError

runner = CliRunner()


def test_env_references() -> None:
    assert resolve("env:DSN", {"DSN": "postgresql://x"}) == "postgresql://x"
    with pytest.raises(SecretError, match="env:DSN: the variable is not set"):
        resolve("env:DSN", {})


def test_file_references(tmp_path: Path) -> None:
    secret = tmp_path / "dsn"
    secret.write_text("postgresql://u:hunter2@h/d\n", encoding="utf-8")
    assert resolve(f"file:{secret}") == "postgresql://u:hunter2@h/d"
    secret.write_text("  \n", encoding="utf-8")
    with pytest.raises(SecretError, match="the file is empty"):
        resolve(f"file:{secret}")
    with pytest.raises(SecretError, match="cannot read the file"):
        resolve(f"file:{tmp_path / 'missing'}")


@pytest.mark.parametrize("ref", ["postgresql://u:hunter2@h/d", "env:1BAD", "file:relative"])
def test_values_are_not_references(ref: str) -> None:
    with pytest.raises(SecretError, match="not a credential reference"):
        resolve(ref)


def test_settings_from_env(tmp_path: Path) -> None:
    env = {"DEPLOYRISK_STORE_DSN": "postgresql://s", "DEPLOYRISK_WORKSPACE": str(tmp_path)}
    assert Settings.from_env(env) == Settings("postgresql://s", tmp_path.resolve())
    with pytest.raises(SettingsError, match="DEPLOYRISK_STORE_DSN is not set"):
        Settings.from_env({})
    with pytest.raises(SettingsError, match="is not a directory"):
        Settings.from_env({**env, "DEPLOYRISK_WORKSPACE": str(tmp_path / "nope")})


@pytest.fixture
def cli_env(store: Engine, store_dsn: str, workspace: Path,
            monkeypatch: pytest.MonkeyPatch) -> Engine:  # fmt: skip
    monkeypatch.setenv("DEPLOYRISK_STORE_DSN", store_dsn)
    monkeypatch.setenv("DEPLOYRISK_WORKSPACE", str(workspace))
    return store


def test_keys(cli_env: Engine) -> None:
    created = runner.invoke(app, ["create-key", "deploy-bot"])
    assert created.exit_code == 0
    key = created.stdout.strip()
    assert key.startswith("dr_")
    assert runner.invoke(app, ["create-key", "deploy-bot"]).exit_code == 2
    assert runner.invoke(app, ["revoke-key", "deploy-bot"]).stdout == "Revoked deploy-bot.\n"
    assert runner.invoke(app, ["revoke-key", "deploy-bot"]).exit_code == 2
    with transaction(cli_env) as s:
        row = s.scalar(select(m.ApiKey))
        assert row is not None
        assert row.revoked_at is not None
        assert key not in row.key_hash
        actions = [a.action for a in s.scalars(select(m.AuditLog).order_by(m.AuditLog.id))]
        assert actions == ["api_key.created", "api_key.revoked"]


def test_worker_once_drains_the_queue(cli_env: Engine, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[int] = []
    queue = [1, 2]
    monkeypatch.setattr(
        worker, "run_once", lambda *_: (seen.append(1), queue.pop() if queue else None)[1]
    )
    assert runner.invoke(app, ["worker", "--once"]).exit_code == 0
    assert len(seen) == 3


def test_cli_refuses_a_bad_store(monkeypatch: pytest.MonkeyPatch, store_dsn: str,
                                 cli_env: Engine) -> None:  # fmt: skip
    monkeypatch.delenv("DEPLOYRISK_STORE_DSN")
    missing = runner.invoke(app, ["create-key", "x"])
    assert (missing.exit_code, "DEPLOYRISK_STORE_DSN is not set" in missing.output) == (2, True)
    monkeypatch.setenv("DEPLOYRISK_STORE_DSN", store_dsn.replace(":deployrisk@", ":hunter2@"))
    unreachable = runner.invoke(app, ["create-key", "x"])
    assert unreachable.exit_code == 2
    assert "cannot reach the app store" in unreachable.output
    assert "hunter2" not in unreachable.output
    monkeypatch.setenv("DEPLOYRISK_STORE_DSN", store_dsn)
    downgrade(cli_env, "base")
    try:
        stale = runner.invoke(app, ["worker", "--once"])
        assert stale.exit_code == 2
        assert "deployrisk store upgrade" in stale.output
    finally:
        from deployrisk.store.db import upgrade

        upgrade(cli_env)


def test_serve_loop_survives_errors_and_stops(monkeypatch: pytest.MonkeyPatch) -> None:
    stop = threading.Event()
    calls: list[str] = []

    def run_once(*_: object) -> int | None:
        calls.append("x")
        if len(calls) == 1:
            raise ConnectionError("store down")
        if len(calls) == 2:
            return 7
        stop.set()
        return None

    monkeypatch.setattr(worker, "run_once", run_once)
    worker.serve(None, Path(), poll=0.0, stop=stop)  # type: ignore[arg-type]
    assert len(calls) == 3
