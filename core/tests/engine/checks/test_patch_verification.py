"""Patch Verification rules on small hand-made snapshots."""

from collections.abc import Mapping

from deployrisk.connectors.git import Commit
from deployrisk.connectors.shadow import AppliedStatement, StatementError, Status
from deployrisk.connectors.sql_patch import PatchStatement
from deployrisk.engine.checks.inputs import (
    CodeRelease,
    DbRelease,
    Release,
    matching_keys,
)
from deployrisk.engine.checks.patch_verification import check_patch_verification
from deployrisk.engine.findings import Finding, FindingCode
from deployrisk.engine.jsonutil import JsonValue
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
from deployrisk.sql.statements import Action, Statement, Target

K = ObjectKind
C = FindingCode


def fn(schema: str, name: str) -> ObjectKey:
    return ObjectKey(K.FUNCTION, schema, name)


def snap(
    layer: Layer,
    objects: Mapping[ObjectKey, str | ObjectVersion],
    edges: tuple[Edge, ...] = (),
) -> Snapshot:
    versions = {k: _version(v) for k, v in objects.items()}
    return Snapshot(SnapshotMeta(layer, "test", "x"), versions, edges)


def _version(value: str | ObjectVersion) -> ObjectVersion:
    return value if isinstance(value, ObjectVersion) else ObjectVersion.of_text(value)


type Objects = Mapping[ObjectKey, str | ObjectVersion]


def db_snap(objects: Objects, edges: tuple[Edge, ...] = ()) -> Snapshot:
    return snap(Layer.DB, objects, edges)


def routine(body: str, **metadata: JsonValue) -> ObjectVersion:
    return ObjectVersion.of_text(body, {"returns": "integer", **metadata})


def stmt(
    target: Target, line: int = 1, file: str = "p.sql", error: str | None = None
) -> AppliedStatement:
    s = Statement("…", line, line, Action.REPLACE, (target,))
    status = Status.FAILED if error else Status.APPLIED
    err = StatementError("42703", error, line) if error else None
    return AppliedStatement(PatchStatement(file, 0, s), status, err)


def codes(findings: list[Finding]) -> set[tuple[FindingCode, str]]:
    return {(f.code, f.subject.display()) for f in findings}


def run_db(**kwargs: object) -> list[Finding]:
    return check_patch_verification(Release("r", db=DbRelease(**kwargs)))  # type: ignore[arg-type]


# --- DB ----------------------------------------------------------------------------------
F = fn("s", "f(integer)")
G = fn("s", "g(integer)")


def test_same_meaning_is_not_a_difference() -> None:
    t = db_snap({F: "x"})
    r = db_snap({F: "x"})
    statements = [stmt(Target(K.FUNCTION, "s", "f"))]
    assert run_db(test=t, prod=db_snap({}), release=r, statements=statements) == []


def test_differs_with_header_changes_and_location() -> None:
    t = db_snap({F: routine("BEGIN RETURN 1; END")})
    r = db_snap({F: routine("BEGIN RETURN 2; END", volatility="stable")})
    statements = [stmt(Target(K.FUNCTION, "s", "f"), line=7, file="02.sql")]
    (finding,) = run_db(test=t, prod=db_snap({}), release=r, statements=statements)
    assert finding.code is C.PATCH_OBJECT_DIFFERS
    assert str(finding.location) == "02.sql:7"
    assert finding.evidence["header_changes"] == {"volatility": {"tested": None, "patch": "stable"}}
    assert "- begin return 1; end" in str(finding.evidence["diff"])


def test_differs_when_the_patch_drops_a_tested_object() -> None:
    table = ObjectKey(K.TABLE, "s", "t")
    view = ObjectKey(K.VIEW, "s", "v")
    p = db_snap({table: "table", view: "select 1"})
    t = db_snap({table: "table", view: "select 1"})
    r = db_snap({table: "table"})
    (finding,) = run_db(test=t, prod=p, release=r)
    assert (finding.code, finding.subject) == (C.PATCH_OBJECT_DIFFERS, view)
    assert "removes it" in finding.message
    assert "-select 1" in str(finding.evidence["diff"])


def test_a_failed_statement_keeps_its_target_in_the_release_set() -> None:
    view = ObjectKey(K.VIEW, "s", "v")
    p = db_snap({view: "select a"})
    t = db_snap({view: "select a, b"})
    target = Target(K.VIEW, "s", "v")
    (finding,) = run_db(test=t, prod=p, release=p, statements=[stmt(target, error="boom")])
    assert finding.evidence["statement_failed"] == "boom"
    unrelated = db_snap({view: "select a"})  # not targeted, R == P: not in the release set
    assert run_db(test=t, prod=p, release=unrelated) == []


def test_missing_via_unresolved_reference_and_via_edge() -> None:
    helper = fn("s", "helper(integer)")
    table = ObjectKey(K.TABLE, "s", "only_on_test")
    view = ObjectKey(K.VIEW, "s", "v")
    t = db_snap({F: "x", helper: "h", table: "table", view: "v"})
    r = db_snap(
        {F: routine("y", unresolved=["s.helper()", "s.only_on_test", "s.nowhere"]), view: "v2"},
        edges=(Edge(view, table, EdgeKind.READS),),
    )
    findings = run_db(test=t, prod=db_snap({}), release=r)
    missing = {f.subject for f in findings if f.code is C.PATCH_OBJECT_MISSING}
    assert missing == {helper, table}
    helper_finding = next(f for f in findings if f.subject == helper)
    assert helper_finding.path == (F, helper)


def test_test_only_objects_nothing_needs_are_not_missing() -> None:
    wip = fn("s", "wip()")
    assert run_db(test=db_snap({wip: "x"}), prod=db_snap({}), release=db_snap({})) == []


def test_extra_and_wrong_target() -> None:
    table = ObjectKey(K.TABLE, "s", "new_table")
    column = ObjectKey.child(K.COLUMN, table, "id")
    renamed = fn("s", "h_renamed(integer)")
    t = db_snap({
        fn("s", "moved(integer)"): "a",
        fn("s", "sig(integer)"): "b",
        fn("s", "h(integer)"): "same body",
    })  # fmt: skip
    r = db_snap({
        fn("public", "moved(integer)"): "a",
        fn("s", "sig(bigint)"): "b",
        renamed: "same body",
        table: "table",
        column: "integer",
        fn("s", "brand_new()"): "c",
    })  # fmt: skip
    findings = run_db(test=t, prod=db_snap({}), release=r)
    assert codes(findings) == {
        (C.PATCH_WRONG_TARGET, "public.moved(integer)"),
        (C.PATCH_WRONG_TARGET, "s.sig(bigint)"),
        (C.PATCH_WRONG_TARGET, "s.h_renamed(integer)"),
        (C.PATCH_OBJECT_EXTRA, "s.new_table"),  # its column isn't reported separately
        (C.PATCH_OBJECT_EXTRA, "s.brand_new()"),
    }
    messages = {f.subject.display(): f.message for f in findings}
    assert messages["public.moved(integer)"].endswith("under another schema")
    assert messages["s.sig(bigint)"].endswith("under another signature")
    assert messages["s.h_renamed(integer)"].endswith("under another name")


def test_db_prod_change_reverted_needs_a_baseline() -> None:
    proc = fn("s", "post()")
    b = db_snap({proc: "v1"})
    p = db_snap({proc: "v1 + hotfix"})
    t = db_snap({proc: "v2"})
    r = db_snap({proc: "v2"})
    kwargs = {"test": t, "prod": p, "release": r}
    assert codes(run_db(**kwargs, baseline=b)) == {(C.PROD_CHANGE_REVERTED, "s.post()")}
    assert run_db(**kwargs) == []  # no baseline: direction unknown, nothing claimed here
    tested_on_top = db_snap({proc: "v1 + hotfix"})
    assert run_db(test=tested_on_top, prod=p, release=db_snap({}), baseline=b) != []
    same_as_test = {"test": p, "prod": p, "release": r, "baseline": b}
    assert [f for f in run_db(**same_as_test) if f.code is C.PROD_CHANGE_REVERTED] == []


def test_matching_keys() -> None:
    table = ObjectKey(K.TABLE, "public", "t")
    view = ObjectKey(K.VIEW, "s", "v")
    index = ObjectKey.child(K.INDEX, ObjectKey(K.TABLE, "s", "t2"), "ix")
    overloads = {fn("s", "f(integer)"), fn("s", "f()")}
    universe = {table, view, index, *overloads, fn("s", "fx()")}
    assert matching_keys(Target(K.TABLE, None, "t"), universe) == {table}  # unqualified: public
    assert matching_keys(Target(None, "s", "v"), universe) == {view}  # UPDATE s.v
    assert matching_keys(Target(K.INDEX, "s", "ix", parent="t2"), universe) == {index}
    assert matching_keys(Target(K.FUNCTION, "s", "f", args="int"), universe) == overloads
    assert matching_keys(Target(K.VIEW, "s", "t2"), universe) == set()


# --- code --------------------------------------------------------------------------------
def file(path: str) -> ObjectKey:
    return ObjectKey(K.FILE, "", path)


def commit(subject: str, *files: str, patch_id: str | None = None) -> Commit:
    return Commit(subject.replace(" ", "-"), subject, "a", "2026-01-01", files, patch_id or subject)


def code_snap(objects: Mapping[ObjectKey, str | ObjectVersion]) -> Snapshot:
    return snap(Layer.CODE, objects)


def test_untested_code_only_when_a_release_commit_was_never_on_test() -> None:
    p = code_snap({file("a.ts"): "1", file("b.ts"): "1"})
    t = code_snap({file("a.ts"): "2", file("b.ts"): "2 + wip"})
    r = code_snap({file("a.ts"): "3", file("b.ts"): "2"})
    findings = check_patch_verification(Release("r", code=CodeRelease(
        test=t, prod=p, release=r,
        release_not_in_test=[commit("cherry b", "b.ts", patch_id="x"), commit("after QA", "a.ts")],
        test_not_in_release=[commit("original b", "b.ts", patch_id="x"), commit("wip", "b.ts")],
    )))  # fmt: skip
    (finding,) = findings
    assert (finding.code, finding.subject) == (C.UNTESTED_CODE, file("a.ts"))
    assert '"after QA"' in finding.message


def test_missing_module_and_broken_imports() -> None:
    unresolved: list[JsonValue] = [
        {"spec": "./cap", "line": 3, "unresolved": "src/cap"},
        {"spec": "./never", "line": 4, "unresolved": "src/never"},  # not on test either
        "junk",
    ]
    importer = ObjectVersion("h2", None, {"unresolved_imports": unresolved})
    p = code_snap({file("src/points.ts"): "1"})
    t = code_snap({file("src/points.ts"): "2", file("src/cap.ts"): "c"})
    r = code_snap({file("src/points.ts"): importer})
    (finding,) = check_patch_verification(Release("r", code=CodeRelease(
        test=t, prod=p, release=r,
        test_not_in_release=[commit("add cap", "src/cap.ts")],
    )))  # fmt: skip
    assert (finding.code, finding.subject) == (C.MISSING_MODULE, file("src/cap.ts"))
    assert str(finding.location) == "src/points.ts:3"
    assert "'add cap'" in finding.message


def test_code_prod_change_reverted() -> None:
    p = code_snap({file("route.ts"): "hotfix"})
    r = code_snap({file("route.ts"): "old"})
    findings = check_patch_verification(Release("r", code=CodeRelease(
        test=p, prod=p, release=r,
        prod_not_in_release=[commit("INC hotfix", "route.ts", patch_id="h")],
        release_not_in_prod=[commit("unrelated", "x.ts")],
    )))  # fmt: skip
    assert codes(findings) == {(C.PROD_CHANGE_REVERTED, "route.ts")}
    cherry_picked = check_patch_verification(Release("r", code=CodeRelease(
        test=p, prod=p, release=r,
        prod_not_in_release=[commit("INC hotfix", "route.ts", patch_id="h")],
        release_not_in_prod=[commit("INC hotfix (picked)", "route.ts", patch_id="h")],
    )))  # fmt: skip
    assert cherry_picked == []


def test_no_layers_no_findings() -> None:
    assert check_patch_verification(Release("empty")) == []
