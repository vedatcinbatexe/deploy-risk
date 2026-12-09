"""Guards the demo application repo: branches must differ exactly as demo/EXPECTED.md says.

Builds the repo with demo/make_app_repo.sh into a temp dir; needs only git and bash.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

DEMO = Path(__file__).resolve().parents[2] / "demo"


def _build(dest: Path) -> Path:
    subprocess.run(
        ["bash", str(DEMO / "make_app_repo.sh"), str(dest)], check=True, capture_output=True
    )
    return dest


def _git(repo: Path, *args: str) -> str:
    cmd = ["git", "-C", str(repo), *args]
    return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout


def _changed(repo: Path, a: str, b: str) -> set[str]:
    lines = _git(repo, "diff", "--name-status", a, b).splitlines()
    return {line.replace("\t", " ") for line in lines}


def _subjects(repo: Path, *rev: str) -> list[str]:
    return _git(repo, "log", "--format=%s", *rev).splitlines()


@pytest.fixture(scope="module")
def repo(demo_repo: Path) -> Path:
    return demo_repo


def test_branches_and_tag(repo: Path) -> None:
    branches = set(_git(repo, "branch", "--format=%(refname:short)").split())
    assert {"env/test", "env/prod", "release/142", "release/142-flawed"} <= branches
    assert _git(repo, "tag").split() == ["v1.4.0"]


def test_good_release_changes_vs_prod(repo: Path) -> None:
    assert _changed(repo, "env/prod", "release/142") == {
        "M package-lock.json",
        "M package.json",
        "A src/app/api/points/expiring/route.ts",
        "M src/components/CampaignBadge.tsx",
        "A src/lib/campaign-cap.ts",
        "M src/lib/campaigns.ts",
        "M src/lib/points.ts",
        # the release's tests (Test Impact evidence)
        "A db/tests/campaign_bonus.sql",
        "A src/lib/campaign-cap.test.ts",
        "A src/lib/campaigns.test.ts",
        "A src/lib/points.test.ts",
    }


def test_good_release_vs_test_is_only_drift(repo: Path) -> None:
    assert _changed(repo, "env/test", "release/142") == {
        "M src/app/api/transactions/route.ts",  # prod hotfix, not on test
        "M src/app/reports/page.tsx",  # RPT-310 WIP
        "M src/lib/reports.ts",  # RPT-310 WIP
        "M src/lib/tier.ts",  # LOY-977 WIP
    }


def test_flawed_release_changes_vs_prod(repo: Path) -> None:
    assert _changed(repo, "env/prod", "release/142-flawed") == {
        "M package-lock.json",
        "M package.json",
        "A src/app/api/points/expiring/route.ts",
        "M src/app/api/transactions/route.ts",  # hotfix reverted
        "M src/lib/points.ts",
        "A db/tests/campaign_bonus.sql",
        "A src/lib/points.test.ts",  # passes only because it mocks the missing campaign-cap
    }


def test_flawed_release_vs_test(repo: Path) -> None:
    assert _changed(repo, "env/test", "release/142-flawed") == {
        "M src/app/api/points/expiring/route.ts",
        "M src/app/reports/page.tsx",
        "M src/components/CampaignBadge.tsx",
        "D src/lib/campaign-cap.ts",
        "D src/lib/campaign-cap.test.ts",
        "D src/lib/campaigns.test.ts",
        "M src/lib/campaigns.ts",
        "M src/lib/reports.ts",
        "M src/lib/tier.ts",
    }


def _not_on_test(repo: Path, release: str) -> list[str]:
    """Commits in the release that test doesn't have, comparing by patch-id."""
    return _subjects(repo, "--cherry-pick", "--right-only", "--no-merges", f"env/test...{release}")


def test_only_the_post_qa_commit_is_untested(repo: Path) -> None:
    assert _not_on_test(repo, "release/142-flawed") == ["Expiring points: add grace period"]
    # the good release is cut from prod, so it carries the hotfix test never had
    assert _not_on_test(repo, "release/142") == [
        "INC-5521: reject non-positive transaction amounts (hotfix)"
    ]


def test_flawed_release_loses_the_prod_hotfix(repo: Path) -> None:
    assert _subjects(repo, "release/142-flawed..env/prod") == [
        "INC-5521: reject non-positive transaction amounts (hotfix)"
    ]
    assert _subjects(repo, "release/142..env/prod") == []


def test_build_is_deterministic(repo: Path, tmp_path: Path) -> None:
    again = _build(tmp_path / "again")
    refs = ["env/test", "env/prod", "release/142", "release/142-flawed", "v1.4.0"]
    assert [_git(repo, "rev-parse", r) for r in refs] == [_git(again, "rev-parse", r) for r in refs]
