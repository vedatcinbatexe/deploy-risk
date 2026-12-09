"""A7 'done when': every drift row of EXPECTED.md, with and without a DB baseline."""

from pathlib import Path

import pytest

from deployrisk.connectors.postgres import PgConnection
from deployrisk.connectors.shadow import ShadowConfig
from deployrisk.engine.checks.drift import check_drift
from deployrisk.engine.checks.patch_verification import check_patch_verification
from deployrisk.engine.findings import FindingCode
from deployrisk.engine.graph import format_path
from tests.integration.demo_release import demo_release

pytestmark = pytest.mark.integration
C = FindingCode
CALC = "loyalty.calc_points(bigint,numeric,text)"
POST = "loyalty.post_transaction(bigint,numeric,text)"
TIER = "loyalty.get_tier_multiplier(bigint)"
EXPIRING = "src/app/api/points/expiring/route.ts"
BADGE = "src/components/CampaignBadge.tsx"
CAMPAIGNS = "src/lib/campaigns.ts"
VIEW = "loyalty.v_active_campaigns"

DB_DRIFT = {  # G1, G2, G3 (F19)
    (C.INTERSECTING_DRIFT, TIER, f"{CALC} → {TIER}"),
    (C.UNRELATED_DRIFT, "reporting.v_daily_points", ""),
    (C.PROD_ONLY_CHANGE, POST, f"{POST} → {CALC}"),
}
SHARED_CODE = {
    (C.INTERSECTING_DRIFT, "src/lib/tier.ts", "src/lib/points.ts → src/lib/tier.ts"),  # G5/F16
    (C.UNRELATED_DRIFT, "src/lib/reports.ts", ""),  # G7/F17
    (C.UNRELATED_DRIFT, "src/app/reports/page.tsx", ""),  # G8/F18
    (C.CONFIG_DRIFT, "POINTS_EXPIRY_DAYS", f"{EXPIRING} → POINTS_EXPIRY_DAYS"),  # G9/F12
}
EXPECTED = {
    "good": DB_DRIFT | SHARED_CODE | {
        (C.PROD_ONLY_CHANGE, "src/app/api/transactions/route.ts",
         f"src/app/api/transactions/route.ts → {POST} → {CALC}"),  # G6
    },
    "flawed": DB_DRIFT | SHARED_CODE | {
        (C.INTERSECTING_DRIFT, CAMPAIGNS, f"{CAMPAIGNS} → {VIEW}"),  # F14
        (C.INTERSECTING_DRIFT, BADGE, f"{BADGE} → {CAMPAIGNS} → {VIEW}"),  # F15
    },
}  # fmt: skip


type Row = tuple[FindingCode, str, str]


def drift(scenario: str, baseline: PgConnection | None, **kw: object) -> set[Row]:
    release = demo_release(scenario, baseline_db=baseline, **kw)  # type: ignore[arg-type]
    findings = check_drift(release, reported=check_patch_verification(release))
    return {(f.code, f.subject.display(), format_path(f.path)) for f in findings}


@pytest.mark.parametrize("scenario", ["good", "flawed"])
def test_drift_with_baseline(
    scenario: str, demo_repo: Path, test_db: PgConnection, prod_db: PgConnection,
    baseline_db: PgConnection, shadow_config: ShadowConfig,
) -> None:  # fmt: skip
    got = drift(scenario, baseline_db, repo_path=demo_repo, test_db=test_db, prod_db=prod_db,
                shadow_config=shadow_config)  # fmt: skip
    assert got == EXPECTED[scenario]


def test_drift_without_baseline(
    demo_repo: Path, test_db: PgConnection, prod_db: PgConnection, shadow_config: ShadowConfig
) -> None:
    got = drift("good", None, repo_path=demo_repo, test_db=test_db, prod_db=prod_db,
                shadow_config=shadow_config)  # fmt: skip
    # G3 without a baseline: the direction is unknown, so it's INTERSECTING_DRIFT
    expected = EXPECTED["good"] - {(C.PROD_ONLY_CHANGE, POST, f"{POST} → {CALC}")}
    assert got == expected | {(C.INTERSECTING_DRIFT, POST, f"{POST} → {CALC}")}
