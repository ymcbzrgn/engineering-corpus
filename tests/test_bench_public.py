"""Public code search tools for the benchmark: Sourcegraph's streaming search API, searchcode's MCP server and
GitHub's MCP `search_code`, each asked in the query's own repo (track A) and parsed into the same envelope.

The answer shapes follow `deep-researcher`'s live probes of 2026-11-04 (code text replaced)."""

import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import httpx2
import pytest
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from engineering_corpus.bench import public
from engineering_corpus.bench.public import (
    GITHUB,
    PARSERS,
    SEARCHCODE,
    SOURCEGRAPH,
    Sourcegraph,
    github_request,
    merged_requests_for,
    native_requests_for,
    parse_github,
    parse_searchcode,
    parse_sourcegraph,
    requests_for,
    retry_after_seconds,
    run_public,
    searchcode_request,
    sourcegraph_request,
    track_plan,
)
from engineering_corpus.bench.run import merged_queries, record
from engineering_corpus.bench.store import ReplayError, Store
from engineering_corpus.bench.tools import Throttled, track_a
from engineering_corpus.evaluate import SeedQuery

pytestmark = pytest.mark.anyio

REPO = "github.com/pallets/itsdangerous"
PIN = "672971d66a2ef9f85151e53283113f33d642dabd"  # gitleaks:allow (itsdangerous's pinned commit, not a token)
QUERY = SeedQuery("sign", "sign a value with HMAC and verify the signature", (f"{REPO}/src/itsdangerous/signer.py",))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def test_sourcegraph_is_asked_in_the_pinned_repo_with_keyword_search() -> None:
    request = sourcegraph_request(QUERY, "keywords", {REPO: PIN})
    assert request == {
        "tool": SOURCEGRAPH,
        "query_id": "sign",
        "form": "keywords",
        # Files, all of them: count: alone counts match ranges and cut lists short (audit, 2026-11-04).
        "args": {
            "q": rf"repo:^github\.com/pallets/itsdangerous$@{PIN} HMAC verify signature select:file count:all",
            "v": "V3",
            "t": "keyword",
        },
    }
    assert sourcegraph_request(QUERY, "query", {REPO: PIN})["args"]["q"].endswith(
        f"{QUERY.query} select:file count:all"
    )


def sse(*events: tuple[str, object]) -> bytes:
    return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events).encode()


MATCHES = [
    {
        "type": "content",
        "repository": "github.com/pallets/itsdangerous",
        "path": "src/itsdangerous/signer.py",
        "commit": PIN,
        "chunkMatches": [{"content": "<code>", "contentStart": {"offset": 0, "line": 140, "column": 0}}],
    },
    {
        "type": "symbol",
        "repository": "github.com/Pallets/itsdangerous",
        "path": "src/itsdangerous/signer.py",
        "symbols": [{"name": "Signer", "kind": "CLASS", "line": 22}],
    },
    {"type": "path", "repository": "github.com/pallets/itsdangerous", "path": "docs/signer.rst", "pathMatches": []},
]


async def test_sourcegraph_streams_events_and_records_them_whole() -> None:
    asked: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        asked.append(request)
        body = sse(("progress", {"done": False}), ("matches", MATCHES), ("done", {}))
        return httpx2.Response(200, content=body, headers={"content-type": "text/event-stream"})

    request = sourcegraph_request(QUERY, "keywords", {REPO: PIN})
    async with Sourcegraph(transport=httpx2.MockTransport(handler), delay_seconds=0) as tool:
        raw = await tool.call(request["args"])
    assert asked[0].url.params["t"] == "keyword"
    assert asked[0].headers["accept"] == "text/event-stream"
    assert [event["event"] for event in raw["events"]] == ["progress", "matches", "done"]
    answer = parse_sourcegraph(raw)
    # Files in stream order, each once; a repo name is lower-cased to its canonical id.
    assert (answer.status, answer.files) == ("ok", (f"{REPO}/src/itsdangerous/signer.py", f"{REPO}/docs/signer.rst"))
    assert "chunkMatches" in answer.text


@pytest.mark.parametrize(
    ("raw", "status", "error"),
    [
        ({"status": 200, "events": [{"event": "done", "data": {}}], "latency_ms": 1.0}, "empty", None),
        (
            {
                "status": 200,
                "latency_ms": 1.0,
                "events": [
                    {"event": "alert", "data": {"title": "Some revisions could not be searched"}},
                    {"event": "done", "data": {}},
                ],
            },
            "error",
            "Some revisions could not be searched",
        ),
        ({"status": 429, "events": [], "latency_ms": 1.0, "body": "slow down"}, "error", "HTTP 429"),
        ({"status": None, "events": [], "latency_ms": 1.0, "error": "ConnectError()"}, "error", "ConnectError()"),
        (
            {
                "status": 200,
                "events": [{"event": "matches", "data": [{"type": "content"}]}, {"event": "done", "data": {}}],
            },
            "error",
            "malformed answer",
        ),
    ],
)
def test_sourcegraph_failures_are_errors_and_no_matches_is_empty(
    raw: dict[str, object], status: str, error: str | None
) -> None:
    answer = parse_sourcegraph(raw)
    assert (answer.status, answer.error) == (status, error)


def test_searchcode_takes_the_repo_url_and_the_keywords() -> None:
    assert searchcode_request(QUERY, "keywords") == {
        "tool": SEARCHCODE,
        "query_id": "sign",
        "form": "keywords",
        "args": {
            "repository": "https://github.com/pallets/itsdangerous",
            "query": "HMAC verify signature",
            "max_results": 20,
        },
    }


def searchcode_raw(results: list[dict[str, object]], *, error: bool = False) -> dict[str, object]:
    body = {"repository": "https://github.com/pallets/itsdangerous", "commit_sha": "abc", "results": results}
    return {
        "is_error": error,
        "text": [json.dumps(body)],
        "structured": None,
        "latency_ms": 5.0,
        "repository": "https://github.com/pallets/itsdangerous",
    }


def test_searchcode_answers_parse_into_files_of_the_repo_asked() -> None:
    raw = searchcode_raw(
        [
            {"file": "src/itsdangerous/signer.py", "matches": [{"line": 141, "content": "<code>"}]},
            {"file": "docs/signer.rst", "matches": []},
        ]
    )
    answer = parse_searchcode(raw)
    assert answer.files == (f"{REPO}/src/itsdangerous/signer.py", f"{REPO}/docs/signer.rst")
    assert parse_searchcode(searchcode_raw([])).status == "empty"
    assert parse_searchcode(searchcode_raw([], error=True)).status == "error"
    assert parse_searchcode({**searchcode_raw([]), "text": ["not json"]}).error == "malformed answer"


def test_github_is_asked_with_a_repo_qualifier_and_parses_owner_name() -> None:
    assert github_request(QUERY, "keywords") == {
        "tool": GITHUB,
        "query_id": "sign",
        "form": "keywords",
        "args": {"query": "HMAC verify signature repo:pallets/itsdangerous", "perPage": 20},
    }
    body = {
        "total_count": 2,
        "incomplete_results": False,
        "items": [
            {
                "name": "signer.py",
                "path": "src/itsdangerous/signer.py",
                "sha": "x",
                "repository": "Pallets/itsdangerous",
            },
            {"name": "signer.rst", "path": "docs/signer.rst", "sha": "y", "repository": "pallets/itsdangerous"},
        ],
    }
    raw = {"is_error": False, "text": [json.dumps(body)], "structured": None, "latency_ms": 9.0}
    assert parse_github(raw).files == (f"{REPO}/src/itsdangerous/signer.py", f"{REPO}/docs/signer.rst")
    assert parse_github({**raw, "text": [json.dumps({"items": []})]}).status == "empty"
    assert parse_github({**raw, "is_error": True, "text": ["bad credentials"]}).error == "bad credentials"


def test_requests_for_each_tool_and_the_pins_they_need(tmp_path) -> None:
    from engineering_corpus.bench.public import pins_from, requests_for

    config = tmp_path / "corpus.toml"
    config.write_text(
        f'[[repos]]\nurl = "https://github.com/pallets/itsdangerous"\ndefault_branch = "main"\ncommit = "{PIN}"\n',
        encoding="utf-8",
    )
    pins = pins_from(config)
    assert pins == {REPO: PIN}
    assert requests_for(SOURCEGRAPH, [QUERY], "keywords", pins) == [sourcegraph_request(QUERY, "keywords", pins)]
    assert requests_for(SEARCHCODE, [QUERY], "query", {}) == [searchcode_request(QUERY, "query")]
    assert requests_for(GITHUB, [QUERY], "query", {}) == [github_request(QUERY, "query")]
    with pytest.raises(ValueError, match="no pinned commit"):
        requests_for(SOURCEGRAPH, [QUERY], "keywords", {})
    with pytest.raises(ValueError, match="unknown query form"):
        requests_for(SEARCHCODE, [QUERY], "prose", {})


def test_github_without_a_token_is_refused_before_any_call() -> None:
    from engineering_corpus.bench.public import connect

    with pytest.raises(ValueError, match="GH_TOKEN"):
        connect(GITHUB, None)


def progress(*reasons: str) -> dict[str, object]:
    return {"event": "progress", "data": {"done": True, "skipped": [{"reason": r, "title": r} for r in reasons]}}


PATH_MATCH = {"type": "path", "repository": REPO, "path": "src/itsdangerous/signer.py"}


@pytest.mark.parametrize("reason", ["shard-match-limit", "document-match-limit", "shard-timedout", "backend-missing"])
def test_a_sourcegraph_answer_it_calls_incomplete_is_an_error_to_ask_again(reason: str) -> None:
    events = [{"event": "matches", "data": [PATH_MATCH]}, progress(reason), {"event": "done", "data": {}}]
    answer = parse_sourcegraph({"status": 200, "events": events, "latency_ms": 1.0})
    assert (answer.status, answer.error) == ("error", f"incomplete: {reason}")


def test_skipped_forks_and_archives_do_not_make_an_answer_incomplete() -> None:
    events = [{"event": "matches", "data": [PATH_MATCH]}, progress("excluded-fork", "excluded-archive")]
    answer = parse_sourcegraph({"status": 200, "events": [*events, {"event": "done", "data": {}}], "latency_ms": 1.0})
    assert answer.status == "ok"


def test_a_stream_that_ends_before_done_is_an_error() -> None:
    answer = parse_sourcegraph({"status": 200, "events": [{"event": "matches", "data": [PATH_MATCH]}]})
    assert (answer.status, answer.error) == ("error", "stream ended before done")


ARGS = sourcegraph_request(QUERY, "keywords", {REPO: PIN})["args"]


def stream_ok() -> httpx2.Response:
    body = sse(("matches", MATCHES), ("done", {}))
    return httpx2.Response(200, content=body, headers={"content-type": "text/event-stream"})


def blocked(status: int = 429, retry_after: str | None = None) -> httpx2.Response:
    headers = {"retry-after": retry_after} if retry_after is not None else {}
    return httpx2.Response(status, content="<title>Just a moment...</title>", headers=headers)


def scripted(*responses: httpx2.Response) -> tuple[httpx2.MockTransport, list[httpx2.Request]]:
    """A transport that answers each request with the next response, and the requests it was asked."""
    queue, asked = list(responses), []

    def handler(request: httpx2.Request) -> httpx2.Response:
        asked.append(request)
        return queue.pop(0)

    return httpx2.MockTransport(handler), asked


async def test_a_request_answered_at_once_is_asked_once() -> None:
    transport, asked = scripted(stream_ok())
    async with Sourcegraph(transport=transport, delay_seconds=0, backoff_seconds=0) as tool:
        raw = await tool.call(ARGS)
    assert len(asked) == 1
    assert (raw["status"], raw["attempts"]) == (200, 1)


async def test_a_429_is_waited_out_once_and_the_request_asked_again() -> None:
    transport, asked = scripted(blocked(retry_after="0"), stream_ok())
    async with Sourcegraph(transport=transport, delay_seconds=0, backoff_seconds=0) as tool:
        raw = await tool.call(ARGS)
    assert len(asked) == 2
    assert (raw["status"], raw["attempts"]) == (200, 2)
    assert parse_sourcegraph(raw).status == "ok"


@pytest.mark.parametrize("status", [429, 500, 502, 503])
async def test_two_blocked_answers_in_a_row_stop_the_run(status: int) -> None:
    transport, asked = scripted(blocked(status), blocked(status), stream_ok())
    async with Sourcegraph(transport=transport, delay_seconds=0, backoff_seconds=0) as tool:
        with pytest.raises(Throttled) as stopped:
            await tool.call(ARGS)
    # The third response, a good one, is never asked for: no request goes out after the block is confirmed.
    assert len(asked) == 2
    assert (stopped.value.tool, stopped.value.status) == (SOURCEGRAPH, status)


async def test_a_long_retry_after_stops_the_run_without_waiting_or_asking_again() -> None:
    transport, asked = scripted(blocked(retry_after="3600"), stream_ok())
    async with Sourcegraph(transport=transport, delay_seconds=0, backoff_seconds=0, max_wait_seconds=120) as tool:
        with pytest.raises(Throttled) as stopped:
            await tool.call(ARGS)
    assert len(asked) == 1
    assert stopped.value.retry_after_seconds == 3600
    assert "wait at least 3600 s" in str(stopped.value)


@pytest.mark.parametrize("status", [400, 403, 404])
async def test_other_client_errors_are_stored_as_errors_and_not_asked_again(status: int) -> None:
    transport, asked = scripted(blocked(status), stream_ok())
    async with Sourcegraph(transport=transport, delay_seconds=0, backoff_seconds=0) as tool:
        raw = await tool.call(ARGS)
    assert len(asked) == 1
    assert (raw["status"], raw["attempts"]) == (status, 1)
    assert parse_sourcegraph(raw).error == f"HTTP {status}"


def test_retry_after_is_read_as_seconds_or_as_a_date() -> None:
    now = datetime(2026, 11, 12, 10, 0, 0, tzinfo=UTC)
    assert retry_after_seconds("120", now) == 120
    assert retry_after_seconds(format_datetime(now + timedelta(seconds=90), usegmt=True), now) == 90
    # A date in the past means no wait; a value that is neither is no value.
    assert retry_after_seconds(format_datetime(now - timedelta(seconds=90), usegmt=True), now) == 0
    assert retry_after_seconds("soon", now) is None
    assert retry_after_seconds("-5", now) is None
    assert retry_after_seconds(None, now) is None


class ThrottledAfterOne:
    """A live session that answers the first request, then is blocked: its second call raises, as an adapter would."""

    def __init__(self) -> None:
        self.calls = 0

    async def __aenter__(self) -> "ThrottledAfterOne":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    async def call(self, arguments: dict[str, object]) -> dict[str, object]:
        self.calls += 1
        if self.calls > 1:
            raise Throttled(SEARCHCODE, 429, 90.0)
        text = json.dumps({"results": []})
        return {"is_error": False, "text": [text], "repository": arguments["repository"], "latency_ms": 1.0}


def test_a_throttled_run_keeps_its_answers_says_how_long_to_wait_and_reports_the_rest_as_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    entry = '[[queries]]\nid = "{id}"\nquery = "{query}"\nrelevant = ["github.com/a/b/c.py"]\n'
    gate = tmp_path / "gate.toml"
    gate.write_text(entry.format(id="one", query="first") + entry.format(id="two", query="second"), encoding="utf-8")
    session = ThrottledAfterOne()
    monkeypatch.setattr(public, "connect", lambda tool, token: session)
    kwargs = {"form": "query", "pins_path": tmp_path / "unused.toml", "record_missing": True, "refresh": False}
    with pytest.raises(ReplayError, match="missing"):
        run_public(SEARCHCODE, [gate], None, tmp_path / "answers", token=None, **kwargs)
    assert session.calls == 2  # the second request is where it stopped; no third is sent
    assert "wait at least 90 s" in capsys.readouterr().err
    requests = requests_for(SEARCHCODE, track_a(merged_queries([gate])), "query", {})
    assert parse_searchcode(Store(tmp_path / "answers").get(requests[0])).status == "empty"


def limited_server(script: list[bool | str]) -> tuple[MCPServer, list[str]]:
    """A `search_code` tool that fails (True), rejects the query ("parse") or answers (False) as `script` says, and the
    queries it was asked."""
    server = MCPServer("fake-github")
    asked: list[str] = []
    leaky = "HTTP 403: API rate limit exceeded; Authorization: Bearer " + "ghp_" + "a" * 36
    unparsable = (
        "failed to search code with query 'f(x) repo:a/b': ERROR_TYPE_QUERY_PARSING_FATAL unable to parse query!"
    )

    @server.tool()
    def search_code(query: str) -> str:
        asked.append(query)
        outcome = script.pop(0)
        if outcome == "parse":
            raise ToolError(unparsable)
        if outcome:
            raise ToolError(leaky)
        return json.dumps({"items": []})

    return server, asked


async def test_an_mcp_answer_is_asked_once_and_recorded_as_it_came() -> None:
    server, asked = limited_server([False, False])
    async with public._PacedMcp(server, "search_code", 0, label=GITHUB, backoff_seconds=0) as tool:
        raw = await tool.call({"query": "a"})
    assert asked == ["a"] and raw["is_error"] is False and "attempts" not in raw


async def test_an_mcp_error_is_waited_out_once_and_the_request_asked_again() -> None:
    server, asked = limited_server([True, False])
    async with public._PacedMcp(server, "search_code", 0, label=GITHUB, backoff_seconds=0) as tool:
        raw = await tool.call({"query": "a"})
    assert asked == ["a", "a"] and raw["is_error"] is False and raw["attempts"] == 2


async def test_two_mcp_errors_in_a_row_stop_the_run_and_never_leak_a_token() -> None:
    server, asked = limited_server([True, True, False])
    async with public._PacedMcp(server, "search_code", 0, label=GITHUB, backoff_seconds=0) as tool:
        with pytest.raises(Throttled) as stopped:
            await tool.call({"query": "a"})
    # The third answer, a good one, is never asked for: no request goes out after the block is confirmed.
    assert asked == ["a", "a"]
    assert (stopped.value.tool, stopped.value.status) == (GITHUB, 403)
    message = str(stopped.value)
    assert "rate limit" in message and "ghp_" not in message and "Bearer a" not in message


async def test_a_blocked_mcp_run_stops_at_the_second_error_and_keeps_the_answers_before_it(tmp_path: Path) -> None:
    server, asked = limited_server([False, True, True, False])
    store = Store(tmp_path / "answers")
    requests = [{"tool": GITHUB, "query_id": q, "form": "query", "args": {"query": q}} for q in ("a", "b", "c")]
    async with public._PacedMcp(server, "search_code", 0, label=GITHUB, backoff_seconds=0) as tool:
        with pytest.raises(Throttled):
            await record(tool, requests, store, now=lambda: "2026-11-12T08:00:00Z")
    assert asked == ["a", "b", "b"]
    assert store.get(requests[0])["is_error"] is False
    with pytest.raises(ReplayError, match="missing"):
        store.get(requests[1])


async def test_a_query_the_tool_cannot_parse_is_its_error_for_that_query_and_the_run_goes_on() -> None:
    # 2026-11-12: GitHub rejected `func (c *Client) Send repo:schollz/croc`; asking again or stopping the run would
    # say nothing about a rate limit, so the error is the answer for that query and the next one is asked.
    server, asked = limited_server(["parse", False])
    async with public._PacedMcp(server, "search_code", 0, label=GITHUB, backoff_seconds=0) as tool:
        first = await tool.call({"query": "f(x)"})
        second = await tool.call({"query": "g"})
    assert asked == ["f(x)", "g"]
    assert first["is_error"] is True and "attempts" not in first and second["is_error"] is False
    answer = parse_github(first)
    assert answer.status == "error" and "unable to parse query" in (answer.error or "")


class StoppedInsideAnMcpClient:
    """A session whose stop reaches the caller wrapped in the task group's ExceptionGroup, as the MCP client does."""

    async def __aenter__(self) -> "StoppedInsideAnMcpClient":
        return self

    async def __aexit__(self, exc_type: object, exc: BaseException | None, tb: object) -> None:
        if exc is not None:
            raise ExceptionGroup("unhandled errors in a TaskGroup", [ExceptionGroup("inner", [exc])]) from None

    async def call(self, arguments: dict[str, object]) -> dict[str, object]:
        raise Throttled(GITHUB, None, None, "rate limit")


def test_a_stop_wrapped_in_exception_groups_is_reported_as_a_stop_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gate = tmp_path / "gate.toml"
    gate.write_text('[[queries]]\nid = "one"\nquery = "first"\nrelevant = ["github.com/a/b/c.py"]\n', encoding="utf-8")
    monkeypatch.setattr(public, "connect", lambda tool, token: StoppedInsideAnMcpClient())
    kwargs = {"form": "query", "pins_path": tmp_path / "unused.toml", "record_missing": True, "refresh": False}
    with pytest.raises(ReplayError, match="missing"):
        run_public(GITHUB, [gate], None, tmp_path / "answers", token=None, **kwargs)
    assert "github is blocking requests" in capsys.readouterr().err


@pytest.mark.parametrize("tool", [GITHUB, SEARCHCODE, SOURCEGRAPH])
def test_track_a_is_asked_in_one_repo_and_read_by_the_tools_own_parser(tool: str) -> None:
    assert track_plan(tool, "A") == (requests_for, PARSERS[tool])


def test_track_b_takes_each_tools_own_method_unless_one_is_named() -> None:
    # TRACK_B_METHOD: Sourcegraph and GitHub native (one request across the repos), searchcode one per repo.
    for tool in (GITHUB, SOURCEGRAPH):
        build, parse = track_plan(tool, "B")
        assert build is native_requests_for and parse is PARSERS[tool]
    build, parse = track_plan(SEARCHCODE, "B")
    assert build is merged_requests_for and parse is not PARSERS[SEARCHCODE]
    assert track_plan(GITHUB, "B", "round-robin")[0] is merged_requests_for
    assert track_plan(SEARCHCODE, "B", "native")[0] is native_requests_for


def test_a_plan_refuses_an_unknown_track_or_method_and_a_method_on_track_a() -> None:
    with pytest.raises(ValueError, match="unknown track 'C'"):
        track_plan(GITHUB, "C")
    with pytest.raises(ValueError, match="unknown method 'both'"):
        track_plan(GITHUB, "B", "both")
    with pytest.raises(ValueError, match="belongs to track B"):
        track_plan(GITHUB, "A", "native")
