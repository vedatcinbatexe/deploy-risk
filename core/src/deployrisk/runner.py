"""Builds a Release from a project's environments with the real connectors.

The only module that talks to git, the databases and the file system for an
analysis; the checks stay pure. DSNs are never printed: errors carry
``redact_dsn`` output only.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from fnmatch import fnmatchcase
from pathlib import Path

import psycopg

from deployrisk.connectors.code import CodeOptions, link_code_to_db, snapshot_code
from deployrisk.connectors.config import new_run_key, snapshot_config
from deployrisk.connectors.coverage import (
    Coverage,
    CoverageError,
    changed_lines,
    db_test_references,
    is_test_file,
    read_db_tests,
    read_lcov,
)
from deployrisk.connectors.git import GitRepo
from deployrisk.connectors.postgres import PgConnection, connect_readonly, redact_dsn
from deployrisk.connectors.postgres_catalog import CatalogOptions, snapshot_database
from deployrisk.connectors.shadow import ShadowConfig, ShadowError, build_shadow
from deployrisk.connectors.sql_patch import Patch, read_patch
from deployrisk.connectors.typescript import is_source_file
from deployrisk.engine.checks.inputs import (
    CodeRelease,
    ConfigRelease,
    DbRelease,
    Release,
    TestEvidence,
)
from deployrisk.engine.jsonutil import JsonValue, loads
from deployrisk.engine.model import ObjectKind, Snapshot
from deployrisk.project import Environment, Project


class RunError(RuntimeError):
    """An input couldn't be read; the message is safe to print."""


@dataclass(frozen=True, slots=True)
class Request:
    release_ref: str | None = None
    sql_patch: Path | None = None
    use_baseline: bool = True
    coverage: tuple[Path, ...] = ()  # lcov files; replaces the project's tests.coverage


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
        tests=_test_evidence(project, request, code, db, info),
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


# --- tests (B2) ----------------------------------------------------------------------------
def _test_evidence(
    project: Project,
    request: Request,
    code: CodeRelease | None,
    db: DbRelease | None,
    info: dict[str, JsonValue],
) -> TestEvidence | None:
    coverage = _coverage(project, request) if code is not None else None
    db_tests: dict[str, str] | None = None
    if db is not None and project.db_tests:
        db_tests = _db_tests(project, request.release_ref)
    if coverage is None and db_tests is None:
        return None
    info["tests"] = {
        "coverage_files": len(coverage.files) if coverage is not None else None,
        "db_test_files": len(db_tests) if db_tests is not None else None,
    }
    changed, sources = _changed_lines(project, code) if coverage is not None and code else ({}, {})
    return TestEvidence(
        changed_lines=changed,
        sources=sources,
        coverage=coverage,
        db_tests=db_test_references(db_tests, db.release) if db and db_tests is not None
        else None,
        db_test_files=tuple(sorted(db_tests or ())),
    )  # fmt: skip


def _coverage(project: Project, request: Request) -> Coverage | None:
    if request.coverage:
        paths = list(request.coverage)
    elif project.coverage:
        paths = sorted({p for pattern in project.coverage for p in project.root.glob(pattern)})
        if not paths:
            raise RunError("tests.coverage matches no file: did the tests run with coverage?")
    else:
        return None
    try:
        return read_lcov(paths)
    except CoverageError as exc:
        raise RunError(str(exc)) from exc


def _changed_lines(
    project: Project, code: CodeRelease
) -> tuple[dict[str, frozenset[int]], dict[str, str]]:
    """Source lines the release adds or changes compared with prod, and the files' text."""
    if project.repo is None:
        return {}, {}
    wanted = {
        key.name: (code.prod.get(key), version)
        for key in code.release_set
        if key.kind is ObjectKind.FILE and (version := code.release.get(key)) is not None
        and is_source_file(key.name) and not is_test_file(key.name)
    }  # fmt: skip
    blobs = [_blob(v) for pair in wanted.values() for v in pair if v is not None]
    try:
        contents = GitRepo(project.repo).read_blobs(b for b in blobs if b)
    except (OSError, ValueError, RuntimeError) as exc:
        raise RunError(f"git: {exc}") from exc

    def text(blob: str | None) -> str | None:
        data = contents.get(blob) if blob else None
        return data.decode("utf-8", errors="replace") if data is not None else None

    changed: dict[str, frozenset[int]] = {}
    sources: dict[str, str] = {}
    for path, (old, new) in wanted.items():
        new_text = text(_blob(new))
        if new_text is not None:
            changed[path] = changed_lines(text(_blob(old)) if old else None, new_text)
            sources[path] = new_text
    return changed, sources


def _blob(version: object) -> str | None:
    metadata = getattr(version, "metadata", None)
    blob = metadata.get("blob") if isinstance(metadata, Mapping) else None
    return blob if isinstance(blob, str) else None


def _db_tests(project: Project, release_ref: str | None) -> dict[str, str]:
    """pgTAP files at the release ref (what ships), or in the working tree for a DB-only run."""

    def wanted(path: str) -> bool:
        return any(fnmatchcase(path, pattern) for pattern in project.db_tests)

    if release_ref is not None and project.repo is not None:
        try:
            repo = GitRepo(project.repo)
            tree = {p: e for p, e in repo.tree(release_ref).items() if wanted(p)}
            blobs = repo.read_blobs(e.blob for e in tree.values())
        except (OSError, ValueError, RuntimeError) as exc:
            raise RunError(f"git: {exc}") from exc
        return {p: blobs[e.blob].decode("utf-8", errors="replace") for p, e in tree.items()
                if e.blob in blobs}  # fmt: skip
    base = project.repo or project.root
    files = [p for p in base.rglob("*.sql") if wanted(p.relative_to(base).as_posix())]
    try:
        return read_db_tests(files, base)
    except CoverageError as exc:
        raise RunError(str(exc)) from exc
