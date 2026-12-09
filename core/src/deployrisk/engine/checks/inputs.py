"""What the checks look at: one release, per layer, as plain data.

Checks never call a database or git themselves. The analysis runner (A9)
collects these inputs with the connectors; tests build them directly.

Notation (ARCHITECTURE §4): **T** = test, **P** = prod, **R** = prod after the
release (the release ref for code, the shadow for the DB), **B** = the prod
baseline (optional, DB only).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from typing import Final

from deployrisk.connectors.code import CodeDbLinks
from deployrisk.connectors.coverage import Coverage
from deployrisk.connectors.git import Commit, unmatched
from deployrisk.connectors.shadow import AppliedStatement
from deployrisk.engine.findings import SourceLocation
from deployrisk.engine.model import ObjectKey, ObjectKind, Snapshot, SnapshotDiff
from deployrisk.sql.statements import Target

K = ObjectKind
DEFAULT_SCHEMA: Final = "public"  # where an unqualified name lands on a default search_path
_ROUTINES: Final = frozenset({K.FUNCTION, K.PROCEDURE})
_RELATIONS: Final = frozenset({K.TABLE, K.VIEW, K.MATERIALIZED_VIEW, K.SEQUENCE})


@dataclass(frozen=True)
class DbRelease:
    test: Snapshot
    prod: Snapshot
    release: Snapshot  # the shadow: prod + the SQL patch
    statements: Sequence[AppliedStatement] = ()
    baseline: Snapshot | None = None

    @cached_property
    def changes(self) -> SnapshotDiff:
        """What the patch changed on prod: R vs P."""
        return SnapshotDiff.between(self.prod, self.release)

    @cached_property
    def targeted(self) -> dict[ObjectKey, AppliedStatement]:
        """Every existing object a statement names (first statement wins), failed ones included."""
        universe = self.release.keys() | self.test.keys() | self.prod.keys()
        found: dict[ObjectKey, AppliedStatement] = {}
        for applied in self.statements:
            for target in applied.statement.statement.targets:
                for key in sorted(matching_keys(target, universe)):
                    found.setdefault(key, applied)
        return found

    @cached_property
    def release_set(self) -> frozenset[ObjectKey]:
        """R ≠ P, plus every object a patch statement targets (ARCHITECTURE §4)."""
        return frozenset(self.changes.all) | frozenset(self.targeted)

    def location(self, key: ObjectKey) -> SourceLocation | None:
        """The patch file and line that creates or changes ``key`` (or its parent)."""
        for candidate in (key, key.parent):
            if candidate is not None and candidate in self.targeted:
                item = self.targeted[candidate].statement
                return SourceLocation(item.file, item.statement.line)
        return None


@dataclass(frozen=True)
class CodeRelease:
    test: Snapshot
    prod: Snapshot
    release: Snapshot  # the release ref
    # Commit lists by side, as GitRepo.commits(exclude, include) returns them.
    release_not_in_test: Sequence[Commit] = ()  # T..R
    test_not_in_release: Sequence[Commit] = ()  # R..T
    prod_not_in_release: Sequence[Commit] = ()  # R..P
    release_not_in_prod: Sequence[Commit] = ()  # P..R
    prod_not_in_test: Sequence[Commit] = ()  # T..P (for PROD_ONLY_CHANGE)
    test_not_in_prod: Sequence[Commit] = ()  # P..T

    @cached_property
    def changes(self) -> SnapshotDiff:
        return SnapshotDiff.between(self.prod, self.release, kinds={K.FILE})

    @cached_property
    def release_set(self) -> frozenset[ObjectKey]:
        """Files where R ≠ P."""
        return frozenset(self.changes.all)

    @cached_property
    def untested_commits(self) -> list[Commit]:
        """Release commits whose change was never on test (cherry-picks count as tested)."""
        return unmatched(self.release_not_in_test, self.test_not_in_release)

    @cached_property
    def test_only_commits(self) -> list[Commit]:
        return unmatched(self.test_not_in_release, self.release_not_in_test)

    @cached_property
    def prod_only_commits(self) -> list[Commit]:
        """Prod commits whose change the release doesn't contain."""
        return unmatched(self.prod_not_in_release, self.release_not_in_prod)

    @cached_property
    def prod_not_on_test(self) -> list[Commit]:
        """Prod commits whose change test never had (hotfixes)."""
        return unmatched(self.prod_not_in_test, self.test_not_in_prod)


@dataclass(frozen=True)
class ConfigRelease:
    """Config doesn't change in the MVP: R = P. Digests share one run key."""

    test: Snapshot
    prod: Snapshot


@dataclass(frozen=True)
class TestEvidence:
    """What the tests exercised (roadmap B2). Each side is None when it wasn't provided,
    so an absent report never turns into "nothing is tested"."""

    __test__ = False  # not a pytest test class

    # repo path → lines the release added or changed compared with prod (source files only)
    changed_lines: Mapping[str, frozenset[int]] = field(default_factory=dict)
    coverage: Coverage | None = None
    db_tests: Mapping[ObjectKey, tuple[str, ...]] | None = None  # object → test files
    db_test_files: tuple[str, ...] = ()
    sources: Mapping[str, str] = field(default_factory=dict)  # changed files at the release ref


@dataclass(frozen=True)
class Release:
    """One analysis: either layer may be absent (code-only or DB-only release)."""

    name: str
    db: DbRelease | None = None
    code: CodeRelease | None = None
    config: ConfigRelease | None = None
    # code → DB links (connectors.code.link_code_to_db): R code with the shadow, T code with T
    release_links: CodeDbLinks | None = None
    test_links: CodeDbLinks | None = None
    tests: TestEvidence | None = None


# ---------------------------------------------------------------------------------------
def matching_keys(target: Target, universe: Iterable[ObjectKey]) -> set[ObjectKey]:
    """The objects a statement target can mean.

    Unqualified names are taken to be in ``public``. A routine matches every
    overload with that name: the argument list as written ("p_before
    timestamptz") can't be compared to catalog types without a parser.
    Index and trigger targets match the child of their table.
    """
    schema = target.schema or DEFAULT_SCHEMA
    out: set[ObjectKey] = set()
    for key in universe:
        if key.namespace != schema or not _kind_matches(target.kind, key.kind):
            continue
        if key.kind in _ROUTINES:
            if key.name.partition("(")[0] == target.name:
                out.add(key)
        elif target.parent is not None:
            if key.name == f"{target.parent}.{target.name}":
                out.add(key)
        elif key.name == target.name:
            out.add(key)
    return out


def _kind_matches(wanted: ObjectKind | None, actual: ObjectKind) -> bool:
    # a statement that doesn't say (INSERT, UPDATE …) means a table or a view
    return actual in _RELATIONS if wanted is None else actual is wanted


def routine_base(key: ObjectKey) -> str:
    """``schema.name`` of a routine key, without its signature."""
    return f"{key.namespace}.{key.name.partition('(')[0]}"


def is_routine(key: ObjectKey) -> bool:
    return key.kind in _ROUTINES


def is_relation(key: ObjectKey) -> bool:
    return key.kind in _RELATIONS
