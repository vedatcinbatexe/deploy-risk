"""A8 'done when': the EXPECTED.md consistency rows, and nothing else for `good`."""

from pathlib import Path

import pytest

from deployrisk.connectors.postgres import PgConnection
from deployrisk.connectors.shadow import ShadowConfig
from deployrisk.engine.checks.consistency import check_consistency
from deployrisk.engine.checks.patch_verification import check_patch_verification
from deployrisk.engine.findings import Finding, FindingCode, Severity
from tests.integration.demo_release import demo_release

pytestmark = pytest.mark.integration
C = FindingCode
EXPIRING = "src/app/api/points/expiring/route.ts"
VIEW = "loyalty.v_active_campaigns"
DEPENDENCY = (C.DEPENDENCY_CHANGE, "npm:date-fns", Severity.MEDIUM, "package.json")  # G10 / F13
EXPECTED = {
    "good": {
        (C.DATA_CHANGE, "loyalty.campaign", Severity.INFO, "06_data.sql:2"),  # G4
        DEPENDENCY,
    },
    "flawed": {
        (C.UNRESOLVED_DEPENDENCY, VIEW, Severity.BLOCKER, "03_views.sql:5"),  # F3a
        (C.DESTRUCTIVE_CHANGE, "loyalty.campaign", Severity.HIGH, "06_data.sql:2"),  # F6
        (C.CODE_DB_MISMATCH, EXPIRING, Severity.BLOCKER, f"{EXPIRING}:11"),  # F10
        (C.CONFIG_MISSING, "POINTS_EXPIRY_GRACE_DAYS", Severity.BLOCKER, f"{EXPIRING}:7"),  # F11
        DEPENDENCY,
    },
}  # fmt: skip


def run(scenario: str, **kw: object) -> list[Finding]:
    release = demo_release(scenario, **kw)  # type: ignore[arg-type]
    return check_consistency(release, reported=check_patch_verification(release))


@pytest.mark.parametrize("scenario", ["good", "flawed"])
def test_consistency(
    scenario: str, demo_repo: Path, test_db: PgConnection, prod_db: PgConnection,
    baseline_db: PgConnection, shadow_config: ShadowConfig,
) -> None:  # fmt: skip
    findings = run(scenario, repo_path=demo_repo, test_db=test_db, prod_db=prod_db,
                   baseline_db=baseline_db, shadow_config=shadow_config)  # fmt: skip
    got = {(f.code, f.subject.display(), f.severity, str(f.location)) for f in findings}
    assert got == EXPECTED[scenario]
    if scenario == "flawed":
        mismatch = next(f for f in findings if f.code is C.CODE_DB_MISMATCH)
        assert mismatch.evidence["found_as"] == ["public.points_expiring"]
