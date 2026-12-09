import pytest

from deployrisk.connectors.postgres_catalog import (
    BodyReference,
    _NameIndex,
    extract_body_references,
)
from deployrisk.engine.model import EdgeKind, ObjectKey, ObjectKind

K = ObjectKind
CALC = ObjectKey(K.FUNCTION, "loyalty", "calc_points(bigint,numeric,text)")
BONUS = ObjectKey(K.FUNCTION, "loyalty", "campaign_bonus(integer,numeric,integer)")
TXN = ObjectKey(K.TABLE, "loyalty", "txn")
ACCOUNT = ObjectKey(K.TABLE, "loyalty", "account")
AUDIT = ObjectKey(K.TABLE, "public", "audit_log")
SUMMARY = ObjectKey(K.VIEW, "loyalty", "v_member_summary")
INDEX = _NameIndex.build(
    [CALC, BONUS, TXN, ACCOUNT, AUDIT, SUMMARY, ObjectKey(K.SCHEMA, "reporting", "reporting")],
    types=[("loyalty", "tier_code")],
)


def refs(body: str) -> tuple[set[tuple[str, EdgeKind]], set[str]]:
    found = extract_body_references(body, own_schema="loyalty", index=INDEX)
    return {(str(r.target), r.kind) for r in found.resolved}, set(found.unresolved)


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("v := loyalty.calc_points(1, 2, 'x');", {(str(CALC), EdgeKind.CALLS)}),
        ("v := LOYALTY.Campaign_Bonus(a, b, c);", {(str(BONUS), EdgeKind.CALLS)}),
        ('v := "loyalty"."campaign_bonus"(a, b, c);', {(str(BONUS), EdgeKind.CALLS)}),
        ("v := campaign_bonus(a, b, c);", {(str(BONUS), EdgeKind.CALLS)}),  # own schema
        ("SELECT sum(points) FROM loyalty.txn", {(str(TXN), EdgeKind.READS)}),
        (
            "SELECT 1 FROM txn t JOIN account a ON true",
            {(str(TXN), EdgeKind.READS), (str(ACCOUNT), EdgeKind.READS)},
        ),
        (
            "INSERT INTO loyalty.txn (account_id, points) VALUES (1, 2)",
            {(str(TXN), EdgeKind.WRITES)},
        ),
        ("UPDATE loyalty.account SET balance = 0", {(str(ACCOUNT), EdgeKind.WRITES)}),
        ("DELETE FROM txn WHERE id = 1", {(str(TXN), EdgeKind.WRITES)}),
        ("TRUNCATE loyalty.txn", {(str(TXN), EdgeKind.WRITES)}),
        ("INSERT INTO audit_log VALUES (1)", {(str(AUDIT), EdgeKind.WRITES)}),  # public
        ("SELECT * FROM loyalty.v_member_summary", {(str(SUMMARY), EdgeKind.READS)}),
    ],
)
def test_resolved_references(body: str, expected: set[tuple[str, EdgeKind]]) -> None:
    assert refs(body) == (expected, set())


@pytest.mark.parametrize(
    "body",
    [
        "v := greatest(a, b); x := coalesce(y, 0);",  # built-ins
        "SELECT t.points, c.bonus FROM unknown_table t",  # aliases, unknown unqualified table
        "v := r.calc_points;",  # record field, not a schema
        "v := txn;",  # a variable that happens to share a table's name
        "EXECUTE 'SELECT * FROM loyalty.missing'",  # dynamic SQL is not analyzed
        "-- loyalty.calc_points(1)\nRETURN 1;",  # comments
        "v := 'loyalty.txn';",  # strings
        "v := x::loyalty.tier_code;",  # a known type
    ],
)
def test_things_that_are_not_references(body: str) -> None:
    assert refs(body) == (set(), set())


def test_unresolved_qualified_references_are_reported() -> None:
    assert refs("v := loyalty.points_expiring(now()); SELECT * FROM loyalty.ghost") == (
        set(),
        {"loyalty.points_expiring()", "loyalty.ghost"},
    )


def test_set_returning_function_in_from() -> None:
    assert refs("SELECT * FROM loyalty.calc_points(1, 2, 'x')") == (
        {(str(CALC), EdgeKind.CALLS)},
        set(),
    )


def test_reference_is_a_value() -> None:
    assert BodyReference(TXN, EdgeKind.READS) == BodyReference(TXN, EdgeKind.READS)
