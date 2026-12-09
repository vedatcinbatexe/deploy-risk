"""Normalization against bodies read from a live catalog (pg_proc.prosrc)."""

import pytest

from deployrisk.connectors.postgres import PgConnection
from deployrisk.engine.normalize.sql import diff_bodies, normalize_body
from tests.sql_files import DEMO, bodies

pytestmark = pytest.mark.integration


def prosrc(conn: PgConnection, signature: str) -> str:
    with conn.cursor() as cur:
        cur.execute("SELECT prosrc FROM pg_proc WHERE oid = %s::regprocedure", [signature])
        row = cur.fetchone()
    assert row is not None
    return str(row[0])


def test_catalog_stores_bodies_exactly_as_written(test_db: PgConnection) -> None:
    """The premise of A3: prosrc is the text between the dollar quotes, untouched."""
    written = bodies(DEMO / "test_changes" / "10_release_campaign_cap.sql")
    stored = prosrc(test_db, "loyalty.campaign_bonus(integer,numeric,integer)")
    assert stored == written["loyalty.campaign_bonus"]


def test_good_patch_matches_test_catalog(test_db: PgConnection) -> None:
    patch = bodies(DEMO / "patches" / "good" / "02_campaign_bonus.sql")["loyalty.campaign_bonus"]
    stored = prosrc(test_db, "loyalty.campaign_bonus(integer,numeric,integer)")
    assert stored != patch  # different text…
    assert normalize_body(stored).same_as(normalize_body(patch))  # …same meaning


def test_flawed_patch_differs_from_test_catalog(test_db: PgConnection) -> None:
    patch = bodies(DEMO / "patches" / "flawed" / "02_calc_points.sql")["loyalty.calc_points"]
    stored = normalize_body(prosrc(test_db, "loyalty.calc_points(bigint,numeric,text)"))
    changes = [d for d in diff_bodies(stored, normalize_body(patch)) if d.op != " "]
    assert [(d.op, d.text) for d in changes] == [("-", "order by c.bonus_multiplier desc")]


def test_drift_is_a_real_difference(test_db: PgConnection, prod_db: PgConnection) -> None:
    sig = "loyalty.get_tier_multiplier(bigint)"
    on_test, on_prod = normalize_body(prosrc(test_db, sig)), normalize_body(prosrc(prod_db, sig))
    assert not on_test.same_as(on_prod)
    added = [d.text for d in diff_bodies(on_prod, on_test) if d.op == "+"]
    assert "if extract(month from now()) = 12 then" in added
