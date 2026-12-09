"""The DeployRisk API (FastAPI). OpenAPI at /docs; the contract is api/openapi.json."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated, Any, Literal

from deployrisk.engine.findings import Severity
from deployrisk.project import ProjectError
from deployrisk.report import Format, render
from deployrisk.store import models as m
from deployrisk.store import runs
from deployrisk.store.db import engine_for, require_current, sessions
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import Engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deployrisk_api import __version__, auth, projects
from deployrisk_api.schemas import (
    ApprovalIn,
    ApprovalOut,
    EnvironmentIn,
    EnvironmentOut,
    OutcomeIn,
    OutcomeOut,
    ProjectIn,
    ProjectOut,
    ProjectPatch,
    RunIn,
    RunOut,
)
from deployrisk_api.settings import Settings
from deployrisk_api.workspace import PathError, inside

bearer = HTTPBearer(auto_error=False, description="Authorization: Bearer <API key>")
header_key = APIKeyHeader(name="X-API-Key", auto_error=False)


def session(request: Request) -> Iterator[Session]:
    with request.app.state.sessions.begin() as s:
        yield s


Db = Annotated[Session, Depends(session)]


def caller(
    db: Db,
    token: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    key: Annotated[str | None, Depends(header_key)],
) -> m.ApiKey:
    value = token.credentials if token is not None else key
    found = auth.lookup(db, value) if value else None
    if found is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "a valid API key is required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return found


Caller = Annotated[m.ApiKey, Depends(caller)]


def create_app(settings: Settings, engine: Engine | None = None) -> FastAPI:
    engine = engine or engine_for(settings.store_dsn)
    require_current(engine)  # fail at startup, not on the first request
    app = FastAPI(
        title="DeployRisk API", version=__version__,
        description="Projects, environments, analysis runs, reports, approvals and "
        "deployment outcomes. Every endpoint except /health needs an API key.",
    )  # fmt: skip

    app.state.sessions = sessions(engine)

    def audit(db: Session, who: m.ApiKey, action: str, run_id: int | None = None,
              **details: Any) -> None:  # fmt: skip
        db.add(m.AuditLog(actor=who.name, action=action, run_id=run_id, details=details))

    # --- health ---------------------------------------------------------------------------
    @app.get("/health", tags=["service"])
    def health(db: Db) -> dict[str, str]:
        db.execute(select(1))
        return {"status": "ok", "version": __version__}

    # --- projects -------------------------------------------------------------------------
    def project_out(db: Session, row: m.Project) -> ProjectOut:
        envs = db.scalars(select(m.Environment).where(m.Environment.project_id == row.id)
                          .order_by(m.Environment.name))  # fmt: skip
        return ProjectOut(id=row.id, name=row.name, settings=row.settings,
                          created_at=row.created_at,
                          environments=[env_out(e) for e in envs])  # fmt: skip

    def get_project(db: Session, project_id: int) -> m.Project:
        row = db.get(m.Project, project_id)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such project")
        return row

    def check_settings(db: Session, row: m.Project) -> None:
        envs = db.scalars(select(m.Environment).where(m.Environment.project_id == row.id))
        try:
            projects.validate(row, envs, settings.workspace)
        except ProjectError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc

    @app.post("/projects", status_code=201, tags=["projects"])
    def create_project(body: ProjectIn, db: Db, who: Caller) -> ProjectOut:
        if db.scalar(select(m.Project).where(m.Project.name == body.name)) is not None:
            raise HTTPException(status.HTTP_409_CONFLICT, "a project with this name exists")
        row = m.Project(name=body.name, settings=body.settings.model_dump(exclude_none=True))
        db.add(row)
        db.flush()
        check_settings(db, row)
        audit(db, who, "project.created", name=row.name)
        return project_out(db, row)

    @app.get("/projects", tags=["projects"])
    def list_projects(db: Db, _who: Caller) -> list[ProjectOut]:
        return [project_out(db, p) for p in db.scalars(select(m.Project).order_by(m.Project.id))]

    @app.get("/projects/{project_id}", tags=["projects"])
    def read_project(project_id: int, db: Db, _who: Caller) -> ProjectOut:
        return project_out(db, get_project(db, project_id))

    @app.patch("/projects/{project_id}", tags=["projects"])
    def update_project(project_id: int, body: ProjectPatch, db: Db, who: Caller) -> ProjectOut:
        row = get_project(db, project_id)
        row.settings = body.settings.model_dump(exclude_none=True)
        check_settings(db, row)
        audit(db, who, "project.updated", name=row.name)
        return project_out(db, row)

    @app.delete("/projects/{project_id}", status_code=204, tags=["projects"])
    def delete_project(project_id: int, db: Db, who: Caller) -> Response:
        row = get_project(db, project_id)
        audit(db, who, "project.deleted", name=row.name)
        db.delete(row)
        return Response(status_code=204)

    # --- environments ---------------------------------------------------------------------
    def env_out(e: m.Environment) -> EnvironmentOut:
        return EnvironmentOut(id=e.id, name=e.name, kind=e.kind, git_ref=e.git_ref,
                              db_ref=e.db_config_ref, baseline_db_ref=e.baseline_db_ref,
                              config_path=e.config_source_ref)  # fmt: skip

    @app.put("/projects/{project_id}/environments/{name}", tags=["projects"])
    def put_environment(project_id: int, name: str, body: EnvironmentIn, db: Db,
                        who: Caller) -> EnvironmentOut:  # fmt: skip
        row = get_project(db, project_id)
        if not name.replace("-", "").replace("_", "").isalnum() or len(name) > 100:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid environment name")
        env = db.scalar(select(m.Environment).where(m.Environment.project_id == row.id,
                                                    m.Environment.name == name))  # fmt: skip
        if env is None:
            env = m.Environment(project_id=row.id, name=name)
            db.add(env)
        env.kind = body.kind or (name if name in ("test", "prod") else "other")
        env.git_ref, env.db_config_ref = body.git_ref, body.db_ref
        env.baseline_db_ref, env.config_source_ref = body.baseline_db_ref, body.config_path
        db.flush()
        check_settings(db, row)
        audit(db, who, "environment.updated", project=row.name, environment=name)
        return env_out(env)

    @app.delete("/projects/{project_id}/environments/{name}", status_code=204, tags=["projects"])
    def delete_environment(project_id: int, name: str, db: Db, who: Caller) -> Response:
        row = get_project(db, project_id)
        env = db.scalar(select(m.Environment).where(m.Environment.project_id == row.id,
                                                    m.Environment.name == name))  # fmt: skip
        if env is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such environment")
        db.delete(env)
        audit(db, who, "environment.deleted", project=row.name, environment=name)
        return Response(status_code=204)

    # --- runs -----------------------------------------------------------------------------
    def get_run(db: Session, run_id: int) -> m.Run:
        run = db.get(m.Run, run_id)
        if run is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no such run")
        return run

    def run_out(db: Session, run: m.Run) -> RunOut:
        report = db.get(m.Report, run.id)
        approvals = db.scalars(select(m.Approval).where(m.Approval.run_id == run.id)
                               .order_by(m.Approval.id))  # fmt: skip
        outcome = db.get(m.DeploymentOutcome, run.id)
        return RunOut(
            id=run.id, project_id=run.project_id, status=run.status,
            release_ref=run.release_ref, sql_patch=run.sql_patch_ref, request=run.request,
            triggered_by=run.triggered_by, created_at=run.created_at,
            started_at=run.started_at, finished_at=run.finished_at, error=run.error,
            risk_level=report.risk_level if report else None,
            score=report.score if report else None,
            summary=report.summary if report else None,
            approvals=[ApprovalOut(id=a.id, decision=a.decision, user=a.user, comment=a.comment,
                                   decided_at=a.decided_at) for a in approvals],
            outcome=OutcomeOut(result=outcome.result, deployed_at=outcome.deployed_at,
                               notes=outcome.notes, recorded_by=outcome.recorded_by,
                               recorded_at=outcome.recorded_at) if outcome else None,
        )  # fmt: skip

    @app.post("/runs", status_code=202, tags=["runs"])
    def create_run(body: RunIn, db: Db, who: Caller) -> RunOut:
        """Queue an analysis; a worker picks it up. Poll GET /runs/{id} for its status."""
        get_project(db, body.project_id)
        try:
            for path in (body.sql_patch, *body.coverage):
                if path is not None:
                    inside(settings.workspace, path)
        except PathError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
        run = runs.create_run(db, body.project_id, request=body.model_dump(exclude={"project_id"}),
                              triggered_by=f"api:{who.name}")  # fmt: skip
        audit(db, who, "run.created", run.id)
        return run_out(db, run)

    @app.get("/runs", tags=["runs"])
    def list_runs(db: Db, _who: Caller, project_id: int | None = None,
                  limit: Annotated[int, Query(ge=1, le=500)] = 50) -> list[RunOut]:  # fmt: skip
        query = select(m.Run).order_by(m.Run.id.desc()).limit(limit)
        if project_id is not None:
            query = query.where(m.Run.project_id == project_id)
        return [run_out(db, r) for r in db.scalars(query)]

    @app.get("/runs/{run_id}", tags=["runs"])
    def read_run(run_id: int, db: Db, _who: Caller) -> RunOut:
        return run_out(db, get_run(db, run_id))

    @app.get("/runs/{run_id}/report", tags=["runs"],
             responses={200: {"content": {"application/json": {}, "text/markdown": {},
                                          "application/xml": {}}}})  # fmt: skip
    def read_report(
        run_id: int,
        db: Db,
        _who: Caller,
        format: Literal["json", "md", "junit"] = "json",
        fail_on: Literal["blocker", "high", "medium", "low"] = "blocker",
    ) -> Response:
        """The report, rendered exactly as `deployrisk analyze --format …` renders it."""
        run = get_run(db, run_id)
        report = runs.load_report(db, run.id)
        if report is None:
            raise HTTPException(status.HTTP_409_CONFLICT, f"the run is {run.status}: no report")
        text = render(report, Format(format), fail_on=Severity.parse(fail_on))
        media = {"json": "application/json", "md": "text/markdown; charset=utf-8",
                 "junit": "application/xml"}[format]  # fmt: skip
        return Response(text, media_type=media)

    @app.post("/runs/{run_id}/approval", status_code=201, tags=["runs"])
    def approve(run_id: int, body: ApprovalIn, db: Db, who: Caller) -> ApprovalOut:
        """Approve or reject a finished run; recorded with an audit entry."""
        run = get_run(db, run_id)
        if run.status != "succeeded":
            raise HTTPException(status.HTTP_409_CONFLICT, f"the run is {run.status}")
        row = m.Approval(run_id=run.id, decision=body.decision, user=who.name,
                         comment=body.comment)  # fmt: skip
        db.add(row)
        db.flush()
        db.refresh(row)
        audit(db, who, f"run.{body.decision}", run.id, approval_id=row.id, comment=body.comment)
        return ApprovalOut(id=row.id, decision=row.decision, user=row.user, comment=row.comment,
                           decided_at=row.decided_at)  # fmt: skip

    @app.post("/runs/{run_id}/outcome", tags=["runs"])
    def record_outcome(run_id: int, body: OutcomeIn, db: Db, who: Caller) -> OutcomeOut:
        """What happened after deploying (success, rollback, incident): the ML labels."""
        run = get_run(db, run_id)
        row = db.get(m.DeploymentOutcome, run.id)
        if row is None:
            row = m.DeploymentOutcome(run_id=run.id)
            db.add(row)
        row.result, row.deployed_at, row.notes = body.result, body.deployed_at, body.notes
        row.recorded_by, row.recorded_at = who.name, runs.now()
        db.flush()
        audit(db, who, "run.outcome", run.id, result=body.result)
        return OutcomeOut(result=row.result, deployed_at=row.deployed_at, notes=row.notes,
                          recorded_by=row.recorded_by, recorded_at=row.recorded_at)  # fmt: skip

    @app.exception_handler(IntegrityError)
    def conflict(_request: Request, _exc: IntegrityError) -> Response:
        return Response('{"detail":"conflicting change"}', status_code=409,
                        media_type="application/json")  # fmt: skip

    return app
