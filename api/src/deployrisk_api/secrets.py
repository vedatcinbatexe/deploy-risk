"""Credential references: ``env:NAME`` or ``file:/path``. The app store keeps only the
reference; the worker resolves it when a run needs it, and never logs the value."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Final

REF_PATTERN: Final = r"^(env:[A-Za-z_][A-Za-z0-9_]*|file:/\S+)$"
_REF = re.compile(REF_PATTERN)


class SecretError(ValueError):
    """A reference can't be resolved; the message names the reference, not a value."""


def resolve(ref: str, env: Mapping[str, str] | None = None) -> str:
    if not _REF.match(ref):
        raise SecretError(f"{ref!r} is not a credential reference (env:NAME or file:/path)")
    kind, _, target = ref.partition(":")
    if kind == "env":
        value = (os.environ if env is None else env).get(target)
        if not value:
            raise SecretError(f"{ref}: the variable is not set")
        return value
    try:
        value = Path(target).read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise SecretError(f"{ref}: cannot read the file ({exc.strerror})") from exc
    if not value:
        raise SecretError(f"{ref}: the file is empty")
    return value
