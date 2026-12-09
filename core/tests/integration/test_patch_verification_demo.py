"""A6 'done when': the EXPECTED.md Patch Verification rows, and nothing for `good`."""

from pathlib import Path

import pytest

from deployrisk.connectors.postgres import PgConnection
from deployrisk.connectors.shadow import ShadowConfig
from deployrisk.engine.checks.patch_verification import check_patch_verification
from deployrisk.engine.findings import Check, Finding, FindingCode, Severity
from tests.integration.demo_release import demo_release

pytestmark = pytest.mark.integration
C = FindingCode


def run(scenario: str, demo_repo: Path, test_db: PgConnection, prod_db: PgConnection,
        baseline_db: PgConnection, shadow_config: ShadowConfig) -> list[Finding]:  # fmt: skip
    release = demo_release(
        scenario, repo_path=demo_repo, test_db=test_db, prod_db=prod_db,
        baseline_db=baseline_db, shadow_config=shadow_config,
    )  # fmt: skip
    return check_patch_verification(release)


def test_good_release_has_no_patch_verification_findings(
    demo_repo: Path, test_db: PgConnection, prod_db: PgConnection,
    baseline_db: PgConnection, shadow_config: ShadowConfig,
) -> None:  # fmt: skip
    assert run("good", demo_repo, test_db, prod_db, baseline_db, shadow_config) == []


def test_flawed_release_matches_expected(
    demo_repo: Path, test_db: PgConnection, prod_db: PgConnection,
    baseline_db: PgConnection, shadow_config: ShadowConfig,
) -> None:  # fmt: skip
    findings = run("flawed", demo_repo, test_db, prod_db, baseline_db, shadow_config)
    got = {(f.code, f.subject.display(), f.severity) for f in findings}
    assert got == {
        (C.PATCH_OBJECT_DIFFERS, "loyalty.calc_points(bigint,numeric,text)", Severity.HIGH),  # F1
        (C.PATCH_OBJECT_MISSING, "loyalty.campaign_bonus(integer,numeric,integer)",
         Severity.BLOCKER),  # F2
        (C.PATCH_OBJECT_DIFFERS, "loyalty.v_active_campaigns", Severity.HIGH),  # F3b
        (C.PATCH_WRONG_TARGET, "public.points_expiring(timestamp with time zone)",
         Severity.HIGH),  # F4
        (C.PATCH_OBJECT_EXTRA, "loyalty.purge_expired_points(timestamp with time zone)",
         Severity.HIGH),  # F5
        (C.MISSING_MODULE, "src/lib/campaign-cap.ts", Severity.BLOCKER),  # F7
        (C.UNTESTED_CODE, "src/app/api/points/expiring/route.ts", Severity.HIGH),  # F8
        (C.PROD_CHANGE_REVERTED, "src/app/api/transactions/route.ts", Severity.HIGH),  # F9
    }  # fmt: skip
    assert all(f.code.spec.check is Check.PATCH_VERIFICATION for f in findings)
    by_code = {f.code: f for f in findings}

    f1 = next(f for f in findings if f.subject.name.startswith("calc_points"))
    assert str(f1.location) == "02_calc_points.sql:3"
    assert "- order by c.bonus_multiplier desc" in str(f1.evidence["diff"])
    f3b = next(f for f in findings if f.subject.name == "v_active_campaigns")
    assert f3b.evidence["statement_failed"] == "column c.bonus_cap does not exist"
    assert str(by_code[C.PATCH_WRONG_TARGET].location) == "04_points_expiring.sql:2"
    assert str(by_code[C.MISSING_MODULE].location) == "src/lib/points.ts:1"
    assert "RELEASE-142: show campaign bonus cap" in by_code[C.MISSING_MODULE].message
    untested = by_code[C.UNTESTED_CODE].evidence["commits"]
    assert [c["subject"] for c in untested] == ["Expiring points: add grace period"]  # type: ignore[index,union-attr]
