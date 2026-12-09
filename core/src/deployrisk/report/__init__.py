"""Report renderers: JSON (versioned schema), Markdown (also the PR comment), JUnit XML."""

from __future__ import annotations

from enum import StrEnum

from deployrisk.engine.findings import Report, Severity
from deployrisk.report.json_report import render_json
from deployrisk.report.junit import render_junit
from deployrisk.report.markdown import render_markdown


class Format(StrEnum):
    MD = "md"
    JSON = "json"
    JUNIT = "junit"


def render(report: Report, fmt: Format, *, fail_on: Severity = Severity.BLOCKER) -> str:
    if fmt is Format.JSON:
        return render_json(report)
    if fmt is Format.JUNIT:
        return render_junit(report, fail_on=fail_on)
    return render_markdown(report)


__all__ = ["Format", "render", "render_json", "render_junit", "render_markdown"]
