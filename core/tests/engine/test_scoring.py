import pytest

from deployrisk.engine.analysis import IgnoreRule, apply_rules, build_report
from deployrisk.engine.findings import Finding, FindingCode, Report, Severity
from deployrisk.engine.model import ObjectKey, ObjectKind
from deployrisk.engine.scoring import score

C, S = FindingCode, Severity


def finding(code: FindingCode, name: str = "s.t", severity: Severity | None = None) -> Finding:
    return Finding.create(code, ObjectKey(ObjectKind.TABLE, *name.split(".")), "m",
                          severity=severity)  # fmt: skip


@pytest.mark.parametrize(
    ("severities", "value", "level"),
    [
        ([], 0, S.LOW),
        ([S.INFO, S.INFO], 0, S.LOW),
        ([S.LOW], 2, S.LOW),
        ([S.MEDIUM], 25, S.MEDIUM),  # held at the bottom of the MEDIUM band
        ([S.MEDIUM] * 7, 35, S.MEDIUM),
        ([S.MEDIUM] * 20, 49, S.MEDIUM),  # never into HIGH without a HIGH finding
        ([S.HIGH, S.HIGH, S.MEDIUM, S.MEDIUM, S.MEDIUM, S.MEDIUM], 50, S.HIGH),  # the good demo
        ([S.BLOCKER], 80, S.BLOCKER),
        ([S.BLOCKER] * 3, 100, S.BLOCKER),
    ],
)
def test_score(severities: list[Severity], value: int, level: Severity) -> None:
    result = score(finding(C.DATA_CHANGE, severity=s) for s in severities)
    assert (result.value, result.level) == (value, level)
    assert result.band[0] <= result.value <= result.band[1]


def test_rules_override_then_ignore() -> None:
    findings = [
        finding(C.DATA_CHANGE),
        finding(C.UNRELATED_DRIFT, "reporting.v"),
        finding(C.UNRELATED_DRIFT, "loyalty.v"),
        finding(C.DESTRUCTIVE_CHANGE),
    ]
    rules = [
        IgnoreRule("owned by BI", subject="reporting.*"),
        IgnoreRule("all drift", code=C.UNRELATED_DRIFT, subject="loyalty.*"),
        IgnoreRule("never matches", code=C.SYNTAX_ERROR),
    ]
    kept, suppressed = apply_rules(
        findings, ignore=rules, severity={C.DESTRUCTIVE_CHANGE: S.BLOCKER}
    )
    assert [(f.code, f.severity) for f in kept] == [
        (C.DATA_CHANGE, S.INFO), (C.DESTRUCTIVE_CHANGE, S.BLOCKER)
    ]  # fmt: skip
    assert [s.reason for s in suppressed] == ["owned by BI", "all drift"]


def test_report_ignores_suppressed_in_score_and_round_trips() -> None:
    report = build_report(
        [finding(C.DESTRUCTIVE_CHANGE), finding(C.SYNTAX_ERROR)],
        release={"release_ref": "r"},
        ignore=[IgnoreRule("known", code=C.SYNTAX_ERROR)],
    )
    assert (report.score, report.level) == (50, S.HIGH)
    assert [s.finding.code for s in report.suppressed] == [C.SYNTAX_ERROR]
    assert Report.from_json(report.to_json()) == report
    legacy = report.to_json()
    del legacy["suppressed"]
    assert Report.from_json(legacy).suppressed == ()
