"""Typed helpers for reading our own JSON documents (snapshots, reports)."""

from __future__ import annotations

import json
from collections.abc import Mapping

type JsonValue = str | int | float | bool | list[JsonValue] | dict[str, JsonValue] | None


def get_str(data: Mapping[str, JsonValue], name: str) -> str:
    value = data.get(name)
    if not isinstance(value, str):
        raise ValueError(f"{name!r} must be a string")
    return value


def as_obj(value: JsonValue) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def get_obj(data: Mapping[str, JsonValue], name: str) -> dict[str, JsonValue]:
    value = data.get(name)
    if not isinstance(value, dict):
        raise ValueError(f"{name!r} must be an object")
    return value


def get_list(data: Mapping[str, JsonValue], name: str) -> list[JsonValue]:
    value = data.get(name)
    if not isinstance(value, list):
        raise ValueError(f"{name!r} must be a list")
    return value


def dumps(document: Mapping[str, JsonValue]) -> str:
    """Deterministic JSON text: sorted keys, 2-space indent, trailing newline.

    Equal documents give byte-identical files, so saved snapshots (e.g. a prod
    baseline) can be diffed and checked into version control.
    """
    return json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def loads(text: str) -> dict[str, JsonValue]:
    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object at the top level")
    return value
