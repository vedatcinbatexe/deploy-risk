"""npm dependencies: package.json plus package-lock.json (ARCHITECTURE §5).

Each direct dependency becomes a PACKAGE object (``npm:date-fns``). Its version
is the exact version the lockfile resolved, or the range in package.json when
there is no lockfile. pnpm and yarn lockfiles come later.
"""

from __future__ import annotations

import json
from typing import Final

from deployrisk.engine.jsonutil import JsonValue
from deployrisk.engine.model import ObjectKey, ObjectKind, ObjectVersion, content_hash

SECTIONS: Final = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")


class NpmError(ValueError):
    """package.json or the lockfile can't be read."""


def npm_key(name: str) -> ObjectKey:
    return ObjectKey(ObjectKind.PACKAGE, "npm", name)


def read_npm(package_json: bytes, lockfile: bytes | None = None) -> dict[ObjectKey, ObjectVersion]:
    manifest = _load("package.json", package_json)
    resolved = _lock_versions(_load("package-lock.json", lockfile)) if lockfile else {}
    packages: dict[ObjectKey, ObjectVersion] = {}
    for section in SECTIONS:
        deps = manifest.get(section)
        if not isinstance(deps, dict):
            continue
        for name, spec in sorted(deps.items()):
            key = npm_key(name)
            if key in packages:  # first section wins: dependencies before devDependencies
                continue
            version = resolved.get(name)
            metadata: dict[str, JsonValue] = {"spec": str(spec), "section": section}
            if version is not None:
                metadata["resolved"] = version
            text = version if version is not None else str(spec)
            packages[key] = ObjectVersion(content_hash(text), text, metadata)
    return packages


def _load(name: str, raw: bytes) -> dict[str, object]:
    try:
        data = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise NpmError(f"{name}: not valid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise NpmError(f"{name}: expected an object")
    return data


def _lock_versions(lock: dict[str, object]) -> dict[str, str]:
    """name → resolved version of the top-level install, for lockfile v1, v2 and v3."""
    versions: dict[str, str] = {}
    packages = lock.get("packages")
    if isinstance(packages, dict):  # v2 / v3
        for path, info in packages.items():
            if not path.startswith("node_modules/") or not isinstance(info, dict):
                continue
            name = path.removeprefix("node_modules/")
            if "/node_modules/" in name:  # nested, not the top-level install
                continue
            if isinstance(info.get("version"), str):
                versions[name] = info["version"]
        return versions
    dependencies = lock.get("dependencies")  # v1
    if isinstance(dependencies, dict):
        for name, info in dependencies.items():
            if isinstance(info, dict) and isinstance(info.get("version"), str):
                versions[name] = info["version"]
    return versions
