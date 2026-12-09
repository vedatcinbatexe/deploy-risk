"""Pieces shared by the CLI commands."""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy.exc import SQLAlchemyError

from deployrisk.engine.findings import Report, Severity
from deployrisk.pipeline import Analysis, analyze
from deployrisk.project import Project, ProjectError, load_project
from deployrisk.runner import Request, RunError

EXIT_OK, EXIT_RISK, EXIT_ERROR = 0, 1, 2

StoreOption = Annotated[
    str | None,
    typer.Option(
        "--store", envvar="DEPLOYRISK_STORE_DSN", show_default=False,
        help="App store DSN (postgresql://…): record this run in the history.",
    ),
]  # fmt: skip

ConfigOption = Annotated[
    Path,
    typer.Option("--config", "-c", envvar="DEPLOYRISK_CONFIG", help="Project file."),
]


class FailOn(StrEnum):
    BLOCKER = "blocker"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"
    NEVER = "never"

    @property
    def severity(self) -> Severity | None:
        return None if self is FailOn.NEVER else Severity.parse(self.value)


def fail(message: str) -> typer.Exit:
    typer.secho(f"✗ {message}", fg="red", err=True)
    return typer.Exit(code=EXIT_ERROR)


def load(config: Path) -> Project:
    try:
        return load_project(config)
    except ProjectError as exc:
        raise fail(str(exc)) from exc


def analyze_project(config: Path, request: Request, *, store: str | None = None,
                    triggered_by: str = "cli") -> tuple[Report, Project]:  # fmt: skip
    """Build the release, run every check, apply the project's rules."""
    project = load(config)
    return analyze_loaded(project, request, store=store, triggered_by=triggered_by), project


def analyze_loaded(project: Project, request: Request, *, store: str | None = None,
                   triggered_by: str = "cli") -> Report:  # fmt: skip
    """With ``store``, the run is recorded (a failed one too, with its error)."""
    recorder = _recorder(store, project, request, triggered_by) if store else None
    try:
        analysis = analyze(project, request)
    except RunError as exc:
        if recorder is not None:
            recorder(None, str(exc))
        raise fail(str(exc)) from exc
    if recorder is not None:
        run_id = recorder(analysis, None)
        typer.echo(f"Stored as run {run_id} in the app store.", err=True)
    return analysis.report


def request_json(request: Request) -> dict[str, object]:
    return {
        "release_ref": request.release_ref,
        "sql_patch": str(request.sql_patch) if request.sql_patch else None,
        "use_baseline": request.use_baseline,
        "coverage": [str(p) for p in request.coverage],
    }


def _recorder(store: str, project: Project, request: Request,
              triggered_by: str) -> Callable[[Analysis | None, str | None], int]:  # fmt: skip
    """Checks the store before the analysis, so a bad DSN fails fast; returns a
    callback that records the outcome."""
    from deployrisk.connectors.postgres import redact_dsn
    from deployrisk.store import runs
    from deployrisk.store.db import StoreError, engine_for, require_current, transaction

    try:
        engine = engine_for(store)
        require_current(engine)
    except StoreError as exc:
        raise fail(f"app store: {exc}") from exc
    except SQLAlchemyError as exc:
        raise fail(f"cannot use the app store ({redact_dsn(store)})") from exc
    started = runs.now()

    def record(analysis: Analysis | None, error: str | None) -> int:
        try:
            with transaction(engine) as session:
                row = runs.project_for_cli(session, project)
                run = runs.create_run(session, row.id, request=request_json(request),
                                      triggered_by=triggered_by, status="running")  # fmt: skip
                run.started_at = started
                if analysis is not None:
                    runs.record_analysis(session, run, analysis)
                else:
                    runs.record_failure(session, run, error or "failed")
                return run.id
        except SQLAlchemyError as exc:
            raise fail(f"cannot write to the app store ({redact_dsn(store)})") from exc
        finally:
            engine.dispose()

    return record


def summary_line(report: Report, out: Path | None = None) -> str:
    level = report.level or Severity.LOW
    return (f"Risk {level.name} (score {report.score}/100), {len(report.findings)} findings"
            + (f", {len(report.suppressed)} ignored" if report.suppressed else "")
            + (f" → {out}" if out else ""))  # fmt: skip
