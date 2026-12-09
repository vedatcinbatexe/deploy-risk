"""Config files as a CONFIG-layer snapshot (ARCHITECTURE §3.3).

``.env``, JSON and YAML files are flattened to dotted keys. A value is never
stored: each one becomes a keyed digest (HMAC-SHA256) under a key that is
random per analysis run, so test and prod can be compared within the run but
a stored digest says nothing about the value.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Collection, Iterator
from datetime import UTC, date, datetime
from fnmatch import fnmatchcase
from pathlib import Path

import yaml

from deployrisk.engine.model import (
    Layer,
    ObjectKey,
    ObjectKind,
    ObjectVersion,
    Snapshot,
    SnapshotMeta,
    config_value_digest,
)


class ConfigError(ValueError):
    """A config file can't be parsed."""


def new_run_key() -> bytes:
    """A fresh secret for one analysis run's config digests. Never persist it."""
    return secrets.token_bytes(32)


def config_key(name: str) -> ObjectKey:
    return ObjectKey(ObjectKind.CONFIG, "", name)


def snapshot_config(
    path: Path | str,
    *,
    environment: str,
    run_key: bytes,
    env_specific: Collection[str] = (),
) -> Snapshot:
    """Read one config file. ``env_specific`` keys (globs allowed) are marked, not dropped."""
    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"{path}: {exc.strerror}") from exc
    values = parse_config(path.name, raw)
    objects: dict[ObjectKey, ObjectVersion] = {}
    for name, value in values.items():
        specific = any(fnmatchcase(name, pattern) for pattern in env_specific)
        metadata = {"env_specific": True} if specific else {}
        digest = config_value_digest(value, run_key)
        objects[config_key(name)] = ObjectVersion(digest, None, metadata)
    meta = SnapshotMeta(Layer.CONFIG, "config-file", environment, path.name, datetime.now(UTC))
    return Snapshot(meta, objects, ())


def parse_config(name: str, raw: bytes) -> dict[str, str]:
    """Flattened key → value (as text) for a .env, .json, .yaml or .yml file."""
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{name}: not UTF-8") from exc
    lower = name.lower()
    if lower.endswith(".json"):
        try:
            data: object = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"{name}: invalid JSON (line {exc.lineno})") from exc
        return dict(_flatten(data))
    if lower.endswith((".yaml", ".yml")):
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ConfigError(f"{name}: invalid YAML") from exc
        return dict(_flatten(data)) if data is not None else {}
    return parse_dotenv(text)


def parse_dotenv(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line or line.startswith("#"):
            continue
        line = line.removeprefix("export ").lstrip()
        key, sep, rest = line.partition("=")
        key = key.strip()
        if not sep or not key:
            continue
        rest = rest.strip()
        if rest[:1] in ("'", '"'):
            quote = rest[0]
            body = rest[1:]
            while quote not in body and i < len(lines):  # multi-line quoted value
                body += "\n" + lines[i]
                i += 1
            value = body.split(quote, 1)[0]
            if quote == '"':
                value = value.replace("\\n", "\n").replace('\\"', '"')
        else:
            value = rest.split(" #", 1)[0].strip()
        values[key] = value
    return values


def _flatten(data: object, prefix: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(data, dict):
        for key, value in data.items():
            yield from _flatten(value, f"{prefix}.{key}" if prefix else str(key))
    elif isinstance(data, list):
        for index, value in enumerate(data):
            yield from _flatten(value, f"{prefix}.{index}" if prefix else str(index))
    elif prefix:
        yield prefix, _scalar(data)


def _scalar(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, datetime | date):
        return value.isoformat()
    return str(value)
