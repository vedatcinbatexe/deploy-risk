"""Recording analyses and reading the history back."""

from pathlib import Path

import pytest
import yaml
from sqlalchemy import Engine, func, select

from deployrisk.connectors.shadow import AppliedStatement, Status
from deployrisk.connectors.sql_patch import parse_patch_text
from deployrisk.engine.analysis import IgnoreRule, build_report
from deployrisk.engine.checks.inputs import DbRelease, Release
from deployrisk.engine.findings import Finding, FindingCode
from deployrisk.engine.model import (
    Edge,
    EdgeKind,
    Layer,
    ObjectKey,
    ObjectKind,
    ObjectVersion,
    Snapshot,
    SnapshotMeta,
)
from deployrisk.pipeline import Analysis, analyze
from deployrisk.project import load_project
from deployrisk.runner import Request
from deployrisk.store import models as m
from deployrisk.store import runs
from deployrisk.store.db import transaction
from tests.sql_files import DEMO

K = ObjectKind
CALC = ObjectKey(K.FUNCTION, "loyalty", "calc(integer)")
BONUS = ObjectKey(K.FUNCTION, "loyalty", "bonus(integer)")
OTHER = ObjectKey(K.FUNCTION, "loyalty", "other(integer)")


def snap(env: str, texts: dict[ObjectKey, str], edges: tuple[Edge, ...] = ()) -> Snapshot:
    versions = {k: ObjectVersion.of_text(v) for k, v in texts.items()}
    return Snapshot(SnapshotMeta(Layer.DB, "postgres", env, "redacted"), versions, edges)


def db_analysis() -> Analysis:
    calls = (Edge(CALC, BONUS, EdgeKind.CALLS),)
    db = DbRelease(
        test=snap("test", {CALC: "v2", BONUS: "b", OTHER: "o"}, calls),
        prod=snap("prod", {CALC: "v1", OTHER: "o"}),
        release=snap("shadow", {CALC: "v2-patch", OTHER: "o"}, calls),
        statements=[AppliedStatement(s, Status.APPLIED)
                    for s in parse_patch_text("02.sql", "SELECT 1;").statements()],
    )  # fmt: skip
    findings = [
        Finding.create(FindingCode.PATCH_OBJECT_DIFFERS, CALC, "differs"),
        Finding.create(FindingCode.PATCH_OBJECT_MISSING, BONUS, "missing", path=(CALC, BONUS)),
        Finding.create(FindingCode.UNRELATED_DRIFT, OTHER, "unrelated"),
    ]
    ignore = [IgnoreRule("owned by BI", FindingCode.UNRELATED_DRIFT)]
    report = build_report(findings, release={"sql_patch": "p"}, ignore=ignore)
    return Analysis(Release("r", db=db), report)


def project_file(tmp_path: Path, repo: Path, name: str = "loyalty") -> Path:
    path = tmp_path / "deployrisk.yml"
    path.write_text(yaml.safe_dump({
        "project": name, "repo": str(repo),
        "config": {"env_specific": ["DATABASE_URL"]},
        "environments": {
            "test": {"git_ref": "env/test", "config": str(DEMO / "config" / "test.env")},
            "prod": {"git_ref": "env/prod", "config": str(DEMO / "config" / "prod.env")},
        },
    }), encoding="utf-8")  # fmt: skip
    return path


def test_record_db_analysis(store: Engine, tmp_path: Path, demo_repo: Path) -> None:
    config = load_project(project_file(tmp_path, demo_repo))
    analysis = db_analysis()
    with transaction(store) as s:
        project = runs.project_for_cli(s, config)
        run = runs.create_run(s, project.id, request={"sql_patch": "/x/p"}, triggered_by="t",
                              status="running")  # fmt: skip
        runs.record_analysis(s, run, analysis)
        run_id = run.id
    with transaction(store) as s:
        run = s.get_one(m.Run, run_id)
        assert (run.status, run.sql_patch_ref, run.error) == ("succeeded", "/x/p", None)
        assert run.finished_at is not None
        objects = {(o.name, o.normalized_text) for o in s.scalars(select(m.SnapshotObject))}
        # text only for objects a finding names (subject or path), suppressed ones too
        assert ("calc(integer)", "v2") in objects
        assert ("calc(integer)", "v1") in objects
        assert ("bonus(integer)", "b") in objects
        assert ("other(integer)", "o") in objects
        rows = s.scalars(select(m.Snapshot))
        snapshots = {(r.environment, r.environment_id is not None) for r in rows}
        assert snapshots == {("test", True), ("prod", True), ("shadow", False)}
        edges = list(s.scalars(select(m.SnapshotEdge)))
        assert {(e.from_key, e.to_key, e.kind) for e in edges} == {
            ("function:loyalty.calc(integer)", "function:loyalty.bonus(integer)", "calls")
        }
        rows = {f.code: f for f in s.scalars(select(m.Finding))}
        assert rows["UNRELATED_DRIFT"].suppressed_reason == "owned by BI"
        assert rows["PATCH_OBJECT_MISSING"].path == [CALC.to_json(), BONUS.to_json()]
        report = s.get_one(m.Report, run_id)
        assert (report.risk_level, report.score) == ("BLOCKER", 80)
        assert report.summary == {"findings": 2, "by_severity": {"BLOCKER": 1, "HIGH": 1},
                                  "suppressed": 1, "tested_percent": None}  # fmt: skip
        assert runs.load_report(s, run_id) == analysis.report
        assert runs.load_report(s, 999) is None


def test_untouched_objects_keep_no_text(store: Engine, tmp_path: Path, demo_repo: Path) -> None:
    config = load_project(project_file(tmp_path, demo_repo))
    analysis = db_analysis()
    analysis = Analysis(analysis.release, build_report([]))  # no findings: no text at all
    with transaction(store) as s:
        run = runs.create_run(s, runs.project_for_cli(s, config).id, request={}, triggered_by="t")
        runs.record_analysis(s, run, analysis)
        texts = s.scalar(select(func.count(m.SnapshotObject.normalized_text)))
        assert texts == 0
        assert s.scalar(select(func.count()).select_from(m.SnapshotObject)) == 7  # 3 + 2 + 2


def test_code_and_config_analysis(store: Engine, tmp_path: Path, demo_repo: Path) -> None:
    config = load_project(project_file(tmp_path, demo_repo))
    analysis = analyze(config, Request("release/142-flawed"))
    with transaction(store) as s:
        run = runs.create_run(s, runs.project_for_cli(s, config).id, request={}, triggered_by="t")
        runs.record_analysis(s, run, analysis)
        counts = runs.snapshot_counts(s, run.id)
        layers = {(env, layer) for env, layer, _, _ in counts}
        assert layers == {("test", "code"), ("prod", "code"), ("release", "code"),
                          ("test", "config"), ("prod", "config")}  # fmt: skip
        # config values never reach the store, not even for objects a finding names
        config_text = (
            select(func.count(m.SnapshotObject.normalized_text))
            .join(m.Snapshot)
            .where(m.Snapshot.layer == "config")
        )
        assert s.scalar(config_text) == 0
        codes = {f.code for f in s.scalars(select(m.Finding))}
        assert codes >= {"MISSING_MODULE", "CONFIG_MISSING"}


def test_cli_project_is_created_once_and_not_modified(store: Engine, tmp_path: Path,
                                                      demo_repo: Path) -> None:  # fmt: skip
    config = load_project(project_file(tmp_path, demo_repo))
    with transaction(store) as s:
        first = runs.project_for_cli(s, config)
        first.settings = {"managed": "by the API"}
    with transaction(store) as s:
        again = runs.project_for_cli(s, config)
        assert again.id == first.id
        assert again.settings == {"managed": "by the API"}
        rows = s.scalars(select(m.Environment))
        envs = {(e.name, e.kind, e.git_ref, e.db_config_ref) for e in rows}
        assert envs == {("test", "test", "env/test", None), ("prod", "prod", "env/prod", None)}


def test_history_and_failures(store: Engine, tmp_path: Path, demo_repo: Path) -> None:
    with transaction(store) as s:
        for name in ("alpha", "beta"):
            config = load_project(project_file(tmp_path, demo_repo, name))
            project = runs.project_for_cli(s, config)
            run = runs.create_run(s, project.id, request={"release_ref": "r1"}, triggered_by="t")
            runs.record_failure(s, run, "git: no such ref")
        ok = runs.create_run(s, project.id, request={"release_ref": "r2", "sql_patch": "/p/good"},
                             triggered_by="t", status="running")  # fmt: skip
        runs.record_analysis(s, ok, db_analysis())
    with transaction(store) as s:
        all_runs = runs.history(s)
        assert [(r.project, r.status, r.release_ref) for r in all_runs] == [
            ("beta", "succeeded", "r2"), ("beta", "failed", "r1"), ("alpha", "failed", "r1")
        ]  # fmt: skip
        latest = all_runs[0]
        assert (latest.risk_level, latest.score, latest.findings) == ("BLOCKER", 80, 2)
        assert all_runs[1].findings is None
        assert [r.project for r in runs.history(s, "alpha")] == ["alpha"]
        assert len(runs.history(s, limit=1)) == 1
        failed = s.get_one(m.Run, all_runs[1].id)
        assert failed.error == "git: no such ref"


def test_create_run_status(store: Engine, tmp_path: Path, demo_repo: Path) -> None:
    config = load_project(project_file(tmp_path, demo_repo))
    with transaction(store) as s:
        project = runs.project_for_cli(s, config)
        queued = runs.create_run(s, project.id, request={}, triggered_by="api:x")
        running = runs.create_run(s, project.id, request={}, triggered_by="cli", status="running")
        assert (queued.status, queued.started_at) == ("queued", None)
        assert running.started_at is not None
    with pytest.raises(Exception, match="ck_run_status"), transaction(store) as s:
        runs.create_run(s, project.id, request={}, triggered_by="x", status="exploded")
