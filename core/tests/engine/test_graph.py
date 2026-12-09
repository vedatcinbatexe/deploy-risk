from deployrisk.engine.graph import Graph, format_path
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


def f(name: str) -> ObjectKey:
    return ObjectKey(K.FILE, "", name)


NAMES = ("route", "points", "tier", "db", "reports", "page")
ROUTE, POINTS, TIER, DB, REPORTS, PAGE = (f(n) for n in NAMES)
GRAPH = Graph([
    Edge(ROUTE, POINTS, EdgeKind.IMPORTS),
    Edge(POINTS, TIER, EdgeKind.IMPORTS),
    Edge(POINTS, DB, EdgeKind.IMPORTS),
    Edge(TIER, DB, EdgeKind.IMPORTS),
    Edge(REPORTS, DB, EdgeKind.IMPORTS),
    Edge(PAGE, REPORTS, EdgeKind.IMPORTS),
])  # fmt: skip


def test_release_depends_on_drift() -> None:
    assert GRAPH.path(TIER, {POINTS}, 2) == (POINTS, TIER)


def test_drift_depends_on_release() -> None:
    assert GRAPH.path(PAGE, {REPORTS}, 2) == (PAGE, REPORTS)
    assert GRAPH.path(ROUTE, {TIER}, 2) == (ROUTE, POINTS, TIER)


def test_a_shared_dependency_does_not_connect() -> None:
    assert GRAPH.path(REPORTS, {POINTS}, 5) is None  # reports → db ← points
    assert GRAPH.path(PAGE, {POINTS, TIER}, 5) is None


def test_max_hops_and_self() -> None:
    assert GRAPH.path(ROUTE, {TIER}, 1) is None
    assert GRAPH.path(TIER, {TIER}, 2) == (TIER,)
    assert GRAPH.path(f("nowhere"), {TIER}, 2) is None


def test_shortest_wins_and_ties_prefer_dependencies() -> None:
    a, b, c = f("a"), f("b"), f("c")
    g = Graph([Edge(a, b, EdgeKind.IMPORTS), Edge(c, a, EdgeKind.IMPORTS)])
    assert g.path(a, {b, c}, 2) == (a, b)  # both one hop: a depends on b
    g.add(Edge(b, f("x"), EdgeKind.IMPORTS))
    assert g.path(f("x"), {a}, 3) == (a, b, f("x"))


def test_graph_of_snapshots_and_helpers() -> None:
    meta = SnapshotMeta(Layer.CODE, "git", "t")
    snap = Snapshot(meta, {ROUTE: ObjectVersion("h")}, [Edge(ROUTE, POINTS, EdgeKind.IMPORTS)])
    g = Graph.of(snap, None, extra=[Edge(POINTS, TIER, EdgeKind.IMPORTS)])
    assert g.dependencies(ROUTE) == {POINTS}
    assert g.dependents(TIER) == {POINTS}
    assert format_path((ROUTE, POINTS)) == "route → points"
