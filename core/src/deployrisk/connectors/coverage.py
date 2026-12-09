"""Test evidence: line coverage (lcov) for code and pgTAP test files for the database.

lcov is what Vitest, Jest, c8 and istanbul write (``coverage/lcov.info``). Only
``SF`` (source file) and ``DA`` (line, hits) records are needed; branch and
function records are ignored. Paths may be absolute (the CI workspace) or
relative; ``Coverage.lines_for`` matches them to repository paths by suffix.

pgTAP tests are SQL. Which DB objects they exercise is read statically, with
the same reference extraction used for function bodies: no test database has to
run, and a test that calls ``loyalty.calc_points(…)`` covers that function.
"""

from __future__ import annotations

import difflib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Final

from deployrisk.connectors.postgres_catalog import NameIndex, extract_body_references
from deployrisk.engine.model import ObjectKey

MAX_LCOV_BYTES: Final = 200 * 1024 * 1024
TEST_FILE_MARKERS: Final = (".test.", ".spec.", "/__tests__/", "/__mocks__/")


class CoverageError(ValueError):
    """A coverage report or test file couldn't be read."""


@dataclass(frozen=True, slots=True)
class Coverage:
    """Line hits per source file, as reported (paths not yet matched to the repo)."""

    files: Mapping[str, Mapping[int, int]] = field(default_factory=dict)

    def lines_for(self, repo_path: str) -> Mapping[int, int] | None:
        """Hits for a repository path; None if the report doesn't instrument the file."""
        if repo_path in self.files:
            return self.files[repo_path]
        # Absolute CI paths end with the repo path; paths relative to the app
        # (code.root is a subdirectory) are a suffix of it.
        matches = [
            p for p in self.files
            if (n := p.replace("\\", "/").removeprefix("./")).endswith("/" + repo_path)
            or repo_path.endswith("/" + n) or n == repo_path
        ]  # fmt: skip
        if not matches:
            return None
        return self.files[min(matches, key=lambda p: abs(len(p) - len(repo_path)))]

    def merged(self, other: Coverage) -> Coverage:
        """Two reports of the same code (e.g. unit + e2e): a line is hit if either hit it."""
        files: dict[str, dict[int, int]] = {p: dict(lines) for p, lines in self.files.items()}
        for path, lines in other.files.items():
            target = files.setdefault(path, {})
            for line, hits in lines.items():
                target[line] = target.get(line, 0) + hits
        return Coverage(files)


def parse_lcov(text: str) -> Coverage:
    files: dict[str, dict[int, int]] = {}
    current: dict[int, int] | None = None
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if line.startswith("SF:"):
            current = files.setdefault(line[3:].strip(), {})
        elif line.startswith("DA:"):
            if current is None:
                raise CoverageError(f"lcov line {number}: DA before SF")
            fields = line[3:].split(",")
            try:
                line_no, hits = int(fields[0]), int(float(fields[1]))
            except (IndexError, ValueError):
                raise CoverageError(f"lcov line {number}: bad DA record {line!r}") from None
            current[line_no] = current.get(line_no, 0) + hits
        elif line == "end_of_record":
            current = None
    return Coverage({path: dict(lines) for path, lines in files.items()})


def read_lcov(paths: Iterable[Path]) -> Coverage:
    coverage = Coverage()
    for path in paths:
        try:
            if path.stat().st_size > MAX_LCOV_BYTES:
                raise CoverageError(f"{path.name} is larger than {MAX_LCOV_BYTES // 2**20} MiB")
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise CoverageError(f"cannot read {path}: {exc.strerror}") from exc
        coverage = coverage.merged(parse_lcov(text))
    return coverage


def is_test_file(path: str) -> bool:
    return any(marker in "/" + path for marker in TEST_FILE_MARKERS)


def changed_lines(old: str | None, new: str) -> frozenset[int]:
    """1-based lines of ``new`` that are added or modified compared with ``old``."""
    new_lines = new.splitlines()
    if old is None:
        return frozenset(range(1, len(new_lines) + 1))
    matcher = difflib.SequenceMatcher(None, old.splitlines(), new_lines, autojunk=False)
    changed: set[int] = set()
    for tag, _i1, _i2, j1, j2 in matcher.get_opcodes():
        if tag in ("replace", "insert"):
            changed.update(range(j1 + 1, j2 + 1))
    return frozenset(changed)


# --- pgTAP --------------------------------------------------------------------------------
def db_test_references(
    tests: Mapping[str, str], objects: Iterable[ObjectKey]
) -> dict[ObjectKey, tuple[str, ...]]:
    """DB object → the test files that reference it. ``tests``: file name → SQL."""
    index = NameIndex.build(objects)
    tested: dict[ObjectKey, set[str]] = {}
    for name, sql in tests.items():
        refs = extract_body_references(sql, own_schema="public", index=index)
        for ref in refs.resolved:
            tested.setdefault(ref.target, set()).add(name)
    return {key: tuple(sorted(files)) for key, files in tested.items()}


def read_db_tests(paths: Iterable[Path], root: Path) -> dict[str, str]:
    """SQL test files by their path relative to ``root`` (as shown in the report)."""
    tests: dict[str, str] = {}
    for path in sorted(set(paths)):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise CoverageError(f"cannot read the DB test {path.name}: {exc}") from exc
        try:
            name = PurePosixPath(path.resolve().relative_to(root.resolve())).as_posix()
        except ValueError:
            name = path.name
        tests[name] = text
    return tests
