import json
from pathlib import Path

import pytest

from deployrisk.connectors.config import (
    ConfigError,
    config_key,
    new_run_key,
    parse_config,
    parse_dotenv,
    snapshot_config,
)
from deployrisk.connectors.npm import NpmError, npm_key, read_npm
from deployrisk.engine.model import Layer, SnapshotDiff
from tests.sql_files import DEMO

PACKAGE = json.dumps({
    "dependencies": {"date-fns": "^4.1.0", "next": "15.1.3", "shared": "1.0.0"},
    "devDependencies": {"vitest": "~2.1.0", "shared": "2.0.0"},
}).encode()  # fmt: skip


def test_npm_with_lockfile_v3() -> None:
    lock = json.dumps({
        "lockfileVersion": 3,
        "packages": {
            "": {"name": "app"},
            "node_modules/date-fns": {"version": "4.1.0"},
            "node_modules/next": {"version": "15.1.3"},
            "node_modules/vitest": {"version": "2.1.8"},
            "node_modules/vitest/node_modules/date-fns": {"version": "2.0.0"},
            "node_modules/broken": "x",
        },
    }).encode()  # fmt: skip
    packages = read_npm(PACKAGE, lock)
    assert {k.display(): v.text for k, v in packages.items()} == {
        "npm:date-fns": "4.1.0",
        "npm:next": "15.1.3",
        "npm:shared": "1.0.0",  # no lock entry: the range from package.json
        "npm:vitest": "2.1.8",
    }
    fns = packages[npm_key("date-fns")]
    assert dict(fns.metadata) == {"spec": "^4.1.0", "section": "dependencies", "resolved": "4.1.0"}
    assert packages[npm_key("shared")].metadata["section"] == "dependencies"  # first wins


def test_npm_lockfile_v1_and_no_lockfile() -> None:
    lock = json.dumps({"dependencies": {"date-fns": {"version": "4.1.0"}, "odd": 1}}).encode()
    assert read_npm(PACKAGE, lock)[npm_key("date-fns")].text == "4.1.0"
    assert read_npm(PACKAGE)[npm_key("date-fns")].text == "^4.1.0"
    assert read_npm(b'{"dependencies": "nope"}') == {}
    assert read_npm(PACKAGE, b"{}")[npm_key("vitest")].text == "~2.1.0"


@pytest.mark.parametrize("raw", [b"{", b"[]", b"\xff"])
def test_npm_errors(raw: bytes) -> None:
    with pytest.raises(NpmError):
        read_npm(raw)


# --- config ------------------------------------------------------------------------------
def test_dotenv() -> None:
    text = """# comment
export A=1
B = two words  # trailing comment
C="quoted # not a comment\\nnext"
D='single'
E="multi
line"
F=
not a pair
=novalue
"""
    assert parse_dotenv(text) == {
        "A": "1",
        "B": "two words",
        "C": "quoted # not a comment\nnext",
        "D": "single",
        "E": "multi\nline",
        "F": "",
    }


def test_json_and_yaml_are_flattened() -> None:
    raw = b'{"db": {"pool": 5, "ssl": true}, "hosts": ["a", "b"], "nothing": null}'
    assert parse_config("app.json", raw) == {
        "db.pool": "5", "db.ssl": "true", "hosts.0": "a", "hosts.1": "b", "nothing": "",
    }  # fmt: skip
    yaml_text = b"db:\n  pool: 5\n  since: 2026-01-02\nflags: [on]\n"
    assert parse_config("app.YML", yaml_text) == {
        "db.pool": "5", "db.since": "2026-01-02", "flags.0": "true",
    }  # fmt: skip
    assert parse_config("empty.yaml", b"") == {}
    assert parse_config("list.json", b"[1]") == {"0": "1"}


@pytest.mark.parametrize(
    ("name", "raw", "error"),
    [
        ("a.json", b"{", "invalid JSON"),
        ("a.yaml", b"a: [", "invalid YAML"),
        ("a.env", b"\xff", "UTF-8"),
    ],
)
def test_config_errors(name: str, raw: bytes, error: str) -> None:
    with pytest.raises(ConfigError, match=error):
        parse_config(name, raw)


def test_demo_config_snapshots() -> None:
    key = new_run_key()
    test = snapshot_config(DEMO / "config" / "test.env", environment="test", run_key=key,
                           env_specific=["DATABASE_*"])  # fmt: skip
    prod = snapshot_config(DEMO / "config" / "prod.env", environment="prod", run_key=key,
                           env_specific=["DATABASE_*"])  # fmt: skip
    assert test.meta.layer is Layer.CONFIG
    assert all(v.text is None for _, v in test.items())  # values are never stored
    diff = SnapshotDiff.between(prod, test)
    assert config_key("POINTS_EXPIRY_DAYS") in diff.changed
    url = test[config_key("DATABASE_URL")]
    assert url.metadata["env_specific"] is True
    # a different run key gives different digests: nothing to compare across runs
    again = snapshot_config(DEMO / "config" / "test.env", environment="test", run_key=new_run_key())
    days = config_key("POINTS_EXPIRY_DAYS")
    assert again[days].hash != test[days].hash


def test_missing_config_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        snapshot_config(tmp_path / "nope.env", environment="x", run_key=b"k")
