"""Test Impact on small hand-made inputs."""

import pytest

from deployrisk.connectors.coverage import Coverage
from deployrisk.connectors.shadow import AppliedStatement
from deployrisk.connectors.shadow import Status as Applied
from deployrisk.connectors.sql_patch import parse_patch_text
from deployrisk.engine.checks.inputs import CodeRelease, DbRelease, Release, TestEvidence
from deployrisk.engine.checks.test_impact import (
    OTHER,
    Module,
    Status,
    assess,
    check_test_impact,
    format_ranges,
    module_of,
    summarize,
)
from deployrisk.engine.findings import FindingCode, Severity
from deployrisk.engine.model import (
    Layer,
    ObjectKey,
    ObjectKind,
    ObjectVersion,
    Snapshot,
    SnapshotMeta,
)

K = ObjectKind


def snap(layer: Layer, objects: dict[ObjectKey, str]) -> Snapshot:
    return Snapshot(SnapshotMeta(layer, "t", "x"),
                    {k: ObjectVersion.of_text(v) for k, v in objects.items()})  # fmt: skip


def file(name: str) -> ObjectKey:
    return ObjectKey(K.FILE, "", name)


FILES = ["src/a.ts", "src/b.ts", "src/c.ts", "src/d.ts", "src/e.ts", "src/a.test.ts"]
CODE = CodeRelease(
    test=snap(Layer.CODE, {}),
    prod=snap(Layer.CODE, {file(p): "old" for p in FILES}),
    release=snap(Layer.CODE, {file(p): "new" for p in FILES}),
)
COVERAGE = Coverage({
    "/ci/src/a.ts": {1: 1, 2: 4, 3: 0},
    "/ci/src/b.ts": {1: 0, 2: 3, 5: 0},
    "/ci/src/c.ts": {1: 0, 2: 0},
    "/ci/src/e.ts": {10: 1},
})  # fmt: skip
CHANGED = {
    "src/a.ts": frozenset({1, 2}),  # all ran
    "src/b.ts": frozenset({1, 2, 4}),  # 1 didn't, 4 isn't executable
    "src/c.ts": frozenset({1, 2, 7}),  # none ran
    "src/d.ts": frozenset({3}),  # not in the report: never loaded
    "src/e.ts": frozenset({2}),  # only non-executable lines changed
    "src/a.test.ts": frozenset({1}),  # tests aren't assessed
    "src/f.ts": frozenset(),
}

CALC = ObjectKey(K.FUNCTION, "loyalty", "calc_points(integer)")
VIEW = ObjectKey(K.VIEW, "loyalty", "v")
PROC = ObjectKey(K.PROCEDURE, "public", "purge()")
TABLE = ObjectKey(K.TABLE, "loyalty", "t")
DROPPED = ObjectKey(K.FUNCTION, "loyalty", "old(integer)")
SQL = """CREATE OR REPLACE FUNCTION loyalty.calc_points(p integer) RETURNS int
    AS 'select 1' LANGUAGE sql;
CREATE VIEW loyalty.v AS SELECT 1;
CREATE PROCEDURE public.purge() LANGUAGE sql AS 'select 1';
"""  # fmt: skip
DB = DbRelease(
    test=snap(Layer.DB, {}),
    prod=snap(Layer.DB, {CALC: "1", TABLE: "t", DROPPED: "x"}),
    release=snap(Layer.DB, {CALC: "2", VIEW: "v", PROC: "p", TABLE: "t2"}),
    statements=[AppliedStatement(s, Applied.APPLIED)
                for s in parse_patch_text("02_calc.sql", SQL).statements()],
)  # fmt: skip


def release(code: bool = True, db: bool = True, tests: TestEvidence | None = None) -> Release:
    evidence = tests or TestEvidence(CHANGED, COVERAGE, {CALC: ("db/tests/calc.sql",)},
                                     ("db/tests/calc.sql",))  # fmt: skip
    return Release("r", db=DB if db else None, code=CODE if code else None, tests=evidence)


def test_code_assessment() -> None:
    got = {a.key.name: (a.status, a.uncovered, a.in_report) for a in assess(release(db=False))}
    assert got == {
        "src/a.ts": (Status.TESTED, (), True),
        "src/b.ts": (Status.PARTIAL, (1,), True),
        "src/c.ts": (Status.UNTESTED, (1, 2), True),
        "src/d.ts": (Status.UNTESTED, (), False),
    }


def test_db_assessment() -> None:
    got = {a.key: (a.status, a.tests) for a in assess(release(code=False))}
    assert got == {
        CALC: (Status.TESTED, ("db/tests/calc.sql",)),
        VIEW: (Status.UNTESTED, ()),
        PROC: (Status.UNTESTED, ()),
    }  # tables aren't testable objects; a dropped function has nothing left to test


def test_findings() -> None:
    findings = {f.subject.display(): f for f in check_test_impact(release())}
    assert set(findings) == {"src/b.ts", "src/c.ts", "src/d.ts", VIEW.display(), PROC.display()}
    assert all(f.code is FindingCode.UNTESTED_CHANGE for f in findings.values())
    partial, untested = findings["src/b.ts"], findings["src/c.ts"]
    assert partial.severity is Severity.LOW
    assert partial.message == "src/b.ts: 1 of 2 changed lines never ran in the tests (1)"
    assert (partial.location.path, partial.location.line) == ("src/b.ts", 1)  # type: ignore[union-attr]
    assert untested.severity is Severity.MEDIUM
    assert untested.evidence["uncovered_lines"] == "1-2"
    missing = findings["src/d.ts"]
    assert "isn't in the coverage report" in missing.message
    assert missing.evidence["in_coverage_report"] is False
    view = findings[VIEW.display()]
    assert view.message.endswith("no DB test references it")
    assert view.evidence["db_test_files"] == ["db/tests/calc.sql"]
    assert view.location is not None
    assert view.location.path == "02_calc.sql"


def test_nothing_without_evidence() -> None:
    bare = Release("r", db=DB, code=CODE)
    assert assess(bare) == []
    assert summarize(bare) is None
    no_sides = Release("r", db=DB, code=CODE, tests=TestEvidence())
    assert assess(no_sides) == []
    assert summarize(no_sides) is None
    # coverage without a code release, DB tests without a DB release: nothing to assess
    assert assess(release(code=False, db=False)) == []


def test_summary_by_module() -> None:
    modules = [Module("lib", paths=("src/a.ts", "src/b.ts/")), Module("db", schemas=("loyalty",))]
    summary = summarize(release(), modules)
    assert summary == {
        "modules": {
            OTHER: {"tested": 0, "partially tested": 0, "untested": 3},  # c.ts, d.ts, purge()
            "db": {"tested": 1, "partially tested": 0, "untested": 1},
            "lib": {"tested": 1, "partially tested": 1, "untested": 0},
        },
        "total": {"tested": 2, "partially tested": 1, "untested": 4},
        "tested_percent": 29,
        "code_assessed": True,
        "db_assessed": True,
    }


def test_summary_with_nothing_changed() -> None:
    empty = Release("r", code=CODE, tests=TestEvidence({}, COVERAGE, None))
    summary = summarize(empty)
    assert summary is not None
    assert summary["tested_percent"] is None
    assert summary["db_assessed"] is False


SOURCE = """import { query } from './db';

export interface Row {
  total: number;
}

export async function load() {
  return query(
    `SELECT total
       FROM t`,
  );
}
"""


@pytest.mark.parametrize(("changed", "hits", "status", "uncovered"), [
    ({4}, {1: 1, 8: 1}, None, ()),  # a type field: not executable
    ({10}, {1: 1, 8: 1}, Status.TESTED, ()),  # inside the template: its statement (8) ran
    ({9, 10}, {1: 1, 8: 0}, Status.UNTESTED, (9, 10)),
    ({10, 13}, {1: 1, 8: 0}, Status.UNTESTED, (10,)),  # 13 is past the end: unknown
])  # fmt: skip
def test_continuation_lines_take_their_statements_hits(
    changed: set[int], hits: dict[int, int], status: Status | None, uncovered: tuple[int, ...]
) -> None:
    evidence = TestEvidence({"src/a.ts": frozenset(changed)}, Coverage({"src/a.ts": hits}),
                            sources={"src/a.ts": SOURCE})  # fmt: skip
    got = [(a.status, a.uncovered) for a in assess(Release("r", code=CODE, tests=evidence))]
    assert got == ([] if status is None else [(status, uncovered)])


def test_without_the_source_only_recorded_lines_count() -> None:
    evidence = TestEvidence({"src/a.ts": frozenset({9, 10})}, Coverage({"src/a.ts": {8: 1}}))
    assert assess(Release("r", code=CODE, tests=evidence)) == []


@pytest.mark.parametrize(("key", "module"), [
    (file("src/lib/x.ts"), "lib"), (file("src/lib"), "lib"), (file("src/library.ts"), OTHER),
    (ObjectKey(K.VIEW, "reporting", "v"), "reports"), (ObjectKey(K.VIEW, "x", "v"), OTHER),
])  # fmt: skip
def test_module_of(key: ObjectKey, module: str) -> None:
    modules = [Module("lib", paths=("src/lib",)), Module("reports", schemas=("reporting",))]
    assert module_of(key, modules) == module


@pytest.mark.parametrize(("lines", "text"), [
    ([], ""), ([4], "4"), ([3, 1, 2], "1-3"), ([1, 2, 5, 7, 8, 9, 9], "1-2, 5, 7-9"),
])  # fmt: skip
def test_format_ranges(lines: list[int], text: str) -> None:
    assert format_ranges(lines) == text
