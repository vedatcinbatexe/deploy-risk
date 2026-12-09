"""``deployrisk github``: run inside a GitHub Actions job (see action.yml)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Annotated

import typer

from deployrisk import __version__
from deployrisk.cli.common import (
    EXIT_OK,
    EXIT_RISK,
    ConfigOption,
    FailOn,
    StoreOption,
    analyze_loaded,
    fail,
    load,
)
from deployrisk.connectors.git import GitError, GitRepo
from deployrisk.engine.findings import Report, Severity
from deployrisk.integrations import github as gh
from deployrisk.project import Project
from deployrisk.report import Format, render
from deployrisk.runner import Request

ICONS = {gh.Verdict.PASS: "✅", gh.Verdict.WARN: "⚠️", gh.Verdict.FAIL: "❌"}


def github(
    config: ConfigOption = Path("deployrisk.yml"),
    release_ref: Annotated[
        str | None, typer.Option(help="Release git ref. Default: the PR head, else HEAD.")
    ] = None,
    sql_patch: Annotated[
        Path | None, typer.Option(help="SQL patch to analyze. Default: the one the PR changes.")
    ] = None,
    patch_root: Annotated[
        list[str] | None,
        typer.Option(help="Repo folder holding SQL patches (repeatable), for auto-detection."),
    ] = None,
    fail_on: Annotated[FailOn, typer.Option(help="Fail the check at this level.")] = FailOn.BLOCKER,
    warn_on: Annotated[FailOn, typer.Option(help="Warn at this level.")] = FailOn.HIGH,
    comment: Annotated[bool, typer.Option(help="Post or update the PR comment.")] = True,
    out_dir: Annotated[Path, typer.Option(help="Where to write the reports.")] = Path(
        "deployrisk-report"
    ),
    baseline: Annotated[bool, typer.Option(help="Use the prod baseline, if configured.")] = True,
    coverage: Annotated[
        list[Path] | None,
        typer.Option(help="lcov file (repeatable). Default: tests.coverage in deployrisk.yml."),
    ] = None,
    store: StoreOption = None,
) -> None:
    """Analyze a pull request in GitHub Actions: report, PR comment, annotations, outputs."""
    env = gh.environ()
    project = load(config)
    pr = gh.pull_request(env)
    ref = release_ref or (pr.head_sha if pr else "HEAD")
    patch = sql_patch.resolve() if sql_patch else _changed_patch(project, pr, patch_root or [])
    cov = tuple(p.resolve() for p in coverage or ())
    repository = pr.repository if pr else env.get("GITHUB_REPOSITORY", "?")
    by = f"github:{repository}" + (f"#{pr.number}" if pr else "")
    report = analyze_loaded(project, Request(ref, patch, baseline, coverage=cov), store=store,
                            triggered_by=by)  # fmt: skip

    fail_level, warn_level = fail_on.severity, warn_on.severity
    level = report.level or Severity.LOW
    verdict = gh.verdict(level, fail_on=fail_level, warn_on=warn_level)
    markdown = render(report, Format.MD)
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {"md": out_dir / "report.md", "json": out_dir / "report.json",
             "junit": out_dir / "report.xml"}  # fmt: skip
    files["md"].write_text(markdown, encoding="utf-8")
    files["json"].write_text(render(report, Format.JSON), encoding="utf-8")
    files["junit"].write_text(render(report, Format.JUNIT, fail_on=fail_level or Severity.BLOCKER),
                              encoding="utf-8")  # fmt: skip

    status = _status_line(verdict, fail_on, warn_on)
    gh.write_summary(env, f"{markdown}\n---\n{status}\n")
    threshold = min(s for s in (fail_level, warn_level, Severity.HIGH) if s is not None)
    for line in gh.annotation_lines(report, threshold=threshold, fail_on=fail_level,
                                    resolve=_resolver(project, patch)):  # fmt: skip
        typer.echo(line)
    gh.write_outputs(env, {
        "level": level.name, "score": str(report.score), "verdict": verdict.value,
        "findings": str(len(report.findings)), "report-md": str(files["md"]),
        "report-json": str(files["json"]), "report-junit": str(files["junit"]),
    })  # fmt: skip
    if comment and pr is not None:
        _comment(env, pr, f"{markdown}\n---\n{status}")
    typer.secho(f"{gh.Verdict(verdict).value}: {_summary(report)}",
                fg="red" if verdict is gh.Verdict.FAIL else "green", err=True)  # fmt: skip
    raise typer.Exit(code=EXIT_RISK if verdict is gh.Verdict.FAIL else EXIT_OK)


def _changed_patch(project: Project, pr: gh.PullRequest | None, roots: list[str]) -> Path | None:
    if pr is None or not roots or project.repo is None:
        return None
    try:
        found = gh.find_patch(GitRepo(project.repo), pr.base_sha, pr.head_sha, roots,
                              exclude=project.db_tests)  # fmt: skip
    except (GitError, gh.GitHubError) as exc:
        raise fail(str(exc)) from exc
    if found is None:
        typer.echo(f"No SQL patch changed under {', '.join(roots)}: analyzing code only.", err=True)
        return None
    typer.echo(f"SQL patch changed by the PR: {found}", err=True)
    return project.repo / found


def _resolver(project: Project, patch: Path | None) -> Callable[[str], str | None]:
    """A finding's location → a repo-relative path GitHub can annotate, if the file exists.

    DB findings point into the patch folder, code findings into the code root.
    """
    if project.repo is None:
        return lambda _path: None
    root = project.repo.resolve()
    bases = [root]
    if project.code_root:
        bases.insert(0, root / project.code_root)
    if patch is not None and patch.is_dir():
        bases.insert(0, patch.resolve())

    def resolve(path: str) -> str | None:
        for base in bases:
            candidate = (base / path).resolve()
            if candidate.is_file() and candidate.is_relative_to(root):
                return candidate.relative_to(root).as_posix()
        return None

    return resolve


def _status_line(verdict: gh.Verdict, fail_on: FailOn, warn_on: FailOn) -> str:
    return (f"{ICONS[verdict]} **{verdict.value}** · fail on `{fail_on.value}`, "
            f"warn on `{warn_on.value}` · DeployRisk {__version__}")  # fmt: skip


def _summary(report: Report) -> str:
    level = report.level or Severity.LOW
    return f"risk {level.name}, score {report.score}/100, {len(report.findings)} findings"


def _comment(env: Mapping[str, str], pr: gh.PullRequest, markdown: str) -> None:
    token = env.get("DEPLOYRISK_GITHUB_TOKEN") or env.get("GITHUB_TOKEN")
    if not token:
        typer.echo("::warning::No GITHUB_TOKEN: the PR comment was skipped")
        return
    api_url = env.get("GITHUB_API_URL") or "https://api.github.com"
    body = gh.comment_body(markdown, details_url=gh.run_url(env))
    try:
        action, url = gh.upsert_comment(gh.GitHubClient(token, api_url=api_url), pr, body)
    except gh.GitHubError as exc:
        typer.echo(f"::warning::The PR comment failed: {exc}")
        return
    typer.echo(f"PR comment {action}: {url}", err=True)
