import pytest

from deployrisk.connectors.postgres import redact_dsn


@pytest.mark.parametrize(
    ("dsn", "expected"),
    [
        (
            "postgresql://ro:pw@db.local:5432/app",
            "user=ro password=*** host=db.local port=5432 dbname=app",
        ),
        ("host=db.local dbname=app user=ro", "user=ro host=db.local dbname=app"),
    ],
)
def test_redact_dsn_never_shows_password(dsn: str, expected: str) -> None:
    assert redact_dsn(dsn) == expected


def test_redact_dsn_invalid() -> None:
    assert redact_dsn("this is = not = valid") == "<invalid dsn>"
