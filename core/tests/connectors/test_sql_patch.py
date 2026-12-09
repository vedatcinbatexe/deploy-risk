import zipfile
from pathlib import Path

import pytest

from deployrisk.connectors.sql_patch import (
    MAX_FILE_BYTES,
    PatchError,
    parse_patch_text,
    read_patch,
)
from deployrisk.sql.statements import Action
from tests.sql_files import DEMO


def write(root: Path, files: dict[str, str | bytes]) -> Path:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content)
    return root


def test_demo_flawed_patch() -> None:
    patch = read_patch(DEMO / "patches" / "flawed")
    assert [f.path for f in patch.files] == [
        "01_campaign_cap_column.sql",
        "02_calc_points.sql",
        "03_views.sql",
        "04_points_expiring.sql",
        "05_purge_expired_points.sql",
        "06_data.sql",
    ]
    stmts = list(patch.statements())
    assert [s.index for s in stmts] == list(range(len(stmts)))
    expiring = next(s for s in stmts if s.file == "04_points_expiring.sql")
    assert expiring.statement.target is not None
    assert expiring.statement.target.schema is None  # lands in public on the shadow
    data = stmts[-1]
    assert (data.location, data.statement.action, data.statement.qualified) == (
        "06_data.sql:2",
        Action.DATA,
        False,
    )


def test_lexical_order_and_subfolders(tmp_path: Path) -> None:
    write(tmp_path, {
        "10_b.sql": "SELECT 10;",
        "02_a.sql": "SELECT 2;",
        "sub/01_c.sql": "SELECT 1;",
        "README.md": "not sql",
        ".DS_Store": "junk",
        ".git/x.sql": "ignored",
        "__MACOSX/02_a.sql": "ignored",
    })  # fmt: skip
    assert [f.path for f in read_patch(tmp_path).files] == ["02_a.sql", "10_b.sql", "sub/01_c.sql"]


def test_manifest_sets_the_order(tmp_path: Path) -> None:
    write(tmp_path, {
        "a.sql": "SELECT 1;",
        "b.sql": "SELECT 2;",
        "c.sql": "SELECT 3;",
        "manifest.txt": "# order matters\nb.sql\n\na.sql  # first fix\n",
    })  # fmt: skip
    patch = read_patch(tmp_path)
    assert [f.path for f in patch.files] == ["b.sql", "a.sql"]
    assert patch.unlisted == ("c.sql",)


@pytest.mark.parametrize(
    ("manifest", "error"),
    [
        ("missing.sql\n", "not a file inside the patch"),
        ("../outside.sql\n", "relative path inside the patch"),
        ("/etc/passwd\n", "relative path inside the patch"),
        ("a.sql\na.sql\n", "listed twice"),
    ],
)
def test_bad_manifests(tmp_path: Path, manifest: str, error: str) -> None:
    write(tmp_path / "p", {"a.sql": "SELECT 1;", "manifest.txt": manifest})
    write(tmp_path, {"outside.sql": "SELECT 1;"})
    with pytest.raises(PatchError, match=error):
        read_patch(tmp_path / "p")


def test_zip_with_and_without_a_top_folder(tmp_path: Path) -> None:
    for name, prefix in [("flat.zip", ""), ("nested.zip", "release-142/")]:
        with zipfile.ZipFile(tmp_path / name, "w") as zf:
            zf.writestr(f"{prefix}02_b.sql", "SELECT 2;")
            zf.writestr(f"{prefix}01_a.sql", "SELECT 1;")
            zf.writestr("__MACOSX/._01_a.sql", "junk")
        patch = read_patch(tmp_path / name)
        assert [f.path for f in patch.files] == ["01_a.sql", "02_b.sql"], name


def test_zip_with_manifest(tmp_path: Path) -> None:
    with zipfile.ZipFile(tmp_path / "p.zip", "w") as zf:
        zf.writestr("a.sql", "SELECT 1;")
        zf.writestr("b.sql", "SELECT 2;")
        zf.writestr("manifest.txt", "b.sql\na.sql\n")
    assert [f.path for f in read_patch(tmp_path / "p.zip").files] == ["b.sql", "a.sql"]
    with zipfile.ZipFile(tmp_path / "bad.zip", "w") as zf:
        zf.writestr("a.sql", "SELECT 1;")
        zf.writestr("manifest.txt", "nope.sql\n")
    with pytest.raises(PatchError, match="not a file"):
        read_patch(tmp_path / "bad.zip")


def test_single_file_bom_and_crlf(tmp_path: Path) -> None:
    path = tmp_path / "fix.sql"
    path.write_bytes(b"\xef\xbb\xbfSELECT 1;\r\nSELECT 2;\r\n")
    patch = read_patch(path)
    assert [s.statement.text for s in patch.statements()] == ["SELECT 1;", "SELECT 2;"]
    assert [s.location for s in patch.statements()] == ["fix.sql:1", "fix.sql:2"]


def test_errors(tmp_path: Path) -> None:
    with pytest.raises(PatchError, match="not found"):
        read_patch(tmp_path / "nope")
    write(tmp_path / "empty", {"README.md": "x"})
    with pytest.raises(PatchError, match=r"no \.sql files"):
        read_patch(tmp_path / "empty")
    write(tmp_path / "latin", {"a.sql": "SELECT 'ç';".encode("latin-1")})
    with pytest.raises(PatchError, match="not UTF-8"):
        read_patch(tmp_path / "latin")


def test_size_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("deployrisk.connectors.sql_patch.MAX_FILE_BYTES", 5)
    write(tmp_path / "big", {"a.sql": "SELECT 1;"})
    with pytest.raises(PatchError, match="larger than"):
        read_patch(tmp_path / "big")
    with zipfile.ZipFile(tmp_path / "big.zip", "w") as zf:
        zf.writestr("a.sql", "SELECT 1;")
    with pytest.raises(PatchError, match="larger than"):
        read_patch(tmp_path / "big.zip")
    assert MAX_FILE_BYTES > 1_000_000


def test_parse_patch_text() -> None:
    patch = parse_patch_text("stdin.sql", "SELECT 1; SELECT 2;")
    assert [s.location for s in patch.statements()] == ["stdin.sql:1", "stdin.sql:1"]
