"""Pieces shared by the CLI commands."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from deployrisk.engine.analysis import build_report, run_checks
from deployrisk.engine.checks.test_impact import summarize
from deployrisk.engine.findings import Report, Severity
from deployrisk.project import Project, ProjectError, load_project
from deployrisk.runner import Request, RunError, build_release

EXIT_OK, EXIT_RISK, EXIT_ERROR = 0, 1, 2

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


def analyze_project(config: Path, request: Request) -> tuple[Report, Project]:
    """Build the release, run every check, apply the project's rules."""
    project = load(config)
    return analyze_loaded(project, request), project


def analyze_loaded(project: Project, request: Request) -> Report:
    try:
        release, info = build_release(project, request)
    except RunError as exc:
        raise fail(str(exc)) from exc
    findings = run_checks(release, max_hops=project.max_hops)
    return build_report(findings, release=info, ignore=project.ignore, severity=project.severity,
                        test_impact=summarize(release, project.modules))  # fmt: skip


def summary_line(report: Report, out: Path | None = None) -> str:
    level = report.level or Severity.LOW
    return (f"Risk {level.name} (score {report.score}/100), {len(report.findings)} findings"
            + (f", {len(report.suppressed)} ignored" if report.suppressed else "")
            + (f" → {out}" if out else ""))  # fmt: skip
