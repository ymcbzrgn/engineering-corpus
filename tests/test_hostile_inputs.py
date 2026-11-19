"""Hostile input at the MCP server's boundary: every argument an agent can fill is bounded, so one
call costs a bounded amount of work and its answer, and an error never echoes more than a short value. A refused call
never reaches the engine. The same holds for the files the CLI reads: a slice file may come from anywhere."""

import io
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from mcp.server.mcpserver import MCPServer
from starlette.testclient import TestClient

from engineering_corpus import hooks
from engineering_corpus.intake import IntakeError, load_slice_config
from engineering_corpus.server import (
    MAX_LINE_NUMBER,
    build_chatgpt_server,
    build_server,
    http_app,
    parse_permalink,
)
from test_server import COMMIT, FakeRepo

pytestmark = pytest.mark.anyio

REPO = "github.com/pallets/itsdangerous"
BIG = "x" * 1_000_000
# A reply to a refused call is a short sentence, not an echo of the value.
MAX_ERROR_CHARS = 2_000


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class Engine:
    """The engine's entry points, each noting that it was reached. A refused call must leave `reached` empty."""

    def __init__(self) -> None:
        self.reached: list[str] = []

    def search(self, query: str, k: int, repos: list[str] | None) -> list[Any]:
        self.reached.append("search")
        return []

    def read(self, repo: str, commit: str, path: str) -> tuple[str, str]:
        self.reached.append("read")
        raise ValueError("no such file")

    def grep(self, *arguments: Any) -> Any:
        self.reached.append("grep")
        raise ValueError("no such pattern")

    def symbols(self, *arguments: Any) -> list[Any]:
        self.reached.append("symbols")
        return []

    def packages(self, *arguments: Any) -> Any:
        self.reached.append("packages")
        raise ValueError("no such package")

    def usage(self, *arguments: Any) -> Any:
        self.reached.append("usage")
        raise ValueError("no such package")


def served() -> tuple[MCPServer, Engine]:
    engine = Engine()
    server = build_server(
        engine.search,
        lambda: [FakeRepo(REPO)],
        engine.read,
        engine.grep,
        symbols=engine.symbols,
        packages=engine.packages,
        usage=engine.usage,
    )
    return server, engine


async def call(name: str, arguments: dict[str, Any]) -> tuple[Any, list[str]]:
    server, engine = served()
    async with Client(server, raise_exceptions=False) as client:
        result = await client.call_tool(name, arguments)
    return result, engine.reached


async def call_chatgpt(name: str, arguments: dict[str, Any]) -> tuple[Any, list[str]]:
    server, engine = served()
    async with Client(build_chatgpt_server(server), raise_exceptions=False) as client:
        result = await client.call_tool(name, arguments)
    return result, engine.reached


def said(result: Any) -> str:
    return "".join(block.text for block in result.content if block.type == "text")


def ids(count: int) -> list[str]:
    return [f"github.com/o{n}/r" for n in range(count)]


def id_of(length: int) -> str:
    """An id of this many characters, shaped like the longest canonical id (a 39-character owner)."""
    return f"github.com/{'a' * 39}/{'b' * (length - 51)}"


# Each case is one hostile value for one argument; every other argument is valid.
HOSTILE: dict[str, tuple[str, dict[str, Any]]] = {
    "search: query of 1 MB": ("corpus_search", {"query": BIG}),
    "search: 10,000 repos": ("corpus_search", {"query": "q", "repos": ids(10_000)}),
    "search: a repo id of 1 MB": ("corpus_search", {"query": "q", "repos": [f"github.com/{BIG}/r"]}),
    "compare: problem of 1 MB": ("corpus_compare", {"problem": BIG}),
    "compare: 10,000 repos": ("corpus_compare", {"problem": "p", "repos": ids(10_000)}),
    "explore: question of 1 MB": ("corpus_explore", {"question": BIG}),
    "explore: 10,000 repos": ("corpus_explore", {"question": "q", "repos": ids(10_000)}),
    "read: repo of 1 MB": ("corpus_read", {"repo": BIG, "path": "a.py"}),
    "read: path of 1 MB": ("corpus_read", {"repo": REPO, "path": BIG}),
    "read: start line of 10**30": ("corpus_read", {"repo": REPO, "path": "a.py", "start_line": 10**30}),
    "read: end line of 10**30": ("corpus_read", {"repo": REPO, "path": "a.py", "end_line": 10**30}),
    "grep: repo of 1 MB": ("corpus_grep", {"repo": BIG, "pattern": "a"}),
    "grep: pattern of 1 MB": ("corpus_grep", {"repo": REPO, "pattern": BIG}),
    "grep: path prefix of 1 MB": ("corpus_grep", {"repo": REPO, "pattern": "a", "path_prefix": BIG}),
    "symbols: 10,000 repos": ("corpus_symbols", {"name": "sign", "repos": ids(10_000)}),
    "references: 10,000 repos": ("corpus_references", {"name": "sign", "repos": ids(10_000)}),
    "context: repo of 1 MB": ("corpus_context", {"name": "sign", "repo": BIG}),
    "context: path of 1 MB": ("corpus_context", {"name": "sign", "path": BIG}),
    "package: 10,000 repos": ("corpus_package", {"package": "serde", "repos": ids(10_000)}),
    "usage: 10,000 repos": ("corpus_usage", {"package": "serde", "api": "get", "repos": ids(10_000)}),
    # Already bounded before the hostile-input pass: numbers, names and specs.
    "search: k of 10**30": ("corpus_search", {"query": "q", "k": 10**30}),
    "search: k of -5": ("corpus_search", {"query": "q", "k": -5}),
    "search: per_repo of 10**30": ("corpus_search", {"query": "q", "per_repo": 10**30}),
    "search: uses of 1 MB": ("corpus_search", {"query": "q", "uses": BIG}),
    "grep: max_matches of 10**30": ("corpus_grep", {"repo": REPO, "pattern": "a", "max_matches": 10**30}),
    "package: limit of 10**30": ("corpus_package", {"package": "serde", "limit": 10**30}),
    "package: spec of 1 MB": ("corpus_package", {"package": BIG}),
    "usage: api of 1 MB": ("corpus_usage", {"package": "serde", "api": BIG}),
    "usage: module of 1 MB": ("corpus_usage", {"package": "serde", "api": "get", "module": BIG}),
    "symbols: name of 1 MB": ("corpus_symbols", {"name": BIG}),
    "symbols: name with a space": ("corpus_symbols", {"name": "two words"}),
    "references: name with a newline": ("corpus_references", {"name": "a\nb"}),
    "read: start line of 0": ("corpus_read", {"repo": REPO, "path": "a.py", "start_line": 0}),
    "read: start line of -1": ("corpus_read", {"repo": REPO, "path": "a.py", "start_line": -1}),
    "read: end line before the start": ("corpus_read", {"repo": REPO, "path": "a.py", "start_line": 9, "end_line": 3}),
    "read: empty path": ("corpus_read", {"repo": REPO, "path": ""}),
    # Wrong types, and a list that is not a list of strings.
    "search: query is a number": ("corpus_search", {"query": 123}),
    "search: query is null": ("corpus_search", {"query": None}),
    "search: query is an object": ("corpus_search", {"query": {"a": 1}}),
    "search: repos is a string": ("corpus_search", {"query": "q", "repos": REPO}),
    "search: repos holds a list": ("corpus_search", {"query": "q", "repos": [[[REPO]]]}),
    "search: repos holds null": ("corpus_search", {"query": "q", "repos": [None]}),
    "read: line is a string": ("corpus_read", {"repo": REPO, "path": "a.py", "start_line": "one"}),
    "read: line is a float": ("corpus_read", {"repo": REPO, "path": "a.py", "start_line": 1.5}),
    # An id that is short enough but not canonical: the server's own check refuses it.
    "search: an id with a path in it": ("corpus_search", {"query": "q", "repos": ["github.com/a/b/../../c"]}),
    "read: an id in capitals": ("corpus_read", {"repo": "github.com/Pallets/ItsDangerous", "path": "a.py"}),
    "grep: an id with a NUL": ("corpus_grep", {"repo": "github.com/a/b\x00", "pattern": "a"}),
    "context: an id with a bidi override": ("corpus_context", {"name": "sign", "repo": "github.com/a/b\u202e"}),
}


@pytest.mark.parametrize("tool, arguments", HOSTILE.values(), ids=HOSTILE)
async def test_an_oversized_value_is_refused_before_the_engine(tool: str, arguments: dict[str, Any]) -> None:
    result, reached = await call(tool, arguments)
    assert result.is_error
    assert reached == []
    assert len(said(result)) < MAX_ERROR_CHARS


async def test_a_list_of_oversized_ids_gets_a_short_refusal_not_one_error_per_item() -> None:
    # Pydantic reports every failing item, so a list of thousands of long ids must not turn into thousands of errors.
    result, reached = await call("corpus_search", {"query": "q", "repos": ["x" * 400] * 5_000})
    assert result.is_error
    assert reached == []
    assert len(said(result)) < MAX_ERROR_CHARS


# The edge of each bound: the longest value is accepted and reaches the engine, one more is refused before it.
EDGES: dict[str, tuple[str, Callable[[int], dict[str, Any]], int, str]] = {
    "query": ("corpus_search", lambda n: {"query": "q" * n}, 4_000, "search"),
    "problem": ("corpus_compare", lambda n: {"problem": "p" * n}, 4_000, "search"),
    "question": ("corpus_explore", lambda n: {"question": "q" * n}, 4_000, "search"),
    "repos": ("corpus_search", lambda n: {"query": "q", "repos": [REPO, *ids(n - 1)]}, 100, "search"),
    "repo id": ("corpus_search", lambda n: {"query": "q", "repos": [REPO, id_of(n)]}, 151, "search"),
    "read path": ("corpus_read", lambda n: {"repo": REPO, "path": "p" * n}, 4_096, "read"),
    "read start line": ("corpus_read", lambda n: {"repo": REPO, "path": "a", "start_line": n}, 2_000_000, "read"),
    "read end line": ("corpus_read", lambda n: {"repo": REPO, "path": "a", "end_line": n}, 2_000_000, "read"),
    "grep pattern": ("corpus_grep", lambda n: {"repo": REPO, "pattern": "a" * n}, 1_000, "grep"),
    "grep path prefix": (
        "corpus_grep",
        lambda n: {"repo": REPO, "pattern": "a", "path_prefix": "p" * n},
        4_096,
        "grep",
    ),
}


@pytest.mark.parametrize("tool, arguments, limit, reaches", EDGES.values(), ids=EDGES)
async def test_the_longest_allowed_value_is_served_and_one_more_is_not(
    tool: str, arguments: Callable[[int], dict[str, Any]], limit: int, reaches: str
) -> None:
    _, reached = await call(tool, arguments(limit))
    assert reaches in reached
    over, reached = await call(tool, arguments(limit + 1))
    assert over.is_error
    assert reached == []


# The HTTP server: stateless JSON over Streamable HTTP at /mcp, and ChatGPT's two tools at /chatgpt/mcp.
HEADERS = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
PATHS = ["/mcp", "/chatgpt/mcp"]


def http(allowed_hosts: tuple[str, ...] = ()) -> tuple[TestClient, Engine]:
    server, engine = served()
    app = http_app(server, build_chatgpt_server(server), allowed_hosts=allowed_hosts)
    return TestClient(app, base_url="http://127.0.0.1:8765"), engine


def search_call(query: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "corpus_search", "arguments": {"query": query}},
    }


@pytest.mark.parametrize("path", PATHS)
def test_a_body_over_the_cap_is_refused_with_413(path: str) -> None:
    client, engine = http()
    with client:
        sent = client.post(path, content=b" " * 200_000, headers=HEADERS)
        streamed = client.post(path, content=iter([b" " * 100_000, b" " * 100_000]), headers=HEADERS)
    assert (sent.status_code, streamed.status_code) == (413, 413)
    assert engine.reached == []


@pytest.mark.parametrize("path", PATHS)
def test_a_body_exactly_at_the_cap_is_read_and_one_byte_more_is_not(path: str) -> None:
    client, _ = http()
    with client:
        at = client.post(path, content=b" " * 131_072, headers=HEADERS)
        over = client.post(path, content=b" " * 131_073, headers=HEADERS)
    # Blank JSON is not a request, but a body within the cap is read to find that out.
    assert (at.status_code, over.status_code) == (400, 413)


@pytest.mark.parametrize("path", PATHS)
def test_a_deeply_nested_body_is_a_client_error_not_a_crash(path: str) -> None:
    client, _ = http()
    with client:
        reply = client.post(path, content=b"[" * 100_000, headers=HEADERS)
    assert 400 <= reply.status_code < 500


LISTING = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


@pytest.mark.parametrize("path", PATHS)
def test_a_foreign_host_is_421_and_a_foreign_origin_403(path: str) -> None:
    # The app states its own Host and Origin rules, so they hold for every bind: the SDK guards only a loopback bind
    # (127.0.0.1, localhost, ::1), and the Docker image and --allow-remote-bind bind to 0.0.0.0, a LAN address or ::.
    client, engine = http()
    with client:
        loopback = client.post(path, json=LISTING, headers=HEADERS)
        by_name = client.post(path, json=LISTING, headers={**HEADERS, "host": "localhost:8765"})
        rebound = client.post(path, json=LISTING, headers={**HEADERS, "host": "evil.example"})
        lookalike = client.post(path, json=LISTING, headers={**HEADERS, "host": "localhost.evil.example:8765"})
        foreign = client.post(path, json=LISTING, headers={**HEADERS, "origin": "https://evil.example"})
        near = client.post(path, json=LISTING, headers={**HEADERS, "origin": "http://localhost.evil.example:8765"})
    assert (loopback.status_code, by_name.status_code) == (200, 200)
    assert (rebound.status_code, lookalike.status_code) == (421, 421)
    assert (foreign.status_code, near.status_code) == (403, 403)
    assert engine.reached == []


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("origin", ["http://localhost:8765", "http://127.0.0.1:3000", "http://[::1]:8765"])
def test_a_page_served_from_a_loopback_name_is_let_in(origin: str, path: str) -> None:
    client, _ = http()
    with client:
        assert client.post(path, json=LISTING, headers={**HEADERS, "origin": origin}).status_code == 200


def test_serve_hands_its_allowed_hosts_to_the_http_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    from engineering_corpus import server as server_module

    built, _ = served()
    monkeypatch.setattr(server_module, "engine_server", lambda data_dir, **options: built)
    apps: list[Any] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: apps.append(app))
    server_module.serve(tmp_path, http=True, host="0.0.0.0", allowed_hosts=("proxy.example",))  # noqa: S104
    with TestClient(apps[0], base_url="http://proxy.example") as client:
        assert client.post("/mcp", json=LISTING, headers=HEADERS).status_code == 200
        assert client.post("/mcp", json=LISTING, headers={**HEADERS, "host": "evil.example"}).status_code == 421


@pytest.mark.parametrize("path", PATHS)
def test_an_allowed_host_is_served_with_or_without_a_port_and_nothing_near_it(path: str) -> None:
    client, _ = http(("proxy.example", "other.example:9000"))

    def status(**headers: str) -> int:
        return client.post(path, json=LISTING, headers={**HEADERS, **headers}).status_code

    with client:
        assert status(host="proxy.example") == 200
        assert status(host="proxy.example:8443") == 200
        assert status(host="proxy.example", origin="https://proxy.example") == 200
        assert status(host="proxy.example", origin="http://proxy.example:8443") == 200
        assert status(host="other.example:9000") == 200
        assert status(host="other.example:9001") == 421
        assert status(host="other.example") == 421
        assert status(host="proxy.example.evil.example") == 421
        assert status(host="evilproxy.example") == 421
        assert status(host="proxy.example", origin="https://evil.example") == 403
        assert status(host="proxy.example", origin="https://proxy.example.evil.example") == 403


def test_a_long_query_in_a_small_body_is_an_error_result_not_an_engine_call() -> None:
    client, engine = http()
    with client:
        reply = client.post("/mcp", json=search_call("q" * 100_000), headers=HEADERS)
    assert reply.status_code == 200
    assert reply.json()["result"]["isError"] is True
    assert engine.reached == []


async def test_an_id_of_152_characters_is_refused_by_the_schema_not_only_by_the_id_check() -> None:
    result, reached = await call("corpus_search", {"query": "q", "repos": [REPO, id_of(152)]})
    assert result.is_error
    assert reached == []
    assert "at most 151 characters" in said(result)


# ChatGPT's two tools reach the corpus tools through the same server, so they need the same bounds.
def permalink(lines: str = "L10-L20", path: str = "src/a.py") -> str:
    return f"https://github.com/pallets/itsdangerous/blob/{COMMIT}/{path}#{lines}"


@pytest.mark.parametrize("digits", ["1" * 5_000, "1" * 8, "٣"], ids=["5,000 digits", "8 digits", "non-ASCII digit"])
def test_a_permalink_with_an_absurd_line_number_is_not_a_permalink(digits: str) -> None:
    assert parse_permalink(permalink(f"L{digits}-L20")) is None
    assert parse_permalink(permalink(f"L10-L{digits}")) is None


async def test_chatgpt_search_refuses_a_query_over_the_bound() -> None:
    result, reached = await call_chatgpt("search", {"query": "q" * 4_001})
    assert result.is_error
    assert reached == []
    served_ok, reached = await call_chatgpt("search", {"query": "q" * 4_000})
    assert not served_ok.is_error
    assert reached == ["search"]


@pytest.mark.parametrize(
    "identifier", [BIG, permalink("L" + "1" * 5_000 + "-L2"), permalink(path="p" * 1_000_000), "", "not a url"]
)
async def test_chatgpt_fetch_refuses_a_hostile_id_before_the_engine(identifier: str) -> None:
    result, reached = await call_chatgpt("fetch", {"id": identifier})
    assert result.is_error
    assert reached == []
    assert len(said(result)) < MAX_ERROR_CHARS


async def test_chatgpt_fetch_takes_the_longest_permalink_the_corpus_makes_and_no_longer() -> None:
    longest = permalink(path="%41" * 4_096)  # the most characters a path has, each one quoted
    assert len(longest) <= 12_512
    _, reached = await call_chatgpt("fetch", {"id": longest})
    assert reached == ["read"]
    refused, reached = await call_chatgpt("fetch", {"id": "h" * 12_513})
    assert refused.is_error
    assert reached == []
    assert "at most 12512 characters" in said(refused)


# Control, invisible and bidirectional characters are text like any other: a query carrying them is served, and an id
# carrying them is refused with the value escaped, never echoed raw.
@pytest.mark.parametrize("text", ["a\x00b", "a\x1b[31mb", "a\u202eb", "a\u200bb", "\ufeff", "a\r\nb", "\U000e0041"])
async def test_a_query_with_control_or_invisible_characters_is_served(text: str) -> None:
    result, reached = await call("corpus_search", {"query": text})
    assert not result.is_error
    assert reached == ["search"]


@pytest.mark.parametrize("tool, field", [("corpus_read", "repo"), ("corpus_grep", "repo"), ("corpus_context", "repo")])
async def test_an_invalid_id_comes_back_escaped(tool: str, field: str) -> None:
    arguments = {"corpus_read": {"path": "a"}, "corpus_grep": {"pattern": "a"}, "corpus_context": {"name": "n"}}[tool]
    result, _ = await call(tool, {**arguments, field: "github.com/a/b\u202e\x00\x1b"})
    assert result.is_error
    shown = said(result)
    assert not any(character in shown for character in "\u202e\x00\x1b")
    assert "invalid repo id" in shown


# A slice file (`corpus index FILE`) is text from anywhere, so each value in it is checked like a tool argument.
def slice_file(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "slice.toml"
    path.write_text('[[repos]]\nurl = "https://github.com/pallets/itsdangerous"\ndefault_branch = "main"\n' + body)
    return path


@pytest.mark.parametrize("where", ["licence", "override"])
def test_a_licence_longer_than_any_expression_is_refused_naming_the_key(tmp_path: Path, where: str) -> None:
    def body(licence: str) -> str:
        return f'licence = "{licence}"\n' if where == "licence" else f'[repos.licence_overrides]\n"src" = "{licence}"\n'

    assert load_slice_config(slice_file(tmp_path, body("x" * 120))).repos
    with pytest.raises(IntakeError, match=r"licence.*at most 120"):
        load_slice_config(slice_file(tmp_path, body("x" * 121)))


@pytest.mark.parametrize(
    "licence",
    ["(" * 100_000, "(" * 1_000 + "MIT" + ")" * 1_000, "é" * 61],
    ids=["100,000 parentheses", "1,000 nested", "61 two-byte characters"],
)
def test_a_deep_or_wide_licence_never_reaches_the_native_parser(tmp_path: Path, licence: str) -> None:
    # Parentheses nest the core's recursive parser; 100,000 of them overflow its stack and end the process.
    with pytest.raises(IntakeError, match="at most 120"):
        load_slice_config(slice_file(tmp_path, f'licence = "{licence}"\n'))


def test_a_deeply_nested_slice_file_is_an_intake_error_not_a_recursion_error(tmp_path: Path) -> None:
    path = tmp_path / "slice.toml"
    path.write_text("a = " + "[" * 1_000 + "]" * 1_000 + "\n")
    with pytest.raises(IntakeError, match="nested too deeply"):
        load_slice_config(path)


# The editor hooks run on every prompt and every new file, so one that fails or hangs would spoil the user's turn.
HOOK_STDIN = {
    "nested arrays": "[" * 200_000,
    "nested objects": '{"a":' * 100_000,
    "not JSON": "\x00\xff{",
    "a prompt of 5 MB": '{"prompt": "' + "x" * (5 * 1024 * 1024) + '"}',
    "a prompt that is a number": '{"prompt": 12345}',
    "tool input that is a list": '{"tool_name": "Write", "tool_input": [1, 2, 3]}',
    "a path of 1 MB": '{"tool_name": "Write", "tool_input": {"file_path": "'
    + "a" * 1_000_000
    + '.py", "content": "x"}}',
}


@pytest.mark.parametrize("event", ["prompt", "write"])
@pytest.mark.parametrize("stdin", HOOK_STDIN.values(), ids=HOOK_STDIN)
def test_a_hook_given_hostile_stdin_exits_quietly(
    event: str, stdin: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert hooks.main([event], data_dir=tmp_path, stdin=stdin, state_dir=tmp_path) == 0
    assert capsys.readouterr().out == ""


def test_a_hook_reads_no_more_of_stdin_than_its_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stream = io.BytesIO(b" " * (hooks.MAX_STDIN + 1_000_000))
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(stream))
    assert hooks.main(["prompt"], data_dir=tmp_path, state_dir=tmp_path) == 0
    assert stream.tell() == hooks.MAX_STDIN


async def test_chatgpt_fetch_of_a_path_longer_than_the_core_allows_is_a_short_refusal() -> None:
    # 5,000 characters pass the id bound, then corpus_read's own path bound refuses them.
    result, reached = await call_chatgpt("fetch", {"id": permalink(path="p" * 5_000)})
    assert result.is_error
    assert reached == []
    assert len(said(result)) < MAX_ERROR_CHARS


def test_a_url_with_a_line_break_is_rebuilt_from_its_owner_and_name(tmp_path: Path) -> None:
    # urlsplit drops tabs and line breaks; the spec keeps only what it parsed, so none reaches a clone or an id.
    path = tmp_path / "linebreak.toml"
    path.write_text('[[repos]]\nurl = "https://github.com/pallets/click\\n"\ndefault_branch = "main"\n')
    spec = load_slice_config(path).repos[0]
    assert (spec.url, spec.canonical_id) == ("https://github.com/pallets/click", "github.com/pallets/click")


def test_the_line_number_bound_is_the_most_bytes_the_core_reads() -> None:
    # A line holds at least one byte, so a file of MAX_READ_BYTES bytes has at most that many lines.
    source = (Path(__file__).resolve().parents[1] / "crates" / "corpus-core" / "src" / "read.rs").read_text(
        encoding="utf-8"
    )
    found = re.search(r"pub const MAX_READ_BYTES: u64 = ([0-9_]+);", source)
    assert found, "read.rs no longer declares MAX_READ_BYTES this way"
    assert int(found.group(1).replace("_", "")) == MAX_LINE_NUMBER
