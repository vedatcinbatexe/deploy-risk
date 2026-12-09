"""Split a SQL script into statements and say what each one does.

The splitter is built on the tokenizer, so a ``;`` inside a string, a
dollar-quoted function body or a comment never ends a statement. It also
understands ``BEGIN ATOMIC … END`` bodies (SQL-standard functions, PG 14+) and
psql meta-commands (``\\i file.sql``), which are not SQL and are kept as their own
statements so the caller can warn about them.

Classification is deliberately shallow: the statement's action (CREATE, ALTER,
DROP, data change, …) and the object(s) it names. Postgres itself (in the
shadow database) is the judge of whether a statement is valid and of what it
really changes; this only gives each statement a target and a location.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from deployrisk.engine.model import ObjectKind
from deployrisk.sql.tokenizer import Token, TokenKind, tokenize

K = ObjectKind


class Action(StrEnum):
    CREATE = "create"
    REPLACE = "replace"  # CREATE OR REPLACE
    ALTER = "alter"
    DROP = "drop"
    DATA = "data"  # INSERT / UPDATE / DELETE / MERGE / TRUNCATE / COPY
    TRANSACTION = "transaction"  # BEGIN / COMMIT / ROLLBACK / SAVEPOINT …
    SESSION = "session"  # SET / RESET
    META = "meta"  # psql meta-command, not SQL
    OTHER = "other"  # GRANT, COMMENT ON, SELECT, DO, …


@dataclass(frozen=True, slots=True)
class Target:
    """An object a statement names, as written (identifiers folded like Postgres).

    ``kind`` is None when the statement doesn't say (``UPDATE t`` may be a
    table or an updatable view). ``schema`` is None when the name is
    unqualified; the shadow's search_path decides. ``parent`` is the table of
    an index or trigger.
    """

    kind: ObjectKind | None
    schema: str | None
    name: str
    parent: str | None = None
    args: str | None = None  # a routine's argument list as written, without parentheses

    def display(self) -> str:
        qualified = f"{self.schema}.{self.name}" if self.schema else self.name
        if self.parent:
            qualified = f"{qualified} on {self.parent}"
        return f"{qualified}({self.args})" if self.args is not None else qualified


@dataclass(frozen=True, slots=True)
class Statement:
    text: str  # exact source text, from the first token through the closing ";"
    line: int  # 1-based line of the first token
    end_line: int
    action: Action
    targets: tuple[Target, ...] = ()
    keyword: str = ""  # the leading words, e.g. "CREATE OR REPLACE FUNCTION"
    # For UPDATE / DELETE: whether there is a top-level WHERE. None for other statements.
    qualified: bool | None = None

    @property
    def target(self) -> Target | None:
        return self.targets[0] if self.targets else None

    @property
    def is_ddl(self) -> bool:
        return self.action in (Action.CREATE, Action.REPLACE, Action.ALTER, Action.DROP)


# ---------------------------------------------------------------------------------------
def split_statements(sql: str) -> list[Statement]:
    """Split a script into classified statements. Never raises.

    A trailing statement without ``;`` is still returned. Comments between
    statements are not part of any statement.
    """
    tokens = tokenize(sql)
    out: list[Statement] = []
    current: list[Token] = []
    atomic_depth = 0  # inside BEGIN ATOMIC … END
    case_depth = 0  # CASE … END inside an atomic body
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        i += 1
        if tok.kind.is_trivia:
            if current:
                current.append(tok)
            continue
        if not current and tok.text.startswith("\\"):  # psql meta-command: rest of the line
            end = sql.find("\n", tok.offset)
            end = len(sql) if end < 0 else end
            text = sql[tok.offset : end].rstrip()
            out.append(Statement(text, tok.line, tok.line, Action.META, keyword=text.split()[0]))
            while i < len(tokens) and tokens[i].offset < end:
                i += 1
            continue
        current.append(tok)
        if tok.kind is TokenKind.WORD:
            word = tok.text.lower()
            if word == "atomic" and _prev_word(current) == "begin":
                atomic_depth += 1
            elif atomic_depth and word == "case":
                case_depth += 1
            elif atomic_depth and word == "end":
                if case_depth:
                    case_depth -= 1
                else:
                    atomic_depth -= 1
        elif tok.text == ";" and tok.kind is TokenKind.PUNCT and not atomic_depth:
            out.append(_build(sql, current))
            current = []
            case_depth = 0
    if any(not t.kind.is_trivia for t in current):
        out.append(_build(sql, current))
    return out


def _prev_word(tokens: list[Token]) -> str | None:
    for tok in reversed(tokens[:-1]):
        if not tok.kind.is_trivia:
            return tok.text.lower()
    return None


def _build(sql: str, tokens: list[Token]) -> Statement:
    sig = [t for t in tokens if not t.kind.is_trivia]
    first, last = sig[0], sig[-1]
    text = sql[first.offset : last.offset + len(last.text)]
    action, targets, keyword, qualified = _classify(sig)
    return Statement(text, first.line, last.end_line, action, targets, keyword, qualified)


# ---------------------------------------------------------------------------------------
# Classification
_OBJECT_WORDS: Final[dict[str, ObjectKind | None]] = {
    "table": K.TABLE,
    "view": K.VIEW,
    "function": K.FUNCTION,
    "procedure": K.PROCEDURE,
    "trigger": K.TRIGGER,
    "sequence": K.SEQUENCE,
    "type": K.TYPE,
    "domain": K.TYPE,
    "schema": K.SCHEMA,
    "index": K.INDEX,
    # objects we don't snapshot, but still name
    "extension": None,
    "role": None,
    "user": None,
    "policy": None,
    "rule": None,
    "aggregate": None,
    "operator": None,
    "collation": None,
    "publication": None,
    "subscription": None,
    "server": None,
    "event": None,
}
# Modifiers that can sit between CREATE / DROP and the object word.
_MODIFIERS: Final = frozenset(
    {"global", "local", "temp", "temporary", "unlogged", "recursive", "unique", "constraint",
     "trusted", "procedural", "materialized", "foreign", "data", "wrapper"}
)  # fmt: skip
_TRANSACTION_WORDS: Final = frozenset(
    {"begin", "start", "commit", "end", "rollback", "abort", "savepoint", "release", "prepare"}
)

type _Classified = tuple[Action, tuple[Target, ...], str, bool | None]


def _classify(sig: list[Token]) -> _Classified:
    words = [t.text.lower() if t.kind is TokenKind.WORD else None for t in sig]
    head = words[0]
    if head == "with":  # WITH … INSERT/UPDATE/DELETE: classify by the first data verb
        depth = 0
        for j, tok in enumerate(sig):
            depth += {"(": 1, ")": -1}.get(tok.text, 0)
            if depth == 0 and words[j] in ("insert", "update", "delete", "merge"):
                return _classify(sig[j:])
        return Action.OTHER, (), "WITH", None
    if head in ("create", "drop"):
        return _create_or_drop(sig, words)
    if head == "alter":
        return _alter(sig, words)
    if head in ("insert", "merge"):
        j = 2 if len(words) > 1 and words[1] == "into" else 1
        target = _name_at(sig, j)
        qualified = True if head == "merge" else None
        return Action.DATA, _just(target), head.upper(), qualified
    if head in ("update", "delete", "truncate", "copy"):
        return _data(sig, words)
    if head in _TRANSACTION_WORDS:
        return Action.TRANSACTION, (), (head or "").upper(), None
    if head in ("set", "reset"):
        return Action.SESSION, (), (head or "").upper(), None
    keyword = (head or sig[0].text).upper()
    return Action.OTHER, (), keyword, None


def _create_or_drop(sig: list[Token], words: list[str | None]) -> _Classified:
    drop = words[0] == "drop"
    j = 1
    replace = False
    if words[j : j + 2] == ["or", "replace"]:
        replace, j = True, j + 2
    kind_word = None
    while j < len(words):
        w = words[j]
        if w in _OBJECT_WORDS:
            kind_word = w
            j += 1
            break
        if w not in _MODIFIERS:
            break
        j += 1
    leading = " ".join(t.text.upper() for t in sig[:j])
    if kind_word is None:
        return Action.OTHER, (), leading, None
    kind = _OBJECT_WORDS[kind_word]
    if kind is K.VIEW and "materialized" in words[1:j]:
        kind = K.MATERIALIZED_VIEW
    if kind_word == "event" and _word(sig, j) == "trigger":  # not a table trigger
        j += 1
        leading += " TRIGGER"
    while j < len(words) and words[j] in ("concurrently", "if", "not", "exists"):
        j += 1
    action = Action.DROP if drop else Action.REPLACE if replace else Action.CREATE

    if drop:
        targets: list[Target] = []
        while (target := _name_at(sig, j, kind)) is not None:
            j = _skip_name(sig, j)
            if kind in (K.FUNCTION, K.PROCEDURE) and _text(sig, j) == "(":
                args, j = _parens(sig, j)
                target = Target(kind, target.schema, target.name, args=args)
            if kind is K.TRIGGER and _word(sig, j) == "on":
                parent = _name_at(sig, j + 1)
                target = _with_parent(target, parent)
                j = _skip_name(sig, j + 1)
            targets.append(target)
            if _text(sig, j) != ",":
                break
            j += 1
        return action, tuple(targets), leading, None

    if kind is K.INDEX:
        # CREATE INDEX [name] ON [ONLY] table …: the name is optional
        name = None if _word(sig, j) == "on" else _name_at(sig, j, kind)
        on = _find_word(sig, "on", j)
        parent = _name_at(sig, on + 1 + (_word(sig, on + 1) == "only")) if on >= 0 else None
        target = _with_parent(name or Target(kind, None, ""), parent)
        return action, _just(target if target.name else None), leading, None
    target = _name_at(sig, j, kind)
    if target is not None and kind in (K.FUNCTION, K.PROCEDURE):
        end = _skip_name(sig, j)
        if _text(sig, end) == "(":
            args, _ = _parens(sig, end)
            target = Target(kind, target.schema, target.name, args=args)
    if target is not None and kind is K.TRIGGER:
        on = _find_word(sig, "on", j)
        parent = _name_at(sig, on + 1) if on >= 0 else None
        target = _with_parent(target, parent)
    if target is not None and kind is K.SCHEMA:
        target = Target(K.SCHEMA, target.name, target.name)
    return action, _just(target), leading, None


def _alter(sig: list[Token], words: list[str | None]) -> _Classified:
    j = 1
    kind_word = None
    while j < len(words):
        w = words[j]
        if w in _OBJECT_WORDS:
            kind_word = w
            j += 1
            break
        if w not in _MODIFIERS:
            break
        j += 1
    leading = " ".join(t.text.upper() for t in sig[:j])
    if kind_word is None:
        return Action.OTHER, (), leading, None
    kind = _OBJECT_WORDS[kind_word]
    if kind is K.VIEW and "materialized" in words[1:j]:
        kind = K.MATERIALIZED_VIEW
    while j < len(words) and words[j] in ("if", "exists", "only"):
        j += 1
    target = _name_at(sig, j, kind)
    if target is not None and kind is K.SCHEMA:
        target = Target(K.SCHEMA, target.name, target.name)
    if target is not None and kind in (K.FUNCTION, K.PROCEDURE):
        end = _skip_name(sig, j)
        if _text(sig, end) == "(":
            args, _ = _parens(sig, end)
            target = Target(kind, target.schema, target.name, args=args)
    if target is not None and kind is K.TRIGGER and _word(sig, _skip_name(sig, j)) == "on":
        target = _with_parent(target, _name_at(sig, _skip_name(sig, j) + 1))
    return Action.ALTER, _just(target), leading, None


def _data(sig: list[Token], words: list[str | None]) -> _Classified:
    head = words[0] or ""
    j = 1
    if head == "delete" and _word(sig, j) == "from":
        j += 1
    if head == "truncate" and _word(sig, j) == "table":
        j += 1
    if _word(sig, j) == "only":
        j += 1
    targets: list[Target] = []
    while (target := _name_at(sig, j)) is not None:
        targets.append(target)
        j = _skip_name(sig, j)
        if head != "truncate" or _text(sig, j) != ",":
            break
        j += 1
    qualified: bool | None = None
    if head in ("update", "delete"):
        qualified = _find_word(sig, "where", j) >= 0
    elif head == "truncate":
        qualified = False
    return Action.DATA, tuple(targets), head.upper(), qualified


# --- token helpers ---------------------------------------------------------------------
def _text(sig: list[Token], j: int) -> str | None:
    return sig[j].text if 0 <= j < len(sig) else None


def _word(sig: list[Token], j: int) -> str | None:
    if 0 <= j < len(sig) and sig[j].kind is TokenKind.WORD:
        return sig[j].text.lower()
    return None


def _ident(tok: Token) -> str | None:
    if tok.kind is TokenKind.WORD:
        return tok.text.lower()
    if tok.kind is TokenKind.QUOTED_IDENT and len(tok.text) >= 2 and tok.text.endswith('"'):
        return tok.text[1:-1].replace('""', '"')
    return None


def _name_parts(sig: list[Token], j: int) -> list[str]:
    parts: list[str] = []
    while j < len(sig) and (part := _ident(sig[j])) is not None:
        parts.append(part)
        if _text(sig, j + 1) != ".":
            break
        j += 2
    return parts


def _skip_name(sig: list[Token], j: int) -> int:
    count = len(_name_parts(sig, j))
    return j + max(2 * count - 1, 0)


def _name_at(sig: list[Token], j: int, kind: ObjectKind | None = None) -> Target | None:
    parts = _name_parts(sig, j)
    if not parts:
        return None
    schema = parts[-2] if len(parts) >= 2 else None
    return Target(kind, schema, parts[-1])


def _with_parent(target: Target, parent: Target | None) -> Target:
    if parent is None:
        return target
    # an index lives in its table's schema; a trigger has no schema of its own
    schema = parent.schema if target.kind in (K.TRIGGER, K.INDEX) else target.schema
    return Target(target.kind, schema, target.name, parent=parent.name, args=target.args)


def _just(target: Target | None) -> tuple[Target, ...]:
    return (target,) if target is not None else ()


def _parens(sig: list[Token], j: int) -> tuple[str, int]:
    """Text between the parentheses opening at ``j`` (normalized spacing), and the index after."""
    depth = 0
    parts: list[str] = []
    for k in range(j, len(sig)):
        text = sig[k].text
        if text == "(":
            depth += 1
            if depth == 1:
                continue
        elif text == ")":
            depth -= 1
            if depth == 0:
                return _join(parts), k + 1
        parts.append(text)
    return _join(parts), len(sig)


def _join(parts: list[str]) -> str:
    return " ".join(parts).replace(" ,", ",").replace("( ", "(").replace(" )", ")")


def _find_word(sig: list[Token], word: str, start: int) -> int:
    """Index of the first top-level ``word`` at or after ``start``, or -1."""
    depth = 0
    for k in range(start, len(sig)):
        text = sig[k].text
        if text == "(":
            depth += 1
        elif text == ")":
            depth -= 1
        elif depth == 0 and sig[k].kind is TokenKind.WORD and text.lower() == word:
            return k
    return -1
