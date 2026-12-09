"""The HTTP API: auth, projects, environments, runs, reports, approvals, outcomes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from deployrisk.cli.main import app as cli
from deployrisk.store import models as m
from deployrisk.store.db import transaction
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from typer.testing import CliRunner

from deployrisk_api import worker
from deployrisk_api.openapi import document
from deployrisk_api.settings import Settings

FLAWED = {"release_ref": "release/142-flawed", "coverage": ["coverage/flawed.lcov"]}


def audit(store: Engine) -> list[tuple[str, str]]:
    with transaction(store) as s:
        return [(a.actor, a.action) for a in s.scalars(select(m.AuditLog).order_by(m.AuditLog.id))]


# --- auth ---------------------------------------------------------------------------------
def test_health_needs_no_key(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok", "version": "0.1.0"}


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer dr_nope"},
                                     {"X-API-Key": "nope"}])  # fmt: skip
def test_a_key_is_required(client: TestClient, headers: dict[str, str]) -> None:
    response = client.get("/projects", headers=headers)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_x_api_key_header_and_revocation(client: TestClient, store: Engine, key: str) -> None:
    assert client.get("/projects", headers={"X-API-Key": key}).status_code == 200
    with transaction(store) as s:
        row = s.scalar(select(m.ApiKey))
        assert row is not None
        assert key not in (row.key_hash, row.name)  # only the digest is stored
        row.revoked_at = row.created_at
    assert client.get("/projects", headers={"X-API-Key": key}).status_code == 401


# --- projects and environments ------------------------------------------------------------
def test_project_crud(client: TestClient, h: dict[str, str], project_id: int,
                      store: Engine) -> None:  # fmt: skip
    project = client.get(f"/projects/{project_id}", headers=h).json()
    assert project["name"] == "loyalty"
    assert [e["name"] for e in project["environments"]] == ["prod", "test"]
    assert project["environments"][1]["kind"] == "test"
    assert client.post("/projects", headers=h, json={"name": "loyalty"}).status_code == 409
    assert [p["id"] for p in client.get("/projects", headers=h).json()] == [project_id]

    changed = dict(project["settings"], drift={"max_hops": 1})
    patched = client.patch(f"/projects/{project_id}", headers=h, json={"settings": changed})
    assert patched.json()["settings"]["drift"] == {"max_hops": 1}
    assert client.delete(f"/projects/{project_id}/environments/prod", headers=h).status_code == 204
    assert client.delete(f"/projects/{project_id}/environments/prod", headers=h).status_code == 404
    assert client.delete(f"/projects/{project_id}", headers=h).status_code == 204
    assert client.get(f"/projects/{project_id}", headers=h).status_code == 404
    assert [a for _, a in audit(store)] == [
        "api_key.created", "project.created", "environment.updated", "environment.updated",
        "project.updated", "environment.deleted", "project.deleted",
    ]  # fmt: skip
    assert {who for who, _ in audit(store)} == {"cli", "ci-bot"}


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"settings": {"repo": "../elsewhere"}}, "outside the workspace"),
        ({"settings": {"repo": "/etc"}}, "outside the workspace"),
        ({"settings": {"severity": {"NO_SUCH_CODE": "LOW"}}}, "NO_SUCH_CODE"),
        ({"settings": {"unknown": 1}}, "extra"),
        ({"settings": {"shadow_db": {"dsn_ref": "postgresql://u:secret@h/d"}}}, "pattern"),
    ],
)
def test_invalid_settings_are_rejected(client: TestClient, h: dict[str, str],
                                       body: dict[str, object], message: str) -> None:  # fmt: skip
    response = client.post("/projects", headers=h, json={"name": "x", **body})
    assert response.status_code == 422
    assert message in response.text
    assert "secret" not in response.text or message == "pattern"
    assert client.get("/projects", headers=h).json() == []  # nothing half-created


def test_environment_validation(client: TestClient, h: dict[str, str], project_id: int) -> None:
    url = f"/projects/{project_id}/environments"
    assert client.put(f"{url}/bad name!", headers=h, json={}).status_code == 422
    escape = {"config_path": "/etc/passwd"}
    assert "outside the workspace" in client.put(f"{url}/test", headers=h, json=escape).text
    plain_dsn = {"db_ref": "postgresql://u:p@h/d"}  # credentials are references, never values
    assert client.put(f"{url}/test", headers=h, json=plain_dsn).status_code == 422
    staging = client.put(f"{url}/staging", headers=h, json={"db_ref": "env:STAGING_DSN"})
    assert staging.json()["kind"] == "other"
    assert client.put("/projects/999/environments/test", headers=h, json={}).status_code == 404


# --- runs -----------------------------------------------------------------------------------
def test_run_lifecycle(client: TestClient, h: dict[str, str], project_id: int,
                       settings: Settings, store: Engine) -> None:  # fmt: skip
    queued = client.post("/runs", headers=h, json={"project_id": project_id, **FLAWED})
    assert queued.status_code == 202
    run = queued.json()
    assert (run["status"], run["triggered_by"], run["risk_level"]) == ("queued", "api:ci-bot", None)
    rid = run["id"]
    assert client.get(f"/runs/{rid}/report", headers=h).status_code == 409
    assert client.post(f"/runs/{rid}/approval", headers=h,
                       json={"decision": "approved"}).status_code == 409  # fmt: skip

    assert worker.run_once(store, settings.workspace) == rid
    assert worker.run_once(store, settings.workspace) is None  # the queue is empty
    done = client.get(f"/runs/{rid}", headers=h).json()
    assert done["status"] == "succeeded", done["error"]
    assert done["risk_level"] == "BLOCKER"
    assert done["summary"]["tested_percent"] is not None
    assert done["started_at"] <= done["finished_at"]

    md = client.get(f"/runs/{rid}/report?format=md", headers=h)
    assert md.headers["content-type"].startswith("text/markdown")
    assert md.text.startswith("# DeployRisk: `release/142-flawed`")
    junit = client.get(f"/runs/{rid}/report", headers=h, params={"format": "junit"})
    assert junit.text.startswith("<?xml")
    assert client.get(f"/runs/{rid}/report?format=pdf", headers=h).status_code == 422

    rejected = client.post(f"/runs/{rid}/approval", headers=h,
                           json={"decision": "rejected", "comment": "fix F2"})  # fmt: skip
    assert rejected.status_code == 201
    assert rejected.json()["user"] == "ci-bot"
    outcome = {"result": "rollback", "deployed_at": "2026-12-01T10:00:00Z"}
    assert client.post(f"/runs/{rid}/outcome", headers=h, json=outcome).status_code == 200
    again = client.post(f"/runs/{rid}/outcome", headers=h, json={**outcome, "result": "success"})
    assert again.json()["result"] == "success"  # corrected, not duplicated
    final = client.get(f"/runs/{rid}", headers=h).json()
    assert [a["decision"] for a in final["approvals"]] == ["rejected"]
    assert final["outcome"]["result"] == "success"
    assert [a for _, a in audit(store)][-5:] == [
        "run.created", "run.succeeded", "run.rejected", "run.outcome", "run.outcome",
    ]  # fmt: skip

    listed = client.get("/runs", headers=h, params={"project_id": project_id}).json()
    assert [r["id"] for r in listed] == [rid]
    assert client.get("/runs", headers=h, params={"project_id": 999}).json() == []
    assert client.get("/runs/999", headers=h).status_code == 404


def test_the_api_report_is_the_cli_report(client: TestClient, h: dict[str, str],
                                          project_id: int, settings: Settings,
                                          store: Engine) -> None:  # fmt: skip
    rid = client.post("/runs", headers=h, json={"project_id": project_id, **FLAWED}).json()["id"]
    worker.run_once(store, settings.workspace)
    via_api = client.get(f"/runs/{rid}/report", headers=h).json()

    project = client.get(f"/projects/{project_id}", headers=h).json()
    data = dict(project["settings"], project="loyalty", environments={
        e["name"]: {"git_ref": e["git_ref"], "config": e["config_path"]}
        for e in project["environments"]
    })  # fmt: skip
    config = settings.workspace / "deployrisk.yml"
    config.write_text(yaml.safe_dump(data), encoding="utf-8")
    out = settings.workspace / "cli.json"
    result = CliRunner().invoke(cli, [
        "analyze", "-c", str(config), "--release-ref", FLAWED["release_ref"],
        "--coverage", str(settings.workspace / "coverage/flawed.lcov"),
        "-f", "json", "-o", str(out), "--fail-on", "never",
    ])  # fmt: skip
    assert result.exit_code == 0, result.output
    assert via_api == json.loads(out.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "body",
    [
        {"sql_patch": "../outside"},
        {"release_ref": "r", "coverage": ["/etc/passwd"]},
    ],
)
def test_run_paths_stay_in_the_workspace(
    client: TestClient, h: dict[str, str], project_id: int, body: dict[str, object]
) -> None:
    response = client.post("/runs", headers=h, json={"project_id": project_id, **body})
    assert response.status_code == 422
    assert "outside the workspace" in response.text


def test_run_request_validation(client: TestClient, h: dict[str, str], project_id: int) -> None:
    assert client.post("/runs", headers=h, json={"project_id": project_id}).status_code == 422
    missing = client.post("/runs", headers=h, json={"project_id": 999, "release_ref": "r"})
    assert missing.status_code == 404


def test_failed_runs_report_why(client: TestClient, h: dict[str, str], project_id: int,
                                settings: Settings, store: Engine) -> None:  # fmt: skip
    bad = client.post("/runs", headers=h, json={"project_id": project_id, "release_ref": "no/ref"})
    rid = bad.json()["id"]
    worker.run_once(store, settings.workspace)
    run = client.get(f"/runs/{rid}", headers=h).json()
    assert run["status"] == "failed"
    assert run["error"].startswith("git:")
    assert client.post(f"/runs/{rid}/approval", headers=h,
                       json={"decision": "approved"}).status_code == 409  # fmt: skip


def test_missing_secret_fails_the_run_without_leaking(
    client: TestClient, h: dict[str, str], project_id: int, settings: Settings, store: Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.delenv("DR_TEST_MISSING_DSN", raising=False)
    env = {"git_ref": "env/test", "config_path": "config/test.env",
           "db_ref": "env:DR_TEST_MISSING_DSN"}  # fmt: skip
    assert client.put(f"/projects/{project_id}/environments/test", headers=h, json=env).is_success
    rid = client.post("/runs", headers=h, json={"project_id": project_id, **FLAWED}).json()["id"]
    worker.run_once(store, settings.workspace)
    run = client.get(f"/runs/{rid}", headers=h).json()
    assert run["status"] == "failed"
    assert "DR_TEST_MISSING_DSN" in run["error"]


def test_unexpected_errors_fail_the_run(client: TestClient, h: dict[str, str], project_id: int,
                                        settings: Settings, store: Engine,
                                        monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    def boom(*_: object) -> None:
        raise ZeroDivisionError

    monkeypatch.setattr(worker, "analyze", boom)
    rid = client.post("/runs", headers=h, json={"project_id": project_id, **FLAWED}).json()["id"]
    worker.run_once(store, settings.workspace)
    run = client.get(f"/runs/{rid}", headers=h).json()
    assert (run["status"], run["error"]) == (
        "failed", "internal error (ZeroDivisionError); see the worker log"
    )  # fmt: skip


def test_two_workers_never_take_the_same_run(client: TestClient, h: dict[str, str],
                                             project_id: int, store: Engine) -> None:  # fmt: skip
    for _ in range(2):
        client.post("/runs", headers=h, json={"project_id": project_id, **FLAWED})
    with transaction(store) as first:
        a = worker.claim(first)
        with transaction(store) as second:
            b = worker.claim(second)
            assert a is not None
            assert b is not None
            assert a.id != b.id
            with transaction(store) as third:
                assert worker.claim(third) is None


def test_openapi_contract_is_current() -> None:
    """api/openapi.json is the published contract; `make openapi` regenerates it."""
    contract = Path(__file__).resolve().parents[1] / "openapi.json"
    assert json.loads(contract.read_text(encoding="utf-8")) == document()
