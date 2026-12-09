"""Helpers for reading the demo's SQL files in tests."""

from pathlib import Path

from deployrisk.sql.tokenizer import TokenKind, significant, tokenize

DEMO = Path(__file__).resolve().parents[2] / "demo"


def bodies(path: Path) -> dict[str, str]:
    """Function name → dollar-quoted body, for every CREATE FUNCTION/PROCEDURE in a file."""
    toks = significant(tokenize(path.read_text()))
    found: dict[str, str] = {}
    for i, tok in enumerate(toks):
        if tok.kind is TokenKind.WORD and tok.text.lower() in {"function", "procedure"}:
            name = toks[i + 1].text.lower() + toks[i + 2].text + toks[i + 3].text.lower()
            body = next(t for t in toks[i:] if t.kind is TokenKind.DOLLAR_STRING)
            assert body.dollar_body is not None
            found[name] = body.dollar_body
    return found
