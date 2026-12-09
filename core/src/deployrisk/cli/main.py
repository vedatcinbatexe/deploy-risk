"""`deployrisk` command-line entry point."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated

import psycopg
import typer

from deployrisk import __version__
from deployrisk.cli.common import (
    EXIT_OK,
    EXIT_RISK,
    ConfigOption,
    FailOn,
    StoreOption,
    analyze_project,
    fail,
    summary_line,
)
from deployrisk.cli.github import github
from deployrisk.cli.store import store_app
from deployrisk.connectors.postgres import connect_readonly, redact_dsn, server_info
from deployrisk.connectors.postgres_catalog import CatalogOptions, snapshot_database
from deployrisk.engine.findings import Severity
from deployrisk.engine.jsonutil import dumps
from deployrisk.project import ProjectError, load_project
from deployrisk.report import Format, render
from deployrisk.runner import Request

app = typer.Typer(
    name="deployrisk",
    help="Pre-deployment risk analysis for code, database patches and config.",
    no_args_is_help=True,
    add_completion=False,
)

DsnOption = Annotated[
    str,
    typer.Option(
        "--dsn",
        envvar="DEPLOYRISK_DSN",
        help="PostgreSQL connection string. Prefer env vars or ~/.pgpass for passwords.",
    ),
]


@app.command()
def version() -> None:
    """Print the DeployRisk version."""
    typer.echo(__version__)


@app.command()
def ping(dsn: DsnOption) -> None:
    """Connect read-only to a database and report what DeployRisk sees."""
    target = redact_dsn(dsn)
    try:
        with connect_readonly(dsn) as conn:
            info = server_info(conn)
    except psycopg.Error as exc:
        typer.secho(f"✗ cannot connect to {target}: {exc}".strip(), fg="red", err=True)
        raise typer.Exit(code=2) from exc

    typer.echo(f"✓ connected to {target}")
    typer.echo(f"  server version : {info.server_version}")
    typer.echo(f"  database       : {info.database}")
    typer.echo(f"  role           : {info.current_user}")
    typer.echo(f"  session        : {'read-only' if info.session_read_only else 'READ-WRITE'}")
    if info.role_can_write:
        typer.secho(
            "  ⚠ this role has write privileges; use a read-only role for DeployRisk",
            fg="yellow",
        )


class Env(StrEnum):
    TEST = "test"
    PROD = "prod"
    BASELINE = "baseline"


@app.command()
def analyze(
    config: ConfigOption = Path("deployrisk.yml"),
    release_ref: Annotated[
        str | None, typer.Option(help="Git ref of the release (branch, tag or commit).")
    ] = None,
    sql_patch: Annotated[
        Path | None, typer.Option(help="SQL patch: a folder, a .zip or a .sql file.")
    ] = None,
    fmt: Annotated[Format, typer.Option("--format", "-f", help="Report format.")] = Format.MD,
    out: Annotated[Path | None, typer.Option("--out", "-o", help="Write the report here.")] = None,
    fail_on: Annotated[
        FailOn, typer.Option(help="Exit with 1 when the risk level is at least this.")
    ] = FailOn.BLOCKER,
    baseline: Annotated[
        bool, typer.Option(help="Use the prod baseline, if configured, to tell drift direction.")
    ] = True,
    coverage: Annotated[
        list[Path] | None,
        typer.Option(help="lcov file (repeatable). Default: tests.coverage in deployrisk.yml."),
    ] = None,
    store: StoreOption = None,
) -> None:
    """Analyze a release against test and prod, and report its risk."""
    request = Request(
        release_ref,
        sql_patch.resolve() if sql_patch else None,
        baseline,
        coverage=tuple(p.resolve() for p in coverage or ()),
    )
    report, _ = analyze_project(config, request, store=store)
    threshold = fail_on.severity
    text = render(report, fmt, fail_on=threshold or Severity.BLOCKER)
    if out is None:
        typer.echo(text, nl=False)
    else:
        out.write_text(text, encoding="utf-8")
    failed = threshold is not None and (report.level or Severity.LOW) >= threshold
    typer.secho(summary_line(report, out), fg="red" if failed else "green", err=True)
    raise typer.Exit(code=EXIT_RISK if failed else EXIT_OK)


@app.command()
def snapshot(
    env: Annotated[Env, typer.Option("--env", help="Which database to read.")],
    out: Annotated[Path, typer.Option("--out", "-o", help="Snapshot JSON file.")],
    config: ConfigOption = Path("deployrisk.yml"),
) -> None:
    """Save a database snapshot, e.g. prod right after a deployment as the next baseline."""
    try:
        project = load_project(config)
    except ProjectError as exc:
        raise fail(str(exc)) from exc
    environment = project.test if env is Env.TEST else project.prod
    dsn = project.prod.baseline_db if env is Env.BASELINE else environment.db
    if not dsn or dsn.endswith(".json"):
        raise fail(f"no {env.value} database DSN is configured")
    try:
        with connect_readonly(dsn) as conn:
            snap = snapshot_database(conn, environment=env.value, options=CatalogOptions())
    except psycopg.Error as exc:
        raise fail(f"cannot read the {env.value} database ({redact_dsn(dsn)})") from exc
    out.write_text(dumps(snap.to_json()), encoding="utf-8")
    typer.echo(f"✓ {len(snap)} objects from {redact_dsn(dsn)} → {out}")


app.command()(github)
app.add_typer(store_app, name="store")


if __name__ == "__main__":  # pragma: no cover
    app()
