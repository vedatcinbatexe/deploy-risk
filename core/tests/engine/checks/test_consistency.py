"""Consistency rules on small hand-made inputs."""

from collections.abc import Mapping

import pytest

from deployrisk.connectors.code import CodeDbLinks, UnresolvedDbRef
from deployrisk.connectors.shadow import AppliedStatement, StatementError, Status
from deployrisk.connectors.sql_patch import parse_patch_text
from deployrisk.engine.checks.consistency import check_consistency, failure_code
from deployrisk.engine.checks.inputs import CodeRelease, ConfigRelease, DbRelease, Release
from deployrisk.engine.findings import Finding, FindingCode, Severity
from deployrisk.engine.model import (
    Edge,
    EdgeKind,
    Layer,
    ObjectKey,
    ObjectKind,
    ObjectVersion,
    Snapshot,
    SnapshotMeta,
)

K = ObjectKind
C = FindingCode
TABLE = ObjectKey(K.TABLE, "s", "t")

type Objects = Mapping[ObjectKey, str | ObjectVersion]


def snap(layer: Layer, objects: Objects, edges: tuple[Edge, ...] = ()) -> Snapshot:
    versions = {
        k: v if isinstance(v, ObjectVersion) else ObjectVersion.of_text(v)
        for k, v in objects.items()
    }
    return Snapshot(SnapshotMeta(layer, "t", "x"), versions, edges)


def col(name: str) -> ObjectKey:
    return ObjectKey.child(K.COLUMN, TABLE, name)


def applied(sql: str, error: tuple[str, str] | None = None) -> list[AppliedStatement]:
    out = []
    for item in parse_patch_text("p.sql", sql).statements():
        if error:
            err = StatementError(error[0], error[1], item.statement.line, "d", "h")
            out.append(AppliedStatement(item, Status.FAILED, err))
        else:
            out.append(AppliedStatement(item, Status.APPLIED))
    return out


def run(**db: object) -> list[Finding]:
    return check_consistency(Release("r", db=DbRelease(**db)))  # type: ignore[arg-type]


def found(findings: list[Finding]) -> set[tuple[FindingCode, str]]:
    return {(f.code, f.subject.display()) for f in findings}


@pytest.mark.parametrize(
    ("state", "code"),
    [
        ("42601", C.SYNTAX_ERROR),
        ("42P01", C.UNRESOLVED_DEPENDENCY),
        ("42883", C.UNRESOLVED_DEPENDENCY),
        ("23505", C.STATEMENT_FAILED),
    ],
)  # fmt: skip
def test_failure_codes(state: str, code: FindingCode) -> None:
    assert failure_code(state) is code


def test_failed_statements_with_and_without_a_known_target() -> None:
    p = snap(Layer.DB, {TABLE: "table"})
    stmts = applied("ALTER TABLE s.t ADD COLUMN x int;\nDO $$ BEGIN END $$;", ("23505", "dup"))
    findings = run(test=p, prod=p, release=p, statements=stmts)
    assert found(findings) == {(C.STATEMENT_FAILED, "s.t"), (C.STATEMENT_FAILED, "p.sql")}
    first = next(f for f in findings if f.subject == TABLE)
    assert first.layer is Layer.DB
    assert (first.evidence["detail"], first.evidence["hint"]) == ("d", "h")
    assert str(first.location) == "p.sql:1"


def test_unresolved_body_references_unless_folded() -> None:
    fn = ObjectKey(K.FUNCTION, "s", "f()")
    gone = ObjectKey(K.FUNCTION, "s", "helper(integer)")
    r = snap(Layer.DB, {fn: ObjectVersion("h", "x", {"unresolved": ["s.helper()", "s.ghost"]})})
    db = DbRelease(snap(Layer.DB, {}), snap(Layer.DB, {}), r)
    assert found(check_consistency(Release("r", db=db))) == {
        (C.UNRESOLVED_DEPENDENCY, "s.f()"),
    }
    assert len(check_consistency(Release("r", db=db))) == 2
    missing = Finding.create(C.PATCH_OBJECT_MISSING, gone, "x")
    left = check_consistency(Release("r", db=db), reported=[missing])
    assert [f.evidence["reference"] for f in left] == ["s.ghost"]


def test_destructive_catalog_changes() -> None:
    view = ObjectKey(K.VIEW, "s", "v")
    old_table = ObjectKey(K.TABLE, "s", "old")
    prod = snap(Layer.DB, {
        TABLE: "table", view: "select 1", old_table: "table",
        ObjectKey.child(K.COLUMN, old_table, "a"): "integer",
        col("dropped"): "text",
        col("small"): "bigint", col("wide"): "integer", col("name"): "character varying(50)",
        col("amount"): "numeric(10,2)", col("free"): "numeric", col("kind"): "text",
        col("req"): "integer", col("req_ok"): "integer",
    })  # fmt: skip
    release = snap(Layer.DB, {
        TABLE: "table",
        col("small"): "integer", col("wide"): "bigint", col("name"): "character varying(20)",
        col("amount"): "numeric(10,1)", col("free"): "numeric(5,2)", col("kind"): "text not null",
        col("req"): "integer not null", col("req_ok"): "integer not null default 0",
        col("new_req"): "integer not null",
        col("new_gen"): "integer not null generated always as (1) stored",
    })  # fmt: skip
    findings = run(test=release, prod=prod, release=release)
    assert {(f.subject.display(), f.evidence["reason"]) for f in findings} == {
        ("s.v", "view dropped"),
        ("s.old", "table dropped"),  # its column isn't reported separately
        ("s.t.dropped", "column dropped"),
        ("s.t.small", "column type narrowed"),
        ("s.t.name", "column type narrowed"),
        ("s.t.amount", "column type narrowed"),
        ("s.t.free", "column type narrowed"),
        ("s.t.kind", "NOT NULL without a default on an existing table"),
        ("s.t.req", "NOT NULL without a default on an existing table"),
        ("s.t.new_req", "NOT NULL without a default on an existing table"),
    }
    assert {f.code for f in findings} == {C.DESTRUCTIVE_CHANGE}


@pytest.mark.parametrize(
    ("before", "after", "narrowed"),
    [
        ("integer", "text", False),
        ("integer", "numeric(12,0)", False),
        ("character varying", "character varying(10)", True),
        ("character varying(10)", "character varying", False),
        ("numeric", "numeric", False),
        ("date", "timestamp with time zone", True),  # unrelated types: may fail
        ('integer collate "C"', "integer", False),
    ],
)
def test_type_narrowing(before: str, after: str, narrowed: bool) -> None:
    prod = snap(Layer.DB, {TABLE: "table", col("c"): before})
    release = snap(Layer.DB, {TABLE: "table", col("c"): after})
    assert bool(run(test=release, prod=prod, release=release)) is narrowed


def test_data_statements() -> None:
    p = snap(Layer.DB, {TABLE: "table", ObjectKey(K.TABLE, "s", "u"): "table"})
    stmts = applied(
        "UPDATE s.t SET a = 1 WHERE id = 1;\nDELETE FROM s.t;\nTRUNCATE s.u;\n"
        "INSERT INTO s.t VALUES (1);\nINSERT INTO s.nowhere VALUES (1);"
    )
    findings = run(test=p, prod=p, release=p, statements=stmts)
    assert {(f.code, f.subject.display(), f.evidence["reason"]) for f in findings} == {
        (C.DATA_CHANGE, "s.t", "UPDATE statement"),
        (C.DESTRUCTIVE_CHANGE, "s.t", "DELETE without WHERE"),
        (C.DESTRUCTIVE_CHANGE, "s.u", "TRUNCATE"),
        (C.DATA_CHANGE, "s.t", "INSERT statement"),
        (C.DATA_CHANGE, "p.sql", "INSERT statement"),
    }


def test_signature_changes() -> None:
    old = ObjectKey(K.FUNCTION, "s", "f(integer)")
    new = ObjectKey(K.FUNCTION, "s", "f(integer,integer)")
    dropped = ObjectKey(K.FUNCTION, "s", "g()")
    caller = ObjectKey(K.FUNCTION, "s", "caller()")
    gone_caller = ObjectKey(K.FUNCTION, "s", "gone_caller()")
    prod = snap(Layer.DB, {old: "1", dropped: "1", caller: "c", gone_caller: "x",
                           ObjectKey(K.FUNCTION, "s", "lonely()"): "1"},
                (Edge(caller, old, EdgeKind.CALLS),
                 Edge(gone_caller, dropped, EdgeKind.CALLS)))  # fmt: skip
    release = snap(Layer.DB, {new: "2", caller: "c"})
    code_file = ObjectKey(K.FILE, "", "a.ts")
    links = CodeDbLinks(frozenset({Edge(code_file, dropped, EdgeKind.CALLS)}), ())
    findings = check_consistency(Release(
        "r", db=DbRelease(release, prod, release), release_links=links,
    ))  # fmt: skip
    signature = {f.subject.display(): f for f in findings if f.code is C.SIGNATURE_CHANGE}
    assert set(signature) == {"s.f(integer)", "s.g()"}
    assert "now takes (integer,integer)" in signature["s.f(integer)"].message
    assert signature["s.g()"].evidence["callers"] == ["a.ts"]  # gone_caller was dropped too


# --- cross-layer and code ----------------------------------------------------------------
def file(name: str) -> ObjectKey:
    return ObjectKey(K.FILE, "", name)


def test_code_db_mismatch_with_a_hint() -> None:
    elsewhere = ObjectKey(K.FUNCTION, "public", "points_expiring(timestamp with time zone)")
    view = ObjectKey(K.VIEW, "public", "v")
    empty = snap(Layer.DB, {})
    db = DbRelease(empty, empty, snap(Layer.DB, {elsewhere: "x", view: "v"}))
    links = CodeDbLinks(frozenset(), (
        UnresolvedDbRef("route.ts", "loyalty.points_expiring", 9, True),
        UnresolvedDbRef("x.ts", "loyalty.nothing", 0, False),
    ))  # fmt: skip
    findings = check_consistency(Release("r", db=db, release_links=links))
    by_file = {f.subject.name: f for f in findings}
    assert "(found as public.points_expiring)" in by_file["route.ts"].message
    assert str(by_file["route.ts"].location) == "route.ts:9"
    assert "reads loyalty.nothing" in by_file["x.ts"].message
    assert str(by_file["x.ts"].location) == "x.ts"
    no_db = check_consistency(Release("r", release_links=links))
    assert all("found as" not in f.message for f in no_db)


def reading(*reads: dict[str, object]) -> ObjectVersion:
    return ObjectVersion("h2", None, {"config_reads": list(reads)})  # type: ignore[dict-item]


def test_config_missing() -> None:
    prod = snap(Layer.CODE, {file("a.ts"): "1", file("old.ts"): "1"})
    release = snap(Layer.CODE, {
        file("a.ts"): reading(
            {"key": "GRACE", "line": 7, "fallback": False},
            {"key": "GRACE", "line": 9, "fallback": False},  # same file and key: once
            {"key": "SOFT", "line": 8, "fallback": True},
            {"key": "DAYS", "line": 5, "fallback": False},
            "junk",
        ),
        file("old.ts"): ObjectVersion.of_text("1"),  # unchanged: not in the release set
    })  # fmt: skip
    config = ConfigRelease(
        test=snap(Layer.CONFIG, {ObjectKey(K.CONFIG, "", "SOFT"): "1"}),
        prod=snap(Layer.CONFIG, {ObjectKey(K.CONFIG, "", "DAYS"): "1"}),
    )
    findings = check_consistency(Release("r", code=CodeRelease(prod, prod, release), config=config))
    by_key = {f.subject.name: f for f in findings if f.code is C.CONFIG_MISSING}
    assert set(by_key) == {"GRACE", "SOFT"}
    assert by_key["GRACE"].severity is Severity.BLOCKER
    assert "defined in neither prod nor test" in by_key["GRACE"].message
    assert by_key["SOFT"].severity is Severity.MEDIUM
    assert "not defined in prod" in by_key["SOFT"].message
    assert check_consistency(Release("r", code=CodeRelease(prod, prod, release))) == []


def test_dependency_changes() -> None:
    def pkg(name: str) -> ObjectKey:
        return ObjectKey(K.PACKAGE, "npm", name)

    prod = snap(Layer.CODE, {pkg("next"): "14.2.0", pkg("zod"): "3.23.0", pkg("old"): "1.0.0",
                             pkg("odd"): "latest"})  # fmt: skip
    release = snap(Layer.CODE, {pkg("next"): "15.1.3", pkg("zod"): "3.24.1",
                                pkg("date-fns"): "4.1.0",
                                pkg("odd"): "latest"})  # fmt: skip
    findings = check_consistency(Release("r", code=CodeRelease(prod, prod, release)))
    assert {(f.subject.display(), f.evidence["change"]) for f in findings} == {
        ("npm:next", "major"), ("npm:date-fns", "added"), ("npm:old", "removed"),
    }  # fmt: skip
    assert all(str(f.location) == "package.json" for f in findings)


def test_nothing_without_inputs() -> None:
    assert check_consistency(Release("r")) == []
