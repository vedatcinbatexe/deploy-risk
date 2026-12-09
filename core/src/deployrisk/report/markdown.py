"""Markdown report: a summary for the PR comment, then every finding with its evidence."""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from deployrisk.engine.findings import Check, Finding, Report, Severity
from deployrisk.engine.graph import format_path
from deployrisk.engine.jsonutil import JsonValue
from deployrisk.engine.scoring import points

ICONS: Mapping[Severity, str] = {
    Severity.BLOCKER: "⛔", Severity.HIGH: "🔴", Severity.MEDIUM: "🟠",
    Severity.LOW: "🟡", Severity.INFO: "⚪",
}  # fmt: skip
TITLES: Mapping[Check, str] = {
    Check.PATCH_VERIFICATION: "Patch Verification: is the release what was tested?",
    Check.CONSISTENCY: "Environment Consistency: will it run on prod?",
    Check.DRIFT: "Drift Detection: will prod behave like test did?",
    Check.TEST_IMPACT: "Test Impact: did a test exercise the change?",
}
_SHOWN_EVIDENCE = ("error", "reason", "direction", "reference", "found_as", "read_by", "before",
                   "after", "callers", "statement")  # fmt: skip


def render_markdown(report: Report) -> str:
    out: list[str] = []
    level = report.level.name if report.level is not None else "UNSCORED"
    icon = ICONS.get(report.level, "") if report.level is not None else ""
    title = str(report.release.get("release_ref") or report.release.get("sql_patch") or "release")
    out.append(f"# DeployRisk: {_code(title)}")
    out.append("")
    out.append(f"**Risk: {icon} {level}** · score **{report.score}**/100 · "
               f"{len(report.findings)} findings")  # fmt: skip
    out += _inputs(report.release)
    out.append("")
    out += _summary(report.findings)
    for check in Check:
        findings = [f for f in report.findings if f.check is check]
        if not findings:
            continue
        out += ["", f"## {TITLES[check]}", "", "| | Finding | Object | Where | Details |",
                "|---|---|---|---|---|"]  # fmt: skip
        out += [_row(f) for f in findings]
        out += _details(findings)
    out += _test_impact(report.test_impact)
    if report.suppressed:
        out += ["", "## Ignored by deployrisk.yml", "", "| Finding | Object | Reason |",
                "|---|---|---|"]  # fmt: skip
        out += [f"| {s.finding.code.value} | {_code(s.finding.subject.display())} | "
                f"{_cell(s.reason)} |" for s in report.suppressed]  # fmt: skip
    out.append("")
    return "\n".join(out)


def _test_impact(summary: Mapping[str, JsonValue] | None) -> list[str]:
    """Changed objects per module and how many a test exercised."""
    if summary is None:
        return []
    out = ["", "## Test coverage of the change", ""]
    percent = summary.get("tested_percent")
    evidence = (("code (lcov)", "code_assessed"), ("DB (pgTAP)", "db_assessed"))
    sides = [name for name, key in evidence if summary.get(key)]
    if percent is None:
        out.append(f"Nothing assessable changed ({', '.join(sides)}).")
        return out
    out.append(f"**{percent}%** of the changed objects were exercised by a test "
               f"(evidence: {', '.join(sides)}).")  # fmt: skip
    out += ["", "| Module | Tested | Partially | Untested |", "|---|---|---|---|"]
    modules = summary.get("modules")
    for name, row in modules.items() if isinstance(modules, dict) else []:
        if isinstance(row, dict):
            keys = ("tested", "partially tested", "untested")
            counts = " | ".join(str(row.get(k, 0)) for k in keys)
            out.append(f"| {_cell(name)} | {counts} |")
    return out


def _inputs(release: Mapping[str, JsonValue]) -> list[str]:
    lines = []
    for label, key in (("Code", "release_ref"), ("SQL patch", "sql_patch")):
        if value := release.get(key):
            lines.append(f"- {label}: {_code(str(value))}")
    if release.get("baseline") == "no":
        lines.append("- No prod baseline: the direction of DB drift is unknown.")
    return ["", *lines] if lines else []


def _summary(findings: Iterable[Finding]) -> list[str]:
    counts = {s: 0 for s in Severity}
    for f in findings:
        counts[f.severity] += 1
    cells = [f"{ICONS[s]} {s.name} {counts[s]}" for s in sorted(Severity, reverse=True)]
    return [" · ".join(cells)]


def _row(f: Finding) -> str:
    where = _code(str(f.location)) if f.location else ""
    details = f.message
    if f.path:
        details += f"<br>path: {_code(format_path(f.path))}"
    return (f"| {ICONS[f.severity]} {f.severity.name} | `{f.code.value}` | "
            f"{_code(f.subject.display())} | {where} | {_cell(details)} |")  # fmt: skip


def _details(findings: Iterable[Finding]) -> list[str]:
    out: list[str] = []
    for f in findings:
        diff = f.evidence.get("diff")
        extra = {k: f.evidence[k] for k in _SHOWN_EVIDENCE if k in f.evidence}
        commits = [c for k in ("commits", "test_only_commits", "prod_only_commits")
                   for c in _list(f.evidence.get(k))]  # fmt: skip
        if not (diff or extra or commits):
            continue
        out += ["", "<details>",
                f"<summary>{f.code.value} · {f.subject.display()} ({points(f)} pts)</summary>",
                ""]  # fmt: skip
        for key, value in extra.items():
            out.append(f"- {key}: {_inline(value)}")
        for commit in commits:
            if isinstance(commit, dict):
                out.append(f"- commit {_code(str(commit.get('sha', ''))[:10])} "
                           f"{commit.get('subject', '')}")  # fmt: skip
        if isinstance(diff, str) and diff:
            out += ["", "```diff", diff.rstrip("\n"), "```"]
        out += ["", "</details>"]
    return out


def _list(value: JsonValue | None) -> list[JsonValue]:
    return value if isinstance(value, list) else []


def _inline(value: JsonValue) -> str:
    if isinstance(value, list):
        return ", ".join(_code(str(v)) for v in value)
    text = str(value)
    return f"\n\n```sql\n{text}\n```\n" if "\n" in text else _code(text)


def _code(text: str) -> str:
    return f"`{text.replace('`', "'")}`"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")
