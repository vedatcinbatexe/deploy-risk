import json
import os
import subprocess
from pathlib import Path

import pytest

from deployrisk.connectors.git import GitError, GitRepo
from deployrisk.engine.findings import Finding, FindingCode, Report, Severity, SourceLocation
from deployrisk.engine.model import ObjectKey, ObjectKind
from deployrisk.integrations import github as gh
from tests.integrations.fake_github import fake_github

S = Severity
PR = gh.PullRequest("acme/app", 7, "base", "head")


@pytest.mark.parametrize(
    ("level", "fail_on", "warn_on", "expected"),
    [
        (S.BLOCKER, S.BLOCKER, S.HIGH, gh.Verdict.FAIL),
        (S.HIGH, S.BLOCKER, S.HIGH, gh.Verdict.WARN),
        (S.MEDIUM, S.BLOCKER, S.HIGH, gh.Verdict.PASS),
        (S.BLOCKER, None, None, gh.Verdict.PASS),
        (S.HIGH, S.HIGH, None, gh.Verdict.FAIL),
    ],
)
def test_verdict(level: Severity, fail_on: Severity | None, warn_on: Severity | None,
                 expected: gh.Verdict) -> None:  # fmt: skip
    assert gh.verdict(level, fail_on=fail_on, warn_on=warn_on) is expected


def test_pull_request_from_the_event(tmp_path: Path) -> None:
    event = tmp_path / "event.json"
    event.write_text(json.dumps({
        "pull_request": {"number": 7, "base": {"sha": "b1"}, "head": {"sha": "h1"}},
        "repository": {"full_name": "acme/app"},
    }), encoding="utf-8")  # fmt: skip
    assert gh.pull_request({"GITHUB_EVENT_PATH": str(event)}) == gh.PullRequest(
        "acme/app", 7, "b1", "h1"
    )
    event.write_text(json.dumps({"ref": "refs/heads/main"}), encoding="utf-8")  # a push
    assert gh.pull_request({"GITHUB_EVENT_PATH": str(event)}) is None
    event.write_text(json.dumps({"pull_request": {"number": 7}}), encoding="utf-8")
    assert gh.pull_request({"GITHUB_EVENT_PATH": str(event)}) is None
    assert gh.pull_request({"GITHUB_EVENT_PATH": str(tmp_path / "none.json")}) is None
    assert gh.pull_request({}) is None


def test_comment_body_is_marked_and_shortened() -> None:
    assert gh.comment_body("# Report\n") == f"{gh.MARKER}\n# Report\n"
    long = "# R\n\n" + "\n".join(f"## Section {i}\n" + "x" * 5000 for i in range(20))
    body = gh.comment_body(long, details_url="https://ci/run/1")
    assert len(body) <= gh.MAX_COMMENT + 200
    assert body.rstrip().endswith("[in the job summary](https://ci/run/1)._")
    assert "## Section 10" in body
    assert "## Section 11" not in body  # cut at a section boundary


def test_upsert_creates_then_updates_across_pages() -> None:
    with fake_github() as api:
        for i in range(3):  # someone else's comments, two pages' worth
            api.comments.append({"id": 100 + i, "issue": 7, "body": f"lgtm {i}"})
        client = gh.GitHubClient("t0ken", api_url=api.url)
        assert gh.upsert_comment(client, PR, gh.comment_body("first"))[0] == "created"
        action, url = gh.upsert_comment(client, PR, gh.comment_body("second"))
        assert (action, url) == ("updated", "https://github.test/c/4")
        ours = [c for c in api.comments if gh.MARKER in c["body"]]
        assert [c["body"] for c in ours] == [f"{gh.MARKER}\nsecond\n"]
        assert {auth for _, _, auth in api.requests} == {"Bearer t0ken"}
        assert sum(method == "GET" for method, _, _ in api.requests) == 4  # 2 pages x 2 runs


def test_api_errors_are_safe_to_print() -> None:
    with fake_github() as api:
        api.fail_with = 403
        client = gh.GitHubClient("s3cret", api_url=api.url)
        with pytest.raises(gh.GitHubError, match="HTTP 403") as caught:
            gh.upsert_comment(client, PR, "x")
        assert "s3cret" not in str(caught.value)
    with pytest.raises(gh.GitHubError, match="GitHub API GET"):
        gh.GitHubClient("t", api_url="http://127.0.0.1:1").request("GET", "/x")
    with pytest.raises(gh.GitHubError, match="https"):
        gh.GitHubClient("t", api_url="http://evil.example")


def test_annotations() -> None:
    def finding(code: FindingCode, location: SourceLocation | None, name: str = "f()") -> Finding:
        return Finding.create(code, ObjectKey(ObjectKind.FUNCTION, "s", name), "a, b: c\nd",
                              location=location)  # fmt: skip

    report = Report((
        finding(FindingCode.PATCH_OBJECT_MISSING, SourceLocation("02.sql", 3)),
        finding(FindingCode.PATCH_OBJECT_DIFFERS, SourceLocation("missing.sql", 1)),
        finding(FindingCode.PROD_ONLY_CHANGE, None, "g()"),
        finding(FindingCode.UNRELATED_DRIFT, None),
    ))  # fmt: skip

    def resolve(path: str) -> str | None:
        return f"db/p/{path}" if path == "02.sql" else None

    lines = gh.annotation_lines(report, threshold=S.MEDIUM, fail_on=S.BLOCKER, resolve=resolve)
    assert lines == [
        "::error file=db/p/02.sql,line=3,title=BLOCKER PATCH_OBJECT_MISSING::s.f(): a, b: c%0Ad",
        "::warning title=HIGH PATCH_OBJECT_DIFFERS::s.f(): a, b: c%0Ad",
        "::warning title=MEDIUM PROD_ONLY_CHANGE::s.g(): a, b: c%0Ad",
    ]
    assert gh.annotation_lines(report, threshold=S.HIGH, fail_on=None, resolve=lambda _: None)[
        0
    ].startswith("::warning title=BLOCKER")


def test_outputs_summary_and_run_url(tmp_path: Path) -> None:
    env = {"GITHUB_OUTPUT": str(tmp_path / "out"), "GITHUB_STEP_SUMMARY": str(tmp_path / "sum")}
    gh.write_outputs(env, {"level": "HIGH", "score": "50"})
    gh.write_summary(env, "# R\n\n")
    assert (tmp_path / "out").read_text() == "level=HIGH\nscore=50\n"
    assert (tmp_path / "sum").read_text() == "# R\n"
    gh.write_outputs({}, {"a": "b"})  # outside Actions: nothing to do
    gh.write_summary({}, "x")
    run = {"GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": "a/b",
           "GITHUB_RUN_ID": "9"}  # fmt: skip
    assert gh.run_url(run) == "https://github.com/a/b/actions/runs/9"
    assert gh.run_url({}) is None


# --- git: changed patches and origin/ refs ------------------------------------------------
def git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}  # fmt: skip
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, env=env).stdout.strip()  # fmt: skip


def commit(repo: Path, files: dict[str, str], message: str) -> str:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "app"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    commit(path, {"src/a.ts": "1", "db/patches/r141/01.sql": "select 1;"}, "base")
    return path


def test_find_patch(repo: Path) -> None:
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "pr")
    files = {"src/a.ts": "2", "db/patches/r142/01.sql": "x", "db/patches/r142/02.sql": "y"}
    head = commit(repo, files, "release 142")
    r = GitRepo(repo)
    assert gh.find_patch(r, base, head, ["db/patches/", "other"]) == "db/patches/r142"
    assert gh.find_patch(r, base, head, ["sql"]) is None
    assert gh.find_patch(r, base, head, []) is None
    tests = commit(repo, {"db/tests/calc.sql": "select plan(1);"}, "a pgTAP test")
    assert gh.find_patch(r, head, tests, ["db"], exclude=["db/tests/*.sql"]) is None
    assert gh.find_patch(r, head, tests, ["db"]) == "db/tests"  # what it'd be without exclude
    both = commit(repo, {"db/patches/r141/02.sql": "z", "db/patches/hotfix.sql": "w"}, "more")
    with pytest.raises(gh.GitHubError, match="several SQL patches"):
        gh.find_patch(r, base, both, ["db/patches"])


def test_origin_branches_resolve(repo: Path, tmp_path: Path) -> None:
    git(repo, "branch", "env/test")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(repo), str(clone)], check=True)
    r = GitRepo(clone)
    assert r.resolve("env/test") == r.resolve("origin/env/test")  # only a remote branch
    with pytest.raises(GitError):
        r.resolve("env/nope")
    with pytest.raises(GitError):
        r.resolve("origin/env/nope")
