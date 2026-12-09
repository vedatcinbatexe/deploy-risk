"""Drift Detection: will prod behave like test did? (ARCHITECTURE §4.3)

Drift is what will still differ from test **after** the release: objects where
R ≠ T that Patch Verification didn't already report. Each drift object is
classified by how it relates to the release in the combined graph:

- PROD_ONLY_CHANGE   prod has a change test never had (code: commits in T..P;
                     DB: P ≠ baseline). Reported connected or not; the path is
                     attached when there is one.
- INTERSECTING_DRIFT connected to a release object by a one-direction path of
                     at most ``max_hops`` edges.
- UNRELATED_DRIFT    not connected.

CONFIG_DRIFT: a config key read by release code differs between test and prod.

Test files (``*.test.ts``, ``__tests__/``…) are not drift: they don't ship, so a
test file that differs between test and the release can't change prod behavior.
Whether the change is tested is Test Impact's question.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import Final

from deployrisk.connectors.coverage import is_test_file
from deployrisk.connectors.git import Commit, touched_files
from deployrisk.engine.checks.inputs import CodeRelease, ConfigRelease, DbRelease, Release
from deployrisk.engine.checks.patch_verification import version_diff
from deployrisk.engine.findings import Finding, FindingCode, SourceLocation
from deployrisk.engine.graph import Graph, Path, format_path
from deployrisk.engine.jsonutil import JsonValue
from deployrisk.engine.model import EdgeKind, ObjectKey, ObjectKind, SnapshotDiff

K = ObjectKind
C = FindingCode
DEFAULT_MAX_HOPS: Final = 2


def check_drift(
    release: Release, *, reported: Iterable[Finding] = (), max_hops: int = DEFAULT_MAX_HOPS
) -> list[Finding]:
    """``reported``: Patch Verification findings; their objects aren't drift."""
    already: set[ObjectKey] = set()
    for finding in reported:
        already.add(finding.subject)
        already.update(finding.path)
    graph = combined_graph(release)
    targets = release_objects(release)
    findings: list[Finding] = []
    if release.db is not None:
        findings += _db_drift(release.db, graph, targets, already, max_hops)
    if release.code is not None:
        findings += _code_drift(release.code, graph, targets, already, max_hops)
    if release.config is not None and release.code is not None:
        findings += _config_drift(release.config, release.code)
    return findings


def combined_graph(release: Release) -> Graph:
    """T and R edges of every layer, plus the code → DB links of both sides."""
    db, code = release.db, release.code
    extra = [
        edge
        for links in (release.release_links, release.test_links)
        if links is not None
        for edge in links.edges
    ]
    return Graph.of(
        db.test if db else None, db.release if db else None,
        code.test if code else None, code.release if code else None,
        extra=extra,
    )  # fmt: skip


def release_objects(release: Release) -> frozenset[ObjectKey]:
    keys: set[ObjectKey] = set()
    if release.db is not None:
        keys |= release.db.release_set
    if release.code is not None:
        keys |= release.code.release_set
    return frozenset(keys)


# ---------------------------------------------------------------------------------------
def _db_drift(
    db: DbRelease, graph: Graph, targets: frozenset[ObjectKey], already: set[ObjectKey],
    max_hops: int,
) -> Iterator[Finding]:  # fmt: skip
    drift = _drift_keys(SnapshotDiff.between(db.test, db.release), already)
    for key in drift:
        tested, released = db.test.get(key), db.release.get(key)
        evidence: dict[str, JsonValue] = {
            "diff": version_diff(key, tested, released) if tested is not None else ""
        }
        prod_only = False
        if db.baseline is not None:
            prod, base = db.prod.get(key), db.baseline.get(key)
            prod_only = (prod is None) != (base is None) or (
                prod is not None and base is not None and not prod.same_as(base)
            )
            evidence["direction"] = "prod changed" if prod_only else "test changed"
        else:
            evidence["direction"] = "unknown (no baseline)"
        path = graph.path(key, targets, max_hops)
        yield _classify(key, path, prod_only, evidence, location=None)


def _code_drift(
    code: CodeRelease, graph: Graph, targets: frozenset[ObjectKey], already: set[ObjectKey],
    max_hops: int,
) -> Iterator[Finding]:  # fmt: skip
    diff = SnapshotDiff.between(code.test, code.release, kinds={K.FILE})
    drift = [k for k in _drift_keys(diff, already) if not is_test_file(k.name)]
    test_side = touched_files(code.test_only_commits)
    prod_side = touched_files(code.prod_not_on_test)
    for key in drift:
        evidence: dict[str, JsonValue] = {}
        if commits := test_side.get(key.name):
            evidence["test_only_commits"] = _commits(commits)
        prod_commits = prod_side.get(key.name, [])
        if prod_commits:
            evidence["prod_only_commits"] = _commits(prod_commits)
        path = graph.path(key, targets, max_hops)
        yield _classify(key, path, bool(prod_commits), evidence, SourceLocation(key.name))


def _drift_keys(diff: SnapshotDiff, already: set[ObjectKey]) -> list[ObjectKey]:
    keys = {k for k in diff.all if k not in already}
    # a changed column of a changed table is part of the table's drift
    return sorted(k for k in keys if k.parent is None or k.parent not in keys)


def _classify(
    key: ObjectKey, path: Path | None, prod_only: bool, evidence: dict[str, JsonValue],
    location: SourceLocation | None,
) -> Finding:  # fmt: skip
    name = key.display()
    route = path or ()
    if path is not None:
        evidence["path"] = format_path(path)
    if prod_only:
        message = f"{name} was changed on prod but never on test"
        if path is not None:
            message += f"; it's connected to the release: {format_path(path)}"
        code = C.PROD_ONLY_CHANGE
    elif path is not None:
        message = (
            f"{name} differs between test and the release, and the release depends on it "
            f"(or it on the release): {format_path(path)}"
        )
        code = C.INTERSECTING_DRIFT
    else:
        message = f"{name} differs between test and the release, but isn't connected to it"
        code = C.UNRELATED_DRIFT
    return Finding.create(code, key, message, path=route, location=location, evidence=evidence)


# ---------------------------------------------------------------------------------------
def _config_drift(config: ConfigRelease, code: CodeRelease) -> Iterator[Finding]:
    readers: dict[ObjectKey, list[ObjectKey]] = {}
    for file in sorted(code.release_set):
        for edge in code.release.edges_from(file):
            if edge.kind is EdgeKind.READS_CONFIG:
                readers.setdefault(edge.dst, []).append(file)
    for key, files in sorted(readers.items()):
        tested, prod = config.test.get(key), config.prod.get(key)
        if tested is None or prod is None or tested.same_as(prod):
            continue  # undefined in prod is CONFIG_MISSING (Consistency), not drift
        if tested.metadata.get("env_specific") or prod.metadata.get("env_specific"):
            continue
        names = [f.name for f in files]
        yield Finding.create(
            C.CONFIG_DRIFT, key,
            f"{key.name} has different values in test and prod (values not shown); "
            f"read by {', '.join(names)}",
            path=(files[0], key),
            evidence={"read_by": list[JsonValue](names)},
        )  # fmt: skip


def _commits(commits: Iterable[Commit]) -> list[JsonValue]:
    return [{"sha": c.sha, "subject": c.subject} for c in commits]
