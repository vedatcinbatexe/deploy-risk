"""`deployrisk` command-line entry point."""

from __future__ import annotations

from typing import Annotated

import psycopg
import typer

from deployrisk import __version__
from deployrisk.connectors.postgres import connect_readonly, redact_dsn, server_info

app = typer.Typer(
    name="deployrisk",
    help="Pre-deployment risk analysis for database patches.",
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


if __name__ == "__main__":  # pragma: no cover
    app()
