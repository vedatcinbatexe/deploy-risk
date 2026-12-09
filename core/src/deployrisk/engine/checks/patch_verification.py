"""Patch Verification: is the release what was tested? (ARCHITECTURE §4.1)

DB (T = test, P = prod, R = the shadow):
- PATCH_OBJECT_DIFFERS  release-set object that exists in T, but R ≠ T;
- PATCH_OBJECT_MISSING  in T, not in P or R, and a release object references it;
- PATCH_OBJECT_EXTRA    the patch creates or changes an object T doesn't have;
- PATCH_WRONG_TARGET    an EXTRA object that is a T object under another schema,
                        name or signature;
- PROD_CHANGE_REVERTED  (with a baseline) the patch replaces an object prod changed.

Code (R = the release ref):
- UNTESTED_CODE         release-set file whose commits include one never on test;
- MISSING_MODULE        a release file imports a module that exists in T but not R;
- PROD_CHANGE_REVERTED  release-set file touched by a prod-only commit.
"""

from __future__ import annotations

import difflib
from collections.abc import Iterator, Sequence
from typing import Final

from deployrisk.connectors.git import Commit, touched_files
from deployrisk.connectors.shadow import Status
from deployrisk.connectors.typescript import candidate_paths
from deployrisk.engine.checks.inputs import (
    CodeRelease,
    DbRelease,
    Release,
    is_relation,
    is_routine,
    routine_base,
)
from deployrisk.engine.findings import Finding, FindingCode, SourceLocation
from deployrisk.engine.jsonutil import JsonValue
from deployrisk.engine.model import ObjectKey, ObjectKind, ObjectVersion, Snapshot
from deployrisk.engine.normalize.sql import diff_bodies, format_diff, normalize_body

K = ObjectKind
C = FindingCode
_HEADER_FIELDS: Final = ("arguments", "returns", "language", "volatility", "security_definer",
                         "strict", "config")  # fmt: skip


def check_patch_verification(release: Release) -> list[Finding]:
    findings: list[Finding] = []
    if release.db is not None:
        findings += check_db(release.db)
    if release.code is not None:
        findings += check_code(release.code)
    return findings


# =======================================================================================
# Database
def check_db(db: DbRelease) -> list[Finding]:
    return [*_differs(db), *_missing(db), *_extra(db), *_db_prod_reverted(db)]


def _differs(db: DbRelease) -> Iterator[Finding]:
    for key in sorted(db.release_set):
        tested = db.test.get(key)
        if tested is None:
            continue  # not on test: EXTRA, or nothing to compare
        released = db.release.get(key)
        if released is not None and released.same_as(tested):
            continue
        evidence: dict[str, JsonValue] = {"diff": _version_diff(key, tested, released)}
        failed = _failed_statement(db, key)
        if released is None:
            message = f"{key.display()} is on test, but the patch removes it"
        elif failed is not None:
            message = (
                f"{key.display()} doesn't match the tested version: the statement that "
                "should change it failed"
            )
            evidence["statement_failed"] = failed
        else:
            message = f"{key.display()} in the patch differs from the tested version"
        if released is not None and is_routine(key):
            header = _header_changes(tested, released)
            if header:
                evidence["header_changes"] = header
        yield Finding.create(
            C.PATCH_OBJECT_DIFFERS, key, message, location=db.location(key), evidence=evidence
        )


def _failed_statement(db: DbRelease, key: ObjectKey) -> str | None:
    applied = db.targeted.get(key)
    if applied is None or applied.status is not Status.FAILED or applied.error is None:
        return None
    return applied.error.message


def _missing(db: DbRelease) -> Iterator[Finding]:
    """Objects on test only, that something the release ships needs."""
    absent = {k for k in db.test if k not in db.prod and k not in db.release}
    if not absent:
        return
    routines: dict[str, list[ObjectKey]] = {}
    relations: dict[str, ObjectKey] = {}
    for key in absent:
        if is_routine(key):
            routines.setdefault(routine_base(key), []).append(key)
        elif is_relation(key):
            relations[f"{key.namespace}.{key.name}"] = key

    referrers: dict[ObjectKey, set[ObjectKey]] = {}
    for key in db.release_set:
        version = db.release.get(key)
        unresolved = version.metadata.get("unresolved") if version is not None else None
        if not isinstance(unresolved, list):
            continue
        for ref in unresolved:
            name = str(ref)
            if name.endswith("()"):
                targets = routines.get(name[:-2], [])
            else:
                targets = [relations[name]] if name in relations else routines.get(name, [])
            for target in targets:
                referrers.setdefault(target, set()).add(key)
    for key in db.release_set:  # edges that already point at a test-only object
        for edge in db.release.edges_from(key):
            if edge.dst in absent:
                referrers.setdefault(edge.dst, set()).add(key)

    for target, refs in sorted(referrers.items()):
        names = sorted(r.display() for r in refs)
        message = (
            f"{target.display()} is on test but not in prod, the patch doesn't create it, "
            f"and {', '.join(names)} needs it"
        )
        first = sorted(refs)[0]
        yield Finding.create(
            C.PATCH_OBJECT_MISSING, target, message,
            path=(first, target), location=db.location(first),
            evidence={"referenced_by": list[JsonValue](names)},
        )  # fmt: skip


def _extra(db: DbRelease) -> Iterator[Finding]:
    """Objects the patch creates or changes that test doesn't have."""
    created = {k for k in db.changes.added | db.changes.changed if k not in db.test}
    lost = [k for k in db.test if k not in db.release]  # T objects R lacks
    for key in sorted(created):
        if key.parent is not None and key.parent in created:
            continue  # the columns of an extra table aren't news
        counterpart = _counterpart(key, db.release[key], lost, db.test)
        location = db.location(key)
        if counterpart is not None:
            yield Finding.create(
                C.PATCH_WRONG_TARGET, key,
                f"{key.display()} looks like the tested {counterpart.display()} "
                f"under another {_what_differs(key, counterpart)}",
                path=(counterpart,), location=location,
                evidence={"tested_as": counterpart.display()},
            )  # fmt: skip
        else:
            yield Finding.create(
                C.PATCH_OBJECT_EXTRA, key,
                f"the patch creates {key.display()}, which was never on test",
                location=location,
            )  # fmt: skip


def _counterpart(
    key: ObjectKey, version: ObjectVersion, lost: Sequence[ObjectKey], test: Snapshot
) -> ObjectKey | None:
    """The T object this extra one most likely meant to be."""
    candidates = [k for k in lost if k.kind is key.kind]
    base = key.name.partition("(")[0]
    for k in candidates:  # same name, another schema
        if k.name == key.name and k.namespace != key.namespace:
            return k
    for k in candidates:  # same routine, another signature
        if is_routine(key) and k.namespace == key.namespace and k.name.partition("(")[0] == base:
            return k
    for k in candidates:  # same definition, another name
        if test[k].same_as(version) and (k.parent == key.parent):
            return k
    return None


def _what_differs(key: ObjectKey, other: ObjectKey) -> str:
    if key.namespace != other.namespace:
        return "schema"
    if is_routine(key) and key.name.partition("(")[0] == other.name.partition("(")[0]:
        return "signature"
    return "name"


def _db_prod_reverted(db: DbRelease) -> Iterator[Finding]:
    """The patch replaces an object that prod changed since the baseline."""
    if db.baseline is None:
        return
    for key in sorted(db.changes.changed | db.changes.removed):
        prod, base = db.prod.get(key), db.baseline.get(key)
        if prod is None or base is None or prod.same_as(base):
            continue
        if (tested := db.test.get(key)) is not None and tested.same_as(prod):
            continue  # test had prod's version too: it was tested on top of it
        yield Finding.create(
            C.PROD_CHANGE_REVERTED, key,
            f"the patch replaces {key.display()}, which was changed directly on prod "
            "since the baseline; that change would be lost",
            location=db.location(key),
            evidence={"diff": _version_diff(key, prod, db.release.get(key))},
        )  # fmt: skip


def _version_diff(key: ObjectKey, old: ObjectVersion, new: ObjectVersion | None) -> str:
    """A readable diff: normalized bodies for routines, plain text for the rest."""
    old_text, new_text = old.text or "", (new.text or "") if new is not None else ""
    if is_routine(key):
        lines = diff_bodies(normalize_body(old_text), normalize_body(new_text))
        return format_diff(lines, "tested", "patch")
    rows = difflib.unified_diff(
        old_text.splitlines(), new_text.splitlines(), "tested", "patch", lineterm="", n=2
    )
    return "\n".join(rows) + "\n" if old_text != new_text else ""


def _header_changes(old: ObjectVersion, new: ObjectVersion) -> dict[str, JsonValue]:
    changes: dict[str, JsonValue] = {}
    for name in _HEADER_FIELDS:
        before, after = old.metadata.get(name), new.metadata.get(name)
        if before != after:
            changes[name] = {"tested": before, "patch": after}
    return changes


# =======================================================================================
# Code
def check_code(code: CodeRelease) -> list[Finding]:
    return [*_untested(code), *_missing_modules(code), *_code_prod_reverted(code)]


def _untested(code: CodeRelease) -> Iterator[Finding]:
    by_file = touched_files(code.untested_commits)
    for key in sorted(code.release_set):
        released, tested = code.release.get(key), code.test.get(key)
        if released is not None and released.same_as(tested):
            continue
        commits = by_file.get(key.name, [])
        if not commits:
            continue  # R ≠ T only because test has more (drift, not untested code)
        subjects = ", ".join(f'"{c.subject}"' for c in commits)
        yield Finding.create(
            C.UNTESTED_CODE, key,
            f"{key.name} contains changes that were never on test: {subjects}",
            location=SourceLocation(key.name),
            evidence={"commits": _commit_evidence(commits)},
        )  # fmt: skip


def _missing_modules(code: CodeRelease) -> Iterator[Finding]:
    test_files = {k.name for k in code.test.of_kind(K.FILE)}
    release_files = {k.name for k in code.release.of_kind(K.FILE)}
    added_on_test = touched_files(code.test_only_commits)
    for key in sorted(code.release_set):
        version = code.release.get(key)
        unresolved = version.metadata.get("unresolved_imports") if version is not None else None
        if not isinstance(unresolved, list):
            continue
        for entry in unresolved:
            if not isinstance(entry, dict):
                continue
            base = str(entry.get("unresolved", ""))
            module = next((p for p in candidate_paths(base) if p in test_files), None)
            if module is None or module in release_files:
                continue  # not on test either: a broken import, not a missing release file
            line = entry.get("line")
            commits = added_on_test.get(module, [])
            message = f"{key.name} imports {module}, which is on test but not in the release"
            if commits:
                message += f" (left out: {', '.join(repr(c.subject) for c in commits)})"
            target = ObjectKey(K.FILE, "", module)
            yield Finding.create(
                C.MISSING_MODULE, target, message,
                path=(key, target),
                location=SourceLocation(key.name, line if isinstance(line, int) else None),
                evidence={"imported_by": key.name, "spec": str(entry.get("spec", "")),
                          "commits": _commit_evidence(commits)},
            )  # fmt: skip


def _code_prod_reverted(code: CodeRelease) -> Iterator[Finding]:
    by_file = touched_files(code.prod_only_commits)
    for key in sorted(code.release_set):
        commits = by_file.get(key.name, [])
        if not commits:
            continue
        subjects = ", ".join(f'"{c.subject}"' for c in commits)
        yield Finding.create(
            C.PROD_CHANGE_REVERTED, key,
            f"the release would undo prod-only changes to {key.name}: {subjects}",
            location=SourceLocation(key.name),
            evidence={"commits": _commit_evidence(commits)},
        )  # fmt: skip


def _commit_evidence(commits: Sequence[Commit]) -> list[JsonValue]:
    return [
        {"sha": c.sha, "subject": c.subject, "author": c.author, "date": c.date} for c in commits
    ]
