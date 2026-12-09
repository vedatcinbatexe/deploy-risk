import pytest

from deployrisk.engine.model import ObjectKind
from deployrisk.sql.statements import Action, Statement, Target, split_statements

K = ObjectKind


def one(sql: str) -> Statement:
    (stmt,) = split_statements(sql)
    return stmt


def test_split_respects_strings_comments_and_dollar_quotes() -> None:
    sql = """-- header; not a statement
CREATE FUNCTION f() RETURNS text AS $$
BEGIN
  RETURN 'a;b'; -- inner ;
END $$ LANGUAGE plpgsql;

/* between; */ UPDATE t SET x = ';' WHERE id = 1;
SELECT 1"""
    stmts = split_statements(sql)
    assert [(s.action, s.line, s.end_line) for s in stmts] == [
        (Action.CREATE, 2, 5),
        (Action.DATA, 7, 7),
        (Action.OTHER, 8, 8),
    ]
    assert stmts[0].text.startswith("CREATE FUNCTION f()")
    assert stmts[0].text.endswith("LANGUAGE plpgsql;")
    assert stmts[1].text == "UPDATE t SET x = ';' WHERE id = 1;"
    assert stmts[2].text == "SELECT 1"  # no trailing ";" needed


def test_begin_atomic_bodies_are_one_statement() -> None:
    sql = """CREATE FUNCTION f(a int) RETURNS int LANGUAGE sql
BEGIN ATOMIC
  SELECT CASE WHEN a > 0 THEN 1 ELSE 0 END;
  SELECT 2;
END;
SELECT 3;"""
    stmts = split_statements(sql)
    assert len(stmts) == 2
    assert stmts[0].text.endswith("END;")
    assert stmts[1].text == "SELECT 3;"


def test_psql_meta_commands_are_kept_apart() -> None:
    stmts = split_statements("\\set ON_ERROR_STOP on\nSELECT 1;\n\\i other.sql\n")
    assert [(s.action, s.text, s.line) for s in stmts] == [
        (Action.META, "\\set ON_ERROR_STOP on", 1),
        (Action.OTHER, "SELECT 1;", 2),
        (Action.META, "\\i other.sql", 3),
    ]


def test_empty_and_comment_only_scripts() -> None:
    assert split_statements("") == []
    assert split_statements("-- nothing\n/* here */\n;") != []  # a lone ";" is a statement
    assert split_statements("-- nothing\n/* here */\n") == []


@pytest.mark.parametrize(
    ("sql", "action", "target", "keyword"),
    [
        ("CREATE TABLE loyalty.t (id int);", Action.CREATE,
         Target(K.TABLE, "loyalty", "t"), "CREATE TABLE"),
        ("create unlogged table if not exists T (id int);", Action.CREATE,
         Target(K.TABLE, None, "t"), "CREATE UNLOGGED TABLE"),
        ('CREATE OR REPLACE VIEW "Rep"."My View" AS SELECT 1;', Action.REPLACE,
         Target(K.VIEW, "Rep", "My View"), "CREATE OR REPLACE VIEW"),
        ("CREATE MATERIALIZED VIEW r.mv AS SELECT 1;", Action.CREATE,
         Target(K.MATERIALIZED_VIEW, "r", "mv"), "CREATE MATERIALIZED VIEW"),
        ("CREATE OR REPLACE FUNCTION s.f(a int, b text DEFAULT 'x') RETURNS int AS $$ $$;",
         Action.REPLACE, Target(K.FUNCTION, "s", "f", args="a int, b text DEFAULT 'x'"),
         "CREATE OR REPLACE FUNCTION"),
        ("CREATE PROCEDURE p() LANGUAGE sql AS $$ $$;", Action.CREATE,
         Target(K.PROCEDURE, None, "p", args=""), "CREATE PROCEDURE"),
        ("CREATE UNIQUE INDEX CONCURRENTLY IF NOT EXISTS ix ON ONLY s.t (a);", Action.CREATE,
         Target(K.INDEX, "s", "ix", parent="t"), "CREATE UNIQUE INDEX"),
        ("CREATE INDEX ON s.t (a);", Action.CREATE, None, "CREATE INDEX"),
        ("CREATE TRIGGER trg AFTER INSERT ON s.t FOR EACH ROW EXECUTE FUNCTION f();",
         Action.CREATE, Target(K.TRIGGER, "s", "trg", parent="t"), "CREATE TRIGGER"),
        ("CREATE SCHEMA IF NOT EXISTS reporting;", Action.CREATE,
         Target(K.SCHEMA, "reporting", "reporting"), "CREATE SCHEMA"),
        ("CREATE DOMAIN s.pos AS int CHECK (VALUE > 0);", Action.CREATE,
         Target(K.TYPE, "s", "pos"), "CREATE DOMAIN"),
        ("CREATE SEQUENCE s.seq;", Action.CREATE, Target(K.SEQUENCE, "s", "seq"),
         "CREATE SEQUENCE"),
        ("CREATE EXTENSION pgcrypto;", Action.CREATE, Target(None, None, "pgcrypto"),
         "CREATE EXTENSION"),
        ("CREATE EVENT TRIGGER et ON ddl_command_end EXECUTE FUNCTION f();", Action.CREATE,
         Target(None, None, "et"), "CREATE EVENT TRIGGER"),
        ("ALTER TABLE IF EXISTS ONLY s.t ADD COLUMN c int;", Action.ALTER,
         Target(K.TABLE, "s", "t"), "ALTER TABLE"),
        ("ALTER FUNCTION s.f(int) OWNER TO x;", Action.ALTER,
         Target(K.FUNCTION, "s", "f", args="int"), "ALTER FUNCTION"),
        ("ALTER TRIGGER trg ON s.t RENAME TO trg2;", Action.ALTER,
         Target(K.TRIGGER, "s", "trg", parent="t"), "ALTER TRIGGER"),
        ("ALTER SCHEMA old RENAME TO new;", Action.ALTER, Target(K.SCHEMA, "old", "old"),
         "ALTER SCHEMA"),
        ("ALTER MATERIALIZED VIEW r.mv RENAME TO mv2;", Action.ALTER,
         Target(K.MATERIALIZED_VIEW, "r", "mv"), "ALTER MATERIALIZED VIEW"),
        ("ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO r;", Action.OTHER, None,
         "ALTER"),
        ("CREATE CAST (int AS text) WITH INOUT;", Action.OTHER, None, "CREATE"),
        ("GRANT SELECT ON s.t TO r;", Action.OTHER, None, "GRANT"),
        ("DO $$ BEGIN END $$;", Action.OTHER, None, "DO"),
        ("BEGIN;", Action.TRANSACTION, None, "BEGIN"),
        ("COMMIT;", Action.TRANSACTION, None, "COMMIT"),
        ("SET search_path TO loyalty, public;", Action.SESSION, None, "SET"),
        ("INSERT INTO s.t (a, b) VALUES (1, 2);", Action.DATA, Target(None, "s", "t"),
         "INSERT"),
        ("MERGE INTO s.t USING x ON true WHEN MATCHED THEN DELETE;", Action.DATA,
         Target(None, "s", "t"), "MERGE"),
        ("COPY s.t FROM stdin;", Action.DATA, Target(None, "s", "t"), "COPY"),
        ("WITH x AS (SELECT 1) INSERT INTO s.t SELECT * FROM x;", Action.DATA,
         Target(None, "s", "t"), "INSERT"),
        ("WITH x AS (SELECT 1) SELECT * FROM x;", Action.OTHER, None, "WITH"),
        ("1;", Action.OTHER, None, "1"),
    ],
)  # fmt: skip
def test_classification(sql: str, action: Action, target: Target | None, keyword: str) -> None:
    stmt = one(sql)
    assert (stmt.action, stmt.target, stmt.keyword) == (action, target, keyword)


@pytest.mark.parametrize(
    ("sql", "targets"),
    [
        ("DROP TABLE IF EXISTS a, s.b CASCADE;", [Target(K.TABLE, None, "a"),
                                                  Target(K.TABLE, "s", "b")]),
        ("DROP FUNCTION s.f(int), s.g();", [Target(K.FUNCTION, "s", "f", args="int"),
                                            Target(K.FUNCTION, "s", "g", args="")]),
        ("DROP FUNCTION s.f;", [Target(K.FUNCTION, "s", "f")]),
        ("DROP TRIGGER IF EXISTS trg ON s.t;", [Target(K.TRIGGER, "s", "trg", parent="t")]),
        ("DROP INDEX CONCURRENTLY s.ix;", [Target(K.INDEX, "s", "ix")]),
        ("DROP MATERIALIZED VIEW r.mv;", [Target(K.MATERIALIZED_VIEW, "r", "mv")]),
        ("DROP SCHEMA x;", [Target(K.SCHEMA, None, "x")]),
        ("DROP OWNED BY r;", []),
    ],
)  # fmt: skip
def test_drop_targets(sql: str, targets: list[Target]) -> None:
    stmt = one(sql)
    assert stmt.action is (Action.DROP if targets else Action.OTHER)
    assert list(stmt.targets) == targets


@pytest.mark.parametrize(
    ("sql", "qualified", "targets"),
    [
        ("UPDATE loyalty.campaign SET max_bonus_points = 500;", False, ["campaign"]),
        ("UPDATE ONLY t SET a = 1 WHERE id = 2;", True, ["t"]),
        ("UPDATE t SET a = (SELECT 1 FROM u WHERE u.id = 1);", False, ["t"]),  # nested WHERE
        ("DELETE FROM t;", False, ["t"]),
        ("delete from t where true;", True, ["t"]),
        ("TRUNCATE TABLE a, b;", False, ["a", "b"]),
        ("INSERT INTO t VALUES (1);", None, ["t"]),
    ],
)
def test_data_statements(sql: str, qualified: bool | None, targets: list[str]) -> None:
    stmt = one(sql)
    assert stmt.action is Action.DATA
    assert stmt.qualified is qualified
    assert [t.name for t in stmt.targets] == targets
    assert not stmt.is_ddl


def test_ddl_flag_and_display() -> None:
    assert one("DROP TABLE t;").is_ddl
    assert Target(K.TRIGGER, "s", "trg", parent="t").display() == "s.trg on t"
    assert Target(K.FUNCTION, None, "f", args="int").display() == "f(int)"
    assert one("SELECT 1;").target is None
