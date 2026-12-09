"""Service settings, from the environment."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path


class SettingsError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Settings:
    store_dsn: str
    # Repos, SQL patches, coverage reports and config files are paths on the worker's
    # host, relative to this directory; run requests can't point outside it.
    workspace: Path

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        env = os.environ if env is None else env
        dsn = env.get("DEPLOYRISK_STORE_DSN")
        if not dsn:
            raise SettingsError("DEPLOYRISK_STORE_DSN is not set")
        workspace = Path(env.get("DEPLOYRISK_WORKSPACE") or Path.cwd()).resolve()
        if not workspace.is_dir():
            raise SettingsError(f"DEPLOYRISK_WORKSPACE {workspace} is not a directory")
        return cls(dsn, workspace)
