"""TypeScript / JavaScript: imports, database references and config reads.

Each module is parsed with tree-sitter, which is error-tolerant: a file with
a syntax error still yields everything outside the broken part.

From each module we extract:
- **imports**: ``import … from``, ``export … from``, ``import type``,
  ``require()`` and ``import()`` with a string argument;
- **database references**: ``schema.object`` in string and template literals
  that look like SQL, for the schemas the project declares (``loyalty.calc_points(``
  is a call, ``FROM loyalty.v_active_campaigns`` a relation), and
  ``.rpc('name')`` calls;
- **config reads**: ``process.env.X``, ``process.env['X']`` and
  ``import.meta.env.X``, with whether the code has a fallback
  (``?? 'default'``, ``|| …``, or a comparison such as ``=== 'true'``).

Import specifiers are resolved like TypeScript's "bundler" resolution:
relative paths, ``tsconfig.json`` ``baseUrl`` and ``paths`` (``@/*``),
extensions and ``index`` files. Anything else is an npm package or a Node
built-in.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cache
from typing import Final

import tree_sitter_javascript
import tree_sitter_typescript
from tree_sitter import Language, Node, Parser

from deployrisk.sql.tokenizer import TokenKind, significant, tokenize

SOURCE_EXTENSIONS: Final = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
_RESOLVE_EXTENSIONS: Final = (".ts", ".tsx", ".d.ts", ".js", ".jsx", ".mjs", ".cjs", ".json")
_JS_TO_TS: Final = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}
_SQL_HINT: Final = re.compile(
    r"\b(select|insert|update|delete|call|from|join|into|merge|with|returning)\b", re.IGNORECASE
)
_FALLBACK_OPERATORS: Final = frozenset({"??", "||", "===", "!==", "==", "!="})
NODE_BUILTINS: Final = frozenset(
    {"assert", "async_hooks", "buffer", "child_process", "cluster", "console", "crypto", "dgram",
     "dns", "events", "fs", "fs/promises", "http", "http2", "https", "module", "net", "os", "path",
     "perf_hooks", "process", "querystring", "readline", "stream", "string_decoder", "timers",
     "tls", "tty", "url", "util", "v8", "vm", "worker_threads", "zlib"}
)  # fmt: skip


# ---------------------------------------------------------------------------------------
# Extraction
@dataclass(frozen=True, slots=True)
class ImportRef:
    spec: str
    line: int
    type_only: bool = False
    dynamic: bool = False  # require() / import()


@dataclass(frozen=True, slots=True)
class DbRef:
    name: str  # "loyalty.calc_points", or an unqualified name for .rpc('name')
    line: int
    call: bool  # a function / procedure call rather than a relation
    via: str = "sql"  # "sql" (string literal) or "rpc"


@dataclass(frozen=True, slots=True)
class EnvRead:
    key: str
    line: int
    fallback: bool


@dataclass(frozen=True, slots=True)
class ModuleInfo:
    imports: tuple[ImportRef, ...] = ()
    db_refs: tuple[DbRef, ...] = ()
    env_reads: tuple[EnvRead, ...] = ()
    has_errors: bool = False  # tree-sitter found a syntax error somewhere


def is_source_file(path: str) -> bool:
    return path.endswith(SOURCE_EXTENSIONS) and not path.endswith(".d.ts")


@cache
def _parser(kind: str) -> Parser:
    if kind == "tsx":
        language = Language(tree_sitter_typescript.language_tsx())
    elif kind == "ts":
        language = Language(tree_sitter_typescript.language_typescript())
    else:
        language = Language(tree_sitter_javascript.language())
    return Parser(language)


def _grammar(path: str) -> str:
    if path.endswith(".tsx"):
        return "tsx"
    if path.endswith((".ts", ".mts", ".cts")):
        return "ts"
    return "js"


def parse_module(path: str, source: bytes, *, db_schemas: Collection[str] = ()) -> ModuleInfo:
    tree = _parser(_grammar(path)).parse(source)
    extractor = _Extractor(frozenset(s.lower() for s in db_schemas))
    for node in _walk(tree.root_node):
        extractor.visit(node)
    return ModuleInfo(
        tuple(extractor.imports),
        tuple(dict.fromkeys(extractor.db_refs)),
        tuple(extractor.env_reads),
        tree.root_node.has_error,
    )


def _walk(root: Node) -> Iterator[Node]:
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(reversed(node.children))


def _text(node: Node | None) -> str:
    return "" if node is None or node.text is None else node.text.decode("utf-8", "replace")


def _line(node: Node) -> int:
    return node.start_point.row + 1


def _string_value(node: Node | None) -> str | None:
    """The value of a plain string literal (or a template without substitutions)."""
    if node is None:
        return None
    if node.type == "string":
        parts = (c for c in node.children if c.type in ("string_fragment", "escape_sequence"))
        return "".join(_text(c) for c in parts)
    if node.type == "template_string" and not any(
        c.type == "template_substitution" for c in node.children
    ):
        return _text(node)[1:-1]
    return None


@dataclass
class _Extractor:
    db_schemas: frozenset[str]
    imports: list[ImportRef] = field(default_factory=list)
    db_refs: list[DbRef] = field(default_factory=list)
    env_reads: list[EnvRead] = field(default_factory=list)

    def visit(self, node: Node) -> None:
        handler = _HANDLERS.get(node.type)
        if handler is not None:
            handler(self, node)

    # --- imports -----------------------------------------------------------------------
    def _import_statement(self, node: Node) -> None:
        spec = _string_value(node.child_by_field_name("source"))
        if spec is not None:
            type_only = any(c.type == "type" for c in node.children)
            self.imports.append(ImportRef(spec, _line(node), type_only=type_only))

    def _export_statement(self, node: Node) -> None:
        spec = _string_value(node.child_by_field_name("source"))
        if spec is not None:
            type_only = any(c.type == "type" for c in node.children)
            self.imports.append(ImportRef(spec, _line(node), type_only=type_only))

    def _call_expression(self, node: Node) -> None:
        function = node.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        first = _first_argument(arguments)
        if function is None:
            return
        is_require = function.type == "identifier" and _text(function) == "require"
        if is_require or function.type == "import":
            spec = _string_value(first)
            if spec is not None:
                self.imports.append(ImportRef(spec, _line(node), dynamic=True))
        elif function.type == "member_expression":
            prop = function.child_by_field_name("property")
            name = _string_value(first)
            if _text(prop) == "rpc" and name:
                self.db_refs.append(DbRef(name, _line(node), call=True, via="rpc"))

    # --- SQL in strings ----------------------------------------------------------------
    def _string(self, node: Node) -> None:
        if not self.db_schemas or node.parent is None or node.parent.type in (
            "import_statement", "export_statement"
        ):  # fmt: skip
            return
        text = _literal_with_placeholders(node)
        if not _SQL_HINT.search(text):
            return
        toks = significant(tokenize(text))
        for i in range(len(toks) - 2):
            first, dot, second = toks[i], toks[i + 1], toks[i + 2]
            if dot.text != "." or (i > 0 and toks[i - 1].text == "."):
                continue
            schema, name = _sql_ident(first.text, first.kind), _sql_ident(second.text, second.kind)
            if schema is None or name is None or schema not in self.db_schemas:
                continue
            call = i + 3 < len(toks) and toks[i + 3].text == "("
            self.db_refs.append(DbRef(f"{schema}.{name}", _line(node) + first.line - 1, call))

    # --- config ------------------------------------------------------------------------
    def _member_expression(self, node: Node) -> None:
        obj = node.child_by_field_name("object")
        if obj is None or not _is_env_object(obj):
            return
        key = _text(node.child_by_field_name("property"))
        if key:
            self.env_reads.append(EnvRead(key, _line(node), _has_fallback(node)))

    def _subscript_expression(self, node: Node) -> None:
        obj = node.child_by_field_name("object")
        key = _string_value(node.child_by_field_name("index"))
        if obj is not None and _is_env_object(obj) and key:
            self.env_reads.append(EnvRead(key, _line(node), _has_fallback(node)))


_HANDLERS: Final[dict[str, Callable[[_Extractor, Node], None]]] = {
    "import_statement": _Extractor._import_statement,
    "export_statement": _Extractor._export_statement,
    "call_expression": _Extractor._call_expression,
    "string": _Extractor._string,
    "template_string": _Extractor._string,
    "member_expression": _Extractor._member_expression,
    "subscript_expression": _Extractor._subscript_expression,
}


def _first_argument(arguments: Node | None) -> Node | None:
    if arguments is None:
        return None
    return next((c for c in arguments.named_children if c.type != "comment"), None)


def _literal_with_placeholders(node: Node) -> str:
    """String content, with ``${…}`` replaced by a placeholder of the same line count."""
    if node.type == "string":
        return _text(node)[1:-1]
    parts: list[str] = []
    for child in node.children:
        if child.type == "template_substitution":
            parts.append("0" + "\n" * _text(child).count("\n"))
        elif child.type != "`":
            parts.append(_text(child))
    return "".join(parts)


def _sql_ident(text: str, kind: TokenKind) -> str | None:
    if kind is TokenKind.WORD:
        return text.lower()
    if kind is TokenKind.QUOTED_IDENT and len(text) >= 2:
        return text[1:-1].replace('""', '"')
    return None


def _is_env_object(node: Node) -> bool:
    """``process.env`` or ``import.meta.env``."""
    if node.type != "member_expression" or _text(node.child_by_field_name("property")) != "env":
        return False
    owner = node.child_by_field_name("object")
    if owner is None:
        return False
    if owner.type == "identifier":
        return _text(owner) == "process"
    return owner.type in ("meta_property", "import_meta") or _text(owner) == "import.meta"


def _has_fallback(node: Node) -> bool:
    """Whether the read is guarded: ``X ?? d``, ``X || d``, ``X === 'true'`` …"""
    current = node
    parent = node.parent
    while parent is not None and parent.type == "parenthesized_expression":
        current, parent = parent, parent.parent
    if parent is None or parent.type != "binary_expression":
        return False
    operator = parent.child_by_field_name("operator")
    left = parent.child_by_field_name("left")
    op = _text(operator)
    if op in ("??", "||"):
        return left is not None and left.id == current.id
    return op in _FALLBACK_OPERATORS


# ---------------------------------------------------------------------------------------
# Resolution
class ImportKind(StrEnum):
    FILE = "file"
    PACKAGE = "package"
    BUILTIN = "builtin"
    UNRESOLVED = "unresolved"  # a local path (relative or alias) that matches no file


@dataclass(frozen=True, slots=True)
class Resolution:
    kind: ImportKind
    target: str  # file path, package name, built-in name, or the unmatched base path


@dataclass(frozen=True, slots=True)
class TsConfig:
    """The parts of tsconfig.json that matter for resolution, with repo-relative paths."""

    base_url: str | None = None  # repo-relative directory, "" for the root
    paths: tuple[tuple[str, tuple[str, ...]], ...] = ()  # pattern → repo-relative targets


def load_tsconfig(read: Callable[[str], bytes | None], path: str = "tsconfig.json") -> TsConfig:
    """Load a tsconfig (or jsconfig), following relative ``extends``.

    ``read`` returns a repo file's bytes, or None if it doesn't exist.
    """
    base_url: str | None = None
    paths: tuple[tuple[str, tuple[str, ...]], ...] = ()
    paths_dir: str | None = None
    seen: set[str] = set()
    chain: list[tuple[str, dict[str, object]]] = []
    current: str | None = path
    while current is not None and current not in seen:
        seen.add(current)
        raw = read(current)
        if raw is None:
            break
        data = _jsonc(raw)
        chain.append((current, data))
        extends = data.get("extends")
        current = None
        if isinstance(extends, str) and extends.startswith("."):
            target = posixpath.normpath(posixpath.join(posixpath.dirname(chain[-1][0]), extends))
            current = target if target.endswith(".json") else target + ".json"
    for config_path, data in reversed(chain):  # base first, so the leaf overrides
        options = data.get("compilerOptions")
        if not isinstance(options, dict):
            continue
        directory = posixpath.dirname(config_path)
        if isinstance(options.get("baseUrl"), str):
            base_url = _norm(posixpath.join(directory, options["baseUrl"]))
        if isinstance(options.get("paths"), dict):
            paths_dir = directory
            paths = tuple(
                (pattern, tuple(t for t in targets if isinstance(t, str)))
                for pattern, targets in options["paths"].items()
                if isinstance(targets, list)
            )
    if paths:  # paths are relative to baseUrl, or to the tsconfig that declares them
        root = base_url if base_url is not None else _norm(paths_dir or "")
        paths = tuple(
            (pattern, tuple(_norm(posixpath.join(root, t)) for t in targets))
            for pattern, targets in paths
        )
    return TsConfig(base_url, paths)


def _norm(path: str) -> str:
    normalized = posixpath.normpath(path)
    return "" if normalized == "." else normalized


def _jsonc(raw: bytes) -> dict[str, object]:
    """Parse JSON with comments and trailing commas (tsconfig style)."""
    text = raw.decode("utf-8-sig", "replace")
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            out.append(text[i : j + 1])
            i = j + 1
        elif text.startswith("//", i):
            i = text.find("\n", i)
            i = n if i < 0 else i
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            out.append(c)
            i += 1
    cleaned = re.sub(r",(\s*[}\]])", r"\1", "".join(out))
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


class ImportResolver:
    def __init__(self, files: Collection[str], tsconfig: TsConfig | None = None) -> None:
        self.files = files if isinstance(files, set | frozenset) else set(files)
        self.tsconfig = tsconfig or TsConfig()

    def resolve(self, importer: str, spec: str) -> Resolution:
        if spec.startswith((".", "/")):
            base = _norm(posixpath.join(posixpath.dirname(importer), spec))
            return self._local(base)
        for base in self._alias_bases(spec):
            found = self._find(base)
            if found is not None:
                return Resolution(ImportKind.FILE, found)
        name = spec.removeprefix("node:")
        if spec.startswith("node:") or name in NODE_BUILTINS or name.split("/")[0] in NODE_BUILTINS:
            return Resolution(ImportKind.BUILTIN, name)
        if self._matches_alias(spec):  # an alias that points nowhere: a missing local module
            bases = list(self._alias_bases(spec))
            return Resolution(ImportKind.UNRESOLVED, bases[0] if bases else spec)
        return Resolution(ImportKind.PACKAGE, package_name(spec))

    def _local(self, base: str) -> Resolution:
        if base.startswith(".."):
            return Resolution(ImportKind.UNRESOLVED, base)
        found = self._find(base)
        if found is not None:
            return Resolution(ImportKind.FILE, found)
        return Resolution(ImportKind.UNRESOLVED, base)

    def _find(self, base: str) -> str | None:
        for candidate in candidate_paths(base):
            if candidate in self.files:
                return candidate
        return None

    def _alias_bases(self, spec: str) -> Iterator[str]:
        for pattern, targets in self.tsconfig.paths:
            star = _match(pattern, spec)
            if star is None:
                continue
            for target in targets:
                yield target.replace("*", star, 1)
        if self.tsconfig.base_url is not None:
            yield _norm(posixpath.join(self.tsconfig.base_url, spec))

    def _matches_alias(self, spec: str) -> bool:
        return any(_match(pattern, spec) is not None for pattern, _ in self.tsconfig.paths)


def _match(pattern: str, spec: str) -> str | None:
    """The part of ``spec`` matched by ``*`` in ``pattern``, or None."""
    if "*" not in pattern:
        return "" if pattern == spec else None
    prefix, _, suffix = pattern.partition("*")
    if spec.startswith(prefix) and spec.endswith(suffix) and len(spec) >= len(prefix) + len(suffix):
        return spec[len(prefix) : len(spec) - len(suffix)]
    return None


def candidate_paths(base: str) -> Iterator[str]:
    """The files an extension-less import base can resolve to, in resolution order."""
    yield base
    stem, ext = posixpath.splitext(base)
    for replacement in _JS_TO_TS.get(ext, ()):  # ESM style: './x.js' written for 'x.ts'
        yield stem + replacement
    for extension in _RESOLVE_EXTENSIONS:
        yield base + extension
    for extension in _RESOLVE_EXTENSIONS:
        yield posixpath.join(base, "index" + extension) if base else "index" + extension


def package_name(spec: str) -> str:
    parts = spec.split("/")
    return "/".join(parts[:2]) if spec.startswith("@") and len(parts) > 1 else parts[0]
