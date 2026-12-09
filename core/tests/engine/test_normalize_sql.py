"""Golden tests for function-body normalization (roadmap A3)."""

import pytest

from deployrisk.engine.normalize.sql import (
    DiffLine,
    NormalizeOptions,
    diff_bodies,
    format_diff,
    normalize_body,
)
from tests.sql_files import DEMO, bodies

# (description, a, b): a and b must normalize to the same body
SAME = [
    ("keyword case", "BEGIN RETURN 1; END", "begin return 1; end"),
    (
        "identifier case",
        "SELECT Base_Rate FROM Loyalty.Point_Rule",
        "select base_rate from loyalty.point_rule",
    ),
    ("indentation", "BEGIN\n    RETURN 1;\nEND", "BEGIN\n  RETURN 1;\nEND"),
    ("tabs vs spaces", "IF x THEN\n\tRETURN 1;\nEND IF;", "IF x THEN\n    RETURN 1;\nEND IF;"),
    ("trailing whitespace", "RETURN 1;   \n", "RETURN 1;\n"),
    ("blank lines", "BEGIN\n\n\nRETURN 1;\nEND", "BEGIN\nRETURN 1;\nEND"),
    ("CRLF line endings", "BEGIN\r\nRETURN 1;\r\nEND", "BEGIN\nRETURN 1;\nEND"),
    ("leading/trailing newlines", "\nBEGIN RETURN 1; END\n", "BEGIN RETURN 1; END"),
    ("line comment", "RETURN 1; -- the answer", "RETURN 1;"),
    ("comment-only line", "BEGIN\n  -- explain\n  RETURN 1;\nEND", "BEGIN\n  RETURN 1;\nEND"),
    ("block comment", "RETURN /* why */ 1;", "RETURN 1;"),
    ("nested block comment", "RETURN /* a /* b */ c */ 1;", "RETURN 1;"),
    ("multi-line block comment", "/*\n header\n*/\nBEGIN END", "BEGIN END"),
    ("space before paren", "least (a, b)", "least(a, b)"),
    ("space after comma", "f(a,b,c)", "f(a, b, c)"),
    ("spaces around operators", "v:=a*b+1", "v := a * b + 1"),
    ("spaces around cast", "x :: integer", "x::integer"),
    ("statement split over lines", "SELECT a\n  FROM t\n WHERE b", "SELECT a FROM t WHERE b"),
    ("foldable quoted identifier", 'SELECT "v_rate" FROM t', "SELECT v_rate FROM t"),
    ("E-string prefix case", "RAISE NOTICE e'a\\n'", "RAISE NOTICE E'a\\n'"),
    ("function call case", "RETURN GREATEST(v_bonus, 0);", "RETURN greatest(v_bonus, 0);"),
    ("comment inside IF", "IF a THEN -- cap\n x := 1; END IF;", "IF a THEN x := 1; END IF;"),
    ("comment between tokens", "a/**/+/**/b", "a + b"),
    (
        "sql function body",
        "\n    SELECT coalesce(sum(t.points), 0)\n      FROM loyalty.txn t\n",
        "SELECT COALESCE(SUM(t.points), 0) FROM loyalty.txn t",
    ),
]

# (description, a, b): a and b must NOT normalize to the same body
DIFFERENT = [
    ("string literal case", "RAISE EXCEPTION 'Amount'", "RAISE EXCEPTION 'amount'"),
    ("string literal spacing", "x := 'a  b'", "x := 'a b'"),
    ("quoted identifier with capitals", 'SELECT "Rate" FROM t', "SELECT rate FROM t"),
    ("number scale", "v := 1.00", "v := 1.0"),
    ("missing clause", "SELECT a FROM t ORDER BY a LIMIT 1", "SELECT a FROM t LIMIT 1"),
    ("different operator", "IF a >= b THEN", "IF a > b THEN"),
    ("different argument", "least(v_bonus, p_cap)", "least(v_bonus, v_cap)"),
    ("comment-looking text in a string", "x := '-- not a comment'", "x := ''"),
    ("nested dollar string content", "EXECUTE $q$SELECT A$q$", "EXECUTE $q$select a$q$"),
    ("parameter number", "RETURN $1", "RETURN $2"),
    ("token boundary", "a := b-1", "a := b - - 1"),
    ("statement order", "x := 1; y := 2;", "y := 2; x := 1;"),
]


@pytest.mark.parametrize(("desc", "a", "b"), SAME, ids=[d for d, _, _ in SAME])
def test_style_only_differences_normalize_away(desc: str, a: str, b: str) -> None:
    na, nb = normalize_body(a), normalize_body(b)
    assert na.canonical == nb.canonical, desc
    assert na.hash == nb.hash
    assert diff_bodies(na, nb) == []


@pytest.mark.parametrize(("desc", "a", "b"), DIFFERENT, ids=[d for d, _, _ in DIFFERENT])
def test_real_differences_are_kept(desc: str, a: str, b: str) -> None:
    na, nb = normalize_body(a), normalize_body(b)
    assert na.canonical != nb.canonical, desc
    assert na.hash != nb.hash
    assert diff_bodies(na, nb) != []


def test_there_are_at_least_30_golden_pairs() -> None:
    assert len(SAME) + len(DIFFERENT) >= 30


@pytest.mark.parametrize(
    ("body", "rendered"),
    [
        ("SELECT c.Rate, t.* FROM loyalty.t", "select c.rate, t.* from loyalty.t"),
        ("least( a , b ) ;", "least(a, b);"),
        ("a [ 1 ]", "a[1]"),
        ('"MyTable" . col', '"MyTable".col'),
        ("x . 5", "x. 5"),  # not "x.5": a "." before a number keeps its space
        ("x .5", "x .5"),  # the number .5
        ("WHERE (a OR b)", "where(a or b)"),
        ("v := 1 .. 10", "v := 1 .. 10"),
    ],
)
def test_rendering_is_compact_but_unambiguous(body: str, rendered: str) -> None:
    assert normalize_body(body).canonical == rendered


def test_options_can_keep_comments_and_case() -> None:
    a, b = "RETURN 1; -- v2", "RETURN 1; -- v3"
    assert normalize_body(a).same_as(normalize_body(b))
    keep = NormalizeOptions(strip_comments=False)
    assert not normalize_body(a, keep).same_as(normalize_body(b, keep))
    assert normalize_body("/* a\n  b */", keep).canonical == "/* a b */"

    exact = NormalizeOptions(fold_case=False)
    assert not normalize_body("RETURN X", exact).same_as(normalize_body("return x", exact))
    assert normalize_body('"v_rate"', exact).canonical == '"v_rate"'


def test_lines_keep_original_numbers() -> None:
    body = normalize_body("\nDECLARE\n  -- note\n  v int;\n\nBEGIN\n  RETURN v;\nEND;\n")
    assert [(ln.number, ln.text) for ln in body.lines] == [
        (2, "declare"),
        (4, "v int;"),
        (6, "begin"),
        (7, "return v;"),
        (8, "end;"),
    ]


def test_diff_points_at_original_lines() -> None:
    old = normalize_body("BEGIN\n  a := 1;\n  b := 2;\n  c := 3;\nEND")
    new = normalize_body("BEGIN\n\n  a := 1;\n  c := 3;\nEND")
    assert diff_bodies(old, new, context=1) == [
        DiffLine(" ", "a := 1;", 2, 3),
        DiffLine("-", "b := 2;", 3, None),
        DiffLine(" ", "c := 3;", 4, 4),
    ]


def test_diff_separates_hunks_and_formats() -> None:
    old = normalize_body("\n".join(f"x{i} := {i};" for i in range(1, 21)))
    new = normalize_body(
        "\n".join(f"x{i} := {i * 10 if i in (3, 18) else i};" for i in range(1, 21))
    )
    lines = diff_bodies(old, new, context=1)
    assert DiffLine(" ", "…", None, None) in lines
    assert [d.op for d in lines].count("-") == 2
    text = format_diff(lines, "test", "patch")
    assert text.startswith("--- test\n+++ patch\n")
    assert "   3      - x3 := 3;" in text
    assert "        3 + x3 := 30;" in text
    assert format_diff([]) == ""


# --- the demo's real functions ----------------------------------------------------------
TESTED = bodies(DEMO / "test_changes" / "10_release_campaign_cap.sql")


def test_demo_good_patch_bodies_match_the_tested_ones() -> None:
    good = {
        **bodies(DEMO / "patches" / "good" / "02_campaign_bonus.sql"),
        **bodies(DEMO / "patches" / "good" / "03_calc_points.sql"),
        **bodies(DEMO / "patches" / "good" / "05_points_expiring.sql"),
    }
    assert set(good) == {"loyalty.campaign_bonus", "loyalty.calc_points", "loyalty.points_expiring"}
    # campaign_bonus differs in text (comments, case, indentation) but not in meaning
    assert good["loyalty.campaign_bonus"] != TESTED["loyalty.campaign_bonus"]
    for name, body in good.items():
        assert normalize_body(body).same_as(normalize_body(TESTED[name])), name


def test_demo_flawed_calc_points_differs_and_the_diff_shows_why() -> None:
    flawed = bodies(DEMO / "patches" / "flawed" / "02_calc_points.sql")["loyalty.calc_points"]
    tested, patched = normalize_body(TESTED["loyalty.calc_points"]), normalize_body(flawed)
    assert not tested.same_as(patched)

    lines = diff_bodies(tested, patched)
    assert [(d.op, d.text) for d in lines if d.op != " "] == [
        ("-", "order by c.bonus_multiplier desc")
    ]
    (removed,) = [d for d in lines if d.op == "-"]
    original = TESTED["loyalty.calc_points"].splitlines()[(removed.old_line or 0) - 1]
    assert original.strip() == "ORDER BY c.bonus_multiplier DESC"
