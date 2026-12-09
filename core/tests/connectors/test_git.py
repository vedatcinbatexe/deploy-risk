import subprocess
from pathlib import Path

import pytest

from deployrisk.connectors.git import GitError, GitRepo, touched_files, unmatched


@pytest.fixture(scope="module")
def repo(demo_repo: Path) -> GitRepo:
    return GitRepo(demo_repo)


def test_tree_and_blobs(repo: GitRepo) -> None:
    tree = repo.tree("env/test")
    assert "src/lib/campaign-cap.ts" in tree
    assert "src/lib/campaign-cap.ts" not in repo.tree("env/prod")
    entry = tree["src/lib/campaign-cap.ts"]
    assert entry.mode == "100644"
    blobs = repo.read_blobs([entry.blob, tree["package.json"].blob, entry.blob])
    assert b"CAMPAIGN_CAP_ENABLED" in blobs[entry.blob]
    assert repo.read_blobs([]) == {}
    assert repo.read_file("env/test", "package.json") == blobs[tree["package.json"].blob]
    assert repo.read_file("env/prod", "src/lib/campaign-cap.ts") is None


def test_resolve(repo: GitRepo) -> None:
    sha = repo.resolve("env/test")
    assert len(sha) == 40
    assert repo.resolve(sha) == sha
    assert repo.resolve("v1.4.0") == repo.merge_base("env/test", "env/prod")
    for bad in ("no-such-branch", "--output=/tmp/x"):
        with pytest.raises(GitError):
            repo.resolve(bad)
    assert repo.merge_base("env/test", "no-such-branch") is None


def test_flawed_release_against_test_and_prod(repo: GitRepo) -> None:
    release_only = repo.commits("env/test", "release/142-flawed")
    test_only = repo.commits("release/142-flawed", "env/test")
    assert [c.subject for c in release_only] == [
        "RELEASE-142: cap in points preview, expiring points API",  # cherry-picked
        "Expiring points: add grace period",  # never on test
    ]
    assert all(c.patch_id for c in release_only)
    untested = unmatched(release_only, test_only)
    assert [c.subject for c in untested] == ["Expiring points: add grace period"]
    assert untested[0].files == ("src/app/api/points/expiring/route.ts",)
    assert untested[0].short == untested[0].sha[:7]

    prod_side = repo.commits("release/142-flawed", "env/prod")
    prod_only = unmatched(prod_side, repo.commits("env/prod", "release/142-flawed"))
    assert [c.subject for c in prod_only] == [
        "INC-5521: reject non-positive transaction amounts (hotfix)"
    ]


def test_touched_files(repo: GitRepo) -> None:
    by_path = touched_files(repo.commits("env/prod", "env/test"))
    assert "src/lib/tier.ts" in by_path
    assert [c.subject for c in by_path["src/lib/tier.ts"]] == [
        "LOY-977 (WIP): December tier promo label"
    ]


def test_empty_range_and_empty_commit(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "one")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "two")
    repo = GitRepo(tmp_path)
    assert repo.commits("main", "main") == []
    (empty,) = repo.commits("main~1", "main")
    assert (empty.subject, empty.files, empty.patch_id) == ("two", (), None)
    assert unmatched([empty], [empty]) == [empty]  # no patch-id: never counted as tested
    assert repo.tree("main") == {}


def test_not_a_repository(tmp_path: Path) -> None:
    with pytest.raises(GitError, match="not a directory"):
        GitRepo(tmp_path / "missing")
    with pytest.raises(GitError):
        GitRepo(tmp_path)
