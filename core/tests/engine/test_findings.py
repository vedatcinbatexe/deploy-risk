import re
from pathlib import Path

import pytest

from deployrisk.engine.findings import (
    FINDING_SPECS,
    Check,
    Finding,
    FindingCode,
    Report,
    Severity,
    SourceLocation,
)
from deployrisk.engine.jsonutil import dumps, loads
from deployrisk.engine.model import Layer, ObjectKey, ObjectKind

ROOT = Path(__file__).resolve().parents[3]
TIER_TS = ObjectKey(ObjectKind.FILE, "", "src/lib/tier.ts")
POINTS_TS = ObjectKey(ObjectKind.FILE, "", "src/lib/points.ts")
CALC = ObjectKey(ObjectKind.FUNCTION, "loyalty", "calc_points(bigint,numeric,text)")
GRACE = ObjectKey(ObjectKind.CONFIG, "", "POINTS_EXPIRY_GRACE_DAYS")
EXPIRING_TS = ObjectKey(ObjectKind.FILE, "", "src/app/api/points/expiring/route.ts")


def sample_findings() -> list[Finding]:
    return [
        Finding.create(
            FindingCode.INTERSECTING_DRIFT,
            TIER_TS,
            "src/lib/tier.ts differs between test and the release",
            path=[POINTS_TS, TIER_TS],
            evidence={"commits_only_on_test": ["LOY-977 (WIP): December tier promo label"]},
        ),
        Finding.create(
            FindingCode.DATA_CHANGE,
            ObjectKey(ObjectKind.TABLE, "loyalty", "campaign"),
            "UPDATE on loyalty.campaign",
            location=SourceLocation("06_data.sql", 2),
        ),
        Finding.create(
            FindingCode.CONFIG_MISSING,
            GRACE,
            "POINTS_EXPIRY_GRACE_DAYS is read without a fallback but prod doesn't define it",
            path=[EXPIRING_TS, GRACE],
            location=SourceLocation("src/app/api/points/expiring/route.ts", 7),
        ),
        Finding.create(
            FindingCode.PATCH_OBJECT_DIFFERS,
            CALC,
            "calc_points in the patch differs from the tested version",
            evidence={"diff": "-     ORDER BY c.bonus_multiplier DESC\n"},
        ),
    ]


# --- registry ----------------------------------------------------------------------------
def test_every_code_has_a_spec() -> None:
    assert set(FINDING_SPECS) == set(FindingCode)
    assert {spec.check for spec in FINDING_SPECS.values()} == set(Check)


def test_severity_ordering_and_parsing() -> None:
    assert Severity.BLOCKER > Severity.HIGH > Severity.MEDIUM > Severity.LOW > Severity.INFO
    assert Severity.parse("high") is Severity.HIGH
    with pytest.raises(ValueError, match="unknown severity"):
        Severity.parse("critical")


def test_architecture_doc_matches_the_registry() -> None:
    """ARCHITECTURE.md §4 tables and FINDING_SPECS must agree on codes and severities."""
    text = (ROOT / "ARCHITECTURE.md").read_text()
    rows = re.findall(r"^\| `([A-Z_]+)` \| (BLOCKER|HIGH|MEDIUM|LOW|INFO) \|", text, re.MULTILINE)
    documented = {FindingCode(code): Severity[sev] for code, sev in rows}
    in_tables = {c: s.severity for c, s in FINDING_SPECS.items() if c in documented}
    assert documented == in_tables
    # every code is documented: in a table, or (Test Impact) in the text
    undocumented = {c for c in FindingCode if c not in documented and f"`{c}`" not in text}
    assert undocumented == set()


def test_expected_findings_only_use_known_codes() -> None:
    """Every finding in demo/EXPECTED.md's tables is a registered code with its default severity
    (unless the row says otherwise)."""
    text = (ROOT / "demo" / "EXPECTED.md").read_text()
    # | G5 | code | `INTERSECTING_DRIFT` | HIGH | ...
    rows = re.findall(
        r"^\| [GF]\d+[ab]? \| [^|]+ \| `([A-Z_]+)` \| (BLOCKER|HIGH|MEDIUM|LOW|INFO) \|",
        text,
        re.MULTILINE,
    )
    assert len(rows) >= 25
    unknown = {code for code, _ in rows if code not in FindingCode.__members__}
    assert unknown == set()
    not_default = {
        code for code, sev in rows if FindingCode(code).spec.severity is not Severity[sev]
    }
    assert not_default == set()


# --- Finding -----------------------------------------------------------------------------
def test_create_uses_registered_defaults() -> None:
    f = Finding.create(FindingCode.UNRELATED_DRIFT, TIER_TS, "x")
    assert f.severity is Severity.INFO
    assert f.layer is Layer.CODE
    assert f.check is Check.DRIFT
    assert f.path == ()
    assert f.location is None


def test_create_allows_overrides_for_cross_layer_findings() -> None:
    f = Finding.create(
        FindingCode.CODE_DB_MISMATCH,
        EXPIRING_TS,
        "calls loyalty.points_expiring, which won't exist",
        severity=Severity.HIGH,
        layer=Layer.DB,
    )
    assert f.severity is Severity.HIGH
    assert f.layer is Layer.DB


def test_evidence_is_read_only() -> None:
    f = sample_findings()[0]
    with pytest.raises(TypeError):
        f.evidence["x"] = 1  # type: ignore[index]


def test_source_location_str() -> None:
    assert str(SourceLocation("06_data.sql", 2)) == "06_data.sql:2"
    assert str(SourceLocation("config/prod.env")) == "config/prod.env"


# --- Report ------------------------------------------------------------------------------
def test_report_orders_findings_most_severe_first() -> None:
    report = Report(tuple(sample_findings()))
    assert [f.severity for f in report.findings] == [
        Severity.BLOCKER,
        Severity.HIGH,
        Severity.HIGH,
        Severity.INFO,
    ]
    # equal severities: grouped by check, then code
    assert [f.code for f in report.findings[1:3]] == [
        FindingCode.INTERSECTING_DRIFT,
        FindingCode.PATCH_OBJECT_DIFFERS,
    ]
    assert report.highest_severity is Severity.BLOCKER


def test_report_queries() -> None:
    report = Report(tuple(sample_findings()))
    assert [f.code for f in report.by_check(Check.CONSISTENCY)] == [
        FindingCode.CONFIG_MISSING,
        FindingCode.DATA_CHANGE,
    ]
    assert len(report.with_code(FindingCode.PATCH_OBJECT_DIFFERS)) == 1
    assert Report(()).highest_severity is None


def test_report_validates_score() -> None:
    with pytest.raises(ValueError, match="score"):
        Report((), score=101)


def test_report_round_trips_through_json() -> None:
    report = Report(
        tuple(sample_findings()),
        release={"code_ref": "release/142-flawed", "sql_patch": "demo/patches/flawed"},
        score=87,
        level=Severity.BLOCKER,
    )
    restored = Report.from_json(loads(dumps(report.to_json())))
    assert restored == report
    expected_location = SourceLocation("src/app/api/points/expiring/route.ts", 7)
    assert restored.findings[0].location == expected_location
    assert restored.findings[0].path == (EXPIRING_TS, GRACE)


def test_report_json_rejects_bad_documents() -> None:
    good = Report(tuple(sample_findings())).to_json()
    with pytest.raises(ValueError, match="schema_version"):
        Report.from_json({**good, "schema_version": 2})
    with pytest.raises(ValueError, match="score"):
        Report.from_json({**good, "score": "high"})
    with pytest.raises(ValueError, match="level"):
        Report.from_json({**good, "level": 3})
    findings = good["findings"]
    assert isinstance(findings, list)
    first = findings[0]
    assert isinstance(first, dict)
    with pytest.raises(ValueError, match="evidence"):
        Finding.from_json({**first, "evidence": []})
    with pytest.raises(ValueError, match="line"):
        SourceLocation.from_json({"path": "x.sql", "line": "2"})
