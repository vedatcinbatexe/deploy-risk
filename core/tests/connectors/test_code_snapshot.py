from datetime import UTC, datetime
from pathlib import Path

import pytest

from deployrisk.connectors.code import (
    CodeOptions,
    UnresolvedDbRef,
    file_key,
    link_code_to_db,
    snapshot_code,
)
from deployrisk.connectors.config import config_key
from deployrisk.connectors.git import GitRepo
from deployrisk.connectors.npm import npm_key
from deployrisk.engine.model import (
    Edge,
    EdgeKind,
    Layer,
    ObjectKey,
    ObjectKind,
    ObjectVersion,
    Snapshot,
    SnapshotDiff,
    SnapshotMeta,
)

K = ObjectKind
OPTIONS = CodeOptions(db_schemas=["loyalty", "reporting"])


@pytest.fixture(scope="module")
def repo(demo_repo: Path) -> GitRepo:
    return GitRepo(demo_repo)


@pytest.fixture(scope="module")
def test_code(repo: GitRepo) -> Snapshot:
    return snapshot_code(repo, "env/test", environment="test", options=OPTIONS)


@pytest.fixture(scope="module")
def flawed_code(repo: GitRepo) -> Snapshot:
    return snapshot_code(repo, "release/142-flawed", environment="release", options=OPTIONS)


def imports(snap: Snapshot, path: str) -> set[str]:
    return {e.dst.name for e in snap.edges_from(file_key(path)) if e.kind is EdgeKind.IMPORTS}


def test_import_graph(test_code: Snapshot) -> None:
    assert test_code.meta.layer is Layer.CODE
    assert imports(test_code, "src/app/api/points/route.ts") == {"src/lib/points.ts"}
    assert imports(test_code, "src/lib/points.ts") == {
        "src/lib/db.ts", "src/lib/tier.ts", "src/lib/campaign-cap.ts",
    }  # fmt: skip
    # a type-only import is still an edge (F15 follows it)
    assert "src/lib/campaigns.ts" in imports(test_code, "src/components/CampaignBadge.tsx")
    badge = test_code[file_key("src/components/CampaignBadge.tsx")]
    expected = {"spec": "@/lib/campaigns", "line": 2, "type_only": True,
                "file": "src/lib/campaigns.ts"}  # fmt: skip
    assert expected in badge.metadata["imports"]  # type: ignore[operator]


def test_package_and_config_edges(test_code: Snapshot) -> None:
    route = file_key("src/app/api/points/expiring/route.ts")
    assert Edge(route, npm_key("date-fns"), EdgeKind.USES_PACKAGE) in test_code.edges
    assert Edge(route, config_key("POINTS_EXPIRY_DAYS"), EdgeKind.READS_CONFIG) in test_code.edges
    assert test_code[npm_key("date-fns")].text == "4.1.0"
    assert test_code[route].metadata["db_refs"] == [
        {"name": "loyalty.points_expiring", "line": 9, "call": True, "via": "sql"}
    ]
    assert test_code[file_key("README.md")].hash.startswith("git-blob:")


def test_flawed_release_is_missing_a_module(flawed_code: Snapshot, test_code: Snapshot) -> None:
    points = flawed_code[file_key("src/lib/points.ts")]
    assert points.metadata["unresolved_imports"] == [
        {"spec": "./campaign-cap", "line": 1, "unresolved": "src/lib/campaign-cap"}
    ]
    route = flawed_code[file_key("src/app/api/points/expiring/route.ts")]
    grace = {"key": "POINTS_EXPIRY_GRACE_DAYS", "line": 7, "fallback": False}
    assert grace in route.metadata["config_reads"]  # type: ignore[operator]
    diff = SnapshotDiff.between(test_code, flawed_code)
    assert file_key("src/lib/campaign-cap.ts") in diff.removed


def test_options_root_and_excludes(repo: GitRepo) -> None:
    only_lib = snapshot_code(repo, "env/test", environment="t", options=CodeOptions(root="src/lib"))
    assert {k.name for k in only_lib} >= {"src/lib/db.ts", "src/lib/points.ts"}
    assert all(k.name.startswith("src/lib/") for k in only_lib)
    assert not [k for k in only_lib if k.kind is K.PACKAGE]  # no package.json under src/lib
    no_app_options = CodeOptions(exclude=("src/app/",))
    no_app = snapshot_code(repo, "env/test", environment="t", options=no_app_options)
    assert not [k for k in no_app if k.name.startswith("src/app/")]
    plain = snapshot_code(repo, "env/test", environment="t")
    assert "db_refs" not in plain[file_key("src/lib/points.ts")].metadata  # no schemas given


def db_snapshot(*keys: ObjectKey) -> Snapshot:
    meta = SnapshotMeta(Layer.DB, "postgres", "x", "", datetime(2026, 1, 1, tzinfo=UTC))
    return Snapshot(meta, {k: ObjectVersion.of_text("x") for k in keys}, ())


def test_link_code_to_db(test_code: Snapshot) -> None:
    calc1 = ObjectKey(K.FUNCTION, "loyalty", "calc_points(bigint,numeric,text)")
    calc2 = ObjectKey(K.FUNCTION, "loyalty", "calc_points(bigint)")
    view = ObjectKey(K.VIEW, "loyalty", "v_active_campaigns")
    db = db_snapshot(calc1, calc2, view, ObjectKey(K.SCHEMA, "loyalty", "loyalty"))
    links = link_code_to_db(test_code, db)
    points = file_key("src/lib/points.ts")
    assert Edge(points, calc1, EdgeKind.CALLS) in links.edges
    assert Edge(points, calc2, EdgeKind.CALLS) in links.edges  # every overload
    assert Edge(file_key("src/lib/campaigns.ts"), view, EdgeKind.READS) in links.edges
    assert (
        UnresolvedDbRef("src/app/api/points/expiring/route.ts", "loyalty.points_expiring", 9, True)
        in links.unresolved
    )


def test_link_rpc_and_fallback_lookups() -> None:
    meta = SnapshotMeta(Layer.CODE, "git", "x", "", None)
    refs = [
        {"name": "award", "line": 1, "call": True, "via": "rpc"},
        {"name": "s.tbl", "line": 2, "call": True},  # called like a function, but it's a table
        {"name": "s.fn", "line": 3, "call": False},  # named like a relation, but it's a function
        "garbage",
    ]
    code = Snapshot(meta, {file_key("a.ts"): ObjectVersion("h", None, {"db_refs": refs})}, ())
    award = ObjectKey(K.FUNCTION, "public", "award(integer)")
    tbl = ObjectKey(K.TABLE, "s", "tbl")
    fn = ObjectKey(K.FUNCTION, "s", "fn()")
    links = link_code_to_db(code, db_snapshot(award, tbl, fn))
    assert {e.dst for e in links.edges} == {award, tbl, fn}
    assert links.unresolved == ()
