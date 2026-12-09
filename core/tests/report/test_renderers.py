import json
from xml.etree.ElementTree import fromstring

from deployrisk.engine.analysis import IgnoreRule, build_report
from deployrisk.engine.findings import Finding, FindingCode, Report, Severity, SourceLocation
from deployrisk.engine.model import ObjectKey, ObjectKind
from deployrisk.report import Format, render

C, K = FindingCode, ObjectKind
CALC = ObjectKey(K.FUNCTION, "loyalty", "calc()")
TIER = ObjectKey(K.FUNCTION, "loyalty", "tier()")
FILE = ObjectKey(K.FILE, "", "src/a|b.ts")


def report() -> Report:
    findings = [
        Finding.create(C.PATCH_OBJECT_DIFFERS, CALC, "differs",
                       location=SourceLocation("02.sql", 3),
                       evidence={"diff": "--- tested\n+++ patch\n- a\n+ b\n"}),
        Finding.create(C.MISSING_MODULE, FILE, "missing",
                       evidence={"commits": [{"sha": "abcdef1234567", "subject": "cap"}, "junk"]}),
        Finding.create(C.INTERSECTING_DRIFT, TIER, "drift", path=(CALC, TIER),
                       evidence={"direction": "test changed", "callers": ["x", "y"]}),
        Finding.create(C.DATA_CHANGE, ObjectKey(K.TABLE, "loyalty", "campaign"), "update",
                       evidence={"statement": "UPDATE t\nSET a = 1;"}),
        Finding.create(C.UNRELATED_DRIFT, ObjectKey(K.VIEW, "reporting", "v"), "unrelated"),
    ]  # fmt: skip
    return build_report(
        findings,
        release={"release_ref": "release/142", "sql_patch": "good", "baseline": "no"},
        ignore=[IgnoreRule("owned by BI", subject="reporting.*")],
    )


def test_markdown() -> None:
    text = render(report(), Format.MD)
    assert text.startswith("# DeployRisk: `release/142`\n\n**Risk: ⛔ BLOCKER** · score **80**/100")
    assert "- No prod baseline" in text
    assert "⛔ BLOCKER 1 · 🔴 HIGH 2 · 🟠 MEDIUM 0 · 🟡 LOW 0 · ⚪ INFO 1" in text
    assert text.index("## Patch Verification") < text.index("## Environment Consistency")
    assert "`src/a|b.ts`" in text  # code spans keep pipes; plain cells escape them
    assert "path: `loyalty.calc() → loyalty.tier()`" in text
    assert "```diff\n--- tested\n+++ patch\n- a\n+ b\n```" in text
    assert "- commit `abcdef1234` cap" in text
    assert "- callers: `x`, `y`" in text
    assert "```sql\nUPDATE t\nSET a = 1;\n```" in text
    assert "| UNRELATED_DRIFT | `reporting.v` | owned by BI |" in text
    assert "## Drift Detection" in text
    assert "Test coverage of the change" not in text  # no evidence given


SUMMARY = {
    "modules": {"points": {"tested": 2, "partially tested": 1, "untested": 1}, "x|y": "junk"},
    "total": {"tested": 2, "partially tested": 1, "untested": 1},
    "tested_percent": 50, "code_assessed": True, "db_assessed": False,
}  # fmt: skip


def test_markdown_test_impact_section() -> None:
    with_summary = build_report(report().findings, test_impact=SUMMARY)
    text = render(with_summary, Format.MD)
    assert (
        "## Test coverage of the change\n\n**50%** of the changed objects were exercised "
        "by a test (evidence: code (lcov))." in text
    )
    assert "| points | 2 | 1 | 1 |" in text
    assert "x|y" not in text  # malformed rows are skipped
    nothing = build_report([], test_impact={**SUMMARY, "tested_percent": None, "db_assessed": True})
    assert "Nothing assessable changed (code (lcov), DB (pgTAP))." in render(nothing, Format.MD)


def test_json_round_trip_with_test_impact() -> None:
    original = build_report(report().findings, test_impact=SUMMARY)
    document = json.loads(render(original, Format.JSON))
    assert document["test_impact"]["tested_percent"] == 50
    assert Report.from_json(document) == original
    assert "test_impact" not in json.loads(render(report(), Format.JSON))


def test_json_is_a_versioned_report_with_points() -> None:
    original = report()
    document = json.loads(render(original, Format.JSON))
    assert document["schema_version"] == 1
    assert [f["points"] for f in document["findings"]] == [40, 15, 15, 0]
    assert document["scoring"] == {
        "raw": 70, "band": [80, 100],
        "weights": {"BLOCKER": 40, "HIGH": 15, "MEDIUM": 5, "LOW": 2, "INFO": 0},
    }  # fmt: skip
    assert Report.from_json(document) == original


def test_junit() -> None:
    root = fromstring(render(report(), Format.JUNIT, fail_on=Severity.HIGH))
    assert (root.get("tests"), root.get("failures")) == ("4", "3")
    suites = {s.get("name"): s for s in root}
    assert set(suites) == {"patch_verification", "consistency", "drift"}
    case = suites["patch_verification"].find("testcase[@name='loyalty.calc()']")
    assert case is not None
    assert (case.get("file"), case.get("line")) == ("02.sql", "3")
    failure = case.find("failure")
    assert failure is not None
    assert failure.get("message") == "HIGH: differs"
    info = suites["consistency"].find("testcase/system-out")
    assert info is not None
    assert info.text == "INFO: update"
    drift = suites["drift"].find("testcase/failure")
    assert drift is not None
    assert drift.text == "drift\npath: loyalty.calc() → loyalty.tier()"
    blocker_only = fromstring(render(report(), Format.JUNIT))
    assert blocker_only.get("failures") == "1"


def test_empty_report() -> None:
    text = render(Report(()), Format.MD)
    assert "**Risk:  UNSCORED** · score **None**/100 · 0 findings" in text
    assert json.loads(render(Report(()), Format.JSON))["scoring"] == {
        "raw": 0, "weights": {"BLOCKER": 40, "HIGH": 15, "MEDIUM": 5, "LOW": 2, "INFO": 0}
    }  # fmt: skip
    assert fromstring(render(Report(()), Format.JUNIT)).get("tests") == "0"
