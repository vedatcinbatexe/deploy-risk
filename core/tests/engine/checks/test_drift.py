"""Drift rules on small hand-made snapshots."""

from collections.abc import Mapping

from deployrisk.connectors.code import CodeDbLinks
from deployrisk.connectors.git import Commit
from deployrisk.engine.checks.drift import check_drift
from deployrisk.engine.checks.inputs import CodeRelease, ConfigRelease, DbRelease, Release
from deployrisk.engine.findings import Finding, FindingCode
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
CALC = ObjectKey(K.FUNCTION, "s", "calc()")
TIER = ObjectKey(K.FUNCTION, "s", "tier()")
POST = ObjectKey(K.PROCEDURE, "s", "post()")
REPORT = ObjectKey(K.VIEW, "r", "daily")


type Objects = Mapping[ObjectKey, str | ObjectVersion]


def snap(layer: Layer, objects: Objects, edges: tuple[Edge, ...] = ()) -> Snapshot:
    versions = {
        k: v if isinstance(v, ObjectVersion) else ObjectVersion.of_text(v)
        for k, v in objects.items()
    }
    return Snapshot(SnapshotMeta(layer, "t", "x"), versions, edges)


def found(findings: list[Finding]) -> set[tuple[FindingCode, str]]:
    return {(f.code, f.subject.display()) for f in findings}


EDGES = (Edge(CALC, TIER, EdgeKind.CALLS), Edge(POST, CALC, EdgeKind.CALLS))
PROD = snap(Layer.DB, {CALC: "v1", TIER: "t1", POST: "p2", REPORT: "r1"}, EDGES)
TEST = snap(Layer.DB, {CALC: "v2", TIER: "t2", POST: "p1", REPORT: "r2"}, EDGES)
SHADOW = snap(Layer.DB, {CALC: "v2", TIER: "t1", POST: "p2", REPORT: "r1"}, EDGES)
BASE = snap(Layer.DB, {CALC: "v1", TIER: "t1", POST: "p1", REPORT: "r1"})


def test_db_drift_with_and_without_baseline() -> None:
    with_base = check_drift(Release("r", db=DbRelease(TEST, PROD, SHADOW, baseline=BASE)))
    assert found(with_base) == {
        (C.INTERSECTING_DRIFT, "s.tier()"),
        (C.PROD_ONLY_CHANGE, "s.post()"),
        (C.UNRELATED_DRIFT, "r.daily"),
    }
    post = next(f for f in with_base if f.subject == POST)
    assert post.path == (POST, CALC)
    assert post.evidence["direction"] == "prod changed"
    without = check_drift(Release("r", db=DbRelease(TEST, PROD, SHADOW)))
    assert (C.INTERSECTING_DRIFT, "s.post()") in found(without)
    post_without = next(f for f in without if f.subject == POST)
    assert post_without.evidence["direction"] == "unknown (no baseline)"


def test_reported_objects_and_their_paths_are_not_drift() -> None:
    reported = [Finding.create(C.PATCH_OBJECT_DIFFERS, REPORT, "x", path=(TIER,))]
    findings = check_drift(Release("r", db=DbRelease(TEST, PROD, SHADOW)), reported=reported)
    assert found(findings) == {(C.INTERSECTING_DRIFT, "s.post()")}


def test_objects_only_on_one_side_and_children() -> None:
    table = ObjectKey(K.TABLE, "s", "t")
    col = ObjectKey.child(K.COLUMN, table, "c")
    hotfix = ObjectKey(K.FUNCTION, "s", "hotfix()")
    prod = snap(Layer.DB, {hotfix: "h"})
    test = snap(Layer.DB, {table: "table", col: "int"})
    db = DbRelease(test, prod, prod, baseline=snap(Layer.DB, {}))
    findings = check_drift(Release("r", db=db))
    assert found(findings) == {(C.UNRELATED_DRIFT, "s.t"), (C.PROD_ONLY_CHANGE, "s.hotfix()")}


# --- code and config ---------------------------------------------------------------------
def file(name: str) -> ObjectKey:
    return ObjectKey(K.FILE, "", name)


def commit(subject: str, *files: str) -> Commit:
    return Commit(subject, subject, "a", "d", files, subject)


POINTS, TIER_TS, ROUTE, DB_TS = file("points.ts"), file("tier.ts"), file("route.ts"), file("db.ts")
DAYS = ObjectKey(K.CONFIG, "", "DAYS")
URL = ObjectKey(K.CONFIG, "", "DATABASE_URL")
SAME = ObjectKey(K.CONFIG, "", "SAME")
CODE_EDGES = (
    Edge(POINTS, TIER_TS, EdgeKind.IMPORTS),
    Edge(POINTS, DB_TS, EdgeKind.IMPORTS),
    Edge(ROUTE, DB_TS, EdgeKind.IMPORTS),
    Edge(POINTS, DAYS, EdgeKind.READS_CONFIG),
    Edge(POINTS, URL, EdgeKind.READS_CONFIG),
    Edge(POINTS, SAME, EdgeKind.READS_CONFIG),
    Edge(POINTS, ObjectKey(K.CONFIG, "", "ONLY_TEST"), EdgeKind.READS_CONFIG),
)


def test_code_drift_config_drift_and_cross_layer_paths() -> None:
    prod = snap(Layer.CODE, {POINTS: "1", TIER_TS: "1", ROUTE: "hotfix", DB_TS: "1"}, CODE_EDGES)
    test = snap(Layer.CODE, {POINTS: "2", TIER_TS: "wip", ROUTE: "1", DB_TS: "1"}, CODE_EDGES)
    release = snap(Layer.CODE, {POINTS: "2", TIER_TS: "1", ROUTE: "hotfix", DB_TS: "1"}, CODE_EDGES)
    code = CodeRelease(
        test, prod, release,
        release_not_in_test=[], test_not_in_release=[commit("wip", "tier.ts")],
        prod_not_in_test=[commit("hotfix", "route.ts")],
    )  # fmt: skip
    meta = {"env_specific": True}
    config = ConfigRelease(
        test=snap(Layer.CONFIG, {DAYS: "365", URL: ObjectVersion("a", None, meta), SAME: "x",
                                 ObjectKey(K.CONFIG, "", "ONLY_TEST"): "1"}),
        prod=snap(Layer.CONFIG, {DAYS: "180", URL: ObjectVersion("b", None, meta), SAME: "x"}),
    )  # fmt: skip
    findings = check_drift(Release("r", code=code, config=config))
    assert found(findings) == {
        (C.INTERSECTING_DRIFT, "tier.ts"),
        (C.PROD_ONLY_CHANGE, "route.ts"),  # not connected: route → db ← points
        (C.CONFIG_DRIFT, "DAYS"),
    }
    tier = next(f for f in findings if f.subject == TIER_TS)
    assert tier.path == (POINTS, TIER_TS)
    assert tier.evidence["test_only_commits"] == [{"sha": "wip", "subject": "wip"}]
    route = next(f for f in findings if f.subject == ROUTE)
    assert route.path == ()
    days = next(f for f in findings if f.subject == DAYS)
    assert days.path == (POINTS, DAYS)

    # a code → DB link connects route.ts to the release through the DB layer
    proc = ObjectKey(K.PROCEDURE, "s", "post()")
    links = CodeDbLinks(frozenset({Edge(ROUTE, proc, EdgeKind.CALLS)}), ())
    db = DbRelease(
        snap(Layer.DB, {proc: "p"}), snap(Layer.DB, {proc: "p"}), snap(Layer.DB, {proc: "p2"})
    )
    linked = check_drift(Release("r", db=db, code=code, release_links=links))
    route = next(f for f in linked if f.subject == ROUTE)
    assert (route.code, route.path) == (C.PROD_ONLY_CHANGE, (ROUTE, proc))


def test_test_files_are_not_drift() -> None:
    spec = file("src/points.test.ts")
    test = snap(Layer.CODE, {POINTS: "1", spec: "test of a WIP feature"})
    release = snap(Layer.CODE, {POINTS: "2"})
    code = CodeRelease(test, release, release)
    assert found(check_drift(Release("r", code=code))) == {(C.UNRELATED_DRIFT, "points.ts")}


def test_config_needs_code() -> None:
    config = ConfigRelease(snap(Layer.CONFIG, {DAYS: "1"}), snap(Layer.CONFIG, {DAYS: "2"}))
    assert check_drift(Release("r", config=config)) == []
