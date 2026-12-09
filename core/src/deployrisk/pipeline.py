"""One analysis, start to finish: inputs → checks → report. The CLI and the API worker
both run exactly this, so they produce the same report for the same inputs."""

from __future__ import annotations

from dataclasses import dataclass

from deployrisk.engine.analysis import build_report, run_checks
from deployrisk.engine.checks.inputs import Release
from deployrisk.engine.checks.test_impact import summarize
from deployrisk.engine.findings import Report
from deployrisk.project import Project
from deployrisk.runner import Request, build_release


@dataclass(frozen=True)
class Analysis:
    release: Release
    report: Report


def analyze(project: Project, request: Request) -> Analysis:
    """Raises ``runner.RunError`` when an input can't be read."""
    release, info = build_release(project, request)
    findings = run_checks(release, max_hops=project.max_hops)
    report = build_report(
        findings, release=info, ignore=project.ignore, severity=project.severity,
        test_impact=summarize(release, project.modules),
    )  # fmt: skip
    return Analysis(release, report)
