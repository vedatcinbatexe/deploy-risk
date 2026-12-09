"""Builds a Release from a project's environments with the real connectors.

The only module that talks to git, the databases and the file system for an
analysis; the checks stay pure. DSNs are never printed: errors carry
``redact_dsn`` output only.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

import psycopg

from deployrisk.connectors.code import CodeOptions, link_code_to_db, snapshot_code
from deployrisk.connectors.config import new_run_key, snapshot_config
from deployrisk.connectors.git import GitRepo
from deployrisk.connectors.postgres import PgConnection, connect_readonly, redact_dsn
from deployrisk.connectors.postgres_catalog import CatalogOptions, snapshot_database
from deployrisk.connectors.shadow import ShadowConfig, ShadowError, build_shadow
from deployrisk.connectors.sql_patch import Patch, read_patch
from deployrisk.engine.checks.inputs import CodeRelease, ConfigRelease, DbRelease, Release
from deployrisk.engine.jsonutil import JsonValue, loads
from deployrisk.engine.model import Snapshot
from deployrisk.project import Environment, Project


class RunError(RuntimeError):
    """An input couldn't be read; the message is safe to print."""


@dataclass(frozen=True, slots=True)
class Request:
    release_ref: str | None = None
    sql_patch: Path | None = None
    use_baseline: bool = True


def build_release(project: Project, request: Request) -> tuple[Release, dict[str, JsonValue]]:
    """The release inputs, and a summary of what was analyzed for the report header."""
    if request.release_ref is None and request.sql_patch is None:
        raise RunError("nothing to analyze: give a release ref, a SQL patch, or both")
    info: dict[str, JsonValue] = {
        "project": project.name,
        "release_ref": request.release_ref,
        "sql_patch": request.sql_patch.name if request.sql_patch else None,
        "environments": {"test": _describe(project.test), "prod": _describe(project.prod)},
    }
    db = _db_release(project, request.sql_patch, request, info) if request.sql_patch else None
    code = _code_release(project, request.release_ref) if request.release_ref else None
    config = _config_release(project) if code is not None else None
    name = request.release_ref or (request.sql_patch.name if request.sql_patch else "release")
    release = Release(
        name, db, code, config=config,
        release_links=link_code_to_db(code.release, db.release) if code and db else None,
        test_links=link_code_to_db(code.test, db.test) if code and db else None,
    )  # fmt: skip
    return release, info


def _describe(env: Environment) -> dict[str, JsonValue]:
    return {
        "git_ref": env.git_ref,
        "db": redact_dsn(env.db) if env.db else None,
        "config": env.config.name if env.config else None,
    }


# --- database ------------------------------------------------------------------------------
def _db_release(project: Project, sql_patch: Path, request: Request,
                info: dict[str, JsonValue]) -> DbRelease:  # fmt: skip
    test_dsn, prod_dsn = _require(project.test.db, "test db"), _require(project.prod.db, "prod db")
    if project.shadow is None:
        raise RunError("shadow_db is required to analyze a SQL patch")
    # Every schema, not just database.schemas: a patch can put objects in the wrong one (F4).
    catalog = CatalogOptions()
    shadow = ShadowConfig(project.shadow.dsn, pg_dump=project.shadow.pg_dump, catalog=catalog)
    patch = _read_patch(sql_patch)
    with ExitStack() as stack:
        test = stack.enter_context(_connect(test_dsn, "test"))
        prod = stack.enter_context(_connect(prod_dsn, "prod"))
        baseline = _baseline(project, request, stack, catalog)
        try:
            result = build_shadow(
                shadow, source_dsn=project.shadow.dump_source or prod_dsn,
                source_conn=prod, patch=patch,
            )  # fmt: skip
        except (ShadowError, psycopg.Error) as exc:
            raise RunError(f"shadow database: {_safe(exc, project)}") from exc
        info["baseline"] = "yes" if baseline is not None else "no"
        info["shadow_server"] = result.server_version
        return DbRelease(
            test=snapshot_database(test, environment="test", options=catalog),
            prod=snapshot_database(prod, environment="prod", options=catalog),
            release=result.snapshot,
            statements=result.statements,
            baseline=baseline,
        )


def _baseline(
    project: Project, request: Request, stack: ExitStack, catalog: CatalogOptions
) -> Snapshot | None:
    source = project.prod.baseline_db
    if not request.use_baseline or source is None:
        return None
    if source.endswith(".json"):
        try:
            return Snapshot.from_json(loads(Path(source).read_text(encoding="utf-8")))
        except (OSError, ValueError) as exc:
            raise RunError(f"cannot read the baseline snapshot {Path(source).name}: {exc}") from exc
    conn = stack.enter_context(_connect(source, "baseline"))
    return snapshot_database(conn, environment="baseline", options=catalog)


def _read_patch(path: Path) -> Patch:
    try:
        return read_patch(path)
    except (OSError, ValueError) as exc:
        raise RunError(f"cannot read the SQL patch {path}: {exc}") from exc


@contextmanager
def _connect(dsn: str, role: str) -> Iterator[PgConnection]:
    try:
        conn = connect_readonly(dsn)
    except psycopg.Error as exc:
        raise RunError(f"cannot connect to the {role} database ({redact_dsn(dsn)})") from exc
    with conn:
        yield conn


def _require(value: str | None, what: str) -> str:
    if not value:
        raise RunError(f"{what} is not configured")
    return value


def _safe(exc: Exception, project: Project) -> str:
    """An error message with every configured DSN redacted."""
    message = str(exc)
    for dsn in (project.test.db, project.prod.db, project.prod.baseline_db,
                project.shadow.dsn if project.shadow else None,
                project.shadow.dump_source if project.shadow else None):  # fmt: skip
        if dsn:
            message = message.replace(dsn, redact_dsn(dsn))
    return message


# --- code and config -----------------------------------------------------------------------
def _code_release(project: Project, ref: str) -> CodeRelease:
    if project.repo is None:
        raise RunError("repo is not configured")
    test_ref, prod_ref = (
        _require(project.test.git_ref, "environments.test.git_ref"),
        _require(project.prod.git_ref, "environments.prod.git_ref"),
    )
    options = CodeOptions(root=project.code_root, db_schemas=project.db_schemas)
    try:
        repo = GitRepo(project.repo)

        def snap(r: str, env: str) -> Snapshot:
            return snapshot_code(repo, r, environment=env, options=options)

        return CodeRelease(
            test=snap(test_ref, "test"),
            prod=snap(prod_ref, "prod"),
            release=snap(ref, "release"),
            release_not_in_test=repo.commits(test_ref, ref),
            test_not_in_release=repo.commits(ref, test_ref),
            prod_not_in_release=repo.commits(ref, prod_ref),
            release_not_in_prod=repo.commits(prod_ref, ref),
            prod_not_in_test=repo.commits(test_ref, prod_ref),
            test_not_in_prod=repo.commits(prod_ref, test_ref),
        )
    except (OSError, ValueError, RuntimeError) as exc:
        raise RunError(f"git: {exc}") from exc


def _config_release(project: Project) -> ConfigRelease | None:
    test, prod = project.test.config, project.prod.config
    if test is None or prod is None:
        return None
    key = new_run_key()  # per run: digests can't be compared across runs

    def snap(path: Path, env: str) -> Snapshot:
        try:
            return snapshot_config(path, environment=env, run_key=key,
                                   env_specific=project.env_specific)  # fmt: skip
        except (OSError, ValueError) as exc:
            raise RunError(f"cannot read the {env} config {path.name}: {exc}") from exc

    return ConfigRelease(test=snap(test, "test"), prod=snap(prod, "prod"))
