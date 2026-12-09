"""Writing analyses into the store and reading the history back."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from deployrisk.engine.findings import Finding as EngineFinding
from deployrisk.engine.findings import Report as EngineReport
from deployrisk.engine.model import Layer, ObjectKey
from deployrisk.engine.model import Snapshot as EngineSnapshot
from deployrisk.pipeline import Analysis
from deployrisk.project import Project as ProjectConfig
from deployrisk.store import models as m

ENV_KINDS = {"test": "test", "prod": "prod"}


def now() -> datetime:
    return datetime.now(UTC)


# --- projects -------------------------------------------------------------------------------
def project_for_cli(session: Session, config: ProjectConfig) -> m.Project:
    """The project a CLI run belongs to, by name. Created with its test and prod
    environments if it's new; an existing project (perhaps managed through the API)
    isn't modified. DSNs are never stored."""
    row = session.scalar(select(m.Project).where(m.Project.name == config.name))
    if row is None:
        row = m.Project(name=config.name, settings={})
        session.add(row)
        session.flush()
        for env in (config.test, config.prod):
            session.add(m.Environment(
                project_id=row.id, name=env.name, kind=ENV_KINDS.get(env.name, "other"),
                git_ref=env.git_ref,
                config_source_ref=str(env.config) if env.config else None,
            ))  # fmt: skip
        session.flush()
    return row


# --- runs -----------------------------------------------------------------------------------
def create_run(session: Session, project_id: int, *, request: dict[str, Any],
               triggered_by: str, status: str = "queued") -> m.Run:  # fmt: skip
    run = m.Run(
        project_id=project_id, status=status, request=request, triggered_by=triggered_by,
        release_ref=request.get("release_ref"), sql_patch_ref=request.get("sql_patch"),
        started_at=now() if status == "running" else None,
    )  # fmt: skip
    session.add(run)
    session.flush()
    return run


def record_failure(session: Session, run: m.Run, message: str) -> None:
    run.status, run.error, run.finished_at = "failed", message, now()


def record_analysis(session: Session, run: m.Run, analysis: Analysis) -> None:
    """Snapshots, findings and the report of a finished run."""
    report = analysis.report
    keep_text = _finding_keys([*report.findings, *(s.finding for s in report.suppressed)])
    query = select(m.Environment).where(m.Environment.project_id == run.project_id)
    environments = {e.name: e.id for e in session.scalars(query)}
    for snapshot in _snapshots(analysis):
        _save_snapshot(session, run.id, snapshot, environments, keep_text)
    rows = [_finding_row(run.id, f, None) for f in report.findings]
    rows += [_finding_row(run.id, s.finding, s.reason) for s in report.suppressed]
    if rows:
        session.execute(insert(m.Finding), rows)
    session.add(m.Report(
        run_id=run.id, risk_level=report.level.name if report.level else None, score=report.score,
        summary=_summary(report), document=report.to_json(),
    ))  # fmt: skip
    run.status, run.error, run.finished_at = "succeeded", None, now()
    session.flush()


def _snapshots(analysis: Analysis) -> Iterator[EngineSnapshot]:
    release = analysis.release
    if release.code is not None:
        yield from (release.code.test, release.code.prod, release.code.release)
    if release.db is not None:
        yield from (release.db.test, release.db.prod, release.db.release)
        if release.db.baseline is not None:
            yield release.db.baseline
    if release.config is not None:
        yield from (release.config.test, release.config.prod)


def _save_snapshot(
    session: Session,
    run_id: int,
    snapshot: EngineSnapshot,
    environments: dict[str, int],
    keep_text: frozenset[ObjectKey],
) -> None:
    meta = snapshot.meta
    row = m.Snapshot(
        run_id=run_id, environment_id=environments.get(meta.environment),
        environment=meta.environment, layer=meta.layer.value, source=meta.source,
        ref=meta.ref, captured_at=meta.captured_at,
    )  # fmt: skip
    session.add(row)
    session.flush()
    objects = [
        {
            "snapshot_id": row.id, "kind": key.kind.value, "namespace": key.namespace,
            "name": key.name, "hash": version.hash, "metadata_": dict(version.metadata),
            "normalized_text": _text(key, version.text, meta.layer, keep_text),
        }
        for key, version in snapshot.items()
    ]  # fmt: skip
    if objects:
        session.execute(insert(m.SnapshotObject), objects)
    edges = [
        {"snapshot_id": row.id, "from_key": str(e.src), "to_key": str(e.dst), "kind": e.kind.value}
        for e in snapshot.edges
    ]
    if edges:
        session.execute(insert(m.SnapshotEdge), edges)


def _text(key: ObjectKey, text: str | None, layer: Layer,
          keep: frozenset[ObjectKey]) -> str | None:  # fmt: skip
    """Config values are never stored; other text only where a finding needs it."""
    return text if key in keep and layer is not Layer.CONFIG else None


def _finding_keys(findings: Iterable[EngineFinding]) -> frozenset[ObjectKey]:
    return frozenset(k for f in findings for k in (f.subject, *f.path))


def _finding_row(run_id: int, f: EngineFinding, suppressed: str | None) -> dict[str, Any]:
    data = f.to_json()
    return {
        "run_id": run_id, "check": f.check.value, "code": f.code.value,
        "severity": f.severity.name, "layer": f.layer.value, "object_key": str(f.subject),
        "message": f.message, "location": data["location"], "path": data["path"],
        "evidence": data["evidence"], "suppressed_reason": suppressed,
    }  # fmt: skip


def _summary(report: EngineReport) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for f in report.findings:
        counts[f.severity.name] = counts.get(f.severity.name, 0) + 1
    tested = report.test_impact.get("tested_percent") if report.test_impact else None
    return {"findings": len(report.findings), "by_severity": counts,
            "suppressed": len(report.suppressed), "tested_percent": tested}  # fmt: skip


# --- reading --------------------------------------------------------------------------------
@dataclass(frozen=True)
class RunSummary:
    id: int
    project: str
    status: str
    release_ref: str | None
    sql_patch_ref: str | None
    risk_level: str | None
    score: int | None
    findings: int | None
    triggered_by: str
    created_at: datetime


def history(session: Session, project: str | None = None, limit: int = 20) -> list[RunSummary]:
    query = (
        select(m.Run, m.Project.name, m.Report)
        .join(m.Project, m.Project.id == m.Run.project_id)
        .outerjoin(m.Report, m.Report.run_id == m.Run.id)
        .order_by(m.Run.id.desc())
        .limit(limit)
    )
    if project is not None:
        query = query.where(m.Project.name == project)
    return [_summary_row(run, name, report) for run, name, report in session.execute(query)]


def _summary_row(run: m.Run, project: str, report: m.Report | None) -> RunSummary:
    findings = report.summary.get("findings") if report is not None else None
    return RunSummary(
        run.id, project, run.status, run.release_ref, run.sql_patch_ref,
        report.risk_level if report else None, report.score if report else None,
        findings if isinstance(findings, int) else None, run.triggered_by, run.created_at,
    )  # fmt: skip


def load_report(session: Session, run_id: int) -> EngineReport | None:
    row = session.get(m.Report, run_id)
    return EngineReport.from_json(row.document) if row is not None else None


def snapshot_counts(session: Session, run_id: int) -> Sequence[tuple[str, str, int, int]]:
    """(environment, layer, objects, objects with text) per snapshot of a run."""
    query = (
        select(
            m.Snapshot.environment,
            m.Snapshot.layer,
            func.count(m.SnapshotObject.name),
            func.count(m.SnapshotObject.normalized_text),
        )
        .join(m.SnapshotObject, m.SnapshotObject.snapshot_id == m.Snapshot.id)
        .where(m.Snapshot.run_id == run_id)
        .group_by(m.Snapshot.id, m.Snapshot.environment, m.Snapshot.layer)
        .order_by(m.Snapshot.id)
    )
    return [(e, layer, n, t) for e, layer, n, t in session.execute(query)]
