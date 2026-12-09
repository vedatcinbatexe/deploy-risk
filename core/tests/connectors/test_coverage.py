"""lcov parsing, path matching, changed lines and static pgTAP references."""

from pathlib import Path

import pytest

from deployrisk.connectors.coverage import (
    Coverage,
    CoverageError,
    changed_lines,
    db_test_references,
    is_test_file,
    parse_lcov,
    read_db_tests,
    read_lcov,
)
from deployrisk.engine.model import ObjectKey, ObjectKind

K = ObjectKind

LCOV = """TN:
SF:/home/runner/work/app/app/src/lib/points.ts
FN:9,previewPoints
DA:1,1
DA:9,3
DA:10,0
BRDA:10,0,0,1
end_of_record
SF:src/lib/tier.ts
DA:3,2
DA:3,1
end_of_record
"""


def test_parse_lcov_keeps_line_hits_only() -> None:
    cov = parse_lcov(LCOV)
    assert cov.files["src/lib/tier.ts"] == {3: 3}  # repeated DA lines add up
    assert cov.files["/home/runner/work/app/app/src/lib/points.ts"] == {1: 1, 9: 3, 10: 0}


@pytest.mark.parametrize(("text", "error"), [
    ("DA:1,1\n", "DA before SF"),
    ("SF:a.ts\nDA:x,1\n", "bad DA record"),
    ("SF:a.ts\nDA:1\n", "bad DA record"),
])  # fmt: skip
def test_parse_lcov_errors(text: str, error: str) -> None:
    with pytest.raises(CoverageError, match=error):
        parse_lcov(text)


def test_float_hits_from_some_tools() -> None:
    assert parse_lcov("SF:a.ts\nDA:1,2.0\nend_of_record\n").files["a.ts"] == {1: 2}


@pytest.mark.parametrize(("report_path", "repo_path"), [
    ("src/lib/a.ts", "src/lib/a.ts"),  # same
    ("/ci/work/repo/src/lib/a.ts", "src/lib/a.ts"),  # absolute CI path
    ("src/lib/a.ts", "app/src/lib/a.ts"),  # relative to the app (code.root: app)
    ("./src/lib/a.ts", "src/lib/a.ts"),
    ("C:\\work\\repo\\src\\lib\\a.ts", "src/lib/a.ts"),  # a Windows runner
])  # fmt: skip
def test_lines_for_matches_report_paths_to_repo_paths(report_path: str, repo_path: str) -> None:
    assert Coverage({report_path: {1: 1}}).lines_for(repo_path) == {1: 1}


def test_lines_for_prefers_the_closest_path_and_misses() -> None:
    cov = Coverage({"/w/src/a.ts": {1: 1}, "/w/pkg/other/src/a.ts": {1: 0}, "lib/x.ts": {}})
    assert cov.lines_for("src/a.ts") == {1: 1}
    assert cov.lines_for("src/b.ts") is None
    assert cov.lines_for("ib/x.ts") is None  # a suffix must start at a path segment


def test_merged_reports_add_hits() -> None:
    merged = Coverage({"a.ts": {1: 0, 2: 1}}).merged(Coverage({"a.ts": {1: 2}, "b.ts": {5: 0}}))
    assert merged.files == {"a.ts": {1: 2, 2: 1}, "b.ts": {5: 0}}


def test_read_lcov_merges_files(tmp_path: Path) -> None:
    unit, e2e = tmp_path / "unit.info", tmp_path / "e2e.info"
    unit.write_text("SF:a.ts\nDA:1,0\nend_of_record\n")
    e2e.write_text("SF:a.ts\nDA:1,4\nend_of_record\n")
    assert read_lcov([unit, e2e]).files == {"a.ts": {1: 4}}
    with pytest.raises(CoverageError, match="cannot read"):
        read_lcov([tmp_path / "missing.info"])


def test_read_lcov_size_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    big = tmp_path / "lcov.info"
    big.write_text("SF:a.ts\n" * 10)
    monkeypatch.setattr("deployrisk.connectors.coverage.MAX_LCOV_BYTES", 10)
    with pytest.raises(CoverageError, match="larger than"):
        read_lcov([big])


@pytest.mark.parametrize(("path", "expected"), [
    ("src/lib/points.test.ts", True), ("src/lib/points.spec.tsx", True),
    ("src/__tests__/points.ts", True), ("__tests__/a.ts", True),
    ("src/__mocks__/pg.ts", True), ("src/lib/points.ts", False), ("src/lib/testing.ts", False),
])  # fmt: skip
def test_is_test_file(path: str, expected: bool) -> None:
    assert is_test_file(path) is expected


def test_changed_lines() -> None:
    old = "a\nb\nc\nd\n"
    assert changed_lines(None, "x\ny\n") == {1, 2}  # a new file: every line
    assert changed_lines(old, "a\nB\nc\nd\n") == {2}  # replaced
    assert changed_lines(old, "a\nb\nnew\nc\nd\n") == {3}  # inserted
    assert changed_lines(old, "a\nd\n") == set()  # deleted lines leave nothing to cover
    assert changed_lines(old, old) == set()


CALC = ObjectKey(K.FUNCTION, "loyalty", "calc_points(bigint,numeric,text)")
VIEW = ObjectKey(K.VIEW, "loyalty", "v_active_campaigns")
OTHER = ObjectKey(K.FUNCTION, "loyalty", "untested(integer)")


def test_db_test_references() -> None:
    tests = {
        "db/tests/calc.sql": "SELECT is(loyalty.calc_points(1, 0, 'x'), 0);\n"
                             "SELECT has_function('loyalty', 'calc_points');",
        "db/tests/view.sql": "SELECT ok((SELECT count(*) FROM loyalty.v_active_campaigns) >= 0);"
                             "SELECT loyalty.calc_points(1, 1, 'y');",
        "db/tests/none.sql": "SELECT plan(0); SELECT loyalty.gone(1);",
    }  # fmt: skip
    refs = db_test_references(tests, [CALC, VIEW, OTHER])
    assert refs == {CALC: ("db/tests/calc.sql", "db/tests/view.sql"), VIEW: ("db/tests/view.sql",)}


def test_read_db_tests(tmp_path: Path) -> None:
    (tmp_path / "db" / "tests").mkdir(parents=True)
    inside = tmp_path / "db" / "tests" / "a.sql"
    inside.write_text("SELECT 1;")
    outside = tmp_path.parent / f"{tmp_path.name}-outside.sql"
    outside.write_text("SELECT 2;")
    try:
        assert read_db_tests([inside, outside, inside], tmp_path) == {
            "db/tests/a.sql": "SELECT 1;", outside.name: "SELECT 2;"
        }  # fmt: skip
    finally:
        outside.unlink()
    with pytest.raises(CoverageError, match="cannot read the DB test"):
        read_db_tests([tmp_path / "nope.sql"], tmp_path)
