"""Read a database patch: a folder, a ``.zip`` or a single ``.sql`` file.

Order of execution:
- if the patch has a ``manifest.txt`` at its root, the files it lists, in that
  order (one path per line; blank lines and ``#`` comments ignored);
- otherwise every ``*.sql`` file, in lexical order of its path relative to the
  root (``01_x.sql`` before ``02_y.sql``; sub-folders sort as part of the path).

Each file is split into classified statements with line numbers
(:mod:`deployrisk.sql.statements`). Nothing is executed here.
"""

from __future__ import annotations

import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Final

from deployrisk.sql.statements import Statement, split_statements

MANIFEST: Final = "manifest.txt"
MAX_FILE_BYTES: Final = 20 * 1024 * 1024  # a single SQL script larger than this is refused
_IGNORED_PARTS: Final = frozenset({"__MACOSX", ".git"})


class PatchError(ValueError):
    """The patch can't be read (missing file, bad encoding, bad manifest …)."""


@dataclass(frozen=True, slots=True)
class PatchFile:
    path: str  # relative POSIX path inside the patch, e.g. "02_calc_points.sql"
    text: str
    statements: tuple[Statement, ...]


@dataclass(frozen=True, slots=True)
class PatchStatement:
    """A statement together with the file it came from."""

    file: str
    index: int  # 0-based position of the statement in the whole patch
    statement: Statement

    @property
    def location(self) -> str:
        return f"{self.file}:{self.statement.line}"


@dataclass(frozen=True, slots=True)
class Patch:
    source: str  # what was read: a folder, zip or file path
    files: tuple[PatchFile, ...]
    unlisted: tuple[str, ...] = ()  # .sql files present but not in manifest.txt

    def statements(self) -> Iterator[PatchStatement]:
        index = 0
        for file in self.files:
            for statement in file.statements:
                yield PatchStatement(file.path, index, statement)
                index += 1


def read_patch(path: Path | str) -> Patch:
    path = Path(path)
    sources: _DirSource | _ZipSource
    if path.is_dir():
        sources = _DirSource(path)
    elif path.is_file() and zipfile.is_zipfile(path):
        sources = _ZipSource(path)
    elif path.is_file():
        name = path.name
        return Patch(str(path), (_parse(name, path.read_bytes()),))
    else:
        raise PatchError(f"patch not found: {path}")
    return _read(str(path), sources)


def parse_patch_text(name: str, sql: str) -> Patch:
    """A one-file patch from text (tests, stdin)."""
    return Patch(name, (PatchFile(name, sql, tuple(split_statements(sql))),))


# ---------------------------------------------------------------------------------------
class _DirSource:
    def __init__(self, root: Path) -> None:
        self.root = root

    def names(self) -> list[str]:
        return [
            p.relative_to(self.root).as_posix()
            for p in self.root.rglob("*")
            if p.is_file() and not _ignored(p.relative_to(self.root).parts)
        ]

    def read(self, name: str) -> bytes:
        target = (self.root / name).resolve()
        if not target.is_relative_to(self.root.resolve()) or not target.is_file():
            raise PatchError(f"{name}: not a file inside the patch")
        if target.stat().st_size > MAX_FILE_BYTES:
            raise PatchError(f"{name}: larger than {MAX_FILE_BYTES} bytes")
        return target.read_bytes()


class _ZipSource:
    def __init__(self, path: Path) -> None:
        self.path = path
        with zipfile.ZipFile(path) as zf:
            self._infos = {
                info.filename: info
                for info in zf.infolist()
                if not info.is_dir() and not _ignored(PurePosixPath(info.filename).parts)
            }
        # A zip that wraps everything in one top folder ("release-142/01.sql") is read
        # as if that folder were the root.
        tops = {PurePosixPath(n).parts[0] for n in self._infos}
        nested = all(len(PurePosixPath(n).parts) > 1 for n in self._infos)
        self._prefix = f"{next(iter(tops))}/" if len(tops) == 1 and nested else ""

    def names(self) -> list[str]:
        return [n.removeprefix(self._prefix) for n in self._infos]

    def read(self, name: str) -> bytes:
        info = self._infos.get(self._prefix + name)
        if info is None:
            raise PatchError(f"{name}: not a file inside the patch")
        if info.file_size > MAX_FILE_BYTES:
            raise PatchError(f"{name}: larger than {MAX_FILE_BYTES} bytes")
        with zipfile.ZipFile(self.path) as zf:
            return zf.read(info)


def _ignored(parts: tuple[str, ...]) -> bool:
    return bool(_IGNORED_PARTS & set(parts)) or parts[-1] == ".DS_Store"


def _read(source: str, files: _DirSource | _ZipSource) -> Patch:
    names = files.names()
    sql_names = sorted(n for n in names if n.lower().endswith(".sql"))
    if MANIFEST in names:
        order = _manifest(files.read(MANIFEST))
        unlisted = tuple(n for n in sql_names if n not in set(order))
    else:
        order, unlisted = sql_names, ()
    if not order:
        raise PatchError(f"{source}: no .sql files")
    return Patch(source, tuple(_parse(n, files.read(n)) for n in order), unlisted)


def _manifest(raw: bytes) -> list[str]:
    order: list[str] = []
    for line in _decode(MANIFEST, raw).splitlines():
        entry = line.split("#", 1)[0].strip()
        if not entry:
            continue
        clean = PurePosixPath(entry)
        if clean.is_absolute() or ".." in clean.parts:
            raise PatchError(f"{MANIFEST}: {entry!r} must be a relative path inside the patch")
        if clean.as_posix() in order:
            raise PatchError(f"{MANIFEST}: {entry!r} is listed twice")
        order.append(clean.as_posix())
    return order


def _decode(name: str, raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PatchError(f"{name}: not UTF-8 (byte {exc.start})") from exc


def _parse(name: str, raw: bytes) -> PatchFile:
    text = _decode(name, raw).replace("\r\n", "\n")
    return PatchFile(name, text, tuple(split_statements(text)))
