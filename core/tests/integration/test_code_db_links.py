"""Code linked to real databases: env/test with pg-test, the flawed release with its shadow."""

from pathlib import Path

import pytest

from deployrisk.connectors.code import CodeOptions, file_key, link_code_to_db, snapshot_code
from deployrisk.connectors.git import GitRepo
from deployrisk.connectors.postgres import PgConnection
from deployrisk.connectors.postgres_catalog import snapshot_database
from deployrisk.connectors.shadow import ShadowConfig, build_shadow
from deployrisk.connectors.sql_patch import read_patch
from deployrisk.engine.model import Edge, EdgeKind, ObjectKey, ObjectKind
from tests.integration.conftest import dump_source_dsn
from tests.sql_files import DEMO

pytestmark = pytest.mark.integration
OPTIONS = CodeOptions(db_schemas=["loyalty", "reporting"])


def test_env_test_code_resolves_against_pg_test(demo_repo: Path, test_db: PgConnection) -> None:
    code = snapshot_code(GitRepo(demo_repo), "env/test", environment="test", options=OPTIONS)
    links = link_code_to_db(code, snapshot_database(test_db, environment="test"))
    calc = ObjectKey(ObjectKind.FUNCTION, "loyalty", "calc_points(bigint,numeric,text)")
    assert Edge(file_key("src/lib/points.ts"), calc, EdgeKind.CALLS) in links.edges
    assert links.unresolved == ()


def test_flawed_release_calls_a_function_the_patch_put_elsewhere(
    demo_repo: Path, prod_db: PgConnection, shadow_config: ShadowConfig
) -> None:
    code = snapshot_code(GitRepo(demo_repo), "release/142-flawed", environment="release",
                         options=OPTIONS)  # fmt: skip
    shadow = build_shadow(
        shadow_config,
        source_dsn=dump_source_dsn(shadow_config),
        source_conn=prod_db,
        patch=read_patch(DEMO / "patches" / "flawed"),
    )
    links = link_code_to_db(code, shadow.snapshot)
    assert [(u.file, u.name) for u in links.unresolved] == [
        ("src/app/api/points/expiring/route.ts", "loyalty.points_expiring")  # F10
    ]
