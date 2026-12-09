"""From stored rows to the core's ``Project``: the same parser as deployrisk.yml, so a
project created through the API behaves exactly like one in a file."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from deployrisk.project import Project, ProjectError, parse_project
from deployrisk.store import models as m

from deployrisk_api.workspace import PathError, inside

ROLES = ("test", "prod")
_PLACEHOLDER_DSN = "postgresql://placeholder"


def build(row: m.Project, environments: Iterable[m.Environment], workspace: Path, *,
          resolve: Callable[[str], str]) -> Project:  # fmt: skip
    """Raises ``ProjectError`` for invalid settings and whatever ``resolve`` raises."""
    data: dict[str, Any] = {k: v for k, v in row.settings.items() if k != "shadow_db"}
    data["project"] = row.name
    shadow = row.settings.get("shadow_db")
    if shadow:
        source = shadow.get("dump_source_ref")
        data["shadow_db"] = {
            "dsn": resolve(shadow["dsn_ref"]),
            "pg_dump": shadow.get("pg_dump", "pg_dump"),
            "dump_source": resolve(source) if source else None,
        }
    envs = [env for env in environments if env.name in ROLES]
    data["environments"] = {env.name: _environment(env, resolve) for env in envs}
    snapshots = [(e.baseline_db_ref or "").removeprefix("file:") for e in envs if _is_snapshot(e)]
    configs = [e.config_source_ref for e in envs]
    _confine(workspace, [data.get("repo"), *configs, *snapshots])
    return parse_project(data, workspace, dict(os.environ))


def _confine(workspace: Path, paths: Iterable[object]) -> None:
    """The repository, config files and baseline snapshots must be in the workspace."""
    for path in paths:
        if isinstance(path, str):
            try:
                inside(workspace, path)
            except PathError as exc:
                raise ProjectError(str(exc)) from None


def validate(row: m.Project, environments: Iterable[m.Environment], workspace: Path) -> None:
    """Parse with placeholder credentials: catches invalid settings when they're saved."""
    build(row, environments, workspace, resolve=lambda _ref: _PLACEHOLDER_DSN)


def _environment(env: m.Environment, resolve: Callable[[str], str]) -> dict[str, Any]:
    baseline = env.baseline_db_ref
    if baseline and _is_snapshot(env):
        baseline_value: str | None = baseline.removeprefix("file:")  # a snapshot file
    else:
        baseline_value = resolve(baseline) if baseline else None
    return {
        "git_ref": env.git_ref,
        "db": resolve(env.db_config_ref) if env.db_config_ref else None,
        "baseline_db": baseline_value,
        "config": env.config_source_ref,
    }


def _is_snapshot(env: m.Environment) -> bool:
    ref = env.baseline_db_ref or ""
    return ref.startswith("file:") and ref.endswith(".json")
