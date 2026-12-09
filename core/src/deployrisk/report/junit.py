"""JUnit XML for CI: one test suite per check, one test case per finding.

A finding at or above ``fail_on`` is a failure; the others pass and carry their
message as output, so CI dashboards show them without failing the build.
"""

from __future__ import annotations

from xml.etree.ElementTree import Element, SubElement, indent, tostring

from deployrisk.engine.findings import Check, Report, Severity
from deployrisk.engine.graph import format_path


def render_junit(report: Report, *, fail_on: Severity = Severity.BLOCKER) -> str:
    root = Element("testsuites", name="deployrisk")
    total = failures = 0
    for check in Check:
        findings = report.by_check(check)
        if not findings:
            continue
        failing = sum(f.severity >= fail_on for f in findings)
        suite = SubElement(root, "testsuite", name=check.value, tests=str(len(findings)),
                           failures=str(failing))  # fmt: skip
        total, failures = total + len(findings), failures + failing
        for f in findings:
            case = SubElement(suite, "testcase", classname=f"{check.value}.{f.code.value}",
                              name=f.subject.display())  # fmt: skip
            if f.location is not None:
                case.set("file", f.location.path)
                if f.location.line is not None:
                    case.set("line", str(f.location.line))
            text = f.message + (f"\npath: {format_path(f.path)}" if f.path else "")
            if f.severity >= fail_on:
                failure = SubElement(case, "failure", type=f.code.value,
                                     message=f"{f.severity.name}: {f.message}")  # fmt: skip
                failure.text = text
            else:
                SubElement(case, "system-out").text = f"{f.severity.name}: {text}"
    root.set("tests", str(total))
    root.set("failures", str(failures))
    indent(root)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + tostring(root, encoding="unicode") + "\n"
