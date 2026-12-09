"""A CODE-layer snapshot of a git ref: files, packages and their edges.

- Every file in the tree is a FILE object; its version is the git blob id, so
  nothing has to be read to compare two refs.
- TS/JS modules are parsed (:mod:`deployrisk.connectors.typescript`) for edges:
  file → file (imports), file → npm package, file → config key.
- Database references found in code are stored on the file
  (``metadata["db_refs"]``) and turned into edges by :func:`link_code_to_db`,
  because only a DB snapshot knows whether ``loyalty.calc_points`` is a
  function, and which overloads exist.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from deployrisk.connectors.config import config_key
from deployrisk.connectors.git import GitRepo
from deployrisk.connectors.npm import NpmError, npm_key, read_npm
from deployrisk.connectors.typescript import (
    ImportKind,
    ImportResolver,
    ModuleInfo,
    is_source_file,
    load_tsconfig,
    parse_module,
)
from deployrisk.engine.jsonutil import JsonValue
from deployrisk.engine.model import (
    Edge,
    EdgeKind,
    Layer,
    ObjectKey,
    ObjectKind,
    ObjectVersion,
    Snapshot,
    SnapshotMeta,
)

K = ObjectKind
DEFAULT_EXCLUDES: Final = ("node_modules/", ".next/", "dist/", "build/", "coverage/", "out/")
_PROJECT_FILES: Final = ("package.json", "package-lock.json", "tsconfig.json", "jsconfig.json")
MAX_SOURCE_BYTES: Final = 2 * 1024 * 1024  # larger "source" files are generated; not parsed


@dataclass(frozen=True, slots=True)
class CodeOptions:
    root: str = ""  # the app's directory inside the repo ("" = repo root)
    db_schemas: Collection[str] = ()  # schemas whose names mark SQL references in code
    exclude: tuple[str, ...] = DEFAULT_EXCLUDES  # path prefixes, relative to root


def file_key(path: str) -> ObjectKey:
    return ObjectKey(K.FILE, "", path)


def snapshot_code(
    repo: GitRepo, ref: str, *, environment: str, options: CodeOptions | None = None
) -> Snapshot:
    options = options or CodeOptions()
    sha = repo.resolve(ref)
    root = options.root.strip("/")
    prefix = f"{root}/" if root else ""
    tree = {
        path: entry
        for path, entry in repo.tree(sha).items()
        if path.startswith(prefix)
        and not any(path[len(prefix) :].startswith(ex) for ex in options.exclude)
    }
    sources = [p for p, e in tree.items() if is_source_file(p) and e.mode != "120000"]
    wanted = [*sources, *(prefix + name for name in _PROJECT_FILES)]
    blobs = repo.read_blobs(tree[p].blob for p in wanted if p in tree)

    def read(path: str) -> bytes | None:
        entry = tree.get(path)
        return None if entry is None else blobs.get(entry.blob)

    has_tsconfig = prefix + "tsconfig.json" in tree
    config_name = prefix + ("tsconfig.json" if has_tsconfig else "jsconfig.json")
    resolver = ImportResolver(set(tree), load_tsconfig(read, config_name))

    objects: dict[ObjectKey, ObjectVersion] = {}
    edges: set[Edge] = set()
    for path, entry in tree.items():
        metadata: dict[str, JsonValue] = {"blob": entry.blob}
        source = read(path) if path in sources else None
        if source is not None and len(source) <= MAX_SOURCE_BYTES:
            info = parse_module(path, source, db_schemas=options.db_schemas)
            metadata.update(_module_metadata(path, info, resolver, edges))
        objects[file_key(path)] = ObjectVersion(f"git-blob:{entry.blob}", None, metadata)

    package_json = read(prefix + "package.json")
    if package_json is not None:
        try:
            objects.update(read_npm(package_json, read(prefix + "package-lock.json")))
        except NpmError as exc:
            objects[file_key(prefix + "package.json")] = ObjectVersion(
                f"git-blob:{tree[prefix + 'package.json'].blob}", None, {"error": str(exc)}
            )
    meta = SnapshotMeta(Layer.CODE, "git", environment, sha, datetime.now(UTC))
    return Snapshot(meta, objects, edges)


def _module_metadata(
    path: str, info: ModuleInfo, resolver: ImportResolver, edges: set[Edge]
) -> dict[str, JsonValue]:
    src = file_key(path)
    imports: list[JsonValue] = []
    unresolved: list[JsonValue] = []
    for ref in info.imports:
        resolution = resolver.resolve(path, ref.spec)
        entry: dict[str, JsonValue] = {"spec": ref.spec, "line": ref.line}
        if ref.type_only:
            entry["type_only"] = True
        if resolution.kind is ImportKind.FILE:
            entry["file"] = resolution.target
            edges.add(Edge(src, file_key(resolution.target), EdgeKind.IMPORTS))
        elif resolution.kind is ImportKind.PACKAGE:
            entry["package"] = resolution.target
            edges.add(Edge(src, npm_key(resolution.target), EdgeKind.USES_PACKAGE))
        elif resolution.kind is ImportKind.BUILTIN:
            entry["builtin"] = resolution.target
        else:
            entry["unresolved"] = resolution.target
            unresolved.append(entry)
        imports.append(entry)
    config_reads: list[JsonValue] = []
    for read in info.env_reads:
        edges.add(Edge(src, config_key(read.key), EdgeKind.READS_CONFIG))
        config_reads.append({"key": read.key, "line": read.line, "fallback": read.fallback})
    db_refs: list[JsonValue] = [
        {"name": r.name, "line": r.line, "call": r.call, "via": r.via} for r in info.db_refs
    ]
    metadata: dict[str, JsonValue] = {"imports": imports}
    if unresolved:
        metadata["unresolved_imports"] = unresolved
    if config_reads:
        metadata["config_reads"] = config_reads
    if db_refs:
        metadata["db_refs"] = db_refs
    if info.has_errors:
        metadata["parse_errors"] = True
    return metadata


# ---------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class UnresolvedDbRef:
    file: str
    name: str
    line: int
    call: bool


@dataclass(frozen=True, slots=True)
class CodeDbLinks:
    edges: frozenset[Edge]
    unresolved: tuple[UnresolvedDbRef, ...]  # what CODE_DB_MISMATCH reports


_ROUTINES: Final = (K.FUNCTION, K.PROCEDURE)
_RELATIONS: Final = (K.TABLE, K.VIEW, K.MATERIALIZED_VIEW, K.SEQUENCE)


def link_code_to_db(code: Snapshot, db: Snapshot, *, rpc_schema: str = "public") -> CodeDbLinks:
    """Edges from code files to the DB objects their SQL names, resolved against ``db``.

    A call (``loyalty.calc_points(``) links to every overload of the routine; a
    relation to the table or view. A name that matches nothing is unresolved.
    ``.rpc('name')`` calls are looked up in ``rpc_schema``.
    """
    routines: dict[str, list[ObjectKey]] = {}
    relations: dict[str, ObjectKey] = {}
    for key in db:
        if key.kind in _ROUTINES:
            routines.setdefault(f"{key.namespace}.{key.name.partition('(')[0]}", []).append(key)
        elif key.kind in _RELATIONS:
            relations[f"{key.namespace}.{key.name}"] = key

    edges: set[Edge] = set()
    unresolved: list[UnresolvedDbRef] = []
    for key, version in code.items():
        refs = version.metadata.get("db_refs")
        if key.kind is not K.FILE or not isinstance(refs, list):
            continue
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            name, call = str(ref.get("name", "")), bool(ref.get("call"))
            if "." not in name:
                name = f"{rpc_schema}.{name}"
            targets = _lookup(name, call, routines, relations)
            if targets:
                kind = EdgeKind.CALLS if call else EdgeKind.READS
                edges.update(Edge(key, target, kind) for target in targets)
            else:
                line = ref.get("line")
                unresolved.append(
                    UnresolvedDbRef(key.name, name, line if isinstance(line, int) else 0, call)
                )
    return CodeDbLinks(frozenset(edges), tuple(sorted(unresolved, key=lambda u: (u.file, u.line))))


def _lookup(
    name: str, call: bool, routines: dict[str, list[ObjectKey]], relations: dict[str, ObjectKey]
) -> list[ObjectKey]:
    if call:
        return routines.get(name) or ([relations[name]] if name in relations else [])
    if name in relations:
        return [relations[name]]
    return routines.get(name, [])
