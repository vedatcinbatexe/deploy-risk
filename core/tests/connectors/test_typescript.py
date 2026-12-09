import pytest

from deployrisk.connectors.typescript import (
    DbRef,
    EnvRead,
    ImportKind,
    ImportRef,
    ImportResolver,
    Resolution,
    TsConfig,
    is_source_file,
    load_tsconfig,
    package_name,
    parse_module,
)

SCHEMAS = ["loyalty", "reporting"]


def parse(source: str, path: str = "src/a.ts"):  # type: ignore[no-untyped-def]
    return parse_module(path, source.encode(), db_schemas=SCHEMAS)


def test_imports_of_every_form() -> None:
    info = parse(
        """import { a } from './a';
import type { T } from "@/lib/types";
import def, * as ns from 'pkg';
import './side-effect.css';
export { b } from './b';
export * from './c';
export type { U } from './u';
const x = require('lodash/fp');
const y = await import('./lazy');
const z = require(name);  // not a literal: ignored
export const k = 1;
"""
    )
    assert info.imports == (
        ImportRef("./a", 1),
        ImportRef("@/lib/types", 2, type_only=True),
        ImportRef("pkg", 3),
        ImportRef("./side-effect.css", 4),
        ImportRef("./b", 5),
        ImportRef("./c", 6),
        ImportRef("./u", 7, type_only=True),
        ImportRef("lodash/fp", 8, dynamic=True),
        ImportRef("./lazy", 9, dynamic=True),
    )
    assert not info.has_errors


def test_sql_references_in_strings_and_templates() -> None:
    info = parse(
        """const a = await query('SELECT loyalty.calc_points($1) AS p');
const b = await query(`SELECT id,
       name
  FROM loyalty.v_active_campaigns c
  JOIN "reporting"."v_daily_points" d ON d.id = ${id}
 WHERE c.x = 1`);
await query('CALL loyalty.post_transaction($1, $2)');
const label = 'loyalty.calc_points is great';       // no SQL words: ignored
const other = 'SELECT other_schema.thing FROM t';  // unknown schema: ignored
const alias = 'SELECT c.name FROM campaigns c';    // alias.column: ignored
await supabase.rpc('award_points', { id });
"""
    )
    assert info.db_refs == (
        DbRef("loyalty.calc_points", 1, call=True),
        DbRef("loyalty.v_active_campaigns", 4, call=False),
        DbRef("reporting.v_daily_points", 5, call=False),
        DbRef("loyalty.post_transaction", 7, call=True),
        DbRef("award_points", 11, call=True, via="rpc"),
    )


def test_no_db_schemas_means_no_sql_scan() -> None:
    info = parse_module("a.ts", b"query('SELECT loyalty.calc_points()')")
    assert info.db_refs == ()


def test_config_reads_and_fallbacks() -> None:
    info = parse(
        """const a = Number(process.env.POINTS_EXPIRY_DAYS ?? '365');
const b = Number(process.env.GRACE);
const c = process.env.FLAG === 'true';
const d = process.env['BRACKETS'] || 'x';
const e = import.meta.env.VITE_API;
const f = (process.env.PAREN) ?? 1;
const g = fallback ?? process.env.RIGHT_SIDE;
const h = process.env;  // the whole env: not a key
"""
    )
    assert info.env_reads == (
        EnvRead("POINTS_EXPIRY_DAYS", 1, fallback=True),
        EnvRead("GRACE", 2, fallback=False),
        EnvRead("FLAG", 3, fallback=True),
        EnvRead("BRACKETS", 4, fallback=True),
        EnvRead("VITE_API", 5, fallback=False),
        EnvRead("PAREN", 6, fallback=True),
        EnvRead("RIGHT_SIDE", 7, fallback=False),
    )


@pytest.mark.parametrize("path", ["a.tsx", "a.jsx", "a.js", "a.mjs", "a.cjs", "a.mts"])
def test_every_grammar(path: str) -> None:
    jsx = "const el = <div>{x}</div>;" if path.endswith(("x", ".js")) else ""
    info = parse(f"import a from './a';\n{jsx}\nconst v = process.env.K;", path)
    assert [i.spec for i in info.imports] == ["./a"]
    assert [r.key for r in info.env_reads] == ["K"]


def test_syntax_errors_are_tolerated() -> None:
    info = parse("import a from './a';\nconst = = ;\nconst v = process.env.K ?? 1;")
    assert info.has_errors
    assert [i.spec for i in info.imports] == ["./a"]
    assert [r.key for r in info.env_reads] == ["K"]


def test_source_files() -> None:
    assert is_source_file("src/a.tsx")
    assert not is_source_file("src/types.d.ts")
    assert not is_source_file("styles.css")


# --- resolution --------------------------------------------------------------------------
FILES = {
    "src/lib/db.ts",
    "src/lib/index.ts",
    "src/lib/util/index.tsx",
    "src/components/Badge.tsx",
    "src/esm.ts",
    "src/data.json",
    "src/app/page.tsx",
    "shared/x.js",
}
TS = TsConfig(base_url="", paths=(("@/*", ("src/*",)), ("~shared", ("shared/x.js",))))


@pytest.mark.parametrize(
    ("importer", "spec", "expected"),
    [
        ("src/app/page.tsx", "../lib/db", Resolution(ImportKind.FILE, "src/lib/db.ts")),
        ("src/app/page.tsx", "../lib", Resolution(ImportKind.FILE, "src/lib/index.ts")),
        ("src/app/page.tsx", "../lib/util", Resolution(ImportKind.FILE, "src/lib/util/index.tsx")),
        ("src/app/page.tsx", "../esm.js", Resolution(ImportKind.FILE, "src/esm.ts")),
        ("src/app/page.tsx", "../data.json", Resolution(ImportKind.FILE, "src/data.json")),
        ("src/app/page.tsx", "@/components/Badge",
         Resolution(ImportKind.FILE, "src/components/Badge.tsx")),
        ("src/app/page.tsx", "~shared", Resolution(ImportKind.FILE, "shared/x.js")),
        ("src/app/page.tsx", "src/lib/db", Resolution(ImportKind.FILE, "src/lib/db.ts")),  # baseUrl
        ("src/app/page.tsx", "./missing", Resolution(ImportKind.UNRESOLVED, "src/app/missing")),
        ("src/app/page.tsx", "@/lib/gone", Resolution(ImportKind.UNRESOLVED, "src/lib/gone")),
        ("a.ts", "../outside", Resolution(ImportKind.UNRESOLVED, "../outside")),
        ("src/a.ts", "next/server", Resolution(ImportKind.PACKAGE, "next")),
        ("src/a.ts", "@types/pg", Resolution(ImportKind.PACKAGE, "@types/pg")),
        ("src/a.ts", "node:fs", Resolution(ImportKind.BUILTIN, "fs")),
        ("src/a.ts", "fs/promises", Resolution(ImportKind.BUILTIN, "fs/promises")),
        ("src/a.ts", "path", Resolution(ImportKind.BUILTIN, "path")),
    ],
)  # fmt: skip
def test_resolution(importer: str, spec: str, expected: Resolution) -> None:
    assert ImportResolver(FILES, TS).resolve(importer, spec) == expected


def test_resolution_without_tsconfig() -> None:
    resolver = ImportResolver(list(FILES))
    assert resolver.resolve("src/a.ts", "@/lib/db") == Resolution(ImportKind.PACKAGE, "@/lib")
    assert resolver.resolve("src/a.ts", "./lib/db").kind is ImportKind.FILE


def test_package_names() -> None:
    assert package_name("date-fns/subDays") == "date-fns"
    assert package_name("@scope/pkg/deep") == "@scope/pkg"
    assert package_name("@scope") == "@scope"


def test_tsconfig_with_comments_trailing_commas_and_extends() -> None:
    files = {
        "app/tsconfig.json": b"""{
  // comment with "quotes"
  "extends": "../tsconfig.base",
  "compilerOptions": {
    /* block */ "paths": { "@/*": ["./src/*",], },
  },
}""",
        "tsconfig.base.json": b'{"compilerOptions": {"baseUrl": "./", "strict": true}}',
    }
    config = load_tsconfig(files.get, "app/tsconfig.json")
    assert config.base_url == ""
    assert config.paths == (("@/*", ("src/*",)),)  # relative to the inherited baseUrl


def test_tsconfig_paths_without_base_url_and_missing_files() -> None:
    files = {"web/tsconfig.json": b'{"compilerOptions": {"paths": {"@/*": ["./src/*"]}}}'}
    expected = TsConfig(None, (("@/*", ("web/src/*",)),))
    assert load_tsconfig(files.get, "web/tsconfig.json") == expected
    assert load_tsconfig(files.get, "nope.json") == TsConfig()
    assert load_tsconfig({"t.json": b"not json"}.get, "t.json") == TsConfig()
    assert load_tsconfig({"t.json": b"[1]"}.get, "t.json") == TsConfig()
    looping = {"a.json": b'{"extends": "./b"}', "b.json": b'{"extends": "./a.json"}'}
    assert load_tsconfig(looping.get, "a.json") == TsConfig()
