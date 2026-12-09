"""Read a PostgreSQL database's schema and code into a DB-layer Snapshot.

Only catalog metadata is read, never table rows. Every object's version is
built from the catalog's own canonical output (``pg_get_viewdef``,
``pg_get_constraintdef``, ``format_type`` …), so two databases with the same
schema produce the same hashes even when it was created by differently written
scripts. Function bodies are the exception: Postgres keeps them as written, so
they go through ``normalize_body`` first (ARCHITECTURE §3.2).

Edges come from two places:
- the catalog (``pg_depend``/``pg_rewrite`` for views, foreign keys, triggers);
- the function bodies themselves, because ``pg_depend`` does not track what a
  PL/pgSQL or SQL body calls or reads. References that point at nothing are
  kept in the function's ``metadata["unresolved"]`` for the MISSING checks.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

from psycopg.rows import dict_row

from deployrisk.connectors.postgres import PgConnection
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
    content_hash,
)
from deployrisk.engine.normalize.sql import DEFAULT_OPTIONS, NormalizeOptions, normalize_body
from deployrisk.sql.tokenizer import Token, TokenKind, significant, tokenize

K = ObjectKind
SYSTEM_SCHEMAS: Final = ("pg_catalog", "information_schema", "pg_toast")
_RELATION_KINDS: Final = {"r": K.TABLE, "p": K.TABLE, "v": K.VIEW, "m": K.MATERIALIZED_VIEW,
                          "S": K.SEQUENCE}  # fmt: skip
_ROUTINE_KINDS: Final = {"f": K.FUNCTION, "p": K.PROCEDURE}
_VOLATILITY: Final = {"i": "immutable", "s": "stable", "v": "volatile"}
_ANALYZED_LANGUAGES: Final = frozenset({"plpgsql", "sql"})


@dataclass(frozen=True, slots=True)
class CatalogOptions:
    """What to read. ``schemas=None`` means every non-system schema."""

    schemas: Sequence[str] | None = None
    normalize: NormalizeOptions = DEFAULT_OPTIONS


def snapshot_database(
    conn: PgConnection,
    *,
    environment: str,
    ref: str = "",
    options: CatalogOptions | None = None,
) -> Snapshot:
    """Read every schema object and its dependencies into one Snapshot."""
    reader = _CatalogReader(conn, options or CatalogOptions())
    reader.read()
    meta = SnapshotMeta(Layer.DB, "postgres", environment, ref, datetime.now(UTC))
    return Snapshot(meta, reader.objects, reader.edges)


# ---------------------------------------------------------------------------------------
# SQL. Each query takes %(schemas)s (a list) and %(all)s (true = every non-system schema).
# Objects that belong to an extension are skipped: they are installed, not developed.
_SCHEMA_FILTER: Final = """(
    CASE WHEN %(all)s
         THEN n.nspname NOT LIKE 'pg\\_%%' AND n.nspname <> 'information_schema'
         ELSE n.nspname = ANY(%(schemas)s) END)"""


def _not_extension_member(oid_expr: str, catalog: str) -> str:
    return (
        f"NOT EXISTS (SELECT 1 FROM pg_depend e WHERE e.objid = {oid_expr} "
        f"AND e.classid = '{catalog}'::regclass AND e.deptype = 'e')"
    )


Q_SCHEMAS: Final = f"""
SELECT n.oid, n.nspname FROM pg_namespace n
WHERE {_SCHEMA_FILTER} AND {_not_extension_member("n.oid", "pg_namespace")}
"""

Q_RELATIONS: Final = f"""
SELECT c.oid, n.nspname, c.relname, c.relkind, c.relpersistence,
       CASE WHEN c.relkind = 'p' THEN pg_get_partkeydef(c.oid) END AS partkey,
       array_to_string(c.reloptions, ',') AS reloptions,
       CASE WHEN c.relkind IN ('v', 'm') THEN pg_get_viewdef(c.oid, true) END AS viewdef,
       format_type(s.seqtypid, NULL) AS seqtype, s.seqstart, s.seqincrement, s.seqmin,
       s.seqmax, s.seqcache, s.seqcycle
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_sequence s ON s.seqrelid = c.oid
WHERE c.relkind IN ('r', 'p', 'v', 'm', 'S') AND {_SCHEMA_FILTER}
  AND {_not_extension_member("c.oid", "pg_class")}
"""

Q_COLUMNS: Final = f"""
SELECT c.oid AS relid, a.attname, a.attnum, format_type(a.atttypid, a.atttypmod) AS type,
       a.attnotnull, pg_get_expr(d.adbin, d.adrelid) AS default_expr, a.attidentity,
       a.attgenerated,
       CASE WHEN a.attcollation <> t.typcollation THEN co.collname END AS collation
FROM pg_attribute a
JOIN pg_class c ON c.oid = a.attrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_type t ON t.oid = a.atttypid
LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
LEFT JOIN pg_collation co ON co.oid = a.attcollation
WHERE c.relkind IN ('r', 'p') AND a.attnum > 0 AND NOT a.attisdropped AND {_SCHEMA_FILTER}
  AND {_not_extension_member("c.oid", "pg_class")}
"""

Q_CONSTRAINTS: Final = f"""
SELECT con.conrelid AS relid, con.conname, con.contype, con.confrelid,
       pg_get_constraintdef(con.oid, true) AS definition
FROM pg_constraint con
JOIN pg_class c ON c.oid = con.conrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE con.conrelid <> 0 AND {_SCHEMA_FILTER} AND {_not_extension_member("c.oid", "pg_class")}
"""

# Indexes that implement a PRIMARY KEY / UNIQUE / EXCLUDE constraint are covered by it.
Q_INDEXES: Final = f"""
SELECT ix.indrelid AS relid, i.relname, pg_get_indexdef(ix.indexrelid) AS definition
FROM pg_index ix
JOIN pg_class i ON i.oid = ix.indexrelid
JOIN pg_class c ON c.oid = ix.indrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE {_SCHEMA_FILTER} AND {_not_extension_member("c.oid", "pg_class")}
  AND NOT EXISTS (SELECT 1 FROM pg_constraint k
                  WHERE k.conindid = ix.indexrelid AND k.contype IN ('p', 'u', 'x'))
"""

Q_ROUTINES: Final = f"""
SELECT p.oid, n.nspname, p.proname, p.prokind,
       replace(oidvectortypes(p.proargtypes), ', ', ',') AS argtypes,
       pg_get_function_arguments(p.oid) AS arguments,
       pg_get_function_result(p.oid) AS result,
       l.lanname, p.provolatile, p.prosecdef, p.proisstrict,
       array_to_string(p.proconfig, ',') AS config,
       coalesce(nullif(p.prosrc, ''), pg_get_function_sqlbody(p.oid)) AS body
FROM pg_proc p
JOIN pg_namespace n ON n.oid = p.pronamespace
JOIN pg_language l ON l.oid = p.prolang
WHERE p.prokind IN ('f', 'p') AND {_SCHEMA_FILTER}
  AND {_not_extension_member("p.oid", "pg_proc")}
"""

Q_TRIGGERS: Final = f"""
SELECT t.tgrelid AS relid, t.tgname, t.tgfoid, pg_get_triggerdef(t.oid, true) AS definition
FROM pg_trigger t
JOIN pg_class c ON c.oid = t.tgrelid
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE NOT t.tgisinternal AND {_SCHEMA_FILTER}
"""

# Enum, composite (stand-alone, not a table's row type) and domain types.
Q_TYPES: Final = f"""
SELECT n.nspname, t.typname, t.typtype,
       (SELECT string_agg(quote_literal(e.enumlabel), ', ' ORDER BY e.enumsortorder)
          FROM pg_enum e WHERE e.enumtypid = t.oid) AS enum_labels,
       (SELECT string_agg(a.attname || ' ' || format_type(a.atttypid, a.atttypmod), ', '
                          ORDER BY a.attnum)
          FROM pg_attribute a WHERE a.attrelid = t.typrelid AND a.attnum > 0
            AND NOT a.attisdropped) AS composite_attrs,
       format_type(t.typbasetype, t.typtypmod) AS domain_base, t.typnotnull, t.typdefault,
       (SELECT string_agg(pg_get_constraintdef(k.oid, true), ' ' ORDER BY k.conname)
          FROM pg_constraint k WHERE k.contypid = t.oid) AS domain_checks
FROM pg_type t
JOIN pg_namespace n ON n.oid = t.typnamespace
LEFT JOIN pg_class rc ON rc.oid = t.typrelid
WHERE t.typtype IN ('e', 'd', 'c') AND (t.typtype <> 'c' OR rc.relkind = 'c')
  AND {_SCHEMA_FILTER} AND {_not_extension_member("t.oid", "pg_type")}
"""

# What views and materialized views depend on (relations and functions).
Q_VIEW_DEPS: Final = """
SELECT DISTINCT r.ev_class AS view_oid, d.refclassid::regclass::text AS refcatalog,
       d.refobjid
FROM pg_depend d
JOIN pg_rewrite r ON r.oid = d.objid AND d.classid = 'pg_rewrite'::regclass
WHERE d.refobjid <> r.ev_class AND d.deptype = 'n'
"""


# ---------------------------------------------------------------------------------------
@dataclass
class _CatalogReader:
    conn: PgConnection
    options: CatalogOptions
    objects: dict[ObjectKey, ObjectVersion] = field(default_factory=dict)
    edges: set[Edge] = field(default_factory=set)
    _relations: dict[int, ObjectKey] = field(default_factory=dict)  # pg_class oid → key
    _routines: dict[int, ObjectKey] = field(default_factory=dict)  # pg_proc oid → key
    _bodies: dict[ObjectKey, tuple[str, str]] = field(default_factory=dict)  # key → (lang, body)
    _types: set[tuple[str, str]] = field(default_factory=set)

    def read(self) -> None:
        self._read_schemas()
        self._read_relations()
        self._read_columns()
        self._read_constraints()
        self._read_indexes()
        self._read_types()
        self._read_routines()
        self._read_triggers()
        self._read_view_dependencies()
        self._read_body_references()

    # --- helpers -----------------------------------------------------------------------
    def _query(self, sql: str) -> list[dict[str, Any]]:
        schemas = list(self.options.schemas or [])
        with self.conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql, {"schemas": schemas, "all": self.options.schemas is None})
            return cur.fetchall()

    def _add(self, key: ObjectKey, text: str, metadata: dict[str, Any] | None = None) -> None:
        self.objects[key] = ObjectVersion.of_text(text, metadata or {})

    # --- objects -----------------------------------------------------------------------
    def _read_schemas(self) -> None:
        for row in self._query(Q_SCHEMAS):
            self._add(ObjectKey(K.SCHEMA, row["nspname"], row["nspname"]), "schema")

    def _read_relations(self) -> None:
        for row in self._query(Q_RELATIONS):
            kind = _RELATION_KINDS[row["relkind"]]
            key = ObjectKey(kind, row["nspname"], row["relname"])
            self._relations[row["oid"]] = key
            if kind in (K.VIEW, K.MATERIALIZED_VIEW):
                self._add(key, row["viewdef"].strip())
            elif kind is K.SEQUENCE:
                text = (
                    f"as {row['seqtype']} start {row['seqstart']} increment {row['seqincrement']}"
                    f" minvalue {row['seqmin']} maxvalue {row['seqmax']} cache {row['seqcache']}"
                    f"{' cycle' if row['seqcycle'] else ''}"
                )
                self._add(key, text)
            else:
                parts = ["table"]
                if row["relpersistence"] == "u":
                    parts.append("unlogged")
                if row["partkey"]:
                    parts.append(f"partition by {row['partkey']}")
                if row["reloptions"]:
                    parts.append(f"with ({row['reloptions']})")
                self._add(key, " ".join(parts), {"relkind": row["relkind"]})

    def _read_columns(self) -> None:
        for row in self._query(Q_COLUMNS):
            table = self._relations.get(row["relid"])
            if table is None:
                continue
            parts = [row["type"]]
            if row["collation"]:
                parts.append(f'collate "{row["collation"]}"')
            if row["attnotnull"]:
                parts.append("not null")
            if row["attidentity"]:
                how = "always" if row["attidentity"] == "a" else "by default"
                parts.append(f"generated {how} as identity")
            if row["attgenerated"] == "s":
                parts.append(f"generated always as ({row['default_expr']}) stored")
            elif row["default_expr"] is not None:
                parts.append(f"default {row['default_expr']}")
            # column order is metadata: reordering columns is not a change we report
            key = ObjectKey.child(K.COLUMN, table, row["attname"])
            self._add(key, " ".join(parts), {"position": row["attnum"]})

    def _read_constraints(self) -> None:
        for row in self._query(Q_CONSTRAINTS):
            table = self._relations.get(row["relid"])
            if table is None:
                continue
            key = ObjectKey.child(K.CONSTRAINT, table, row["conname"])
            self._add(key, row["definition"], {"type": row["contype"]})
            referenced = self._relations.get(row["confrelid"])
            if row["contype"] == "f" and referenced is not None:
                self.edges.add(Edge(key, referenced, EdgeKind.DEPENDS_ON))

    def _read_indexes(self) -> None:
        for row in self._query(Q_INDEXES):
            table = self._relations.get(row["relid"])
            if table is not None:
                self._add(ObjectKey.child(K.INDEX, table, row["relname"]), row["definition"])

    def _read_types(self) -> None:
        for row in self._query(Q_TYPES):
            typtype = row["typtype"]
            if typtype == "e":
                text = f"enum ({row['enum_labels'] or ''})"
            elif typtype == "c":
                text = f"composite ({row['composite_attrs'] or ''})"
            else:
                parts = [f"domain {row['domain_base']}"]
                if row["typnotnull"]:
                    parts.append("not null")
                if row["typdefault"] is not None:
                    parts.append(f"default {row['typdefault']}")
                if row["domain_checks"]:
                    parts.append(row["domain_checks"])
                text = " ".join(parts)
            self._types.add((row["nspname"], row["typname"]))
            self._add(ObjectKey(K.TYPE, row["nspname"], row["typname"]), text)

    def _read_routines(self) -> None:
        for row in self._query(Q_ROUTINES):
            kind = _ROUTINE_KINDS[row["prokind"]]
            key = ObjectKey(kind, row["nspname"], f"{row['proname']}({row['argtypes']})")
            self._routines[row["oid"]] = key
            body: str = row["body"] or ""
            header = {
                "arguments": row["arguments"],
                "returns": row["result"],
                "language": row["lanname"],
                "volatility": _VOLATILITY.get(row["provolatile"], row["provolatile"]),
                "security_definer": bool(row["prosecdef"]),
                "strict": bool(row["proisstrict"]),
                "config": row["config"] or "",
            }
            canonical_header = "\n".join(f"{k}: {v}" for k, v in header.items())
            normalized = normalize_body(body, self.options.normalize)
            version_hash = content_hash(canonical_header + "\n\n" + normalized.canonical)
            self.objects[key] = ObjectVersion(version_hash, body, header)
            self._bodies[key] = (row["lanname"], body)

    def _read_triggers(self) -> None:
        for row in self._query(Q_TRIGGERS):
            table = self._relations.get(row["relid"])
            if table is None:
                continue
            key = ObjectKey.child(K.TRIGGER, table, row["tgname"])
            self._add(key, row["definition"])
            function = self._routines.get(row["tgfoid"])
            if function is not None:
                self.edges.add(Edge(key, function, EdgeKind.CALLS))

    # --- edges -------------------------------------------------------------------------
    def _read_view_dependencies(self) -> None:
        for row in self._query(Q_VIEW_DEPS):
            view = self._relations.get(row["view_oid"])
            if view is None:
                continue
            if row["refcatalog"] == "pg_class":
                target = self._relations.get(row["refobjid"])
                kind = EdgeKind.READS
            elif row["refcatalog"] == "pg_proc":
                target = self._routines.get(row["refobjid"])
                kind = EdgeKind.CALLS
            else:
                continue
            if target is not None:
                self.edges.add(Edge(view, target, kind))

    def _read_body_references(self) -> None:
        index = _NameIndex.build(self.objects.keys(), self._types)
        for key, (language, body) in self._bodies.items():
            if language not in _ANALYZED_LANGUAGES:
                continue
            refs = extract_body_references(body, own_schema=key.namespace, index=index)
            for ref in refs.resolved:
                if ref.target != key:
                    self.edges.add(Edge(key, ref.target, ref.kind))
            if refs.unresolved:
                version = self.objects[key]
                metadata: dict[str, JsonValue] = {
                    **version.metadata,
                    "unresolved": list[JsonValue](sorted(refs.unresolved)),
                }
                self.objects[key] = ObjectVersion(version.hash, version.text, metadata)


# ---------------------------------------------------------------------------------------
# Body reference extraction
@dataclass(frozen=True, slots=True)
class BodyReference:
    target: ObjectKey
    kind: EdgeKind


@dataclass(frozen=True, slots=True)
class BodyReferences:
    resolved: frozenset[BodyReference]
    unresolved: frozenset[str]  # e.g. "loyalty.campaign_bonus()" or "loyalty.bonus_table"


@dataclass(frozen=True, slots=True)
class _NameIndex:
    """Lookup of routine and relation keys by (schema, name)."""

    schemas: frozenset[str]
    routines: dict[tuple[str, str], list[ObjectKey]]
    relations: dict[tuple[str, str], ObjectKey]
    types: frozenset[tuple[str, str]]

    @classmethod
    def build(cls, keys: Iterable[ObjectKey], types: Iterable[tuple[str, str]] = ()) -> _NameIndex:
        schemas: set[str] = set()
        routines: dict[tuple[str, str], list[ObjectKey]] = defaultdict(list)
        relations: dict[tuple[str, str], ObjectKey] = {}
        for key in keys:
            schemas.add(key.namespace)
            if key.kind in (K.FUNCTION, K.PROCEDURE):
                routines[(key.namespace, key.name.partition("(")[0])].append(key)
            elif key.kind in (K.TABLE, K.VIEW, K.MATERIALIZED_VIEW, K.SEQUENCE):
                relations[(key.namespace, key.name)] = key
        return cls(frozenset(schemas), dict(routines), relations, frozenset(types))


_WRITE_LEADS: Final = {
    ("insert", "into"),
    ("delete", "from"),
    ("merge", "into"),
}
_WRITE_WORDS: Final = frozenset({"update", "truncate"})
_RELATION_LEADS: Final = frozenset({"from", "join", "update", "into", "table", "truncate"})


def extract_body_references(body: str, *, own_schema: str, index: _NameIndex) -> BodyReferences:
    """Find the routines and relations a function body uses.

    - ``schema.name(`` is a call, ``schema.name`` elsewhere a relation (or a
      type); after FROM / JOIN / INTO … a relation wins (``INSERT INTO t (a)``).
      Schema-qualified references that resolve to nothing are reported as
      unresolved: they are exactly what PATCH_OBJECT_MISSING looks for.
    - Unqualified names are only linked when they resolve in the routine's own
      schema or ``public``, and only in a call position or after FROM / JOIN /
      UPDATE / INTO / TABLE; otherwise they are probably variables or built-ins.
    - Dynamic SQL (``EXECUTE '…'`` strings) is not analyzed.
    """
    toks = significant(tokenize(body))
    resolved: set[BodyReference] = set()
    unresolved: set[str] = set()

    for i, tok in enumerate(toks):
        if not _is_name(tok) or (i > 0 and toks[i - 1].text == "."):
            continue
        qualified = _peek(toks, i + 1) == "." and i + 2 < len(toks) and _is_name(toks[i + 2])
        if qualified:
            schema, name, after = _ident(toks[i]), _ident(toks[i + 2]), i + 3
            if schema not in index.schemas:
                continue  # alias.column, record.field, …
            candidates = [schema]
        else:
            name, after = _ident(tok), i + 1
            candidates = [own_schema, "public"]

        paren = _peek(toks, after) == "("
        relation_position = _prev_word(toks, i) in _RELATION_LEADS
        writes = _is_write_target(toks, i)
        if not qualified and not paren and not relation_position:
            continue

        # After FROM/INTO/… a name is a relation, even with "(" (INSERT INTO t (cols));
        # it is a call only if no relation matches (FROM some_function(…)).
        target = None
        is_call = paren
        if relation_position or not paren:
            target = _resolve(index, candidates, name, call=False)
            is_call = target is None and paren
        if target is None and paren:
            target = _resolve(index, candidates, name, call=True)
        if target is not None:
            if is_call:
                resolved.update(BodyReference(k, EdgeKind.CALLS) for k in target)
            else:
                kind = EdgeKind.WRITES if writes else EdgeKind.READS
                resolved.update(BodyReference(k, kind) for k in target)
        elif qualified and (schema, name) not in index.types:
            unresolved.add(f"{schema}.{name}()" if is_call else f"{schema}.{name}")

    return BodyReferences(frozenset(resolved), frozenset(unresolved))


def _resolve(
    index: _NameIndex, schemas: list[str], name: str, *, call: bool
) -> list[ObjectKey] | None:
    for schema in schemas:
        if call and (found := index.routines.get((schema, name))):
            return found
        if not call and (rel := index.relations.get((schema, name))) is not None:
            return [rel]
    return None


def _is_name(tok: Token) -> bool:
    return tok.kind in (TokenKind.WORD, TokenKind.QUOTED_IDENT)


def _ident(tok: Token) -> str:
    """Identifier as Postgres stores it: unquoted names fold to lower case."""
    if tok.kind is TokenKind.QUOTED_IDENT:
        return tok.text[1:-1].replace('""', '"')
    return tok.text.lower()


def _peek(toks: list[Token], i: int) -> str | None:
    return toks[i].text if i < len(toks) else None


def _prev_word(toks: list[Token], i: int) -> str | None:
    return toks[i - 1].text.lower() if i > 0 else None


def _is_write_target(toks: list[Token], i: int) -> bool:
    prev = _prev_word(toks, i)
    if prev in _WRITE_WORDS:
        return True
    before = toks[i - 2].text.lower() if i > 1 else None
    return (before, prev) in _WRITE_LEADS
