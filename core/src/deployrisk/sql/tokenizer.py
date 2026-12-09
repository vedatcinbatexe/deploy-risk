"""A lenient PostgreSQL / PL/pgSQL tokenizer.

It follows the PostgreSQL lexer closely enough for three jobs:
- normalizing function bodies for comparison (A3),
- splitting patch files into statements (A4b),
- extracting the objects a body references (A4a).

It never raises: unterminated strings, comments and dollar quotes run to the
end of the input. Input that Postgres itself rejects will be reported by the
shadow database, not here.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Final


class TokenKind(StrEnum):
    WORD = "word"  # keyword or unquoted identifier
    QUOTED_IDENT = "quoted_ident"  # "Foo"
    STRING = "string"  # 'text', E'text', B'0101', X'ff', N'text'
    DOLLAR_STRING = "dollar_string"  # $$text$$, $tag$text$tag$
    NUMBER = "number"
    PARAM = "param"  # $1
    OPERATOR = "operator"  # + - * / < > = ~ ! @ # % ^ & | ` ? and runs of them, :: := ..
    PUNCT = "punct"  # ( ) [ ] , ; . :
    LINE_COMMENT = "line_comment"  # -- …
    BLOCK_COMMENT = "block_comment"  # /* … */ (nestable)
    WHITESPACE = "whitespace"
    OTHER = "other"

    @property
    def is_trivia(self) -> bool:
        """Whitespace and comments: no meaning to Postgres."""
        return self in _TRIVIA


_TRIVIA: Final = frozenset({TokenKind.WHITESPACE, TokenKind.LINE_COMMENT, TokenKind.BLOCK_COMMENT})


@dataclass(frozen=True, slots=True)
class Token:
    kind: TokenKind
    text: str
    line: int  # 1-based line where the token starts
    offset: int  # 0-based character offset in the input

    @property
    def end_line(self) -> int:
        return self.line + self.text.count("\n")

    @property
    def dollar_tag(self) -> str | None:
        """For a DOLLAR_STRING: the delimiter, e.g. "$function$"."""
        if self.kind is not TokenKind.DOLLAR_STRING:
            return None
        m = _DOLLAR_TAG.match(self.text)
        return m.group(0) if m else None

    @property
    def dollar_body(self) -> str | None:
        """For a DOLLAR_STRING: the content between the delimiters."""
        tag = self.dollar_tag
        if tag is None:
            return None
        inner = self.text[len(tag) :]
        return inner[: -len(tag)] if inner.endswith(tag) else inner


_WORD_START: Final = re.compile(r"[A-Za-z_\u0080-￿]")
_WORD: Final = re.compile(r"[A-Za-z_\u0080-￿][A-Za-z0-9_$\u0080-￿]*")
# "1..10" in a PL/pgSQL FOR loop is 1, .., 10, so a "." followed by "." ends the number.
_NUMBER: Final = re.compile(r"(?:\d+(?:\.(?!\.)\d*)?|\.\d+)(?:[eE][+-]?\d+)?")
_PARAM: Final = re.compile(r"\$\d+")
_DOLLAR_TAG: Final = re.compile(r"\$(?:[A-Za-z_\u0080-￿][A-Za-z0-9_\u0080-￿]*)?\$")
_WHITESPACE: Final = re.compile(r"\s+")
_OP_CHARS: Final = frozenset("+-*/<>=~!@#%^&|`?")
_OP_SPECIAL: Final = frozenset("~!@#%^&|`?")
_PUNCT: Final = frozenset("()[],;.:")
_STRING_PREFIXES: Final = frozenset({"e", "b", "x", "n"})
_TWO_CHAR_OPERATORS: Final = frozenset({"::", ":=", ".."})  # cast, PL/pgSQL assign, FOR range


def tokenize(sql: str) -> list[Token]:
    """Split ``sql`` into tokens, including whitespace and comments.

    Concatenating every token's text gives back the input exactly.
    """
    tokens: list[Token] = []
    i, line, n = 0, 1, len(sql)

    def emit(kind: TokenKind, end: int) -> None:
        nonlocal i, line
        text = sql[i:end]
        tokens.append(Token(kind, text, line, i))
        line += text.count("\n")
        i = end

    while i < n:
        c = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        if c.isspace():
            m = _WHITESPACE.match(sql, i)
            emit(TokenKind.WHITESPACE, m.end() if m else i + 1)
        elif c == "-" and nxt == "-":
            end = sql.find("\n", i)
            emit(TokenKind.LINE_COMMENT, n if end == -1 else end)
        elif c == "/" and nxt == "*":
            emit(TokenKind.BLOCK_COMMENT, _block_comment_end(sql, i))
        elif c == "'":
            emit(TokenKind.STRING, _string_end(sql, i + 1, backslash_escapes=False))
        elif c == '"':
            emit(TokenKind.QUOTED_IDENT, _quoted_end(sql, i + 1, '"'))
        elif c == "$":
            if m := _PARAM.match(sql, i):
                emit(TokenKind.PARAM, m.end())
            elif m := _DOLLAR_TAG.match(sql, i):
                tag = m.group(0)
                close = sql.find(tag, m.end())
                emit(TokenKind.DOLLAR_STRING, n if close == -1 else close + len(tag))
            else:
                emit(TokenKind.OTHER, i + 1)
        elif c.isdigit() or (c == "." and nxt.isdigit()):
            m = _NUMBER.match(sql, i)
            emit(TokenKind.NUMBER, m.end() if m else i + 1)
        elif _WORD_START.match(c):
            m = _WORD.match(sql, i)
            end = m.end() if m else i + 1
            word = sql[i:end]
            if word.lower() in _STRING_PREFIXES and end < n and sql[end] == "'":
                escapes = word.lower() == "e"
                emit(TokenKind.STRING, _string_end(sql, end + 1, backslash_escapes=escapes))
            else:
                emit(TokenKind.WORD, end)
        elif c + nxt in _TWO_CHAR_OPERATORS:
            emit(TokenKind.OPERATOR, i + 2)
        elif c in _OP_CHARS:
            emit(TokenKind.OPERATOR, _operator_end(sql, i))
        elif c in _PUNCT:
            emit(TokenKind.PUNCT, i + 1)
        else:
            emit(TokenKind.OTHER, i + 1)
    return tokens


def significant(tokens: list[Token]) -> list[Token]:
    """Tokens without whitespace and comments."""
    return [t for t in tokens if not t.kind.is_trivia]


def _block_comment_end(sql: str, start: int) -> int:
    """Postgres block comments nest: /* a /* b */ c */ is one comment."""
    depth, i, n = 0, start, len(sql)
    while i < n:
        if sql.startswith("/*", i):
            depth += 1
            i += 2
        elif sql.startswith("*/", i):
            depth -= 1
            i += 2
            if depth == 0:
                return i
        else:
            i += 1
    return n


def _string_end(sql: str, i: int, *, backslash_escapes: bool) -> int:
    """``i`` is just after the opening quote. '' is an escaped quote."""
    n = len(sql)
    while i < n:
        c = sql[i]
        if backslash_escapes and c == "\\":
            i += 2
        elif c == "'":
            if i + 1 < n and sql[i + 1] == "'":
                i += 2
            else:
                return i + 1
        else:
            i += 1
    return n


def _quoted_end(sql: str, i: int, quote: str) -> int:
    n = len(sql)
    while i < n:
        if sql[i] == quote:
            if i + 1 < n and sql[i + 1] == quote:
                i += 2
            else:
                return i + 1
        else:
            i += 1
    return n


def _operator_end(sql: str, start: int) -> int:
    """Longest run of operator characters, following the Postgres lexer rules.

    A run stops before a comment start (-- or /*). A multi-character operator
    can't end in + or - unless it contains one of ~!@#%^&|`?, so "x=-1" gives
    the tokens "x", "=", "-", "1".
    """
    i, n = start, len(sql)
    while i < n and sql[i] in _OP_CHARS:
        if i > start and (sql.startswith("--", i) or sql.startswith("/*", i)):
            break
        i += 1
    run = sql[start:i]
    if len(run) > 1 and not (_OP_SPECIAL & set(run)):
        while len(run) > 1 and run[-1] in "+-":
            run = run[:-1]
    return start + len(run)
