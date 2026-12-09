"""`deployrisk-api`: serve the API, run the worker, manage API keys."""

from __future__ import annotations

import logging
import signal
import threading
from typing import Annotated

import typer
from deployrisk.connectors.postgres import redact_dsn
from deployrisk.store import models as m
from deployrisk.store.db import StoreError, engine_for, require_current, transaction
from sqlalchemy import Engine, select
from sqlalchemy.exc import SQLAlchemyError

from deployrisk_api import auth
from deployrisk_api.settings import Settings, SettingsError

app = typer.Typer(name="deployrisk-api", no_args_is_help=True, add_completion=False,
                  help="DeployRisk API service and analysis worker.")  # fmt: skip


def _settings() -> Settings:
    try:
        return Settings.from_env()
    except SettingsError as exc:
        typer.secho(f"✗ {exc}", fg="red", err=True)
        raise typer.Exit(2) from exc


def _ready(settings: Settings) -> Engine:
    try:
        engine = engine_for(settings.store_dsn)
        require_current(engine)
        return engine
    except StoreError as exc:
        typer.secho(f"✗ app store: {exc}", fg="red", err=True)
        raise typer.Exit(2) from exc
    except SQLAlchemyError as exc:
        typer.secho(f"✗ cannot reach the app store ({redact_dsn(settings.store_dsn)})",
                    fg="red", err=True)  # fmt: skip
        raise typer.Exit(2) from exc


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000) -> None:
    """Run the API (uvicorn)."""
    import uvicorn

    from deployrisk_api.app import create_app

    settings = _settings()
    uvicorn.run(create_app(settings, _ready(settings)), host=host, port=port,
                proxy_headers=True, log_level="info")  # fmt: skip


@app.command()
def worker(
    once: Annotated[bool, typer.Option(help="Process the queued runs, then exit.")] = False,
    poll: Annotated[float, typer.Option(help="Seconds between checks of an empty queue.")] = 2.0,
) -> None:
    """Run the analysis worker."""
    from deployrisk_api import worker as w

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    settings = _settings()
    engine = _ready(settings)
    if once:
        while w.run_once(engine, settings.workspace) is not None:
            pass
        return
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    w.serve(engine, settings.workspace, poll=poll, stop=stop)


@app.command("create-key")
def create_key(name: Annotated[str, typer.Argument(help="Who or what uses the key.")]) -> None:
    """Create an API key. It's printed once; only its digest is stored."""
    engine = _ready(_settings())
    with transaction(engine) as session:
        if session.scalar(select(m.ApiKey).where(m.ApiKey.name == name)) is not None:
            typer.secho(f"✗ a key named {name!r} exists", fg="red", err=True)
            raise typer.Exit(2)
        key = auth.create(session, name)
    typer.echo(key)


@app.command("revoke-key")
def revoke_key(name: str) -> None:
    """Revoke an API key."""
    from deployrisk.store.runs import now

    engine = _ready(_settings())
    with transaction(engine) as session:
        row = session.scalar(select(m.ApiKey).where(m.ApiKey.name == name))
        if row is None or row.revoked_at is not None:
            typer.secho(f"✗ no active key named {name!r}", fg="red", err=True)
            raise typer.Exit(2)
        row.revoked_at = now()
        session.add(m.AuditLog(actor="cli", action="api_key.revoked", details={"name": name}))
    typer.echo(f"Revoked {name}.")
