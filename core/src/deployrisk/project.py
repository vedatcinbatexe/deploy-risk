"""`deployrisk.yml`: the project configuration (ARCHITECTURE §6).

``${VAR}`` is replaced from the environment, so DSNs and their passwords stay out
of the file (libpq also reads ``~/.pgpass``). Relative paths are relative to the
file. Ignore rules need a reason: a suppressed finding stays in the report, with
that reason, so the decision is auditable.

``tests.coverage`` are lcov files (globs, relative to this file: CI writes them);
``tests.db`` are pgTAP files (globs over repo paths, read at the release ref).
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

import yaml

from deployrisk.engine.analysis import IgnoreRule
from deployrisk.engine.checks.test_impact import Module
from deployrisk.engine.findings import FindingCode, Severity

_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


class ProjectError(ValueError):
    """The project configuration is invalid or incomplete."""


@dataclass(frozen=True, slots=True)
class Environment:
    name: str
    git_ref: str | None = None
    db: str | None = None
    baseline_db: str | None = None  # a DSN, or a snapshot JSON file (`deployrisk snapshot`)
    config: Path | None = None


@dataclass(frozen=True, slots=True)
class ShadowSettings:
    dsn: str
    pg_dump: tuple[str, ...] = ("pg_dump",)
    dump_source: str | None = None  # prod as pg_dump reaches it, if not the same DSN


@dataclass(frozen=True, slots=True)
class Project:
    name: str
    root: Path  # the directory of deployrisk.yml
    repo: Path | None
    code_root: str
    db_schemas: tuple[str, ...]  # how code names the DB; the catalog reads every schema
    env_specific: tuple[str, ...]
    test: Environment
    prod: Environment
    shadow: ShadowSettings | None
    max_hops: int = 2
    ignore: tuple[IgnoreRule, ...] = ()
    severity: Mapping[FindingCode, Severity] = field(default_factory=dict)
    coverage: tuple[str, ...] = ()  # lcov globs, relative to root
    db_tests: tuple[str, ...] = ()  # pgTAP globs over repo paths
    modules: tuple[Module, ...] = ()


def expand(value: str, env: Mapping[str, str]) -> str:
    """``${VAR}`` and ``${VAR:-default}``; an unset variable without a default is an error."""

    def replace(match: re.Match[str]) -> str:
        name, default = match.group(1), match.group(2)
        if name in env:
            return env[name]
        if default is not None:
            return default
        raise ProjectError(f"environment variable {name} is not set")

    return _VAR.sub(replace, value)


def load_project(path: Path | str, env: Mapping[str, str] | None = None) -> Project:
    path = Path(path)
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ProjectError(f"cannot read {path}: {exc.strerror}") from exc
    except yaml.YAMLError as exc:
        raise ProjectError(f"{path} is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ProjectError(f"{path} must be a mapping")
    return parse_project(data, path.parent.resolve(), os.environ if env is None else env)


def parse_project(data: Mapping[str, object], root: Path, env: Mapping[str, str]) -> Project:
    reader = _Reader(root, env)
    environments = _mapping(data, "environments")
    code = _mapping(data, "code")
    shadow = data.get("shadow_db")
    tests = _mapping(data, "tests")
    return Project(
        name=reader.text(data, "project") or root.name,
        root=root,
        repo=reader.path(data, "repo"),
        code_root=_repo_path(reader.text(code, "root") or ""),
        db_schemas=_strings(_mapping(data, "database"), "schemas"),
        env_specific=_strings(_mapping(data, "config"), "env_specific"),
        test=reader.environment("test", environments),
        prod=reader.environment("prod", environments),
        shadow=reader.shadow(shadow) if shadow is not None else None,
        max_hops=_int(_mapping(data, "drift"), "max_hops", 2),
        ignore=tuple(_ignore_rule(item) for item in _list(data, "ignore")),
        severity=_severity_overrides(_mapping(data, "severity")),
        coverage=tuple(expand(p, env) for p in _strings(tests, "coverage")),
        db_tests=tuple(_repo_glob(expand(p, env)) for p in _strings(tests, "db")),
        modules=tuple(_module(item) for item in _list(data, "modules")),
    )


class _Reader:
    def __init__(self, root: Path, env: Mapping[str, str]) -> None:
        self.root, self.env = root, env

    def text(self, data: Mapping[str, object], key: str) -> str | None:
        value = data.get(key)
        if value is None:
            return None
        if not isinstance(value, str | int):
            raise ProjectError(f"{key} must be a string")
        return expand(str(value), self.env) or None

    def path(self, data: Mapping[str, object], key: str) -> Path | None:
        value = self.text(data, key)
        return (self.root / value).resolve() if value is not None else None

    def environment(self, name: str, environments: Mapping[str, object]) -> Environment:
        data = environments.get(name)
        if data is None:
            return Environment(name)
        if not isinstance(data, dict):
            raise ProjectError(f"environments.{name} must be a mapping")
        baseline = self.text(data, "baseline_db")
        if baseline is not None and baseline.endswith(".json"):
            baseline = str((self.root / baseline).resolve())
        return Environment(
            name=name,
            git_ref=self.text(data, "git_ref"),
            db=self.text(data, "db"),
            baseline_db=baseline,
            config=self.path(data, "config"),
        )

    def shadow(self, value: object) -> ShadowSettings:
        if isinstance(value, str):
            return ShadowSettings(expand(value, self.env))
        if not isinstance(value, dict):
            raise ProjectError("shadow_db must be a DSN or a mapping")
        dsn = self.text(value, "dsn")
        if dsn is None:
            raise ProjectError("shadow_db.dsn is required")
        pg_dump = self.text(value, "pg_dump")
        return ShadowSettings(
            dsn,
            tuple(shlex.split(pg_dump)) if pg_dump else ("pg_dump",),
            self.text(value, "dump_source"),
        )


def _repo_path(value: str, what: str = "code.root") -> str:
    """A directory inside the repo, as git names it: "." and "./app/" → "" and "app"."""
    parts = [p for p in PurePosixPath(value).parts if p not in (".", "/")]
    if ".." in parts:
        raise ProjectError(f"{what} must stay inside the repo: {value!r}")
    return "/".join(parts)


def _repo_glob(value: str) -> str:
    parts = [p for p in PurePosixPath(value).parts if p not in (".", "/")]
    if ".." in parts or not parts:
        raise ProjectError(f"tests.db must be a glob inside the repo: {value!r}")
    return "/".join(parts)


def _module(item: object) -> Module:
    if not isinstance(item, dict) or not item.get("name"):
        raise ProjectError("each module must be a mapping with a name")
    paths = tuple(_repo_path(p, "module paths") for p in _strings(item, "paths"))
    schemas = _strings(item, "schemas")
    if not paths and not schemas:
        raise ProjectError(f"module {item['name']!r} needs paths or schemas")
    return Module(str(item["name"]), paths, schemas)


def _mapping(data: Mapping[str, object], key: str) -> Mapping[str, object]:
    value = data.get(key) or {}
    if not isinstance(value, dict):
        raise ProjectError(f"{key} must be a mapping")
    return value


def _list(data: Mapping[str, object], key: str) -> Sequence[object]:
    value = data.get(key) or []
    if not isinstance(value, list):
        raise ProjectError(f"{key} must be a list")
    return value


def _strings(data: Mapping[str, object], key: str) -> tuple[str, ...]:
    return tuple(str(item) for item in _list(data, key))


def _int(data: Mapping[str, object], key: str, default: int) -> int:
    value = data.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ProjectError(f"{key} must be a non-negative integer")
    return value


def _code(value: object, where: str) -> FindingCode:
    try:
        return FindingCode(str(value).upper())
    except ValueError:
        raise ProjectError(f"{where}: unknown finding code {value!r}") from None


def _ignore_rule(item: object) -> IgnoreRule:
    if not isinstance(item, dict):
        raise ProjectError("each ignore rule must be a mapping")
    reason = str(item.get("reason") or "").strip()
    if not reason:
        raise ProjectError("each ignore rule needs a reason")
    code, subject = item.get("code"), item.get("subject")
    if code is None and subject is None:
        raise ProjectError(f"ignore rule {reason!r} needs a code or a subject")
    return IgnoreRule(
        reason=reason,
        code=_code(code, "ignore") if code is not None else None,
        subject=str(subject) if subject is not None else None,
    )


def _severity_overrides(data: Mapping[str, object]) -> dict[FindingCode, Severity]:
    out: dict[FindingCode, Severity] = {}
    for name, value in data.items():
        code = _code(name, "severity")
        try:
            out[code] = Severity.parse(str(value))
        except ValueError as exc:
            raise ProjectError(f"severity.{name}: {exc}") from None
    return out
