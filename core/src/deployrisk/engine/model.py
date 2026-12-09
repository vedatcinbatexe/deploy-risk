"""Snapshot model: the common shape every source is turned into.

A *snapshot* is what one environment looks like in one layer (code, database
or config) at one moment: a set of objects, each with a content hash, plus the
edges between them (imports, calls, reads, ...). Every check is a comparison
between snapshots. See ARCHITECTURE.md §3.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from deployrisk.engine.jsonutil import JsonValue, as_obj, get_list, get_obj, get_str


class Layer(StrEnum):
    CODE = "code"
    DB = "db"
    CONFIG = "config"


class ObjectKind(StrEnum):
    # database
    SCHEMA = "schema"
    TABLE = "table"
    COLUMN = "column"
    CONSTRAINT = "constraint"
    INDEX = "index"
    VIEW = "view"
    MATERIALIZED_VIEW = "materialized_view"
    FUNCTION = "function"
    PROCEDURE = "procedure"
    TRIGGER = "trigger"
    SEQUENCE = "sequence"
    TYPE = "type"
    # code
    FILE = "file"
    PACKAGE = "package"
    # config
    CONFIG = "config"

    @property
    def layer(self) -> Layer:
        return _KIND_LAYER[self]

    @property
    def parent_kind(self) -> ObjectKind | None:
        """The kind of the object this one belongs to, for child objects."""
        return _CHILD_OF.get(self)


_NON_DB_KINDS: Final[Mapping[ObjectKind, Layer]] = {
    ObjectKind.FILE: Layer.CODE,
    ObjectKind.PACKAGE: Layer.CODE,
    ObjectKind.CONFIG: Layer.CONFIG,
}
_KIND_LAYER: Final[Mapping[ObjectKind, Layer]] = {
    k: _NON_DB_KINDS.get(k, Layer.DB) for k in ObjectKind
}

# Child objects are named "<parent>.<child>" inside the parent's namespace, e.g.
# COLUMN loyalty / campaign.max_bonus_points belongs to TABLE loyalty / campaign.
_CHILD_OF: Final[Mapping[ObjectKind, ObjectKind]] = {
    ObjectKind.COLUMN: ObjectKind.TABLE,
    ObjectKind.CONSTRAINT: ObjectKind.TABLE,
    ObjectKind.INDEX: ObjectKind.TABLE,
    ObjectKind.TRIGGER: ObjectKind.TABLE,
}


@dataclass(frozen=True, order=True, slots=True)
class ObjectKey:
    """Identity of an object, stable across environments.

    - DB objects: namespace = schema; functions include their argument types,
      because Postgres allows overloads: ``calc_points(bigint,numeric,text)``.
    - FILE: namespace = "" and name = repo-relative path with "/" separators.
    - PACKAGE: namespace = ecosystem ("npm"), name = package name.
    - CONFIG: namespace = "" and name = the flattened key.
    """

    kind: ObjectKind
    namespace: str
    name: str

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("ObjectKey.name must not be empty")
        if self.kind.parent_kind is not None and "." not in self.name:
            raise ValueError(f"{self.kind} keys are named '<parent>.<child>', got {self.name!r}")

    @property
    def layer(self) -> Layer:
        return self.kind.layer

    @property
    def parent(self) -> ObjectKey | None:
        parent_kind = self.kind.parent_kind
        if parent_kind is None:
            return None
        parent_name, _, _ = self.name.partition(".")
        return ObjectKey(parent_kind, self.namespace, parent_name)

    @classmethod
    def child(cls, kind: ObjectKind, parent: ObjectKey, child_name: str) -> ObjectKey:
        if kind.parent_kind != parent.kind:
            raise ValueError(f"{kind} cannot be a child of {parent.kind}")
        return cls(kind, parent.namespace, f"{parent.name}.{child_name}")

    def display(self) -> str:
        """Human-readable form used in reports, e.g. ``loyalty.calc_points(bigint)``."""
        if self.kind is ObjectKind.PACKAGE:
            return f"{self.namespace}:{self.name}"
        if not self.namespace:
            return self.name
        return f"{self.namespace}.{self.name}"

    def __str__(self) -> str:
        return f"{self.kind}:{self.display()}"

    def to_json(self) -> dict[str, JsonValue]:
        return {"kind": self.kind.value, "namespace": self.namespace, "name": self.name}

    @classmethod
    def from_json(cls, data: Mapping[str, JsonValue]) -> ObjectKey:
        kind = ObjectKind(get_str(data, "kind"))
        return cls(kind, get_str(data, "namespace"), get_str(data, "name"))


def content_hash(text: str) -> str:
    """Stable hash of an object's (normalized) content."""
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def config_value_digest(value: str, key: bytes) -> str:
    """Keyed digest of a config value.

    Config values may be secrets, and a plain hash of a short value ("true",
    "180") can be reversed by guessing. A keyed HMAC can only be compared
    against digests made with the same key, i.e. within one analysis run.
    """
    return "hmac-sha256:" + hmac.new(key, value.encode("utf-8"), hashlib.sha256).hexdigest()


@dataclass(frozen=True, slots=True)
class ObjectVersion:
    """One object's content in one snapshot.

    Two versions are *the same* when their ``hash`` is equal; ``text`` is kept
    only to produce diffs and is never set for config values.
    """

    hash: str
    text: str | None = None
    metadata: Mapping[str, JsonValue] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "metadata", MappingProxyType(dict(self.metadata)))

    @classmethod
    def of_text(cls, text: str, metadata: Mapping[str, JsonValue] | None = None) -> ObjectVersion:
        return cls(hash=content_hash(text), text=text, metadata=metadata or {})

    def same_as(self, other: ObjectVersion | None) -> bool:
        return other is not None and self.hash == other.hash

    def to_json(self) -> dict[str, JsonValue]:
        data: dict[str, JsonValue] = {"hash": self.hash}
        if self.text is not None:
            data["text"] = self.text
        if self.metadata:
            data["metadata"] = dict(self.metadata)
        return data

    @classmethod
    def from_json(cls, data: Mapping[str, JsonValue]) -> ObjectVersion:
        text = data.get("text")
        metadata = data.get("metadata", {})
        if text is not None and not isinstance(text, str):
            raise ValueError("ObjectVersion.text must be a string")
        if not isinstance(metadata, dict):
            raise ValueError("ObjectVersion.metadata must be an object")
        return cls(hash=get_str(data, "hash"), text=text, metadata=metadata)


class EdgeKind(StrEnum):
    IMPORTS = "imports"  # code file → code file
    USES_PACKAGE = "uses_package"  # code file → npm package
    CALLS = "calls"  # function → function, code → db routine
    READS = "reads"  # function/view/code → table/view
    WRITES = "writes"  # function/code → table
    DEPENDS_ON = "depends_on"  # catalog-level dependency (FK, view, trigger → function)
    READS_CONFIG = "reads_config"  # code → config key


@dataclass(frozen=True, order=True, slots=True)
class Edge:
    """A directed dependency: ``src`` depends on ``dst``."""

    src: ObjectKey
    dst: ObjectKey
    kind: EdgeKind

    def to_json(self) -> dict[str, JsonValue]:
        return {"src": self.src.to_json(), "dst": self.dst.to_json(), "kind": self.kind.value}

    @classmethod
    def from_json(cls, data: Mapping[str, JsonValue]) -> Edge:
        return cls(
            ObjectKey.from_json(get_obj(data, "src")),
            ObjectKey.from_json(get_obj(data, "dst")),
            EdgeKind(get_str(data, "kind")),
        )


@dataclass(frozen=True, slots=True)
class SnapshotMeta:
    layer: Layer
    source: str  # "git", "postgres", "shadow", "config-file", ...
    environment: str  # "test", "prod", "release", "baseline", ...
    ref: str = ""  # git ref/SHA, redacted DSN, file path, ...
    captured_at: datetime | None = None

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "layer": self.layer.value,
            "source": self.source,
            "environment": self.environment,
            "ref": self.ref,
            "captured_at": self.captured_at.isoformat() if self.captured_at else None,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, JsonValue]) -> SnapshotMeta:
        captured = data.get("captured_at")
        if captured is not None and not isinstance(captured, str):
            raise ValueError("captured_at must be an ISO-8601 string")
        return cls(
            layer=Layer(get_str(data, "layer")),
            source=get_str(data, "source"),
            environment=get_str(data, "environment"),
            ref=get_str(data, "ref"),
            captured_at=datetime.fromisoformat(captured) if captured else None,
        )


class Snapshot:
    """What one environment looks like in one layer.

    Invariants:
    - every object belongs to ``meta.layer``;
    - every edge starts at an object in this snapshot. It may end anywhere:
      in another layer (code → db), or at an object that doesn't exist, which
      is exactly what MISSING findings look for.
    """

    __slots__ = ("_edges", "_objects", "meta")

    def __init__(
        self,
        meta: SnapshotMeta,
        objects: Mapping[ObjectKey, ObjectVersion] | None = None,
        edges: Iterable[Edge] = (),
    ) -> None:
        self.meta = meta
        self._objects: dict[ObjectKey, ObjectVersion] = dict(objects or {})
        self._edges: frozenset[Edge] = frozenset(edges)
        for key in self._objects:
            if key.layer is not meta.layer:
                raise ValueError(f"{key} does not belong to a {meta.layer} snapshot")
        for edge in self._edges:
            if edge.src not in self._objects:
                raise ValueError(f"edge source {edge.src} is not in the snapshot")

    # --- objects -------------------------------------------------------------
    def __contains__(self, key: object) -> bool:
        return key in self._objects

    def __len__(self) -> int:
        return len(self._objects)

    def __iter__(self) -> Iterator[ObjectKey]:
        return iter(sorted(self._objects))

    def get(self, key: ObjectKey) -> ObjectVersion | None:
        return self._objects.get(key)

    def __getitem__(self, key: ObjectKey) -> ObjectVersion:
        return self._objects[key]

    def keys(self) -> frozenset[ObjectKey]:
        return frozenset(self._objects)

    def items(self) -> Iterator[tuple[ObjectKey, ObjectVersion]]:
        for key in sorted(self._objects):
            yield key, self._objects[key]

    def of_kind(self, *kinds: ObjectKind) -> list[ObjectKey]:
        return sorted(k for k in self._objects if k.kind in kinds)

    def children(self, parent: ObjectKey) -> list[ObjectKey]:
        return sorted(k for k in self._objects if k.parent == parent)

    # --- edges ---------------------------------------------------------------
    @property
    def edges(self) -> frozenset[Edge]:
        return self._edges

    def edges_from(self, key: ObjectKey) -> list[Edge]:
        return sorted(e for e in self._edges if e.src == key)

    def edges_to(self, key: ObjectKey) -> list[Edge]:
        return sorted(e for e in self._edges if e.dst == key)

    # --- equality and serialization -------------------------------------------
    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Snapshot):
            return NotImplemented
        return (self.meta, self._objects, self._edges) == (other.meta, other._objects, other._edges)

    __hash__ = None  # type: ignore[assignment]  # mutable-looking container; not hashable

    def __repr__(self) -> str:
        m = self.meta
        counts = f"{len(self)} objects, {len(self._edges)} edges"
        return f"<Snapshot {m.layer}/{m.environment} {m.ref!r}: {counts}>"

    def to_json(self) -> dict[str, JsonValue]:
        """Deterministic JSON: objects and edges are sorted, so equal snapshots give equal files."""
        return {
            "schema_version": SNAPSHOT_SCHEMA_VERSION,
            "meta": self.meta.to_json(),
            "objects": [{"key": k.to_json(), "version": v.to_json()} for k, v in self.items()],
            "edges": [e.to_json() for e in sorted(self._edges)],
        }

    @classmethod
    def from_json(cls, data: Mapping[str, JsonValue]) -> Snapshot:
        version = data.get("schema_version")
        if version != SNAPSHOT_SCHEMA_VERSION:
            raise ValueError(f"unsupported snapshot schema_version {version!r}")
        objects: dict[ObjectKey, ObjectVersion] = {}
        for item in get_list(data, "objects"):
            entry = as_obj(item)
            key = ObjectKey.from_json(get_obj(entry, "key"))
            if key in objects:
                raise ValueError(f"duplicate object {key}")
            objects[key] = ObjectVersion.from_json(get_obj(entry, "version"))
        edges = [Edge.from_json(as_obj(e)) for e in get_list(data, "edges")]
        return cls(SnapshotMeta.from_json(get_obj(data, "meta")), objects, edges)


SNAPSHOT_SCHEMA_VERSION: Final = 1


@dataclass(frozen=True, slots=True)
class SnapshotDiff:
    """Object-level difference between two snapshots of the same layer."""

    added: frozenset[ObjectKey]  # only in ``after``
    removed: frozenset[ObjectKey]  # only in ``before``
    changed: frozenset[ObjectKey]  # in both, with a different hash

    @classmethod
    def between(
        cls,
        before: Snapshot,
        after: Snapshot,
        kinds: Iterable[ObjectKind] | None = None,
    ) -> SnapshotDiff:
        if before.meta.layer is not after.meta.layer:
            raise ValueError(f"cannot diff a {before.meta.layer} and a {after.meta.layer} snapshot")
        wanted = set(kinds) if kinds is not None else None
        b = {k for k in before if wanted is None or k.kind in wanted}
        a = {k for k in after if wanted is None or k.kind in wanted}
        changed = {k for k in a & b if not after[k].same_as(before[k])}
        return cls(frozenset(a - b), frozenset(b - a), frozenset(changed))

    @property
    def all(self) -> frozenset[ObjectKey]:
        return self.added | self.removed | self.changed

    def __bool__(self) -> bool:
        return bool(self.added or self.removed or self.changed)

    def __contains__(self, key: object) -> bool:
        return key in self.added or key in self.removed or key in self.changed
