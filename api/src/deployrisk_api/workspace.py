"""Paths in run requests are confined to the workspace."""

from __future__ import annotations

from pathlib import Path


class PathError(ValueError):
    pass


def inside(workspace: Path, value: str) -> Path:
    path = (workspace / value).resolve()
    if not path.is_relative_to(workspace):
        raise PathError(f"{value!r} is outside the workspace")
    return path
