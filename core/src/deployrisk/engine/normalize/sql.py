"""Normalization of SQL and PL/pgSQL function bodies.

Postgres stores a function body (``pg_proc.prosrc``) exactly as it was written,
so the same function deployed from two differently formatted scripts has two
different bodies. Before comparing, we reduce a body to its meaning:

- comments are removed (configurable);
- whitespace and line breaks don't matter;
- keywords and unquoted identifiers are lower-cased (Postgres folds them);
- a quoted identifier that Postgres would fold anyway ("v_rate") is unquoted;
- string literals, quoted identifiers with capitals, numbers and nested
  dollar-quoted strings are kept exactly: their content matters.

Two bodies are *the same* when their ``canonical`` text (the normalized tokens,
joined by single spaces except around punctuation) is equal. ``lines`` keeps
the normalized tokens grouped by their original line, so a diff can point at
the line in the source.

Not normalized (on purpose, for now): type aliases (``int`` vs ``integer``),
number formats (``1.0`` vs ``1.00``), redundant parentheses. Each of those can
change meaning or needs a parser; they would show up as real differences.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import Final, Literal

from deployrisk.engine.model import content_hash
from deployrisk.sql.tokenizer import Token, TokenKind, tokenize

_FOLDABLE_IDENT: Final = re.compile(r"[a-z_][a-z0-9_$]*")


@dataclass(frozen=True, slots=True)
class NormalizeOptions:
    strip_comments: bool = True
    fold_case: bool = True


DEFAULT_OPTIONS: Final = NormalizeOptions()


@dataclass(frozen=True, slots=True)
class NormalizedLine:
    number: int  # 1-based line number in the original body
    text: str  # the line's normalized tokens, joined by single spaces


@dataclass(frozen=True, slots=True)
class NormalizedBody:
    canonical: str
    lines: tuple[NormalizedLine, ...]

    @property
    def hash(self) -> str:
        return content_hash(self.canonical)

    def same_as(self, other: NormalizedBody) -> bool:
        return self.canonical == other.canonical


def normalize_token(token: Token, options: NormalizeOptions = DEFAULT_OPTIONS) -> str | None:
    """The normalized text of one token, or None if it carries no meaning."""
    kind = token.kind
    if kind is TokenKind.WHITESPACE:
        return None
    if kind in (TokenKind.LINE_COMMENT, TokenKind.BLOCK_COMMENT):
        return None if options.strip_comments else " ".join(token.text.split())
    if kind is TokenKind.WORD:
        return token.text.lower() if options.fold_case else token.text
    if kind is TokenKind.QUOTED_IDENT and options.fold_case:
        inner = token.text[1:-1] if token.text.endswith('"') and len(token.text) > 1 else ""
        if _FOLDABLE_IDENT.fullmatch(inner):
            return inner
    if kind is TokenKind.STRING and options.fold_case and token.text[0] in "EeBbXxNn":
        return token.text[0].upper() + token.text[1:]  # e'…' and E'…' are the same literal
    return token.text


def normalize_body(body: str, options: NormalizeOptions = DEFAULT_OPTIONS) -> NormalizedBody:
    by_line: dict[int, list[_Part]] = {}
    parts: list[_Part] = []
    for token in tokenize(body):
        text = normalize_token(token, options)
        if text is None:
            continue
        part = _Part(token.kind, text)
        parts.append(part)
        by_line.setdefault(token.line, []).append(part)
    lines = tuple(NormalizedLine(n, _render(ps)) for n, ps in sorted(by_line.items()))
    return NormalizedBody(_render(parts), lines)


@dataclass(frozen=True, slots=True)
class _Part:
    kind: TokenKind
    text: str


_NAME_KINDS: Final = frozenset({TokenKind.WORD, TokenKind.QUOTED_IDENT})
_NO_SPACE_BEFORE: Final = frozenset({",", ";", ")", "]"})
_NO_SPACE_AFTER: Final = frozenset({"(", "["})


def _render(parts: list[_Part]) -> str:
    """Join tokens with single spaces, except where no space is conventional.

    Spaces are only dropped next to punctuation that can never merge with a
    neighbour into a different token, so two different token sequences never
    render the same: "c.rate" (qualified name), "least(a, b);", "a[1]".
    """
    out: list[str] = []
    prev: _Part | None = None
    for part in parts:
        if prev is not None and _space_between(prev, part):
            out.append(" ")
        out.append(part.text)
        prev = part
    return "".join(out)


def _space_between(prev: _Part, cur: _Part) -> bool:
    if cur.kind is TokenKind.PUNCT and cur.text in _NO_SPACE_BEFORE:
        return False
    if prev.kind is TokenKind.PUNCT and prev.text in _NO_SPACE_AFTER:
        return False
    if cur.kind is TokenKind.PUNCT and cur.text in {".", "(", "["} and prev.kind in _NAME_KINDS:
        return False  # qualified names and calls: c.rate, least(a, b), arr[1]
    return not (
        prev.kind is TokenKind.PUNCT
        and prev.text == "."
        and (cur.kind in _NAME_KINDS or cur.text == "*")
    )


# --- diffs -----------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class DiffLine:
    op: Literal[" ", "-", "+"]
    text: str
    old_line: int | None  # line number in the old body (for " " and "-")
    new_line: int | None  # line number in the new body (for " " and "+")


def diff_bodies(old: NormalizedBody, new: NormalizedBody, context: int = 2) -> list[DiffLine]:
    """Line diff of two normalized bodies, with original line numbers.

    Empty when the bodies are the same. Hunks are separated by a DiffLine with
    op " ", text "…" and no line numbers.
    """
    if old.same_as(new):
        return []
    a = [line.text for line in old.lines]
    b = [line.text for line in new.lines]
    matcher = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    out: list[DiffLine] = []
    for group in matcher.get_grouped_opcodes(context):
        if out:
            out.append(DiffLine(" ", "…", None, None))
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                out.extend(
                    DiffLine(" ", a[i], old.lines[i].number, new.lines[j].number)
                    for i, j in zip(range(i1, i2), range(j1, j2), strict=True)
                )
                continue
            out.extend(DiffLine("-", a[i], old.lines[i].number, None) for i in range(i1, i2))
            out.extend(DiffLine("+", b[j], None, new.lines[j].number) for j in range(j1, j2))
    return out


def format_diff(lines: list[DiffLine], old_label: str = "tested", new_label: str = "patch") -> str:
    """Render a diff for reports::

    --- tested
    +++ patch
      24   24    and now() between c.starts_at and c.ends_at
      25       - order by c.bonus_multiplier desc
      26   25    limit 1;
    """
    if not lines:
        return ""

    def num(n: int | None) -> str:
        return f"{n:>4}" if n is not None else "    "

    rows = [f"--- {old_label}", f"+++ {new_label}"]
    rows.extend(f"{num(d.old_line)} {num(d.new_line)} {d.op} {d.text}" for d in lines)
    return "\n".join(rows) + "\n"
