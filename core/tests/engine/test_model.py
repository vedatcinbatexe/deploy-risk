from datetime import UTC, datetime

import pytest

from deployrisk.engine.jsonutil import dumps, loads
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
    config_value_digest,
    content_hash,
)

K = ObjectKind
CALC = ObjectKey(K.FUNCTION, "loyalty", "calc_points(bigint,numeric,text)")
TIER_FN = ObjectKey(K.FUNCTION, "loyalty", "get_tier_multiplier(bigint)")
CAMPAIGN = ObjectKey(K.TABLE, "loyalty", "campaign")
CAP_COL = ObjectKey.child(K.COLUMN, CAMPAIGN, "max_bonus_points")
CAP_CK = ObjectKey.child(K.CONSTRAINT, CAMPAIGN, "ck_campaign_max_bonus_pos")
POINTS_TS = ObjectKey(K.FILE, "", "src/lib/points.ts")
TIER_TS = ObjectKey(K.FILE, "", "src/lib/tier.ts")
DATE_FNS = ObjectKey(K.PACKAGE, "npm", "date-fns")
EXPIRY = ObjectKey(K.CONFIG, "", "POINTS_EXPIRY_DAYS")


def meta(layer: Layer, env: str = "test") -> SnapshotMeta:
    return SnapshotMeta(layer, "test-fixture", env, ref="env/test")


def db_snapshot(env: str = "test", calc_body: str = "BEGIN RETURN 1; END") -> Snapshot:
    return Snapshot(
        SnapshotMeta(
            Layer.DB,
            "postgres",
            env,
            ref="host=pg-test dbname=app",
            captured_at=datetime(2026, 12, 9, 10, 0, tzinfo=UTC),
        ),
        {
            CALC: ObjectVersion.of_text(calc_body, {"language": "plpgsql", "volatility": "stable"}),
            TIER_FN: ObjectVersion.of_text("BEGIN RETURN 1.0; END"),
            CAMPAIGN: ObjectVersion.of_text("table loyalty.campaign"),
            CAP_COL: ObjectVersion.of_text("integer", {"nullable": True}),
            CAP_CK: ObjectVersion.of_text("CHECK (max_bonus_points > 0)"),
        },
        [
            Edge(CALC, TIER_FN, EdgeKind.CALLS),
            Edge(CALC, CAMPAIGN, EdgeKind.READS),
            # a reference to an object that doesn't exist here is allowed: that's what
            # PATCH_OBJECT_MISSING looks for
            Edge(
                CALC,
                ObjectKey(K.FUNCTION, "loyalty", "campaign_bonus(integer,numeric,integer)"),
                EdgeKind.CALLS,
            ),
        ],
    )


def code_snapshot() -> Snapshot:
    return Snapshot(
        meta(Layer.CODE),
        {
            POINTS_TS: ObjectVersion(hash="git:1111", metadata={"lines": 20}),
            TIER_TS: ObjectVersion(hash="git:2222"),
            DATE_FNS: ObjectVersion.of_text("4.1.0"),
        },
        [
            Edge(POINTS_TS, TIER_TS, EdgeKind.IMPORTS),
            Edge(POINTS_TS, CALC, EdgeKind.CALLS),  # code → db
            Edge(POINTS_TS, EXPIRY, EdgeKind.READS_CONFIG),  # code → config
            Edge(POINTS_TS, DATE_FNS, EdgeKind.USES_PACKAGE),
        ],
    )


# --- ObjectKind / ObjectKey ---------------------------------------------------------
def test_every_kind_has_a_layer() -> None:
    assert {k.layer for k in ObjectKind} == set(Layer)
    assert K.FILE.layer is Layer.CODE
    assert K.CONFIG.layer is Layer.CONFIG
    assert K.TRIGGER.layer is Layer.DB


@pytest.mark.parametrize(
    ("key", "display", "as_str"),
    [
        (
            CALC,
            "loyalty.calc_points(bigint,numeric,text)",
            "function:loyalty.calc_points(bigint,numeric,text)",
        ),
        (CAP_COL, "loyalty.campaign.max_bonus_points", "column:loyalty.campaign.max_bonus_points"),
        (POINTS_TS, "src/lib/points.ts", "file:src/lib/points.ts"),
        (DATE_FNS, "npm:date-fns", "package:npm:date-fns"),
        (EXPIRY, "POINTS_EXPIRY_DAYS", "config:POINTS_EXPIRY_DAYS"),
    ],
)
def test_key_display(key: ObjectKey, display: str, as_str: str) -> None:
    assert key.display() == display
    assert str(key) == as_str


def test_child_keys_know_their_parent() -> None:
    assert CAP_COL.name == "campaign.max_bonus_points"
    assert CAP_COL.parent == CAMPAIGN
    assert CAP_CK.parent == CAMPAIGN
    assert CAMPAIGN.parent is None
    assert POINTS_TS.parent is None


def test_child_key_validation() -> None:
    with pytest.raises(ValueError, match="cannot be a child"):
        ObjectKey.child(K.COLUMN, CALC, "x")
    with pytest.raises(ValueError, match=r"<parent>\.<child>"):
        ObjectKey(K.COLUMN, "loyalty", "no_parent")
    with pytest.raises(ValueError, match="empty"):
        ObjectKey(K.TABLE, "loyalty", "")


def test_keys_are_hashable_and_ordered() -> None:
    keys = [POINTS_TS, CALC, CAMPAIGN, CALC]
    assert len(set(keys)) == 3
    assert sorted(keys) == sorted(reversed(keys))


# --- hashing ----------------------------------------------------------------------------
def test_content_hash_is_stable() -> None:
    assert content_hash("abc") == content_hash("abc")
    assert content_hash("abc") != content_hash("abd")
    assert content_hash("abc").startswith("sha256:")


def test_config_digest_is_keyed() -> None:
    run1, run2 = b"run-1-key", b"run-2-key"
    assert config_value_digest("180", run1) == config_value_digest("180", run1)
    assert config_value_digest("180", run1) != config_value_digest("365", run1)
    # the same value gives a different digest under another run's key: stored
    # digests can't be matched against guesses later
    assert config_value_digest("180", run1) != config_value_digest("180", run2)
    assert "180" not in config_value_digest("180", run1)


# --- ObjectVersion ----------------------------------------------------------------------
def test_versions_compare_by_hash_only() -> None:
    a = ObjectVersion.of_text("x", {"owner": "alice"})
    b = ObjectVersion(hash=a.hash, text=None, metadata={"owner": "bob"})
    assert a.same_as(b)
    assert not a.same_as(None)
    assert not a.same_as(ObjectVersion.of_text("y"))


def test_version_metadata_is_read_only() -> None:
    v = ObjectVersion.of_text("x", {"a": 1})
    with pytest.raises(TypeError):
        v.metadata["a"] = 2  # type: ignore[index]


# --- Snapshot --------------------------------------------------------------------------
def test_snapshot_lookups() -> None:
    snap = db_snapshot()
    assert len(snap) == 5
    assert CALC in snap
    assert snap.get(POINTS_TS) is None
    assert snap.of_kind(K.FUNCTION) == [CALC, TIER_FN]
    assert snap.children(CAMPAIGN) == [CAP_COL, CAP_CK]
    assert {e.dst for e in snap.edges_from(CALC)} >= {TIER_FN, CAMPAIGN}
    assert snap.edges_to(TIER_FN) == [Edge(CALC, TIER_FN, EdgeKind.CALLS)]
    assert list(snap) == sorted(snap.keys())
    assert "5 objects, 3 edges" in repr(snap)


def test_snapshot_rejects_objects_from_another_layer() -> None:
    with pytest.raises(ValueError, match="does not belong"):
        Snapshot(meta(Layer.DB), {POINTS_TS: ObjectVersion(hash="git:1")})


def test_snapshot_rejects_edges_from_unknown_objects() -> None:
    with pytest.raises(ValueError, match="edge source"):
        Snapshot(meta(Layer.CODE), {}, [Edge(POINTS_TS, TIER_TS, EdgeKind.IMPORTS)])


def test_cross_layer_edges_are_allowed() -> None:
    snap = code_snapshot()
    kinds = {e.dst.layer for e in snap.edges_from(POINTS_TS)}
    assert kinds == {Layer.CODE, Layer.DB, Layer.CONFIG}


def test_snapshot_equality() -> None:
    assert db_snapshot() == db_snapshot()
    assert db_snapshot() != db_snapshot(calc_body="changed")
    assert db_snapshot() != code_snapshot()
    assert db_snapshot() != "not a snapshot"


# --- SnapshotDiff ----------------------------------------------------------------------
def test_diff_between_test_and_prod() -> None:
    test = db_snapshot("test")
    prod = Snapshot(
        meta(Layer.DB, "prod"),
        {
            CALC: ObjectVersion.of_text("BEGIN RETURN 0; END"),  # changed
            TIER_FN: test[TIER_FN],  # same
            CAMPAIGN: test[CAMPAIGN],  # same
            ObjectKey(K.FUNCTION, "loyalty", "old_fn()"): ObjectVersion.of_text("x"),  # only prod
        },
    )
    d = SnapshotDiff.between(prod, test)
    assert d.changed == {CALC}
    assert d.added == {CAP_COL, CAP_CK}
    assert d.removed == {ObjectKey(K.FUNCTION, "loyalty", "old_fn()")}
    assert d.all == d.added | d.removed | d.changed
    assert CALC in d
    assert TIER_FN not in d
    assert d

    only_functions = SnapshotDiff.between(prod, test, kinds=[K.FUNCTION])
    assert only_functions.added == frozenset()
    assert only_functions.changed == {CALC}


def test_diff_of_identical_snapshots_is_empty() -> None:
    assert not SnapshotDiff.between(db_snapshot(), db_snapshot("prod"))


def test_diff_requires_same_layer() -> None:
    with pytest.raises(ValueError, match="cannot diff"):
        SnapshotDiff.between(db_snapshot(), code_snapshot())


# --- JSON ------------------------------------------------------------------------------
@pytest.mark.parametrize("make", [db_snapshot, code_snapshot])
def test_snapshot_round_trips_through_json(make: object) -> None:
    snap = make()  # type: ignore[operator]
    restored = Snapshot.from_json(loads(dumps(snap.to_json())))
    assert restored == snap
    assert restored.meta == snap.meta
    for key, version in snap.items():
        assert restored[key] == version


def test_json_is_deterministic_regardless_of_insertion_order() -> None:
    a = db_snapshot()
    b = Snapshot(a.meta, dict(reversed(list(a.items()))), reversed(sorted(a.edges)))
    assert dumps(a.to_json()) == dumps(b.to_json())


def test_json_text_is_formatted_for_diffing() -> None:
    text = dumps(code_snapshot().to_json())
    assert text.endswith("\n")
    assert '\n  "edges": [' in text
    assert '"schema_version": 1' in text


def test_from_json_rejects_bad_documents() -> None:
    good = db_snapshot().to_json()
    with pytest.raises(ValueError, match="schema_version"):
        Snapshot.from_json({**good, "schema_version": 99})
    objects = good["objects"]
    assert isinstance(objects, list)
    with pytest.raises(ValueError, match="duplicate"):
        Snapshot.from_json({**good, "objects": [*objects, objects[0]]})
    with pytest.raises(ValueError, match="must be a list"):
        Snapshot.from_json({**good, "edges": "nope"})
    with pytest.raises(ValueError, match="must be an object"):
        Snapshot.from_json({**good, "meta": None})
    with pytest.raises(ValueError, match="top level"):
        loads("[1, 2]")


def test_version_from_json_validates_types() -> None:
    with pytest.raises(ValueError, match="text"):
        ObjectVersion.from_json({"hash": "h", "text": 5})
    with pytest.raises(ValueError, match="metadata"):
        ObjectVersion.from_json({"hash": "h", "metadata": []})
    with pytest.raises(ValueError, match="hash"):
        ObjectVersion.from_json({"text": "x"})
    with pytest.raises(ValueError, match="ISO-8601"):
        SnapshotMeta.from_json({**meta(Layer.DB).to_json(), "captured_at": 5})
