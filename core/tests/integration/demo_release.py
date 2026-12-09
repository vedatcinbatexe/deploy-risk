"""Builds the demo's Release inputs from the real connectors (what the A9 runner will do)."""

from pathlib import Path

from deployrisk.connectors.code import CodeOptions, link_code_to_db, snapshot_code
from deployrisk.connectors.config import new_run_key, snapshot_config
from deployrisk.connectors.git import GitRepo
from deployrisk.connectors.postgres import PgConnection
from deployrisk.connectors.postgres_catalog import snapshot_database
from deployrisk.connectors.shadow import ShadowConfig, build_shadow
from deployrisk.connectors.sql_patch import read_patch
from deployrisk.engine.checks.inputs import CodeRelease, ConfigRelease, DbRelease, Release
from tests.integration.conftest import dump_source_dsn
from tests.sql_files import DEMO

SCENARIOS = {"good": "release/142", "flawed": "release/142-flawed"}
CODE_OPTIONS = CodeOptions(db_schemas=["loyalty", "reporting"])
ENV_SPECIFIC = ["DATABASE_URL"]  # as in demo/deployrisk.yml


def demo_release(
    scenario: str,
    *,
    repo_path: Path,
    test_db: PgConnection,
    prod_db: PgConnection,
    baseline_db: PgConnection | None,
    shadow_config: ShadowConfig,
) -> Release:
    ref = SCENARIOS[scenario]
    shadow = build_shadow(
        shadow_config,
        source_dsn=dump_source_dsn(shadow_config),
        source_conn=prod_db,
        patch=read_patch(DEMO / "patches" / scenario),
    )
    db = DbRelease(
        test=snapshot_database(test_db, environment="test"),
        prod=snapshot_database(prod_db, environment="prod"),
        release=shadow.snapshot,
        statements=shadow.statements,
        baseline=snapshot_database(baseline_db, environment="baseline") if baseline_db else None,
    )
    repo = GitRepo(repo_path)

    def code(r: str, env: str):  # type: ignore[no-untyped-def]
        return snapshot_code(repo, r, environment=env, options=CODE_OPTIONS)

    code_release = CodeRelease(
        test=code("env/test", "test"),
        prod=code("env/prod", "prod"),
        release=code(ref, "release"),
        release_not_in_test=repo.commits("env/test", ref),
        test_not_in_release=repo.commits(ref, "env/test"),
        prod_not_in_release=repo.commits(ref, "env/prod"),
        release_not_in_prod=repo.commits("env/prod", ref),
        prod_not_in_test=repo.commits("env/test", "env/prod"),
        test_not_in_prod=repo.commits("env/prod", "env/test"),
    )
    key = new_run_key()

    def config(env: str):  # type: ignore[no-untyped-def]
        return snapshot_config(DEMO / "config" / f"{env}.env", environment=env, run_key=key,
                               env_specific=ENV_SPECIFIC)  # fmt: skip

    return Release(
        scenario, db, code_release,
        config=ConfigRelease(test=config("test"), prod=config("prod")),
        release_links=link_code_to_db(code_release.release, db.release),
        test_links=link_code_to_db(code_release.test, db.test),
    )  # fmt: skip
