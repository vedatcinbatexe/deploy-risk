from pathlib import Path

import pytest

from deployrisk.engine.findings import FindingCode, Severity
from deployrisk.project import ProjectError, expand, load_project, parse_project
from tests.sql_files import DEMO

ENV = {
    "DEPLOYRISK_TEST_DSN": "postgresql://ro:secret@t/app",
    "DEPLOYRISK_PROD_DSN": "postgresql://ro:secret@p/app",
    "DEPLOYRISK_BASELINE_DSN": "postgresql://ro:secret@p/app_baseline",
    "DEPLOYRISK_SHADOW_DSN": "postgresql://sh:sh@s/postgres",
}


def test_expand() -> None:
    assert expand("a ${X} b ${Y:-dflt} ${Z:-}", {"X": "1"}) == "a 1 b dflt "
    with pytest.raises(ProjectError, match="NOPE is not set"):
        expand("${NOPE}", {})


def test_demo_project() -> None:
    project = load_project(DEMO / "deployrisk.yml", ENV)
    assert project.name == "loyalty"
    assert project.repo == (DEMO / ".generated" / "loyalty-web").resolve()
    assert project.code_root == ""  # "." in the file
    assert project.db_schemas == ("loyalty", "reporting")
    assert project.env_specific == ("DATABASE_URL",)
    assert (project.test.git_ref, project.test.db) == ("env/test", ENV["DEPLOYRISK_TEST_DSN"])
    assert project.test.config == (DEMO / "config" / "test.env").resolve()
    assert project.prod.baseline_db == ENV["DEPLOYRISK_BASELINE_DSN"]
    assert project.shadow is not None
    assert project.shadow.pg_dump == ("pg_dump",)
    assert project.shadow.dump_source is None
    assert project.max_hops == 2
    assert project.coverage == ()  # `make demo` passes --coverage per scenario
    assert project.db_tests == ("db/tests/*.sql",)
    assert [m.name for m in project.modules] == ["campaigns", "points", "reports", "database"]
    assert project.modules[2].schemas == ("reporting",)


def parse(data: dict[str, object], env: dict[str, str] | None = None):  # type: ignore[no-untyped-def]
    return parse_project(data, Path("/proj"), env or {})


def test_options() -> None:
    project = parse({
        "code": {"root": "./apps/web/"},
        "environments": {"prod": {"baseline_db": "baselines/prod.json"}},
        "shadow_db": {"dsn": "postgresql://s/postgres",
                      "pg_dump": "docker exec -e PGPASSWORD c pg_dump",
                      "dump_source": "postgresql://pg-prod/app"},
        "ignore": [{"code": "unrelated_drift", "subject": "reporting.*", "reason": "owned by BI"}],
        "severity": {"DATA_CHANGE": "low"},
        "drift": {"max_hops": 3},
        "tests": {"coverage": ["${COV:-coverage}/lcov.info"], "db": ["./db/tests/**/*.sql"]},
        "modules": [{"name": "web", "paths": ["./apps/web/"]}, {"name": "db", "schemas": ["s"]}],
    })  # fmt: skip
    assert project.name == "proj"
    assert project.code_root == "apps/web"
    assert project.prod.baseline_db == str(Path("/proj/baselines/prod.json").resolve())
    assert project.test.db is None
    assert project.shadow is not None
    assert project.shadow.pg_dump == ("docker", "exec", "-e", "PGPASSWORD", "c", "pg_dump")
    assert project.shadow.dump_source == "postgresql://pg-prod/app"
    (rule,) = project.ignore
    assert (rule.code, rule.subject, rule.reason) == (
        FindingCode.UNRELATED_DRIFT,
        "reporting.*",
        "owned by BI",
    )
    assert project.severity == {FindingCode.DATA_CHANGE: Severity.LOW}
    assert project.max_hops == 3
    assert project.coverage == ("coverage/lcov.info",)
    assert project.db_tests == ("db/tests/**/*.sql",)
    assert [(m.name, m.paths, m.schemas) for m in project.modules] == [
        ("web", ("apps/web",), ()), ("db", (), ("s",))
    ]  # fmt: skip
    assert parse({"shadow_db": "postgresql://x"}).shadow.dsn == "postgresql://x"  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"ignore": [{"code": "DATA_CHANGE"}]}, "needs a reason"),
        ({"ignore": [{"reason": "x"}]}, "needs a code or a subject"),
        ({"ignore": ["DATA_CHANGE"]}, "must be a mapping"),
        ({"ignore": [{"code": "NOPE", "reason": "x"}]}, "unknown finding code"),
        ({"ignore": {"a": 1}}, "must be a list"),
        ({"severity": {"DATA_CHANGE": "huge"}}, "unknown severity"),
        ({"code": {"root": "../elsewhere"}}, "inside the repo"),
        ({"code": "x"}, "code must be a mapping"),
        ({"environments": {"test": "x"}}, "environments.test must be a mapping"),
        ({"shadow_db": 5}, "DSN or a mapping"),
        ({"shadow_db": {"pg_dump": "x"}}, "dsn is required"),
        ({"drift": {"max_hops": -1}}, "non-negative"),
        ({"project": ["x"]}, "must be a string"),
        ({"tests": {"db": ["../other/*.sql"]}}, "tests.db must be a glob inside the repo"),
        ({"tests": {"db": ["."]}}, "tests.db must be a glob inside the repo"),
        ({"tests": ["x"]}, "tests must be a mapping"),
        ({"modules": [{"paths": ["src"]}]}, "must be a mapping with a name"),
        ({"modules": ["web"]}, "must be a mapping with a name"),
        ({"modules": [{"name": "web"}]}, "needs paths or schemas"),
        ({"modules": [{"name": "web", "paths": ["../x"]}]}, "module paths must stay inside"),
    ],
)
def test_errors(data: dict[str, object], message: str) -> None:
    with pytest.raises(ProjectError, match=message):
        parse(data)


def test_file_errors(tmp_path: Path) -> None:
    with pytest.raises(ProjectError, match="cannot read"):
        load_project(tmp_path / "missing.yml")
    (tmp_path / "bad.yml").write_text("a: [", encoding="utf-8")
    with pytest.raises(ProjectError, match="not valid YAML"):
        load_project(tmp_path / "bad.yml")
    (tmp_path / "list.yml").write_text("- a", encoding="utf-8")
    with pytest.raises(ProjectError, match="must be a mapping"):
        load_project(tmp_path / "list.yml")
