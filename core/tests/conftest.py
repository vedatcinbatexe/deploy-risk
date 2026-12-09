"""Fixtures shared by all tests."""

import subprocess
from pathlib import Path

import pytest

from tests.sql_files import DEMO


@pytest.fixture(scope="session")
def demo_repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The demo Next.js app repo, built by demo/make_app_repo.sh (needs git and bash)."""
    dest = tmp_path_factory.mktemp("demo") / "loyalty-web"
    subprocess.run(
        ["bash", str(DEMO / "make_app_repo.sh"), str(dest)], check=True, capture_output=True
    )
    return dest
