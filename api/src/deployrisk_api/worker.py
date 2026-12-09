"""The analysis worker. The ``run`` table is the queue: a queued run is claimed with
``FOR UPDATE SKIP LOCKED``, so several workers never take the same run, and nothing
but Postgres is needed (no Redis, no broker: simpler on-prem)."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from deployrisk.pipeline import analyze
from deployrisk.project import ProjectError
from deployrisk.runner import Request, RunError
from deployrisk.store import models as m
from deployrisk.store import runs
from deployrisk.store.db import transaction
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from deployrisk_api import projects
from deployrisk_api.secrets import SecretError, resolve
from deployrisk_api.workspace import PathError, inside

log = logging.getLogger("deployrisk.worker")


def claim(session: Session) -> m.Run | None:
    query = (
        select(m.Run)
        .where(m.Run.status == "queued")
        .order_by(m.Run.created_at, m.Run.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    run = session.scalar(query)
    if run is not None:
        run.status, run.started_at = "running", runs.now()
    return run


def run_once(engine: Engine, workspace: Path) -> int | None:
    """Process the oldest queued run, if any; returns its id."""
    with transaction(engine) as session:
        run = claim(session)
        if run is None:
            return None
        run_id = run.id
    process(engine, workspace, run_id)
    return run_id


def process(engine: Engine, workspace: Path, run_id: int) -> None:
    with transaction(engine) as session:
        run = session.get_one(m.Run, run_id)
        project = session.get_one(m.Project, run.project_id)
        envs = list(
            session.scalars(select(m.Environment).where(m.Environment.project_id == project.id))
        )
        request_data = dict(run.request)
    error: str | None = None
    analysis = None
    try:
        config = projects.build(project, envs, workspace, resolve=resolve)
        analysis = analyze(config, _request(request_data, workspace))
    except (ProjectError, SecretError, PathError, RunError) as exc:
        error = str(exc)
    except Exception as exc:  # a bug must not leave the run "running" forever
        log.exception("run %s failed", run_id)
        error = f"internal error ({type(exc).__name__}); see the worker log"
    with transaction(engine) as session:
        run = session.get_one(m.Run, run_id)
        if analysis is not None:
            runs.record_analysis(session, run, analysis)
        else:
            runs.record_failure(session, run, error or "failed")
        session.add(m.AuditLog(actor="worker", action=f"run.{run.status}", run_id=run_id))
    log.info("run %s %s", run_id, "succeeded" if analysis is not None else f"failed: {error}")


def _request(data: dict[str, object], workspace: Path) -> Request:
    patch, release = data.get("sql_patch"), data.get("release_ref")
    coverage = data.get("coverage")
    paths = [str(p) for p in coverage] if isinstance(coverage, list) else []
    return Request(
        release_ref=release if isinstance(release, str) else None,
        sql_patch=inside(workspace, patch) if isinstance(patch, str) else None,
        use_baseline=bool(data.get("use_baseline", True)),
        coverage=tuple(inside(workspace, p) for p in paths),
    )


def serve(engine: Engine, workspace: Path, *, poll: float = 2.0,
          stop: threading.Event | None = None) -> None:  # fmt: skip
    """Process runs until ``stop`` is set; sleeps ``poll`` seconds when the queue is empty."""
    stop = stop or threading.Event()
    log.info("worker started (workspace %s)", workspace)
    while not stop.is_set():
        try:
            if run_once(engine, workspace) is None:
                stop.wait(poll)
        except Exception:  # the store is unreachable, …: keep going
            log.exception("worker loop error")
            stop.wait(poll)
