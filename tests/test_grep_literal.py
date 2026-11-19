"""`corpus_grep` with `literal=true`: the pattern is plain text, so a pasted snippet with `(`, `[`, `|` or `.` in
it matches itself and nothing else. The engine still gets a regular expression, and only the tool's text is escaped."""

import re
from typing import Any

import pytest
from mcp import Client

from engineering_corpus.server import build_server
from test_server import INDEXED, FakeRepo, _no_read

pytestmark = pytest.mark.anyio

REPO = "github.com/pallets/itsdangerous"
# Characters Rust's regex gives a meaning, which `regex::escape` escapes (regex-syntax `is_meta_character`).
META = r"\.+*?()|[]{}^$#&-~"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def grep(arguments: dict[str, Any]) -> tuple[Any, list[tuple[str, bool]]]:
    """The tool's answer, and each (pattern, case-folded) the engine got."""
    calls: list[tuple[str, bool]] = []

    def engine(
        repo: str, commit: str, pattern: str, prefix: str | None, folded: bool, limit: int
    ) -> tuple[list[tuple[str, int, str]], int, int, bool]:
        calls.append((pattern, folded))
        return [("src/a.py", 3, "x")], 4, 0, False

    repos = [FakeRepo(r) for r in INDEXED]
    server = build_server(lambda q, k, r: [], lambda: repos, _no_read, engine)
    async with Client(server, raise_exceptions=False) as client:
        result = await client.call_tool("corpus_grep", {"repo": REPO, **arguments})
    return result, calls


@pytest.mark.parametrize(
    "snippet",
    [
        'os.getenv("MARKITDOWN_ENABLE_PLUGINS", "false")',
        "def sign(self, value: str | bytes) -> bytes:",
        "items[0] = {'a': 1}",
        "a+b*c?d^e$f",
        "price = 3.50",
        "x = y & z - w ~ v # comment",
        "back\\slash",
        r"\d+\.\w*",
        "plain words only",
        "tab\tseparated",
        "unicode é ü 日本語",
    ],
)
async def test_the_engine_gets_a_regex_that_matches_exactly_the_snippet(snippet: str) -> None:
    _, calls = await grep({"pattern": snippet, "literal": True})
    ((pattern, folded),) = calls
    assert folded is False
    # Python's re and Rust's regex agree on every escape used here, so re checks what Rust will match.
    assert re.fullmatch(pattern, snippet)
    assert re.search(pattern, f"before {snippet} after")
    # Each character changed in turn must stop it matching: a `.` or `|` left alive would still match.
    for at, character in enumerate(snippet):
        changed = snippet[:at] + ("Z" if character != "Z" else "Y") + snippet[at + 1 :]
        assert not re.search(pattern, changed), changed


@pytest.mark.parametrize("meta", list(META))
async def test_every_regex_metacharacter_is_escaped_on_its_own(meta: str) -> None:
    _, calls = await grep({"pattern": f"a{meta}b", "literal": True})
    assert calls == [(f"a\\{meta}b", False)]


async def test_a_literal_that_a_regex_would_refuse_is_served() -> None:
    result, calls = await grep({"pattern": "def sign(self, value", "literal": True})
    assert not result.is_error
    assert calls == [("def sign\\(self, value", False)]


@pytest.mark.parametrize("arguments", [{}, {"literal": False}])
async def test_without_literal_the_pattern_is_a_regex_as_before(arguments: dict[str, Any]) -> None:
    _, calls = await grep({"pattern": "def sign\\(self.*", **arguments})
    assert calls == [("def sign\\(self.*", False)]


async def test_literal_and_case_insensitive_work_together() -> None:
    _, calls = await grep({"pattern": "Foo.Bar(", "literal": True, "case_insensitive": True})
    assert calls == [("Foo\\.Bar\\(", True)]


async def test_a_literal_may_not_be_longer_than_a_pattern_may() -> None:
    result, calls = await grep({"pattern": "(" * 1_001, "literal": True})
    assert result.is_error
    assert calls == []
    result, calls = await grep({"pattern": "(" * 1_000, "literal": True})
    assert not result.is_error
    assert len(calls[0][0]) == 2_000


async def test_the_result_says_whether_the_pattern_was_taken_literally() -> None:
    literal, _ = await grep({"pattern": "a.b", "literal": True})
    regex, _ = await grep({"pattern": "a.b"})
    assert literal.structured_content["literal"] is True
    assert regex.structured_content["literal"] is False


async def test_literal_must_be_a_boolean() -> None:
    result, calls = await grep({"pattern": "a", "literal": "yes please"})
    assert result.is_error
    assert calls == []
