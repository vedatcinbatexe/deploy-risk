"""Environment Consistency: will it run on prod? (ARCHITECTURE §4.2)

DB (from the shadow run and the P → R catalog diff):
- SYNTAX_ERROR / UNRESOLVED_DEPENDENCY / STATEMENT_FAILED  a patch statement failed,
  classified by SQLSTATE; also UNRESOLVED_DEPENDENCY for a release routine whose
  body names something that doesn't exist in R (unless PATCH_OBJECT_MISSING
  already reports that object);
- DESTRUCTIVE_CHANGE  objects or columns dropped, a column type narrowed, NOT NULL
  without a default on an existing table, TRUNCATE, UPDATE / DELETE without WHERE;
- SIGNATURE_CHANGE    a routine's arguments changed while something still calls it;
- DATA_CHANGE         the other data statements, listed for the reviewer.

Cross-layer and code:
- CODE_DB_MISMATCH    release code names a DB object that doesn't exist in R;
- CONFIG_MISSING      a release file reads a config key prod doesn't define
                      (BLOCKER without a fallback in the code, MEDIUM with one);
- DEPENDENCY_CHANGE   npm packages added, removed, or with a new major version.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import Final

from deployrisk.connectors.shadow import AppliedStatement, Status
from deployrisk.engine.checks.inputs import (
    DbRelease,
    Release,
    is_relation,
    is_routine,
    matching_keys,
    routine_base,
)
from deployrisk.engine.findings import Finding, FindingCode, Severity, SourceLocation
from deployrisk.engine.jsonutil import JsonValue
from deployrisk.engine.model import EdgeKind, Layer, ObjectKey, ObjectKind, ObjectVersion
from deployrisk.sql.statements import Action

K = ObjectKind
C = FindingCode
SYNTAX_STATES: Final = frozenset({"42601"})  # syntax_error
UNRESOLVED_STATES: Final = frozenset({
    "42P01",  # undefined_table
    "42703",  # undefined_column
    "42883",  # undefined_function
    "42704",  # undefined_object
    "3F000",  # invalid_schema_name
    "42P02",  # undefined_parameter
})  # fmt: skip
_DROPPABLE: Final = frozenset({
    K.TABLE, K.VIEW, K.MATERIALIZED_VIEW, K.FUNCTION, K.PROCEDURE, K.INDEX, K.SEQUENCE, K.TYPE,
    K.SCHEMA, K.COLUMN, K.TRIGGER,
})  # fmt: skip
_INTEGER_WIDTH: Final = {"smallint": 2, "integer": 4, "bigint": 8}
_TEXTUAL: Final = re.compile(r"^(character varying|varchar|character|char)(\((\d+)\))?$")
_NUMERIC: Final = re.compile(r"^numeric(\((\d+)(,(\d+))?\))?$")


def check_consistency(release: Release, *, reported: Iterable[Finding] = ()) -> list[Finding]:
    """``reported``: Patch Verification findings (their MISSING objects fold in body references)."""
    missing = {_qualified(f.subject) for f in reported if f.code is C.PATCH_OBJECT_MISSING}
    findings: list[Finding] = []
    if release.db is not None:
        findings += _statement_failures(release.db)
        findings += _unresolved_bodies(release.db, missing)
        findings += _destructive_and_data(release.db)
        findings += _signature_changes(release, release.db)
    findings += _code_db_mismatch(release)
    findings += _config_missing(release)
    findings += _dependency_changes(release)
    return findings


def _qualified(key: ObjectKey) -> str:
    return routine_base(key) if is_routine(key) else f"{key.namespace}.{key.name}"


# =======================================================================================
# Statement failures
def failure_code(sqlstate: str) -> FindingCode:
    if sqlstate in SYNTAX_STATES:
        return C.SYNTAX_ERROR
    if sqlstate in UNRESOLVED_STATES:
        return C.UNRESOLVED_DEPENDENCY
    return C.STATEMENT_FAILED


def _statement_failures(db: DbRelease) -> Iterator[Finding]:
    for applied in db.statements:
        if applied.status is not Status.FAILED or applied.error is None:
            continue
        error, item = applied.error, applied.statement
        evidence: dict[str, JsonValue] = {
            "sqlstate": error.sqlstate,
            "error": error.message,
            "statement": item.statement.text,
        }
        if error.detail:
            evidence["detail"] = error.detail
        if error.hint:
            evidence["hint"] = error.hint
        yield Finding.create(
            failure_code(error.sqlstate), _subject(db, applied),
            f"{item.file}:{error.line}: {error.message}",
            layer=Layer.DB, location=SourceLocation(item.file, error.line), evidence=evidence,
        )  # fmt: skip


def _subject(db: DbRelease, applied: AppliedStatement) -> ObjectKey:
    """The object a statement is about, or its file when it names none we know."""
    universe = db.release.keys() | db.test.keys() | db.prod.keys()
    for target in applied.statement.statement.targets:
        keys = sorted(matching_keys(target, universe))
        if keys:
            return keys[0]
    return ObjectKey(K.FILE, "", applied.statement.file)


def _unresolved_bodies(db: DbRelease, folded: set[str]) -> Iterator[Finding]:
    for key in sorted(db.release_set):
        version = db.release.get(key)
        refs = version.metadata.get("unresolved") if version is not None else None
        if not isinstance(refs, list):
            continue
        for ref in sorted(str(r) for r in refs):
            if ref.removesuffix("()") in folded:
                continue  # PATCH_OBJECT_MISSING already explains it
            yield Finding.create(
                C.UNRESOLVED_DEPENDENCY, key,
                f"{key.display()} references {ref}, which doesn't exist after the patch",
                location=db.location(key), evidence={"reference": ref},
            )  # fmt: skip


# =======================================================================================
# Destructive and data changes
def _destructive_and_data(db: DbRelease) -> Iterator[Finding]:
    seen: set[tuple[ObjectKey, str]] = set()

    def emit(code: FindingCode, key: ObjectKey, reason: str, location: SourceLocation | None,
             **evidence: JsonValue) -> Iterator[Finding]:  # fmt: skip
        if (key, reason) in seen:
            return
        seen.add((key, reason))
        yield Finding.create(code, key, f"{key.display()}: {reason}", layer=Layer.DB,
                             location=location,
                             evidence={"reason": reason, **evidence})  # fmt: skip

    # catalog: what R lost or narrowed compared to P
    removed = db.changes.removed
    for key in sorted(removed):
        if key.kind not in _DROPPABLE or (key.parent is not None and key.parent in removed):
            continue
        what = "column dropped" if key.kind is K.COLUMN else f"{key.kind.value} dropped"
        yield from emit(C.DESTRUCTIVE_CHANGE, key, what, db.location(key))
    for key in sorted(db.changes.changed | db.changes.added):
        if key.kind is not K.COLUMN:
            continue
        before, after = db.prod.get(key), db.release[key]
        if before is not None and _narrowed(before, after):
            yield from emit(C.DESTRUCTIVE_CHANGE, key, "column type narrowed", db.location(key),
                            before=_type_of(before), after=_type_of(after))  # fmt: skip
        if _requires_values(before, after, table_existed=key.parent in db.prod):
            reason = "NOT NULL without a default on an existing table"
            yield from emit(C.DESTRUCTIVE_CHANGE, key, reason, db.location(key))

    # statements: data changes
    universe = db.release.keys() | db.prod.keys()
    for applied in db.statements:
        stmt = applied.statement.statement
        if stmt.action is not Action.DATA:
            continue
        location = SourceLocation(applied.statement.file, stmt.line)
        keys = [k for t in stmt.targets for k in sorted(matching_keys(t, universe))] or [
            ObjectKey(K.FILE, "", applied.statement.file)
        ]
        for key in keys:
            if stmt.qualified is False:
                truncate = stmt.keyword == "TRUNCATE"
                reason = "TRUNCATE" if truncate else f"{stmt.keyword} without WHERE"
                yield from emit(C.DESTRUCTIVE_CHANGE, key, reason, location, statement=stmt.text)
            else:
                yield from emit(C.DATA_CHANGE, key, f"{stmt.keyword} statement", location,
                                statement=stmt.text)  # fmt: skip


def _type_of(version: ObjectVersion) -> str:
    """The column type at the start of a column version's text ("integer not null …")."""
    text = version.text or ""
    for marker in (" collate ", " not null", " default ", " generated "):
        index = text.find(marker)
        if index >= 0:
            text = text[:index]
    return text.strip()


def _narrowed(before: ObjectVersion, after: ObjectVersion) -> bool:
    """A type change that can lose data. Known widenings are not destructive."""
    old, new = _type_of(before), _type_of(after)
    if old == new or new == "text":
        return False
    if old in _INTEGER_WIDTH and new in _INTEGER_WIDTH:
        return _INTEGER_WIDTH[new] < _INTEGER_WIDTH[old]
    if old in _INTEGER_WIDTH and new.startswith(("numeric", "bigint")):
        return False
    old_text, new_text = _TEXTUAL.match(old), _TEXTUAL.match(new)
    if old_text and new_text:
        old_len, new_len = old_text.group(3), new_text.group(3)
        return new_len is not None and (old_len is None or int(new_len) < int(old_len))
    old_num, new_num = _NUMERIC.match(old), _NUMERIC.match(new)
    if old_num and new_num:
        if new_num.group(2) is None:
            return False  # unconstrained numeric holds everything
        if old_num.group(2) is None:
            return True
        old_p, old_s = int(old_num.group(2)), int(old_num.group(4) or 0)
        new_p, new_s = int(new_num.group(2)), int(new_num.group(4) or 0)
        return new_s < old_s or (new_p - new_s) < (old_p - old_s)
    return True  # an unrelated type: conversion may fail or lose data


def _requires_values(
    before: ObjectVersion | None, after: ObjectVersion, *, table_existed: bool
) -> bool:
    """NOT NULL without a default, added to existing rows: fails or forces a backfill."""
    text = after.text or ""
    if "not null" not in text or " default " in text or "generated" in text:
        return False
    if before is None:
        return table_existed  # a new column on an existing table
    return "not null" not in (before.text or "")  # SET NOT NULL on an existing column


# =======================================================================================
# Signatures
def _signature_changes(release: Release, db: DbRelease) -> Iterator[Finding]:
    gone = [k for k in db.changes.removed if is_routine(k)]
    if not gone:
        return
    new_by_base: dict[str, list[ObjectKey]] = {}
    for key in db.changes.added:
        if is_routine(key):
            new_by_base.setdefault(routine_base(key), []).append(key)
    callers_of = _callers(release, db)
    for old in sorted(gone):
        replacements = sorted(new_by_base.get(routine_base(old), []))
        callers = sorted(
            {c for k in (old, *replacements) for c in callers_of.get(k, set())}, key=str
        )
        if not callers:
            continue
        names = [c.display() for c in callers]
        if replacements:
            message = (
                f"{old.display()} now takes ({_args(replacements[0])}); "
                f"check its callers pass the new arguments: {', '.join(names)}"
            )
        else:
            message = f"{old.display()} is dropped, but {', '.join(names)} still call it"
        yield Finding.create(
            C.SIGNATURE_CHANGE, old, message,
            layer=Layer.DB, path=(callers[0], old), location=db.location(old),
            evidence={"callers": list[JsonValue](names),
                      "replaced_by": list[JsonValue]([r.display() for r in replacements])},
        )  # fmt: skip


def _args(key: ObjectKey) -> str:
    return key.name.partition("(")[2].removesuffix(")")


def _callers(release: Release, db: DbRelease) -> dict[ObjectKey, set[ObjectKey]]:
    """Who calls each routine: DB bodies in P and R, and code (R and T code links)."""
    callers: dict[ObjectKey, set[ObjectKey]] = {}
    edges = [*db.prod.edges, *db.release.edges]
    for links in (release.release_links, release.test_links):
        if links is not None:
            edges += links.edges
    for edge in edges:
        removed_caller = edge.src in db.changes.removed
        if edge.kind is EdgeKind.CALLS and is_routine(edge.dst) and not removed_caller:
            callers.setdefault(edge.dst, set()).add(edge.src)
    return callers


# =======================================================================================
# Cross-layer
def _code_db_mismatch(release: Release) -> Iterator[Finding]:
    links = release.release_links
    if links is None:
        return
    others = _names_elsewhere(release)
    for ref in links.unresolved:
        file = ObjectKey(K.FILE, "", ref.file)
        what = "calls" if ref.call else "reads"
        message = f"{ref.file} {what} {ref.name}, which doesn't exist in the DB after the patch"
        hint = others.get(ref.name.rpartition(".")[2], [])
        evidence: dict[str, JsonValue] = {"name": ref.name, "call": ref.call}
        if hint:
            message += f" (found as {', '.join(hint)})"
            evidence["found_as"] = list[JsonValue](hint)
        yield Finding.create(
            C.CODE_DB_MISMATCH, file, message,
            layer=Layer.CODE, location=SourceLocation(ref.file, ref.line or None),
            evidence=evidence,
        )  # fmt: skip


def _names_elsewhere(release: Release) -> dict[str, list[str]]:
    """object name → where R has it, for "did you mean" hints."""
    out: dict[str, list[str]] = {}
    if release.db is None:
        return out
    for key in release.db.release:
        if is_routine(key):
            out.setdefault(key.name.partition("(")[0], []).append(routine_base(key))
        elif is_relation(key):
            out.setdefault(key.name, []).append(f"{key.namespace}.{key.name}")
    return {name: sorted(set(found)) for name, found in out.items()}


def _config_missing(release: Release) -> Iterator[Finding]:
    code, config = release.code, release.config
    if code is None or config is None:
        return
    seen: set[tuple[ObjectKey, ObjectKey]] = set()
    for file in sorted(code.release_set):
        version = code.release.get(file)
        reads = version.metadata.get("config_reads") if version is not None else None
        if not isinstance(reads, list):
            continue
        for read in reads:
            if not isinstance(read, dict):
                continue
            key = ObjectKey(K.CONFIG, "", str(read.get("key", "")))
            if key in config.prod or (file, key) in seen:
                continue
            seen.add((file, key))
            fallback = bool(read.get("fallback"))
            line = read.get("line")
            in_test = key in config.test
            where = "not defined in prod" if in_test else "defined in neither prod nor test"
            message = (
                f"{key.name} is read by {file.name} "
                + ("with a fallback" if fallback else "without a fallback")
                + f", and it's {where}"
            )
            yield Finding.create(
                C.CONFIG_MISSING, key, message,
                severity=Severity.MEDIUM if fallback else None, path=(file, key),
                location=SourceLocation(file.name, line if isinstance(line, int) else None),
                evidence={"read_by": file.name, "fallback": fallback, "in_test": in_test},
            )  # fmt: skip


def _dependency_changes(release: Release) -> Iterator[Finding]:
    code = release.code
    if code is None:
        return
    prod = {k: v for k, v in code.prod.items() if k.kind is K.PACKAGE}
    new = {k: v for k, v in code.release.items() if k.kind is K.PACKAGE}
    for key in sorted(prod.keys() | new.keys()):
        before, after = prod.get(key), new.get(key)
        if before is not None and after is not None:
            if _major(before.text) == _major(after.text):
                continue
            change = "major"
            message = f"{key.display()} {before.text} → {after.text} (new major version)"
        elif after is not None:
            change, message = "added", f"{key.display()} added, {after.text}"
        elif before is not None:
            change, message = "removed", f"{key.display()} removed (was {before.text})"
        evidence: dict[str, JsonValue] = {
            "change": change,
            "before": before.text if before is not None else None,
            "after": after.text if after is not None else None,
        }
        yield Finding.create(
            C.DEPENDENCY_CHANGE, key, message,
            location=SourceLocation("package.json"), evidence=evidence,
        )  # fmt: skip


def _major(version: str | None) -> str | None:
    match = re.search(r"\d+", version or "")
    return match.group(0) if match else version
