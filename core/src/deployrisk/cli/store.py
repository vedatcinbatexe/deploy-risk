"""`deployrisk store`: the app store's schema and run history (roadmap B3)."""

from __future__ import annotations

from typing import Annotated

import typer
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from deployrisk.cli.common import fail
from deployrisk.connectors.postgres import redact_dsn
from deployrisk.store import runs
from deployrisk.store.db import (
    StoreError,
    current_revision,
    downgrade,
    engine_for,
    head_revision,
    require_current,
    sessions,
    upgrade,
)

store_app = typer.Typer(help="The app store: run history in DeployRisk's own database.",
                        no_args_is_help=True)  # fmt: skip

RequiredStore = Annotated[
    str,
    typer.Option(
        "--store",
        envvar="DEPLOYRISK_STORE_DSN",
        show_default=False,
        help="App store DSN (postgresql://…).",
    ),
]


@store_app.command("upgrade")
def upgrade_cmd(store: RequiredStore, to: str = "head") -> None:
    """Create or migrate the store schema."""
    engine = _engine(store)
    try:
        upgrade(engine, to)
        typer.echo(f"Store schema at {current_revision(engine)} ({redact_dsn(store)}).")
    except SQLAlchemyError as exc:
        raise fail(f"cannot migrate the app store ({redact_dsn(store)}): {_reason(exc)}") from exc


@store_app.command("downgrade")
def downgrade_cmd(
    store: RequiredStore,
    to: Annotated[str, typer.Option(help="Target revision; 'base' drops every table.")],
) -> None:
    """Migrate the store schema down."""
    engine = _engine(store)
    try:
        downgrade(engine, to)
        typer.echo(f"Store schema at {current_revision(engine) or 'base'}.")
    except SQLAlchemyError as exc:
        raise fail(f"cannot migrate the app store ({redact_dsn(store)}): {_reason(exc)}") from exc


@store_app.command("runs")
def runs_cmd(
    store: RequiredStore,
    project: Annotated[str | None, typer.Option(help="Only this project.")] = None,
    limit: Annotated[int, typer.Option(min=1, max=1000)] = 20,
) -> None:
    """List the most recent runs."""
    engine = _engine(store)
    try:
        require_current(engine)
        with sessions(engine)() as session:
            rows = runs.history(session, project, limit)
    except StoreError as exc:
        raise fail(f"app store: {exc}") from exc
    except SQLAlchemyError as exc:
        raise fail(f"cannot read the app store ({redact_dsn(store)})") from exc
    if not rows:
        typer.echo("No runs yet.")
        return
    typer.echo(f"{'run':>6}  {'when (UTC)':16}  {'project':12}  {'status':9}  {'risk':7}  "
               f"{'score':>5}  {'findings':>8}  release")  # fmt: skip
    for r in rows:
        risk = r.risk_level or "-"
        score = "-" if r.score is None else str(r.score)
        found = "-" if r.findings is None else str(r.findings)
        what = " + ".join(x for x in (r.release_ref, _patch(r.sql_patch_ref)) if x) or "-"
        typer.echo(f"{r.id:>6}  {r.created_at:%Y-%m-%d %H:%M}  {r.project[:12]:12}  "
                   f"{r.status:9}  {risk:7}  {score:>5}  {found:>8}  {what}")  # fmt: skip
    typer.echo(f"(schema {head_revision()})", err=True)


def _engine(store: str) -> Engine:
    try:
        return engine_for(store)
    except StoreError as exc:
        raise fail(f"app store: {exc}") from exc


def _patch(ref: str | None) -> str | None:
    return ref.rsplit("/", 1)[-1] if ref else None


def _reason(exc: SQLAlchemyError) -> str:
    """The driver's error class (e.g. DuplicateTable), never its message: it can echo the DSN."""
    orig = getattr(exc, "orig", None)
    return type(orig if orig is not None else exc).__name__
