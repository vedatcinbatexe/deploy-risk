"""Test Impact: did any test exercise what the release changes? (ARCHITECTURE §4.4)

- Code: the lines the release adds or changes (compared with prod) against lcov line
  hits. A changed file none of whose changed executable lines ran is MEDIUM; one
  where only some ran is LOW. A changed source file missing from the report was
  never loaded by a test (MEDIUM). Test files themselves aren't assessed.
  Coverage tools record a multi-line statement on its first line only, so a
  changed line without a record takes the hits of the nearest recorded line above
  it in the same paragraph (no blank line between): a changed line inside a SQL
  template string counts as run when its statement ran. A changed line with none
  (a type, a comment) isn't executable.
- DB: functions, procedures and views the patch changes, against the objects the
  pgTAP test files reference. Unreferenced ones are MEDIUM.

Nothing is assessed for a side whose evidence wasn't provided. The summary counts
tested objects per module (deployrisk.yml ``modules``) for the report.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from deployrisk.connectors.coverage import is_test_file
from deployrisk.engine.checks.inputs import Release, TestEvidence
from deployrisk.engine.findings import Finding, FindingCode, Severity, SourceLocation
from deployrisk.engine.jsonutil import JsonValue
from deployrisk.engine.model import ObjectKey, ObjectKind

K = ObjectKind
DB_TESTABLE = frozenset({K.FUNCTION, K.PROCEDURE, K.VIEW, K.MATERIALIZED_VIEW})
OTHER = "(other)"


class Status(StrEnum):
    TESTED = "tested"
    PARTIAL = "partially tested"
    UNTESTED = "untested"


@dataclass(frozen=True, slots=True)
class Module:
    """A named part of the system: repo path prefixes and/or DB schemas."""

    name: str
    paths: tuple[str, ...] = ()
    schemas: tuple[str, ...] = ()

    def owns(self, key: ObjectKey) -> bool:
        if key.kind is K.FILE:
            return any(key.name == p.rstrip("/") or key.name.startswith(p.rstrip("/") + "/")
                       for p in self.paths)  # fmt: skip
        return key.namespace in self.schemas


def module_of(key: ObjectKey, modules: Sequence[Module]) -> str:
    return next((m.name for m in modules if m.owns(key)), OTHER)


@dataclass(frozen=True, slots=True)
class Assessment:
    key: ObjectKey
    status: Status
    executable: int = 0  # changed lines with coverage data (code)
    uncovered: tuple[int, ...] = ()
    in_report: bool = True
    tests: tuple[str, ...] = ()  # test files that reference it (DB)
    location: SourceLocation | None = None


def assess(release: Release) -> list[Assessment]:
    tests = release.tests
    if tests is None:
        return []
    return [*_code(release, tests), *_db(release, tests)]


def _code(release: Release, tests: TestEvidence) -> Iterator[Assessment]:
    if tests.coverage is None or release.code is None:
        return
    for path, lines in sorted(tests.changed_lines.items()):
        if is_test_file(path) or not lines:
            continue
        key = ObjectKey(K.FILE, "", path)
        hits = tests.coverage.lines_for(path)
        if hits is None:
            yield Assessment(key, Status.UNTESTED, in_report=False, location=SourceLocation(path))
            continue
        text = tests.sources.get(path, "").splitlines()
        anchors = {line: a for line in lines if (a := _anchor(line, hits, text)) is not None}
        executable = sorted(anchors)
        if not executable:
            continue  # only comments, types or blank lines changed
        uncovered = tuple(line for line in executable if hits[anchors[line]] == 0)
        if not uncovered:
            status = Status.TESTED
        elif len(uncovered) == len(executable):
            status = Status.UNTESTED
        else:
            status = Status.PARTIAL
        location = SourceLocation(path, uncovered[0] if uncovered else None)
        yield Assessment(key, status, len(executable), uncovered, location=location)


def _anchor(line: int, hits: Mapping[int, int], text: Sequence[str]) -> int | None:
    """The recorded line whose hits apply to ``line``: itself, or the statement it continues."""
    for candidate in range(line, 0, -1):
        if candidate in hits:
            return candidate
        if candidate > len(text) or not text[candidate - 1].strip():
            return None  # a blank line ends the statement (or the text isn't known)
    return None


def _db(release: Release, tests: TestEvidence) -> Iterator[Assessment]:
    db = release.db
    if tests.db_tests is None or db is None:
        return
    for key in sorted(db.release_set):
        if key.kind not in DB_TESTABLE or key not in db.release:
            continue
        files = tests.db_tests.get(key, ())
        yield Assessment(key, Status.TESTED if files else Status.UNTESTED, tests=files,
                         location=db.location(key))  # fmt: skip


def check_test_impact(release: Release) -> list[Finding]:
    return [f for a in assess(release) if (f := _finding(a, release)) is not None]


def _finding(a: Assessment, release: Release) -> Finding | None:
    if a.status is Status.TESTED:
        return None
    evidence: dict[str, JsonValue] = {}
    if a.key.kind is K.FILE:
        if not a.in_report:
            message = (f"{a.key.name} changed, but no test loaded it "
                       "(it isn't in the coverage report)")  # fmt: skip
            evidence["in_coverage_report"] = False
        else:
            ranges = format_ranges(a.uncovered)
            message = (f"{a.key.name}: {len(a.uncovered)} of {a.executable} changed lines "
                       f"never ran in the tests ({ranges})")  # fmt: skip
            evidence.update(uncovered_lines=ranges, changed_executable_lines=a.executable)
    else:
        message = f"{a.key.display()} is changed by the patch, but no DB test references it"
        files = release.tests.db_test_files if release.tests else ()
        evidence["db_test_files"] = list[JsonValue](files)
    severity = Severity.LOW if a.status is Status.PARTIAL else None
    return Finding.create(FindingCode.UNTESTED_CHANGE, a.key, message, severity=severity,
                          location=a.location, evidence=evidence)  # fmt: skip


def format_ranges(lines: Iterable[int]) -> str:
    """[3, 4, 5, 9] → "3-5, 9"."""
    out: list[str] = []
    ordered = sorted(set(lines))
    start = prev = ordered[0] if ordered else 0
    for line in ordered[1:]:
        if line != prev + 1:
            out.append(f"{start}-{prev}" if start != prev else str(start))
            start = line
        prev = line
    if ordered:
        out.append(f"{start}-{prev}" if start != prev else str(start))
    return ", ".join(out)


def summarize(release: Release, modules: Sequence[Module] = ()) -> dict[str, JsonValue] | None:
    """Tested objects per module, for the report; None when no test evidence was given."""
    assessments = assess(release)
    if release.tests is None or (release.tests.coverage is None and release.tests.db_tests is None):
        return None
    rows: dict[str, dict[str, int]] = {}
    for a in assessments:
        row = rows.setdefault(module_of(a.key, modules), {s.value: 0 for s in Status})
        row[a.status.value] += 1
    total = {s.value: sum(r[s.value] for r in rows.values()) for s in Status}
    changed = sum(total.values())
    return {
        "modules": {name: dict(row) for name, row in sorted(rows.items())},
        "total": dict(total),
        "tested_percent": round(100 * total[Status.TESTED] / changed) if changed else None,
        "code_assessed": release.tests.coverage is not None,
        "db_assessed": release.tests.db_tests is not None,
    }
