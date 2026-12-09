"""API tests: a scratch app store, a workspace with the demo app repo, a client with a key."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from deployrisk.store.db import engine_for, transaction
from deployrisk.store.models import Base
from deployrisk.store.testing import scratch_store
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text

from deployrisk_api import auth
from deployrisk_api.app import create_app
from deployrisk_api.settings import Settings

DEMO = Path(__file__).resolve().parents[2] / "demo"


@pytest.fixture(scope="session")
def store_dsn() -> Iterator[str]:
    try:
        with scratch_store() as dsn:
            yield dsn
    except psycopg.OperationalError as exc:
        message = f"app-db not reachable ({type(exc).__name__}); run `make up`"
        if os.environ.get("DEPLOYRISK_REQUIRE_DB") == "1":
            pytest.fail(f"{message} and DEPLOYRISK_REQUIRE_DB=1", pytrace=False)
        pytest.skip(message)


@pytest.fixture
def store(store_dsn: str) -> Iterator[Engine]:
    engine = engine_for(store_dsn)
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def workspace(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """What a worker host has: the app repo, config files, SQL patches, coverage reports."""
    root = tmp_path_factory.mktemp("workspace")
    subprocess.run(["bash", str(DEMO / "make_app_repo.sh"), str(root / "loyalty-web")],
                   check=True, capture_output=True)  # fmt: skip
    for name in ("config", "patches", "coverage"):
        shutil.copytree(DEMO / name, root / name)
    return root


@pytest.fixture
def settings(store_dsn: str, workspace: Path) -> Settings:
    return Settings(store_dsn, workspace)


@pytest.fixture
def client(store: Engine, settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings, store)) as c:
        yield c


@pytest.fixture
def key(store: Engine) -> str:
    with transaction(store) as session:
        return auth.create(session, "ci-bot")


@pytest.fixture
def h(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


SETTINGS = {
    "repo": "loyalty-web",
    "code": {"root": "."},
    "database": {"schemas": ["loyalty", "reporting"]},
    "config": {"env_specific": ["DATABASE_URL"]},
    "tests": {"db": ["db/tests/*.sql"]},
    "modules": [{"name": "points", "paths": ["src/lib/points.ts", "src/app/api/points"]}],
}
ENVIRONMENTS = {
    "test": {"git_ref": "env/test", "config_path": "config/test.env"},
    "prod": {"git_ref": "env/prod", "config_path": "config/prod.env"},
}


@pytest.fixture
def project_id(client: TestClient, h: dict[str, str]) -> int:
    """The demo project, code and config only (no customer databases needed)."""
    created = client.post("/projects", headers=h, json={"name": "loyalty", "settings": SETTINGS})
    assert created.status_code == 201, created.text
    pid: int = created.json()["id"]
    for name, body in ENVIRONMENTS.items():
        assert client.put(f"/projects/{pid}/environments/{name}", headers=h, json=body).is_success
    return pid
