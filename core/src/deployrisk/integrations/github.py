"""GitHub Actions: the pull request context, the sticky PR comment, annotations, outputs.

Only the standard library is used. The token is the workflow's ``GITHUB_TOKEN``
(``pull-requests: write`` is enough for the comment); it is sent only to
``GITHUB_API_URL`` and never printed.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Any, Final
from urllib.error import HTTPError, URLError

from deployrisk.connectors.git import GitRepo
from deployrisk.engine.findings import Finding, Report, Severity

MARKER: Final = "<!-- deployrisk-report -->"
MAX_COMMENT: Final = 60_000  # GitHub's limit is 65,536 characters
MAX_ANNOTATIONS: Final = 20  # GitHub shows at most 10 errors and 10 warnings per step
_NEXT: Final = re.compile(r'<([^>]+)>;\s*rel="next"')
type Opener = Callable[[urllib.request.Request], Any]


class GitHubError(RuntimeError):
    """A GitHub API call failed; the message is safe to print."""


class Verdict(StrEnum):
    PASS = "pass"  # noqa: S105 - a verdict, not a password
    WARN = "warn"
    FAIL = "fail"


def verdict(level: Severity, *, fail_on: Severity | None, warn_on: Severity | None) -> Verdict:
    if fail_on is not None and level >= fail_on:
        return Verdict.FAIL
    if warn_on is not None and level >= warn_on:
        return Verdict.WARN
    return Verdict.PASS


# --- context -----------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class PullRequest:
    repository: str  # "owner/name"
    number: int
    base_sha: str
    head_sha: str


def pull_request(env: Mapping[str, str]) -> PullRequest | None:
    """The pull request this workflow runs for, or None (a push, a schedule …)."""
    path = env.get("GITHUB_EVENT_PATH")
    if not path:
        return None
    try:
        event = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    pr = event.get("pull_request") if isinstance(event, dict) else None
    if not isinstance(pr, dict):
        return None
    repo = (event.get("repository") or {}).get("full_name") or env.get("GITHUB_REPOSITORY", "")
    try:
        return PullRequest(str(repo), int(pr["number"]), str(pr["base"]["sha"]),
                           str(pr["head"]["sha"]))  # fmt: skip
    except (KeyError, TypeError, ValueError):
        return None


# --- API ---------------------------------------------------------------------------------
class GitHubClient:
    def __init__(self, token: str, *, api_url: str = "https://api.github.com",
                 opener: Opener | None = None, timeout_s: float = 30.0) -> None:  # fmt: skip
        if not api_url.startswith("https://") and not api_url.startswith("http://127.0.0.1"):
            raise GitHubError("GITHUB_API_URL must be https")
        self.token, self.api_url, self.timeout_s = token, api_url.rstrip("/"), timeout_s
        self._open = opener or self._urlopen

    def _urlopen(self, request: urllib.request.Request) -> Any:
        return urllib.request.urlopen(request, timeout=self.timeout_s)  # noqa: S310 - https only

    def request(self, method: str, path: str, body: object | None = None) -> tuple[Any, str | None]:
        """JSON response and the next page's URL, if any."""
        url = path if path.startswith(self.api_url) else self.api_url + path
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(url, data=data, method=method, headers={  # noqa: S310
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "deployrisk",
            **({"Content-Type": "application/json"} if data is not None else {}),
        })  # fmt: skip
        try:
            with self._open(request) as response:
                payload = response.read()
                link = response.headers.get("Link") or ""
        except HTTPError as exc:
            raise GitHubError(f"GitHub API {method} {path}: HTTP {exc.code} {exc.reason}") from exc
        except URLError as exc:
            raise GitHubError(f"GitHub API {method} {path}: {exc.reason}") from exc
        match = _NEXT.search(link)
        return (json.loads(payload) if payload else None), (match.group(1) if match else None)

    def paginate(self, path: str) -> Iterable[Any]:
        url: str | None = path
        while url is not None:
            page, url = self.request("GET", url)
            yield from page or []


def comment_body(markdown: str, *, details_url: str | None = None) -> str:
    """The marker that finds the comment again, then the report (shortened if too long)."""
    body = markdown.strip()
    if len(body) > MAX_COMMENT:
        cut = body.rfind("\n## ", 0, MAX_COMMENT)
        body = body[: cut if cut > 0 else MAX_COMMENT].rstrip()
        where = f" [in the job summary]({details_url})" if details_url else " in the job summary"
        body += f"\n\n_The report is too long for a comment; see the full report{where}._"
    return f"{MARKER}\n{body}\n"


def upsert_comment(client: GitHubClient, pr: PullRequest, body: str) -> tuple[str, str]:
    """Update DeployRisk's comment on the PR, or create it. Returns (action, URL)."""
    base = f"/repos/{pr.repository}/issues"
    for comment in client.paginate(f"{base}/{pr.number}/comments?per_page=100"):
        if isinstance(comment, dict) and MARKER in str(comment.get("body", "")):
            updated, _ = client.request("PATCH", f"{base}/comments/{comment['id']}",
                                        {"body": body})  # fmt: skip
            return "updated", str(updated.get("html_url", ""))
    created, _ = client.request("POST", f"{base}/{pr.number}/comments", {"body": body})
    return "created", str(created.get("html_url", ""))


# --- the SQL patch a PR changes ----------------------------------------------------------
def find_patch(repo: GitRepo, base: str, head: str, roots: Iterable[str],
               exclude: Iterable[str] = ()) -> str | None:  # fmt: skip
    """The patch (a folder, .zip or .sql directly under a root) the PR changes.

    None if it changes none; an error if it changes more than one, because a
    run analyzes one patch. ``exclude``: globs of files that aren't patches
    (the project's pgTAP tests, often next to the migrations).
    """
    folders = [PurePosixPath(r.strip("/")) for r in roots if r.strip("/")]
    skip = tuple(exclude)
    found: set[str] = set()
    for path in map(PurePosixPath, repo.changed_files(base, head)):
        if any(fnmatchcase(str(path), pattern) for pattern in skip):
            continue
        for root in folders:
            if path.is_relative_to(root) and path != root:
                found.add(str(root / path.relative_to(root).parts[0]))
    if len(found) > 1:
        raise GitHubError(
            f"the pull request changes several SQL patches ({', '.join(sorted(found))}); "
            "set sql-patch to choose one"
        )
    return found.pop() if found else None


# --- workflow commands -------------------------------------------------------------------
def annotation_lines(report: Report, *, threshold: Severity, fail_on: Severity | None,
                resolve: Callable[[str], str | None]) -> list[str]:  # fmt: skip
    """``::error``/``::warning`` lines for findings at or above ``threshold``."""
    lines: list[str] = []
    for f in report.findings[:MAX_ANNOTATIONS]:
        if f.severity < threshold:
            break  # findings are sorted most severe first
        kind = "error" if fail_on is not None and f.severity >= fail_on else "warning"
        props = [f"title={_escape_property(f'{f.severity.name} {f.code.value}')}"]
        if f.location is not None and (file := resolve(f.location.path)):
            props.insert(0, f"file={_escape_property(file)}")
            if f.location.line is not None:
                props.insert(1, f"line={f.location.line}")
        lines.append(f"::{kind} {','.join(props)}::{_escape_data(_text(f))}")
    return lines


def _text(f: Finding) -> str:
    return f"{f.subject.display()}: {f.message}"


def _escape_data(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _escape_property(text: str) -> str:
    return _escape_data(text).replace(":", "%3A").replace(",", "%2C")


def write_outputs(env: Mapping[str, str], values: Mapping[str, str]) -> None:
    if path := env.get("GITHUB_OUTPUT"):
        with open(path, "a", encoding="utf-8") as out:
            for key, value in values.items():
                out.write(f"{key}={value}\n")


def write_summary(env: Mapping[str, str], markdown: str) -> None:
    if path := env.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as out:
            out.write(markdown.rstrip() + "\n")


def run_url(env: Mapping[str, str]) -> str | None:
    server, repo, run = (env.get(k) for k in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY",
                                               "GITHUB_RUN_ID"))  # fmt: skip
    return f"{server}/{repo}/actions/runs/{run}" if server and repo and run else None


def environ() -> Mapping[str, str]:
    return os.environ
