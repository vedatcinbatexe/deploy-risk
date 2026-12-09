"""A9 'done when': `deployrisk analyze` on the demo gives exactly EXPECTED.md, with the
right exit code for --fail-on, in every format."""

import json
import shlex
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from deployrisk.cli.main import app
from deployrisk.connectors.shadow import ShadowConfig
from deployrisk.engine.findings import Report
from tests.integration.conftest import BASELINE_DSN, PROD_DSN, TEST_DSN, dump_source_dsn
from tests.sql_files import DEMO

pytestmark = pytest.mark.integration
runner = CliRunner()

CALC = "loyalty.calc_points(bigint,numeric,text)"
POST = "loyalty.post_transaction(bigint,numeric,text)"
EXPIRING = "src/app/api/points/expiring/route.ts"
TRANSACTIONS = "src/app/api/transactions/route.ts"
DRIFT = {  # G1, G2, G3 (F19)
    ("INTERSECTING_DRIFT", "HIGH", "loyalty.get_tier_multiplier(bigint)"),
    ("UNRELATED_DRIFT", "INFO", "reporting.v_daily_points"),
    ("PROD_ONLY_CHANGE", "MEDIUM", POST),
    ("INTERSECTING_DRIFT", "HIGH", "src/lib/tier.ts"),
    ("UNRELATED_DRIFT", "INFO", "src/lib/reports.ts"),
    ("UNRELATED_DRIFT", "INFO", "src/app/reports/page.tsx"),
    ("CONFIG_DRIFT", "MEDIUM", "POINTS_EXPIRY_DAYS"),
    ("DEPENDENCY_CHANGE", "MEDIUM", "npm:date-fns"),
}
EXPECTED = {
    "good": DRIFT | {
        ("DATA_CHANGE", "INFO", "loyalty.campaign"),  # G4
        ("PROD_ONLY_CHANGE", "MEDIUM", TRANSACTIONS),  # G6
        ("UNTESTED_CHANGE", "MEDIUM", EXPIRING),  # G11
        ("UNTESTED_CHANGE", "MEDIUM", "src/components/CampaignBadge.tsx"),
        ("UNTESTED_CHANGE", "MEDIUM", "loyalty.points_expiring(timestamp with time zone)"),
    },
    "flawed": DRIFT | {
        ("PATCH_OBJECT_DIFFERS", "HIGH", CALC),  # F1
        ("PATCH_OBJECT_MISSING", "BLOCKER", "loyalty.campaign_bonus(integer,numeric,integer)"),
        ("UNRESOLVED_DEPENDENCY", "BLOCKER", "loyalty.v_active_campaigns"),  # F3a
        ("PATCH_OBJECT_DIFFERS", "HIGH", "loyalty.v_active_campaigns"),  # F3b
        ("PATCH_WRONG_TARGET", "HIGH", "public.points_expiring(timestamp with time zone)"),
        ("PATCH_OBJECT_EXTRA", "HIGH", "loyalty.purge_expired_points(timestamp with time zone)"),
        ("DESTRUCTIVE_CHANGE", "HIGH", "loyalty.campaign"),  # F6
        ("MISSING_MODULE", "BLOCKER", "src/lib/campaign-cap.ts"),  # F7
        ("UNTESTED_CODE", "HIGH", EXPIRING),  # F8
        ("PROD_CHANGE_REVERTED", "HIGH", TRANSACTIONS),  # F9
        ("CODE_DB_MISMATCH", "BLOCKER", EXPIRING),  # F10
        ("CONFIG_MISSING", "BLOCKER", "POINTS_EXPIRY_GRACE_DAYS"),  # F11
        ("INTERSECTING_DRIFT", "HIGH", "src/lib/campaigns.ts"),  # F14
        ("INTERSECTING_DRIFT", "HIGH", "src/components/CampaignBadge.tsx"),  # F15
        ("UNTESTED_CHANGE", "MEDIUM", EXPIRING),  # F20
        ("UNTESTED_CHANGE", "MEDIUM", TRANSACTIONS),
        ("UNTESTED_CHANGE", "MEDIUM", "public.points_expiring(timestamp with time zone)"),
        ("UNTESTED_CHANGE", "MEDIUM", "loyalty.purge_expired_points(timestamp with time zone)"),
    },
}  # fmt: skip
RELEASES = {"good": "release/142", "flawed": "release/142-flawed"}


@pytest.fixture(scope="module")
def project(
    tmp_path_factory: pytest.TempPathFactory, demo_repo: Path, shadow_config: ShadowConfig,
    prod_db: object, baseline_db: object,
) -> Path:  # fmt: skip
    """deployrisk.yml for the demo, pointing at the docker-compose databases."""
    env = {"config": None}
    demo = yaml.safe_load((DEMO / "deployrisk.yml").read_text("utf-8"))
    data = {
        "project": "loyalty",
        "repo": str(demo_repo),
        "code": {"root": "."},
        "database": {"schemas": ["loyalty", "reporting"]},
        "config": {"env_specific": ["DATABASE_URL"]},
        "environments": {
            "test": {**env, "git_ref": "env/test", "db": TEST_DSN,
                     "config": str(DEMO / "config" / "test.env")},
            "prod": {**env, "git_ref": "env/prod", "db": PROD_DSN, "baseline_db": BASELINE_DSN,
                     "config": str(DEMO / "config" / "prod.env")},
        },
        "tests": demo["tests"],
        "modules": demo["modules"],
        "shadow_db": {"dsn": shadow_config.admin_dsn, "pg_dump": shlex.join(shadow_config.pg_dump),
                      "dump_source": dump_source_dsn(shadow_config)},
    }  # fmt: skip
    path = tmp_path_factory.mktemp("project") / "deployrisk.yml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def analyze(project: Path, scenario: str, *args: str) -> tuple[int, Report, str]:
    out = project.parent / f"{scenario}.json"
    result = runner.invoke(app, [
        "analyze", "-c", str(project), "--release-ref", RELEASES[scenario],
        "--sql-patch", str(DEMO / "patches" / scenario), "-f", "json", "-o", str(out),
        "--coverage", str(DEMO / "coverage" / f"{scenario}.lcov"), *args,
    ])  # fmt: skip
    assert result.exit_code in (0, 1), result.output
    return result.exit_code, Report.from_json(json.loads(out.read_text("utf-8"))), result.output


def rows(report: Report) -> set[tuple[str, str, str]]:
    return {(f.code.value, f.severity.name, f.subject.display()) for f in report.findings}


@pytest.mark.parametrize(("scenario", "level", "score"), [("good", "HIGH", 65),
                                                          ("flawed", "BLOCKER", 100)])  # fmt: skip
def test_report_matches_expected(project: Path, scenario: str, level: str, score: int) -> None:
    code, report, output = analyze(project, scenario, "--fail-on", "high")
    assert rows(report) == EXPECTED[scenario]
    assert (report.level.name if report.level else None, report.score) == (level, score)
    assert code == 1  # both reach --fail-on high
    assert f"Risk {level} (score {score}/100)" in output
    assert report.release["baseline"] == "yes"
    header = json.dumps(dict(report.release))
    assert "password=***" in header
    assert "password=deployrisk_ro" not in header


@pytest.mark.parametrize(("scenario", "percent", "modules"), [
    ("good", 67, {"campaigns": [2, 0, 1], "database": [3, 0, 1], "points": [1, 0, 1]}),
    ("flawed", 43, {"database": [2, 0, 2], "points": [1, 0, 2]}),
])  # fmt: skip
def test_test_impact_summary(project: Path, scenario: str, percent: int,
                             modules: dict[str, list[int]]) -> None:  # fmt: skip
    _, report, _ = analyze(project, scenario)
    summary = report.test_impact
    assert summary is not None
    assert summary["tested_percent"] == percent
    got = summary["modules"]
    assert isinstance(got, dict)
    assert {name: [row["tested"], row["partially tested"], row["untested"]]  # type: ignore[index]
            for name, row in got.items()} == modules  # fmt: skip


def test_fail_on_threshold(project: Path) -> None:
    assert analyze(project, "good")[0] == 0  # HIGH < the default blocker
    assert analyze(project, "flawed", "--fail-on", "never")[0] == 0


def test_without_baseline(project: Path) -> None:
    _, report, _ = analyze(project, "good", "--no-baseline")
    expected = EXPECTED["good"] - {("PROD_ONLY_CHANGE", "MEDIUM", POST)}
    assert rows(report) == expected | {("INTERSECTING_DRIFT", "HIGH", POST)}  # G3 note
    assert report.release["baseline"] == "no"


def test_saved_baseline_snapshot(project: Path) -> None:
    saved = project.parent / "prod-baseline.json"
    args = ["snapshot", "-c", str(project), "--env", "baseline", "-o", str(saved)]
    snap = runner.invoke(app, args)
    assert snap.exit_code == 0, snap.output
    data = yaml.safe_load(project.read_text("utf-8"))
    data["environments"]["prod"]["baseline_db"] = saved.name  # relative to deployrisk.yml
    with_file = project.parent / "with-file.yml"
    with_file.write_text(yaml.safe_dump(data), encoding="utf-8")
    _, report, _ = analyze(with_file, "good")
    assert rows(report) == EXPECTED["good"]


def test_markdown_and_junit(project: Path) -> None:
    md = runner.invoke(app, ["analyze", "-c", str(project), "--release-ref", "release/142-flawed",
                             "--sql-patch", str(DEMO / "patches" / "flawed"),
                             "--coverage", str(DEMO / "coverage" / "flawed.lcov")])  # fmt: skip
    assert md.stdout.startswith("# DeployRisk: `release/142-flawed`")
    assert "**Risk: ⛔ BLOCKER** · score **100**/100 · 26 findings" in md.stdout
    assert "**43%** of the changed objects were exercised by a test" in md.stdout
    junit = runner.invoke(app, ["analyze", "-c", str(project), "--release-ref", "release/142",
                                "--sql-patch", str(DEMO / "patches" / "good"), "-f", "junit",
                                "--fail-on", "high",
                                "--coverage", str(DEMO / "coverage" / "good.lcov")])  # fmt: skip
    assert 'tests="13" failures="2"' in junit.stdout
