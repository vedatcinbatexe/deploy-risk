import pytest

from deployrisk.sql.tokenizer import Token, TokenKind, significant, tokenize

T = TokenKind


def kinds(sql: str) -> list[tuple[TokenKind, str]]:
    return [(t.kind, t.text) for t in significant(tokenize(sql))]


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1;",
        "CREATE FUNCTION f() RETURNS int AS $$ BEGIN RETURN 1; END $$ LANGUAGE plpgsql;",
        "select 'it''s' || E'a\\'b' -- trailing\n/* block /* nested */ still */ x",
        "unterminated 'string",
        "unterminated $tag$ body",
        "unterminated /* comment",
        'odd "quoted""ident" $ ` çok',
        "",
    ],
)
def test_tokens_reassemble_the_input_exactly(sql: str) -> None:
    assert "".join(t.text for t in tokenize(sql)) == sql


def test_basic_statement() -> None:
    assert kinds("SELECT a, b FROM t WHERE x >= 10;") == [
        (T.WORD, "SELECT"),
        (T.WORD, "a"),
        (T.PUNCT, ","),
        (T.WORD, "b"),
        (T.WORD, "FROM"),
        (T.WORD, "t"),
        (T.WORD, "WHERE"),
        (T.WORD, "x"),
        (T.OPERATOR, ">="),
        (T.NUMBER, "10"),
        (T.PUNCT, ";"),
    ]


def test_strings_and_escapes() -> None:
    assert kinds("'it''s'") == [(T.STRING, "'it''s'")]
    assert kinds("E'a\\'b' x") == [(T.STRING, "E'a\\'b'"), (T.WORD, "x")]
    # without the E prefix a backslash is just a character
    assert kinds("'a\\' x") == [(T.STRING, "'a\\'"), (T.WORD, "x")]
    assert kinds("B'0101' X'ff' n'abc'") == [
        (T.STRING, "B'0101'"),
        (T.STRING, "X'ff'"),
        (T.STRING, "n'abc'"),
    ]
    # a word that merely starts with e is not a prefix
    assert kinds("else 'x'") == [(T.WORD, "else"), (T.STRING, "'x'")]


def test_quoted_identifiers() -> None:
    assert kinds('"My ""Table"""') == [(T.QUOTED_IDENT, '"My ""Table"""')]


def test_dollar_quotes_params_and_nesting() -> None:
    sql = "AS $fn$ EXECUTE $q$ SELECT 1 $q$; $fn$ x $1 $$"
    toks = significant(tokenize(sql))
    assert [(t.kind, t.text) for t in toks[:2]] == [
        (T.WORD, "AS"),
        (T.DOLLAR_STRING, "$fn$ EXECUTE $q$ SELECT 1 $q$; $fn$"),
    ]
    assert toks[1].dollar_tag == "$fn$"
    assert toks[1].dollar_body == " EXECUTE $q$ SELECT 1 $q$; "
    assert (toks[3].kind, toks[3].text) == (T.PARAM, "$1")
    assert (toks[4].kind, toks[4].text) == (T.DOLLAR_STRING, "$$")  # unterminated, empty tag
    assert toks[0].dollar_tag is None
    assert toks[0].dollar_body is None


def test_unterminated_dollar_body_runs_to_the_end() -> None:
    (tok,) = significant(tokenize("$x$ abc"))
    assert tok.dollar_body == " abc"


def test_comments() -> None:
    toks = tokenize("a -- one\n/* two /* nested */ still two */ b")
    assert [(t.kind, t.text) for t in toks if t.kind.is_trivia and t.kind is not T.WHITESPACE] == [
        (T.LINE_COMMENT, "-- one"),
        (T.BLOCK_COMMENT, "/* two /* nested */ still two */"),
    ]
    assert kinds("a -- one\n/* two */ b") == [(T.WORD, "a"), (T.WORD, "b")]


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("x::integer", [(T.WORD, "x"), (T.OPERATOR, "::"), (T.WORD, "integer")]),
        ("v := 1", [(T.WORD, "v"), (T.OPERATOR, ":="), (T.NUMBER, "1")]),
        ("1..10", [(T.NUMBER, "1"), (T.OPERATOR, ".."), (T.NUMBER, "10")]),
        ("a||b", [(T.WORD, "a"), (T.OPERATOR, "||"), (T.WORD, "b")]),
        ("a<>b", [(T.WORD, "a"), (T.OPERATOR, "<>"), (T.WORD, "b")]),
        ("x=-1", [(T.WORD, "x"), (T.OPERATOR, "="), (T.OPERATOR, "-"), (T.NUMBER, "1")]),
        ("a @- b", [(T.WORD, "a"), (T.OPERATOR, "@-"), (T.WORD, "b")]),
        ("a=--c\n1", [(T.WORD, "a"), (T.OPERATOR, "="), (T.NUMBER, "1")]),
        ("p => 1", [(T.WORD, "p"), (T.OPERATOR, "=>"), (T.NUMBER, "1")]),
        ("1.5e-3 .5 3.", [(T.NUMBER, "1.5e-3"), (T.NUMBER, ".5"), (T.NUMBER, "3.")]),
        ("t.col", [(T.WORD, "t"), (T.PUNCT, "."), (T.WORD, "col")]),
        (
            "a[1]:b",
            [
                (T.WORD, "a"),
                (T.PUNCT, "["),
                (T.NUMBER, "1"),
                (T.PUNCT, "]"),
                (T.PUNCT, ":"),
                (T.WORD, "b"),
            ],
        ),
        ("$ \\", [(T.OTHER, "$"), (T.OTHER, "\\")]),
    ],
)
def test_operators_numbers_and_punctuation(sql: str, expected: list[tuple[TokenKind, str]]) -> None:
    assert kinds(sql) == expected


def test_line_numbers() -> None:
    toks = significant(tokenize("a\n'multi\nline'\n  b"))
    assert [(t.text, t.line, t.end_line) for t in toks] == [
        ("a", 1, 1),
        ("'multi\nline'", 2, 3),
        ("b", 4, 4),
    ]
    assert toks[2].offset == len("a\n'multi\nline'\n  ")


def test_token_is_a_value() -> None:
    assert Token(T.WORD, "a", 1, 0) == Token(T.WORD, "a", 1, 0)
