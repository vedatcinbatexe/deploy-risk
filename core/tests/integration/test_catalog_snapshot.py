"""The catalog reader against the demo databases (roadmap A4a)."""

import pytest

from deployrisk.connectors.postgres import PgConnection
from deployrisk.connectors.postgres_catalog import CatalogOptions, snapshot_database
from deployrisk.engine.model import (
    Edge,
    EdgeKind,
    Layer,
    ObjectKey,
    ObjectKind,
    Snapshot,
    SnapshotDiff,
)

pytestmark = pytest.mark.integration
K = ObjectKind
CALC = ObjectKey(K.FUNCTION, "loyalty", "calc_points(bigint,numeric,text)")
BONUS = ObjectKey(K.FUNCTION, "loyalty", "campaign_bonus(integer,numeric,integer)")
POST = ObjectKey(K.PROCEDURE, "loyalty", "post_transaction(bigint,numeric,text)")
TXN = ObjectKey(K.TABLE, "loyalty", "txn")
CAMPAIGN = ObjectKey(K.TABLE, "loyalty", "campaign")


@pytest.fixture(scope="module")
def test_snap(test_db: PgConnection) -> Snapshot:
    return snapshot_database(test_db, environment="test")


@pytest.fixture(scope="module")
def prod_snap(prod_db: PgConnection) -> Snapshot:
    return snapshot_database(prod_db, environment="prod")


def test_reads_every_kind_of_demo_object(test_snap: Snapshot) -> None:
    assert test_snap.meta.layer is Layer.DB
    assert {k.name for k in test_snap.of_kind(K.SCHEMA)} == {"loyalty", "reporting", "public"}
    assert {k.name for k in test_snap.of_kind(K.TABLE)} == {
        "tier", "member", "account", "point_rule", "campaign", "txn",
    }  # fmt: skip
    assert {k.name for k in test_snap.of_kind(K.VIEW)} == {
        "v_member_summary", "v_active_campaigns", "v_daily_points",
    }  # fmt: skip
    assert CALC in test_snap
    assert BONUS in test_snap
    assert POST in test_snap
    assert ObjectKey(K.TRIGGER, "loyalty", "account.trg_account_tier") in test_snap
    assert ObjectKey(K.COLUMN, "loyalty", "campaign.max_bonus_points") in test_snap
    assert test_snap[CALC].metadata["language"] == "plpgsql"
    assert test_snap[CALC].metadata["returns"] == "integer"


def test_edges_from_catalog_and_bodies(test_snap: Snapshot) -> None:
    edges = test_snap.edges
    assert Edge(POST, CALC, EdgeKind.CALLS) in edges
    assert Edge(POST, TXN, EdgeKind.WRITES) in edges  # INSERT INTO loyalty.txn (…)
    assert Edge(CALC, BONUS, EdgeKind.CALLS) in edges
    assert Edge(CALC, CAMPAIGN, EdgeKind.READS) in edges
    assert Edge(ObjectKey(K.VIEW, "reporting", "v_daily_points"), TXN, EdgeKind.READS) in edges
    trigger = ObjectKey(K.TRIGGER, "loyalty", "account.trg_account_tier")
    assert {e.dst.name for e in test_snap.edges_from(trigger)} == {"refresh_member_tier()"}
    assert all("unresolved" not in v.metadata for _, v in test_snap.items())


def test_prod_to_test_diff_is_the_demo_story(prod_snap: Snapshot, test_snap: Snapshot) -> None:
    diff = SnapshotDiff.between(prod_snap, test_snap)
    assert {str(k) for k in diff.added} == {
        "function:loyalty.points_expiring(timestamp with time zone)",
        "function:loyalty.campaign_bonus(integer,numeric,integer)",
        "column:loyalty.campaign.max_bonus_points",
        "constraint:loyalty.campaign.ck_campaign_max_bonus_pos",
    }
    assert not diff.removed
    assert {str(k) for k in diff.changed} == {
        "function:loyalty.calc_points(bigint,numeric,text)",  # RELEASE-142
        "view:loyalty.v_active_campaigns",  # RELEASE-142
        "function:loyalty.get_tier_multiplier(bigint)",  # LOY-977 WIP
        "view:reporting.v_daily_points",  # RPT-310 WIP
        "procedure:loyalty.post_transaction(bigint,numeric,text)",  # INC-5521 prod hotfix
    }


def test_baseline_equals_the_base_scripts(baseline_db: PgConnection, prod_snap: Snapshot) -> None:
    baseline = snapshot_database(baseline_db, environment="baseline")
    diff = SnapshotDiff.between(baseline, prod_snap)
    assert {str(k) for k in diff.all} == {"procedure:loyalty.post_transaction(bigint,numeric,text)"}


def test_snapshot_is_deterministic_and_round_trips(
    test_db: PgConnection, test_snap: Snapshot
) -> None:
    again = snapshot_database(test_db, environment="test")
    assert not SnapshotDiff.between(test_snap, again)
    assert again.edges == test_snap.edges
    assert Snapshot.from_json(test_snap.to_json()).edges == test_snap.edges


def test_schema_filter(test_db: PgConnection) -> None:
    only = snapshot_database(test_db, environment="test", options=CatalogOptions(["reporting"]))
    assert {k.namespace for k in only} == {"reporting"}
