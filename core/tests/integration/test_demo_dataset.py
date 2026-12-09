"""Guards the demo dataset: the seeded drift must be exactly what demo/EXPECTED.md says."""

import pytest

from deployrisk.connectors.postgres import PgConnection as Conn

pytestmark = pytest.mark.integration

ROUTINES_SQL = """
SELECT p.oid::regprocedure::text, md5(pg_get_functiondef(p.oid))
FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname IN ('loyalty', 'reporting', 'public') AND p.prokind IN ('f', 'p')
  AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = p.oid AND d.deptype = 'e')
"""
VIEWS_SQL = """
SELECT c.oid::regclass::text, md5(pg_get_viewdef(c.oid))
FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind = 'v' AND n.nspname IN ('loyalty', 'reporting')
"""
COLUMNS_SQL = """
SELECT a.attrelid::regclass::text || '.' || a.attname, format_type(a.atttypid, a.atttypmod)
FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE c.relkind = 'r' AND n.nspname = 'loyalty' AND a.attnum > 0 AND NOT a.attisdropped
"""


def _objects(conn: Conn, sql: str) -> dict[str, str]:
    with conn.cursor() as cur:
        cur.execute(sql)
        return {str(k): str(v) for k, v in cur.fetchall()}


def _diff(a: dict[str, str], b: dict[str, str]) -> set[str]:
    return {k for k in a.keys() | b.keys() if a.get(k) != b.get(k)}


def test_routines_differ_exactly_as_documented(test_db: Conn, prod_db: Conn) -> None:
    assert _diff(_objects(test_db, ROUTINES_SQL), _objects(prod_db, ROUTINES_SQL)) == {
        # RELEASE-142
        "loyalty.campaign_bonus(integer,numeric,integer)",
        "loyalty.calc_points(bigint,numeric,text)",
        "loyalty.points_expiring(timestamp with time zone)",
        # D1: test-only WIP
        "loyalty.get_tier_multiplier(bigint)",
        # D3: prod-only hotfix
        "loyalty.post_transaction(bigint,numeric,text)",
    }


def test_views_differ_exactly_as_documented(test_db: Conn, prod_db: Conn) -> None:
    assert _diff(_objects(test_db, VIEWS_SQL), _objects(prod_db, VIEWS_SQL)) == {
        "loyalty.v_active_campaigns",  # RELEASE-142
        "reporting.v_daily_points",  # D2: test-only WIP
    }


def test_columns_differ_exactly_as_documented(test_db: Conn, prod_db: Conn) -> None:
    assert _diff(_objects(test_db, COLUMNS_SQL), _objects(prod_db, COLUMNS_SQL)) == {
        "loyalty.campaign.max_bonus_points",
    }


def test_baseline_differs_from_prod_only_by_the_hotfix(prod_db: Conn, baseline_db: Conn) -> None:
    assert _diff(_objects(prod_db, ROUTINES_SQL), _objects(baseline_db, ROUTINES_SQL)) == {
        "loyalty.post_transaction(bigint,numeric,text)",
    }
    assert _diff(_objects(prod_db, VIEWS_SQL), _objects(baseline_db, VIEWS_SQL)) == set()
