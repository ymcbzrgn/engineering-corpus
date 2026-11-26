"""The runner of the Engineering Corpus / GitMCP comparison (eval/tool-comparison/README.md, sections 5 to 7).

No test here touches the network or loads a model: GitMCP is a mock transport that answers on `https://gitmcp.io/...`
(so the URL guard is tested in its production form), our server is an in-process fake, the clock and the sleeps are
injected, and every file is written under `tmp_path`.
"""

import itertools
import json
import sys
from collections.abc import Callable
from typing import Any

import httpx2
import pytest

from engineering_corpus.bench.tool_comparison import (
    ARMS,
    FOLDERS,
    Cite,
    ForbiddenUrl,
    GitFiles,
    GitMcpClient,
    OursArm,
    RateLimited,
    RunExists,
    answer_tokens,
    build_plan,
    check_folder,
    check_out,
    check_url,
    citation_summary,
    describe_plan,
    gh_command,
    load_folders,
    load_pins,
    load_questions,
    main,
    parse_citations,
    plan_counts,
    resolve_citation,
    run_plan,
    score_run,
    write_results,
)
from engineering_corpus.intake import is_canonical_id

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


# ---------------------------------------------------------------- the plan (README section 5)


@pytest.fixture(scope="module")
def questions() -> list:
    return load_questions()


@pytest.fixture(scope="module")
def folders() -> dict[str, str]:
    return load_folders()


def test_the_frozen_questions_load_with_their_fields(questions: list) -> None:
    assert len(questions) == 20
    first = questions[0]
    assert (first.id, first.pool, first.repos) == ("A1", "A", ("sindresorhus/ky",))
    assert first.question.startswith("With ky, how do I retry")
    assert first.keywords == "retry limit status codes methods"
    assert first.must_haves == ("A1.1", "A1.2", "A1.3")


def test_the_two_index_folders_hold_25_distinct_repos_and_the_overlap_goes_to_the_gate(folders: dict) -> None:
    assert FOLDERS == ("gate", "night")
    assert sum(1 for folder in folders.values() if folder == "gate") == 12
    assert sum(1 for folder in folders.values() if folder == "night") == 13
    assert len(folders) == 25
    assert folders["github.com/microsoft/markitdown"] == "gate"
    assert folders["github.com/bytedance/deer-flow"] == "night"


def test_the_folders_are_read_from_the_two_index_configs(tmp_path: Any) -> None:
    (tmp_path / "bakeoff").mkdir()
    (tmp_path / "eval").mkdir()
    (tmp_path / "bakeoff" / "corpus.toml").write_text(
        '[[repos]]\nurl = "https://github.com/Pallets/ItsDangerous"\n[[repos]]\nurl = "https://github.com/a/shared"\n'
    )
    (tmp_path / "eval" / "compare.toml").write_text(
        '[[repos]]\nurl = "https://github.com/a/shared"\n[[repos]]\nurl = "https://github.com/schollz/croc"\n'
    )
    assert load_folders(tmp_path) == {
        "github.com/pallets/itsdangerous": "gate",
        "github.com/a/shared": "gate",
        "github.com/schollz/croc": "night",
    }


def test_the_plan_has_52_gitmcp_calls_and_50_of_ours_on_the_frozen_questions(questions: list, folders: dict) -> None:
    plan = build_plan(questions, folders)
    assert plan_counts(plan) == {"ours": 25, "ours-keywords": 25, "gitmcp": 52}
    pool_c = [call for call in plan if call.arm == "gitmcp" and call.question_id.startswith("C")]
    assert len(pool_c) == 22
    assert ARMS == ("ours", "ours-keywords", "gitmcp")
    by_folder = {folder: sum(1 for call in plan if call.index == folder) for folder in FOLDERS}
    assert by_folder == {"gate": 40, "night": 10}
    assert all(call.index is None for call in plan if call.arm == "gitmcp")


def test_a_question_whose_repo_is_in_neither_folder_stops_the_plan(questions: list, folders: dict) -> None:
    without = {repo: folder for repo, folder in folders.items() if repo != "github.com/sindresorhus/ky"}
    with pytest.raises(ValueError, match="sindresorhus/ky"):
        build_plan(questions, without)


def test_ours_is_asked_with_the_query_and_the_repo_only_in_the_folder_that_holds_it(
    questions: list, folders: dict
) -> None:
    plan = [call for call in build_plan(questions, folders) if call.arm != "gitmcp"]
    ky = next(call for call in plan if (call.arm, call.question_id) == ("ours", "A1"))
    assert ky.tool == "corpus_search" and ky.index == "gate"
    assert ky.arguments == {"query": questions[0].question, "repos": ["github.com/sindresorhus/ky"]}
    keywords = next(call for call in plan if (call.arm, call.question_id) == ("ours-keywords", "A1"))
    assert keywords.arguments == {"query": "retry limit status codes methods", "repos": ["github.com/sindresorhus/ky"]}
    for call in plan:
        assert "k" not in call.arguments and "per_repo" not in call.arguments, call.question_id
        if call.question_id.startswith("C"):
            assert set(call.arguments) == {"query"}, call.question_id
        else:
            assert all(is_canonical_id(repo) for repo in call.arguments["repos"]), call.question_id
            assert len(call.arguments["repos"]) == 1 and call.index == "gate"


def test_pool_c_asks_both_folders_gate_first_with_no_repo_filter(questions: list, folders: dict) -> None:
    plan = build_plan(questions, folders)
    for question in questions:
        if question.pool != "C":
            continue
        asked = [
            (call.arm, call.index, call.arguments["query"])
            for call in plan
            if call.question_id == question.id and call.arm != "gitmcp"
        ]
        assert asked == [
            ("ours", "gate", question.question),
            ("ours", "night", question.question),
            ("ours-keywords", "gate", question.keywords),
            ("ours-keywords", "night", question.keywords),
        ], question.id


def test_gitmcp_gets_the_question_for_documentation_then_the_keywords_for_code_per_repo(
    questions: list, folders: dict
) -> None:
    plan = [call for call in build_plan(questions, folders) if call.arm == "gitmcp"]
    ky = [call for call in plan if call.question_id == "A1"]
    assert [(call.tool, call.arguments, call.endpoint) for call in ky] == [
        ("search_documentation", {"query": questions[0].question}, "https://gitmcp.io/sindresorhus/ky"),
        ("search_code", {"query": "retry limit status codes methods"}, "https://gitmcp.io/sindresorhus/ky"),
    ]
    c1 = next(q for q in questions if q.id == "C1")
    pair = [call for call in plan if call.question_id == "C1"]
    assert [call.endpoint for call in pair] == [f"https://gitmcp.io/{repo}" for repo in c1.repos for _ in (0, 1)]
    assert [call.tool for call in pair] == ["search_documentation", "search_code"] * len(c1.repos)
    assert all(call.repo in c1.repos for call in pair)


def test_the_calls_of_one_question_run_back_to_back_ours_then_keywords_then_gitmcp(
    questions: list, folders: dict
) -> None:
    plan = build_plan(questions, folders)
    first = [call for call in plan if call.question_id == "A1"]
    assert [call.arm for call in first] == ["ours", "ours-keywords", "gitmcp", "gitmcp"]
    assert plan.index(first[0]) < plan.index(next(call for call in plan if call.question_id == "A2"))
    assert [call.question_id for call in plan if call.arm == "ours"] == [
        q.id for q in questions for _ in range(2 if q.pool == "C" else 1)
    ]


def test_dry_run_prints_every_call_the_folder_and_the_counts(questions: list, folders: dict) -> None:
    text = describe_plan(build_plan(questions, folders))
    assert "gitmcp 52" in text and "ours 25" in text and "ours-keywords 25" in text
    assert "gate 40" in text and "night 10" in text
    assert text.count("\n") >= 102
    assert "https://gitmcp.io/sindresorhus/ky" in text and " night " in text


# ---------------------------------------------------------------- the URL guard (README section 7)


@pytest.mark.parametrize(
    "url",
    [
        "https://gitmcp.io/owner/repo",
        "https://gitmcp.io/a/b",
    ],
)
def test_gitmcp_urls_pass_the_guard(url: str) -> None:
    check_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "https://mcp.context7.com/mcp",
        "https://mcp.deepwiki.com/mcp",
        "http://gitmcp.io/owner/repo",
        "https://gitmcp.io.example.org/owner/repo",
        "https://example.org/https://gitmcp.io/",
        "https://" + "someone" + "@gitmcp.io/owner/repo",
        "https://gitmcp.io:8443/owner/repo",
        "https://gitmcp.io./owner/repo",
        "https://api.github.com/repos/o/r",
        "http://localhost:8000/mcp",
        "gitmcp.io/owner/repo",
    ],
)
def test_every_other_url_is_refused(url: str) -> None:
    with pytest.raises(ForbiddenUrl):
        check_url(url)


async def test_a_redirect_to_another_host_is_not_followed() -> None:
    # The guard checks the URL we ask; only the client's refusal to follow a redirect keeps a 3xx from taking a request
    # to a host this run must never touch.
    fake = FakeGitMcp()
    fake.forced = [httpx2.Response(307, headers={"Location": "https://mcp.context7.com/mcp"})]
    async with make_client(fake) as client:
        raw = await client.call(ENDPOINT, "search_documentation", {"query": "x"}, CONTEXT)
    assert [r["url"] for r in fake.requests] == [ENDPOINT]
    assert raw["is_error"] is True and raw["status"] == 307 and raw["text"] == []


async def test_a_refused_url_sends_nothing() -> None:
    fake = FakeGitMcp()
    async with make_client(fake) as client:
        with pytest.raises(ForbiddenUrl):
            await client.call("https://mcp.context7.com/mcp", "search_documentation", {"query": "x"}, {})
    assert fake.requests == []


# ---------------------------------------------------------------- a fake GitMCP on a mock transport

ENDPOINT = "https://gitmcp.io/owner/repo"


def slug(repo: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in repo.split("/")[-1])


class FakeGitMcp:
    """What GitMCP does on the wire as far as the runner relies on it: JSON-RPC over POST, a JSON or SSE body, an
    optional session id, an empty 202 for a notification. `forced` holds responses to give before the normal ones."""

    def __init__(self, *, sse: bool = False, session: bool = True, tools: Callable[[str], list[str]] | None = None):
        self.sse, self.session = sse, session
        self.requests: list[dict[str, Any]] = []
        self.forced: list[httpx2.Response | Exception] = []
        self.text_of: Callable[[str, dict[str, Any]], str] = lambda tool, args: f"result of {tool} for {args['query']}"
        self.tools = tools or (
            lambda repo: [
                f"fetch_{slug(repo)}_documentation",
                f"search_{slug(repo)}_documentation",
                f"search_{slug(repo)}_code",
                "fetch_generic_url_content",
            ]
        )
        self.on_request: Callable[[dict[str, Any]], None] = lambda request: None

    def reply(self, payload: dict[str, Any], headers: dict[str, str] | None = None) -> httpx2.Response:
        if self.sse:
            body = f"event: message\ndata: {json.dumps(payload)}\n\n"
            return httpx2.Response(200, content=body, headers={"content-type": "text/event-stream", **(headers or {})})
        return httpx2.Response(200, json=payload, headers=headers or {})

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        record = {
            "url": str(request.url),
            "method": body["method"],
            "headers": dict(request.headers),
            "body": body,
        }
        self.requests.append(record)
        self.on_request(record)
        if self.forced:
            forced = self.forced.pop(0)
            if isinstance(forced, Exception):
                raise forced
            return forced
        method, rid = body["method"], body.get("id")
        repo = request.url.path.strip("/")
        if method == "initialize":
            result = {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "GitMCP", "version": "1.1.0"},
            }
            headers = {"Mcp-Session-Id": "session-1"} if self.session else {}
            return self.reply({"jsonrpc": "2.0", "id": rid, "result": result}, headers)
        if method == "notifications/initialized":
            return httpx2.Response(202)
        if method == "tools/list":
            tools = [{"name": name, "inputSchema": {"type": "object"}} for name in self.tools(repo)]
            return self.reply({"jsonrpc": "2.0", "id": rid, "result": {"tools": tools}})
        text = self.text_of(body["params"]["name"], body["params"]["arguments"])
        result = {"content": [{"type": "text", "text": text}], "isError": False}
        return self.reply({"jsonrpc": "2.0", "id": rid, "result": result})


class Timeline:
    """An injected clock and sleep: sleeping moves the clock, requests take no time."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.slept: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def make_client(fake: FakeGitMcp, timeline: Timeline | None = None, records: list | None = None) -> GitMcpClient:
    timeline = timeline or Timeline()
    sink = records if records is not None else []
    return GitMcpClient(
        transport=httpx2.MockTransport(fake),
        sleep=timeline.sleep,
        clock=timeline.clock,
        log=sink.append,
    )


CONTEXT = {"arm": "gitmcp", "question_id": "A1"}


async def test_an_endpoint_is_opened_once_and_the_tool_names_come_from_its_tools_list() -> None:
    fake = FakeGitMcp(session=True)
    endpoint = "https://gitmcp.io/ChromeDevTools/chrome-devtools-mcp"
    async with make_client(fake) as client:
        first = await client.call(endpoint, "search_documentation", {"query": "how"}, CONTEXT)
        second = await client.call(endpoint, "search_code", {"query": "page new"}, CONTEXT)
    methods = [r["method"] for r in fake.requests]
    assert methods == ["initialize", "notifications/initialized", "tools/list", "tools/call", "tools/call"]
    assert [r["body"]["params"]["name"] for r in fake.requests[3:]] == [
        "search_chrome_devtools_mcp_documentation",
        "search_chrome_devtools_mcp_code",
    ]
    assert first["is_error"] is False and first["text"] == [
        "result of search_chrome_devtools_mcp_documentation for how"
    ]
    assert second["status"] == 200 and second["tool"] == "search_chrome_devtools_mcp_code"
    # The session id of the initialize answer goes on every later request.
    assert all(r["headers"].get("mcp-session-id") == "session-1" for r in fake.requests[1:])
    assert "mcp-session-id" not in fake.requests[0]["headers"]
    assert client.server_infos[endpoint] == {"name": "GitMCP", "version": "1.1.0"}


async def test_gitmcps_shortened_tool_names_are_found_in_the_tools_list() -> None:
    # `enforceToolNameLengthLimit` in GitMCP's source shortens `_documentation` to `_docs`, drops words from a long repo
    # name, and at the last resort names the tools `search_docs` and `search_code`.
    for names in (
        ["fetch_x_docs", "search_chrome_devtools_docs", "search_chrome_devtools_mcp_code", "fetch_generic_url_content"],
        ["fetch_docs", "search_docs", "search_code"],
        ["fetch_documentation", "search_documentation", "search_code"],
    ):
        fake = FakeGitMcp(tools=lambda repo, names=names: names)
        async with make_client(fake) as client:
            docs = await client.call(ENDPOINT, "search_documentation", {"query": "q"}, CONTEXT)
            code = await client.call(ENDPOINT, "search_code", {"query": "q"}, CONTEXT)
        assert docs["failure"] is None and docs["tool"] == names[1], names
        assert code["failure"] is None and code["tool"] == names[2], names


async def test_two_tools_that_could_both_be_the_documentation_search_are_not_guessed_between() -> None:
    fake = FakeGitMcp(tools=lambda repo: ["search_a_docs", "search_b_documentation", "search_a_code"])
    async with make_client(fake) as client:
        raw = await client.call(ENDPOINT, "search_documentation", {"query": "q"}, CONTEXT)
    assert raw["failure"] == "coverage" and "search_a_docs" in raw["error"]


@pytest.mark.parametrize("sse", [False, True])
async def test_json_and_server_sent_event_bodies_are_both_read(sse: bool) -> None:
    fake = FakeGitMcp(sse=sse, session=False)
    async with make_client(fake) as client:
        raw = await client.call(ENDPOINT, "search_code", {"query": "x y"}, CONTEXT)
    assert raw["is_error"] is False and raw["text"] == ["result of search_repo_code for x y"]
    assert all("mcp-session-id" not in r["headers"] for r in fake.requests)


async def test_the_request_carries_a_user_agent_that_names_the_project_and_nothing_personal() -> None:
    fake = FakeGitMcp()
    async with make_client(fake) as client:
        await client.call(ENDPOINT, "search_documentation", {"query": "x"}, CONTEXT)
    for record in fake.requests:
        headers = record["headers"]
        assert headers["user-agent"].startswith("engineering-corpus")
        assert "@" not in headers["user-agent"]
        assert not ({"authorization", "cookie", "x-api-key"} & set(headers))
        assert "application/json" in headers["accept"] and "text/event-stream" in headers["accept"]


async def test_requests_are_two_seconds_apart_and_code_searches_six() -> None:
    fake, timeline = FakeGitMcp(), Timeline()
    starts: list[tuple[str, float]] = []
    fake.on_request = lambda record: starts.append(
        (record["body"].get("params", {}).get("name", record["method"]), timeline.now)
    )
    async with make_client(fake, timeline) as client:
        await client.call(ENDPOINT, "search_documentation", {"query": "a"}, CONTEXT)
        await client.call(ENDPOINT, "search_code", {"query": "b c"}, CONTEXT)
        await client.call(ENDPOINT, "search_code", {"query": "d e"}, CONTEXT)
    times = [at for _, at in starts]
    assert all(later - earlier >= 2.0 for earlier, later in itertools.pairwise(times))
    code = [at for name, at in starts if name.endswith("_code")]
    assert len(code) == 2 and code[1] - code[0] >= 6.0
    # No wait before the first request, and none longer than the rule needs.
    assert times[0] == 1000.0
    assert max(timeline.slept) <= 6.0


async def test_a_5xx_is_asked_again_once_after_sixty_seconds_and_both_attempts_are_logged() -> None:
    fake, timeline, records = FakeGitMcp(), Timeline(), []
    async with make_client(fake, timeline, records) as client:
        await client.call(ENDPOINT, "search_documentation", {"query": "warm"}, CONTEXT)
        fake.forced = [httpx2.Response(503, text="upstream down")]
        raw = await client.call(ENDPOINT, "search_documentation", {"query": "again"}, CONTEXT)
    assert raw["is_error"] is False and raw["text"] == ["result of search_repo_documentation for again"]
    assert len(raw["attempts"]) == 2 and [a["status"] for a in raw["attempts"]] == [503, 200]
    assert 60.0 in timeline.slept
    calls = [r for r in records if r["kind"] == "call"]
    assert [(r["attempt"], r["status"]) for r in calls[1:]] == [(1, 503), (2, 200)]
    assert calls[1]["error_body"] == "upstream down"


async def test_a_timeout_is_asked_again_once_like_a_5xx() -> None:
    fake, timeline = FakeGitMcp(), Timeline()
    async with make_client(fake, timeline) as client:
        await client.call(ENDPOINT, "search_documentation", {"query": "warm"}, CONTEXT)
        fake.forced = [httpx2.ReadTimeout("slow")]
        raw = await client.call(ENDPOINT, "search_documentation", {"query": "again"}, CONTEXT)
    assert raw["is_error"] is False and [a["status"] for a in raw["attempts"]] == [None, 200]
    assert raw["attempts"][0]["outcome"] == "timeout"


async def test_two_5xx_in_a_row_are_that_calls_error_and_the_run_goes_on() -> None:
    fake, timeline = FakeGitMcp(), Timeline()
    async with make_client(fake, timeline) as client:
        await client.call(ENDPOINT, "search_documentation", {"query": "warm"}, CONTEXT)
        fake.forced = [httpx2.Response(502, text="bad gateway"), httpx2.Response(502, text="bad gateway")]
        failed = await client.call(ENDPOINT, "search_documentation", {"query": "x"}, CONTEXT)
        after = await client.call(ENDPOINT, "search_documentation", {"query": "y"}, CONTEXT)
    assert failed["is_error"] is True and failed["failure"] == "error" and failed["status"] == 502
    assert len(failed["attempts"]) == 2
    assert after["is_error"] is False


async def test_a_429_stops_at_once_with_no_retry_and_logs_the_headers() -> None:
    fake, records = FakeGitMcp(), []
    async with make_client(fake, records=records) as client:
        await client.call(ENDPOINT, "search_documentation", {"query": "warm"}, CONTEXT)
        before = len(fake.requests)
        fake.forced = [
            httpx2.Response(
                429,
                text="slow down",
                headers={"Retry-After": "120", "RateLimit-Remaining": "0", "X-RateLimit-Limit": "60"},
            )
        ]
        with pytest.raises(RateLimited) as stopped:
            await client.call(ENDPOINT, "search_documentation", {"query": "x"}, CONTEXT)
    assert len(fake.requests) == before + 1
    assert stopped.value.status == 429 and stopped.value.retry_after == "120"
    last = records[-1]
    assert (last["status"], last["retry_after"], last["error_body"]) == (429, "120", "slow down")
    assert last["ratelimit"] == {"ratelimit-remaining": "0", "x-ratelimit-limit": "60"}


async def test_an_error_that_names_a_rate_limit_stops_the_run_whatever_the_status() -> None:
    for forced in (
        httpx2.Response(403, text="API rate limit exceeded for this address"),
        httpx2.Response(
            200, json={"jsonrpc": "2.0", "id": 4, "error": {"code": -32000, "message": "Rate limit exceeded"}}
        ),
        httpx2.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 4,
                "result": {"content": [{"type": "text", "text": "Too many requests, retry later"}], "isError": True},
            },
        ),
    ):
        fake = FakeGitMcp()
        async with make_client(fake) as client:
            await client.call(ENDPOINT, "search_documentation", {"query": "warm"}, CONTEXT)
            fake.forced = [forced]
            with pytest.raises(RateLimited):
                await client.call(ENDPOINT, "search_documentation", {"query": "x"}, CONTEXT)


async def test_an_error_page_that_merely_contains_the_number_429_does_not_stop_the_run() -> None:
    fake = FakeGitMcp()
    fake.forced = [httpx2.Response(404, text="<html><script src='/assets/chunk.429.js'></script>not found</html>")]
    async with make_client(fake) as client:
        raw = await client.call(ENDPOINT, "search_documentation", {"query": "x"}, CONTEXT)
    assert raw["failure"] == "coverage" and raw["status"] == 404
    fake = FakeGitMcp()
    async with make_client(fake) as client:
        await client.call(ENDPOINT, "search_documentation", {"query": "warm"}, CONTEXT)
        fake.forced = [
            httpx2.Response(
                200, json={"jsonrpc": "2.0", "id": 4, "error": {"code": -32000, "message": "upstream said HTTP 429"}}
            )
        ]
        with pytest.raises(RateLimited):
            await client.call(ENDPOINT, "search_documentation", {"query": "x"}, CONTEXT)


async def test_a_good_answer_that_talks_about_status_codes_does_not_stop_the_run() -> None:
    fake = FakeGitMcp()
    fake.text_of = lambda tool, args: "ky retries 408, 413, 429, 500; a rate limit of 429 is honoured via Retry-After"
    async with make_client(fake) as client:
        raw = await client.call(ENDPOINT, "search_documentation", {"query": "retry"}, CONTEXT)
    assert raw["is_error"] is False and "429" in raw["text"][0]


async def test_an_unreadable_body_is_that_calls_error_with_the_raw_text_never_a_crash() -> None:
    fake, records = FakeGitMcp(), []
    async with make_client(fake, records=records) as client:
        await client.call(ENDPOINT, "search_documentation", {"query": "warm"}, CONTEXT)
        fake.forced = [httpx2.Response(200, text="<html>not json</html>" + "x" * 500)]
        raw = await client.call(ENDPOINT, "search_documentation", {"query": "x"}, CONTEXT)
        after = await client.call(ENDPOINT, "search_documentation", {"query": "y"}, CONTEXT)
    assert raw["is_error"] is True and raw["failure"] == "error" and raw["text"] == []
    assert records[-2]["error_body"].startswith("<html>not json</html>") and len(records[-2]["error_body"]) == 200
    assert after["is_error"] is False


async def test_a_tool_error_is_recorded_as_an_error_with_its_text() -> None:
    fake = FakeGitMcp()
    async with make_client(fake) as client:
        await client.call(ENDPOINT, "search_documentation", {"query": "warm"}, CONTEXT)
        fake.forced = [
            httpx2.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "result": {"content": [{"type": "text", "text": "Repository not found"}], "isError": True},
                },
            )
        ]
        raw = await client.call(ENDPOINT, "search_documentation", {"query": "x"}, CONTEXT)
    assert raw["is_error"] is True and raw["text"] == ["Repository not found"] and raw["failure"] == "error"


async def test_an_endpoint_without_the_search_tool_is_a_coverage_failure_and_no_call_is_made() -> None:
    fake = FakeGitMcp(tools=lambda repo: ["fetch_x_documentation", "fetch_generic_url_content"])
    async with make_client(fake) as client:
        raw = await client.call(ENDPOINT, "search_code", {"query": "x"}, CONTEXT)
    assert raw["is_error"] is True and raw["failure"] == "coverage" and raw["attempts"] == []
    assert [r["method"] for r in fake.requests] == ["initialize", "notifications/initialized", "tools/list"]


async def test_an_endpoint_that_refuses_the_handshake_is_a_coverage_failure() -> None:
    fake = FakeGitMcp()
    fake.forced = [httpx2.Response(404, text="no such repository")]
    async with make_client(fake) as client:
        raw = await client.call(ENDPOINT, "search_documentation", {"query": "x"}, CONTEXT)
    assert raw["is_error"] is True and raw["failure"] == "coverage" and raw["status"] == 404


async def test_every_request_is_logged_as_it_completes_with_the_fields_the_protocol_names() -> None:
    fake, records = FakeGitMcp(), []
    seen_before_next: list[int] = []
    fake.on_request = lambda record: seen_before_next.append(len(records))
    async with make_client(fake, records=records) as client:
        await client.call(ENDPOINT, "search_code", {"query": "a b"}, {"arm": "gitmcp", "question_id": "B1"})
    # Each request is logged before the next one goes out.
    assert seen_before_next == [0, 1, 2, 3]
    assert [r["kind"] for r in records] == ["initialize", "initialized", "tools/list", "call"]
    record = records[-1]
    assert {
        "arm",
        "question_id",
        "tool",
        "arguments",
        "started",
        "seconds",
        "status",
        "error_body",
        "retry_after",
        "ratelimit",
        "bytes",
        "attempt",
        "outcome",
    } <= set(record)
    assert (record["arm"], record["question_id"], record["tool"], record["arguments"]) == (
        "gitmcp",
        "B1",
        "search_repo_code",
        {"query": "a b"},
    )
    assert record["started"].endswith("Z") and record["bytes"] > 0 and record["outcome"] == "ok"


# ---------------------------------------------------------------- our arm, through the real MCP call path

SHA = "f87a75e15262614ce8aa0e6a0664df9d0823fb92"  # gitleaks:allow (a commit of fmt, not a token)


def fake_ours() -> tuple[Any, list[dict[str, Any]]]:
    from mcp.server import MCPServer

    asked: list[dict[str, Any]] = []
    server = MCPServer("fake-ours", version="0.1.0")

    @server.tool()
    def corpus_search(query: str, repos: list[str] | None = None) -> dict[str, Any]:
        asked.append({"query": query, "repos": repos})
        return {"hits": [{"repo": "github.com/fmtlib/fmt", "path": "include/fmt/core.h"}]}

    return server, asked


async def test_our_arm_asks_corpus_search_through_one_session_and_reports_the_server_version() -> None:
    server, asked = fake_ours()
    async with OursArm(server) as ours:
        first = await ours.call({"query": "a", "repos": ["github.com/fmtlib/fmt"]}, {})
        second = await ours.call({"query": "b"}, {})
        assert ours.version == "0.1.0"
    assert asked == [{"query": "a", "repos": ["github.com/fmtlib/fmt"]}, {"query": "b", "repos": None}]
    assert first["is_error"] is False and first["failure"] is None and first["tool"] == "corpus_search"
    assert first["structured"]["hits"][0]["path"] == "include/fmt/core.h"
    assert first["text"] and second["status"] is None and second["attempts"] == []


async def test_a_failed_call_of_ours_is_that_calls_error_and_the_session_goes_on() -> None:
    from mcp.server import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    server = MCPServer("fake-ours")

    @server.tool()
    def corpus_search(query: str) -> str:
        if query == "bad":
            raise ToolError("not indexed")
        return "fine"

    async with OursArm(server) as ours:
        bad = await ours.call({"query": "bad"}, {})
        good = await ours.call({"query": "ok"}, {})
    assert bad["is_error"] is True and bad["failure"] == "error" and "not indexed" in bad["text"][0]
    assert good["is_error"] is False


# ---------------------------------------------------------------- M1: tokens


def test_tokens_count_the_text_blocks_in_o200k_and_treat_special_token_text_as_text() -> None:
    assert answer_tokens([]) == 0
    one = answer_tokens(["def sign(value): return value"])
    assert one > 0
    # Third-party repo text can hold the tokenizer's special strings; counting must not raise.
    assert answer_tokens(["<|endoftext|> and <|fim_prefix|>"]) > 3
    assert answer_tokens(["a", "b"]) == answer_tokens(["a\nb"])


# ---------------------------------------------------------------- M3: what counts as a citation

FMT = "github.com/fmtlib/fmt"


def cites(text: str, default: str | None = FMT) -> list[Cite]:
    return parse_citations(text, default)


def test_a_permalink_with_a_range_is_a_pinned_citation_of_kind_a() -> None:
    [cite] = cites(f"see https://github.com/fmtlib/fmt/blob/{SHA}/include/fmt/core.h#L2651-L2710 for it", None)
    assert (cite.kind, cite.repo, cite.path, cite.ref, cite.pinned) == ("a", FMT, "include/fmt/core.h", SHA, True)
    assert (cite.start, cite.end) == (2651, 2710)


def test_a_branch_url_is_unpinned_and_a_single_line_fragment_is_a_range_of_one() -> None:
    [with_line] = cites("https://github.com/Owner/Repo/blob/main/src/a.py#L7")
    assert (with_line.kind, with_line.repo, with_line.ref, with_line.pinned) == (
        "a",
        "github.com/owner/repo",
        "main",
        False,
    )
    assert (with_line.start, with_line.end) == (7, 7)
    [no_line] = cites("https://github.com/owner/repo/blob/v1.2.0/src/a.py")
    assert (no_line.kind, no_line.ref, no_line.start) == ("b", "v1.2.0", None)
    [raw] = cites("https://raw.githubusercontent.com/owner/repo/refs/heads/main/src/a.py")
    assert (raw.kind, raw.ref, raw.path) == ("b", "main", "src/a.py")


def test_a_raw_url_and_a_bare_path_of_a_file_already_cited_with_a_range_are_not_counted_again() -> None:
    text = (
        '{"repo": "github.com/fmtlib/fmt", "path": "include/fmt/core.h", '
        f'"permalink": "https://github.com/fmtlib/fmt/blob/{SHA}/include/fmt/core.h#L1-L9", '
        f'"raw_url": "https://raw.githubusercontent.com/fmtlib/fmt/{SHA}/include/fmt/core.h"}}'
    )
    found = cites(text, None)
    assert [(c.kind, c.path) for c in found] == [("a", "include/fmt/core.h")]


def test_two_ranges_of_one_file_are_two_citations_and_a_repeat_is_one() -> None:
    base = "https://github.com/o/r/blob/main/x.py"
    found = cites(f"{base}#L1-L5 {base}#L9-L12 {base}#L1-L5")
    assert [(c.start, c.end) for c in found] == [(1, 5), (9, 12)]


def test_a_path_with_a_line_in_text_is_kind_a_in_the_default_repo() -> None:
    found = cites("It is in `src/ky/index.ts:12-40` and also readme.md:7, see src/lib.rs:3")
    assert [(c.kind, c.path, c.start, c.end, c.repo) for c in found] == [
        ("a", "src/ky/index.ts", 12, 40, FMT),
        ("a", "readme.md", 7, 7, FMT),
        ("a", "src/lib.rs", 3, 3, FMT),
    ]
    assert all(c.ref is None and not c.pinned for c in found)


def test_citations_of_different_kinds_come_back_in_text_order() -> None:
    text = "docs https://docs.example.org/x then `lib/a.py` then src/b.py:4 then https://github.com/o/r/blob/main/c.py"
    assert [(c.kind, c.path) for c in cites(text)] == [
        ("c", None),
        ("b", "lib/a.py"),
        ("a", "src/b.py"),
        ("b", "c.py"),
    ]


GITMCP_CODE_ANSWER = f"""### Code Search Results for: "retry limit"

Found 12 matches in sindresorhus/ky.
Page 1 of 1.

#### index.ts
- **Path**: source/index.ts
- **URL**: https://github.com/sindresorhus/ky/blob/{SHA}/source/index.ts
- **Git URL**: https://api.github.com/repos/sindresorhus/ky/git/blobs/{SHA}
- **Score**: 1.0

"""
GITMCP_DOCS_ANSWER = """## Query

retry.

## Response

### Sources:
Important: you can fetch the full content of any source using the fetch_url_content tool

#### (sindresorhus/ky/readme.md)[https://raw.githubusercontent.com/sindresorhus/ky/main/readme.md] (Score: 0.61)
- Retry: see https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/429 for 429
"""


def test_the_shape_of_gitmcps_code_answer_is_one_file_without_a_line_named_at_a_commit() -> None:
    # What `searchRepositoryCode` writes (src/api/tools/commonTools.ts): name, path, html_url, git_url, score. The
    # API URL of the blob is another name for the file the html_url already names, so it is not a citation.
    [found] = cites(GITMCP_CODE_ANSWER, "github.com/sindresorhus/ky")
    assert (found.kind, found.path, found.ref, found.pinned, found.start) == ("b", "source/index.ts", SHA, True, None)


def test_the_shape_of_gitmcps_documentation_answer_is_a_raw_url_on_the_default_branch_and_links_in_the_text() -> None:
    found = cites(GITMCP_DOCS_ANSWER, "github.com/sindresorhus/ky")
    assert [(c.kind, c.path, c.ref, c.pinned) for c in found] == [
        ("b", "readme.md", "main", False),
        ("c", None, None, False),
    ]


def test_a_host_and_a_port_is_not_a_file() -> None:
    assert cites("connect to localhost:8080 or gitmcp.io:443 or example.com:25") == []


def test_a_bare_path_counts_only_when_it_is_quoted_labelled_or_a_json_path() -> None:
    text = (
        "Look at `src/main.go` and the file src/other.go.\n"
        'import "vendor/thing.js"\n'
        '{"path": "lib/json_path.py"}\n'
        "File: docs/guide.md\n"
    )
    assert sorted(c.path for c in cites(text) if c.kind == "b") == [
        "docs/guide.md",
        "lib/json_path.py",
        "src/main.go",
    ]


def test_urls_that_are_not_a_file_are_kind_c_and_never_scored() -> None:
    text = (
        "https://docs.example.org/guide/retry. and (https://github.com/owner/repo/issues/12) "
        "https://github.com/owner/repo and https://github.com/owner/repo/tree/main/src"
    )
    found = cites(text)
    assert [c.kind for c in found] == ["c", "c", "c", "c"]
    assert found[0].path is None and found[0].raw == "https://docs.example.org/guide/retry"


def test_a_fenced_snippet_with_no_location_is_kind_c_and_a_located_one_is_not() -> None:
    bare = "text\n```js\nconst x = 1\n```\n"
    located = "from `src/a.py:3-9`:\n```py\nx = 1\n```\n"
    assert [c.kind for c in cites(bare)] == ["c"]
    assert [c.kind for c in cites(located)] == ["a"]


class Files:
    """A file source: `(repo, path, ref)` to the file's lines, None for a missing file, or an error."""

    def __init__(self, files: dict[tuple[str, str, str | None], list[str] | Exception]) -> None:
        self.files, self.asked = files, []

    def lines(self, repo: str, path: str, ref: str | None) -> list[str] | None:
        self.asked.append((repo, path, ref))
        found = self.files.get((repo, path, ref))
        if isinstance(found, Exception):
            raise found
        return found


def cite(kind: str = "a", **kwargs: Any) -> Cite:
    base = {"kind": kind, "repo": FMT, "path": "a.py", "ref": None, "pinned": False, "start": 1, "end": 2, "raw": "x"}
    return Cite(**{**base, **kwargs})


def test_a_range_resolves_when_the_file_exists_and_the_range_lies_inside_it() -> None:
    files = Files({(FMT, "a.py", None): ["l1", "l2", "l3"], (FMT, "a.py", SHA): ["l1"]})
    assert resolve_citation(cite(start=2, end=3), files) == "ok"
    assert resolve_citation(cite(start=2, end=4), files) == "line-out-of-range"
    assert resolve_citation(cite(ref=SHA, pinned=True, start=1, end=1), files) == "ok"
    assert resolve_citation(cite(path="gone.py"), files) == "no-such-file"
    assert resolve_citation(cite("b", path="a.py", start=None, end=None), files) == "ok"
    assert resolve_citation(cite("b", path="gone.py", start=None, end=None), files) == "no-such-file"
    assert files.asked[0] == (FMT, "a.py", None)  # no commit named: the file source takes the default branch


def test_a_citation_with_no_repo_or_a_documentation_url_is_not_a_resolving_citation() -> None:
    files = Files({})
    assert resolve_citation(cite(repo=None), files) == "unknown-repo"
    assert resolve_citation(cite("c", repo=None, path=None, start=None, end=None), files) == "not-scored"
    assert files.asked == []


def test_a_lookup_that_failed_is_unchecked_not_a_missing_file() -> None:
    files = Files({(FMT, "a.py", None): RuntimeError("rate limited")})
    assert resolve_citation(cite(), files) == "unchecked"


def test_the_summary_counts_kinds_resolving_and_the_pinned_share() -> None:
    files = Files(
        {
            (FMT, "a.py", SHA): ["x"] * 10,
            (FMT, "b.py", None): ["x"] * 10,
        }
    )
    answer = [
        cite(path="a.py", ref=SHA, pinned=True, start=1, end=5),
        cite(path="a.py", ref=SHA, pinned=True, start=1, end=50),
        cite("b", path="b.py", start=None, end=None),
        cite("b", path="missing.py", start=None, end=None),
        cite("c", path=None, repo=None, start=None, end=None),
    ]
    assert citation_summary(answer, files) == {
        "a": 2,
        "b": 2,
        "c": 1,
        "a_resolving": 1,
        "b_resolving": 1,
        "a_pinned_resolving": 1,
        "unchecked": 0,
    }


# ---------------------------------------------------------------- where the files come from


def _git(repo: Any, *args: str) -> str:
    import subprocess

    done = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "-c", "user.name=bench", "-c", "user.email=bench", *args],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


def test_a_pinned_commit_is_read_from_the_clone_and_anything_else_from_the_fetch(tmp_path: Any) -> None:
    clone = tmp_path / "fmt.git"
    clone.mkdir()
    _git(clone, "init", "-q")
    (clone / "src").mkdir()
    (clone / "src" / "a.txt").write_text("one\ntwo\nthree\n")
    _git(clone, "add", "-A")
    _git(clone, "commit", "-q", "-m", "first")
    pin = _git(clone, "rev-parse", "HEAD")
    asked: list[tuple[str, str, str | None]] = []

    def fetch(repo: str, path: str, ref: str | None) -> list[str] | None:
        asked.append((repo, path, ref))
        return ["from", "github"]

    files = GitFiles({FMT: (pin, clone)}, fetch)
    assert files.lines(FMT, "src/a.txt", pin) == ["one", "two", "three"]
    assert files.commit_date(FMT, pin)[:2] == "20"
    assert files.commit_date(FMT, "0" * 40) is None
    assert files.commit_date("github.com/other/repo", pin) is None
    assert files.lines(FMT, "src/missing.txt", pin) is None
    assert asked == []
    assert files.lines(FMT, "src/a.txt", None) == ["from", "github"]
    assert files.lines(FMT, "src/a.txt", None) == ["from", "github"]
    assert files.lines("github.com/other/repo", "x", pin) == ["from", "github"]
    assert asked == [(FMT, "src/a.txt", None), ("github.com/other/repo", "x", pin)]  # the repeat came from the cache


def test_the_github_read_is_one_read_only_get_of_the_contents_api() -> None:
    assert gh_command("github.com/o/r", "src/a b.py", None) == [
        "gh",
        "api",
        "-H",
        "Accept: application/vnd.github.raw",
        "repos/o/r/contents/src/a%20b.py",
    ]
    assert gh_command("github.com/o/r", "a.py", "v1.0")[-1] == "repos/o/r/contents/a.py?ref=v1.0"


# ---------------------------------------------------------------- the run: durable, resumable, stops for the day

KY = "github.com/sindresorhus/ky"
DAY = "2026-12-02"


def result_of(text: str, *, failure: str | None = None, hits: list | None = None, latency_ms: float = 50.0) -> dict:
    return {
        "is_error": failure is not None,
        "text": [text],
        "structured": {"hits": hits} if hits is not None else None,
        "latency_ms": latency_ms,
        "status": None,
        "tool": "corpus_search",
        "attempts": [],
        "failure": failure,
        "error": None,
    }


class FakeOurs:
    version = "0.1.0"

    def __init__(self, script: Callable[[dict, dict], dict] | None = None) -> None:
        self.asked: list[tuple[str, dict]] = []
        self.script = script or (lambda args, context: result_of(f"ours says {args['query']}"))

    async def call(self, arguments: dict, context: dict) -> dict:
        self.asked.append((context["question_id"], dict(arguments)))
        return self.script(arguments, context)


class FakeGitmcp:
    def __init__(self, script: Callable[[str, str, dict], dict] | None = None, stop_at: int | None = None) -> None:
        self.asked: list[tuple[str, str, str]] = []
        self.server_infos: dict[str, dict] = {}
        self.stop_at = stop_at
        self.script = script or (
            lambda endpoint, tool, args: {
                **result_of(f"gitmcp {tool}: {args['query']}"),
                "tool": f"search_x_{tool.removeprefix('search_')}",
                "status": 200,
                "attempts": [{"attempt": 1, "status": 200, "outcome": "ok", "seconds": 1.0}],
                "latency_ms": 1000.0,
            }
        )

    async def call(self, endpoint: str, tool: str, arguments: dict, context: dict) -> dict:
        self.asked.append((context["question_id"], endpoint, tool))
        if self.stop_at is not None and len(self.asked) == self.stop_at:
            raise RateLimited(429, "3600", "slow down")
        self.server_infos[endpoint] = {"name": "GitMCP", "version": "1.1.0"}
        return self.script(endpoint, tool, arguments)


def read_lines(path: Any) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()]


async def test_a_run_asks_every_call_of_the_chosen_questions_in_order_and_records_each_one(tmp_path: Any) -> None:
    plan = build_plan(load_questions(), load_folders())
    ours, gitmcp = FakeOurs(), FakeGitmcp()
    summary = await run_plan(plan, ours=ours, gitmcp=gitmcp, out_dir=tmp_path, day=DAY, only=("A1", "C1"))
    assert [question for question, _ in ours.asked] == ["A1", "A1", "C1", "C1", "C1", "C1"]
    assert [(question, tool) for question, _, tool in gitmcp.asked] == [
        ("A1", "search_documentation"),
        ("A1", "search_code"),
        *[("C1", tool) for tool in ("search_documentation", "search_code") * 2],
    ]
    rows = read_lines(tmp_path / "results.jsonl")
    assert len(rows) == 6 + 6 and summary == {"made": 12, "skipped": 0, "not_run": 0, "stopped": False}
    first = rows[0]
    assert (first["arm"], first["question_id"], first["n"], first["day"], first["not_run"]) == (
        "ours",
        "A1",
        0,
        DAY,
        None,
    )
    assert first["result"]["text"] == [f"ours says {plan[0].arguments['query']}"]
    assert (first["index"], rows[2]["index"]) == ("gate", None)
    assert rows[2]["endpoint"] == "https://gitmcp.io/sindresorhus/ky" and rows[2]["repo"] == "sindresorhus/ky"


async def test_the_two_folders_are_two_passes_over_one_run_and_the_second_continues_the_first(tmp_path: Any) -> None:
    plan = build_plan(load_questions(), load_folders())
    gate_ours, gitmcp = FakeOurs(), FakeGitmcp()
    first = await run_plan(
        plan, ours=gate_ours, gitmcp=gitmcp, out_dir=tmp_path, day=DAY, only=("A1", "C3"), folder="gate"
    )
    # The gate pass asks ours in the gate folder and makes every GitMCP call; the night calls wait for their pass.
    assert [(q, a["query"][:12]) for q, a in gate_ours.asked] == [
        ("A1", "With ky, how"),
        ("A1", "retry limit "),
        ("C3", "How do real "),
        ("C3", "retry delay "),
    ]
    assert len(gitmcp.asked) == 2 + 4 and first == {"made": 4 + 6, "skipped": 0, "not_run": 0, "stopped": False}
    plan_rows = {(row["arm"], row["question_id"], row["n"]) for row in read_lines(tmp_path / "results.jsonl")}
    assert ("ours", "C3", 0) in plan_rows and ("ours", "C3", 1) not in plan_rows
    midway = {
        (row["question_id"], row["arm"]): row["status"]
        for row in score_run(tmp_path, plan, load_questions(), Files({}), day=DAY)
    }
    assert midway[("C3", "ours")] == "incomplete" and midway[("A1", "ours")] == "ok"
    with pytest.raises(RunExists):
        await run_plan(plan, ours=FakeOurs(), gitmcp=None, out_dir=tmp_path, day=DAY, only=("C3",), folder="night")
    night_ours = FakeOurs()
    second = await run_plan(
        plan, ours=night_ours, gitmcp=None, out_dir=tmp_path, day=DAY, only=("A1", "C3"), folder="night", resume=True
    )
    assert [(q, a["query"][:12]) for q, a in night_ours.asked] == [("C3", "How do real "), ("C3", "retry delay ")]
    assert second["made"] == 2 and second["stopped"] is False
    done = {
        (row["question_id"], row["arm"]): row["status"]
        for row in score_run(tmp_path, plan, load_questions(), Files({}), day=DAY)
    }
    assert done[("C3", "ours")] == "ok" and done[("C3", "ours-keywords")] == "ok"
    sessions = json.loads((tmp_path / "run.json").read_text())["sessions"]
    assert [session["folder"] for session in sessions] == ["gate", "night"]


async def test_each_result_is_on_disk_before_the_next_call_is_asked(tmp_path: Any) -> None:
    plan = build_plan(load_questions(), load_folders())
    seen: list[int] = []

    def script(arguments: dict, context: dict) -> dict:
        seen.append(
            len((tmp_path / "results.jsonl").read_text().splitlines()) if (tmp_path / "results.jsonl").exists() else 0
        )
        return result_of("x")

    await run_plan(plan, ours=FakeOurs(script), gitmcp=FakeGitmcp(), out_dir=tmp_path, day=DAY, only=("A1",))
    assert seen == [0, 1]


async def test_a_429_stops_gitmcp_for_the_day_the_rest_are_not_run_and_ours_goes_on(tmp_path: Any) -> None:
    plan = build_plan(load_questions(), load_folders())
    ours, gitmcp = FakeOurs(), FakeGitmcp(stop_at=2)
    summary = await run_plan(plan, ours=ours, gitmcp=gitmcp, out_dir=tmp_path, day=DAY, only=("A1", "A2"))
    assert len(gitmcp.asked) == 2  # the second one drew the 429; nothing is asked after it
    assert [question for question, _ in ours.asked] == ["A1", "A1", "A2", "A2"]
    assert summary == {"made": 5, "skipped": 0, "not_run": 3, "stopped": True}
    rows = read_lines(tmp_path / "results.jsonl")
    not_run = [row for row in rows if row["not_run"]]
    assert [(row["question_id"], row["arm"], row["not_run"], row["result"]) for row in not_run] == [
        ("A1", "gitmcp", "limit", None),
        ("A2", "gitmcp", "limit", None),
        ("A2", "gitmcp", "limit", None),
    ]
    stop = json.loads((tmp_path / "run.json").read_text())["sessions"][0]["events"][0]
    assert (stop["event"], stop["status"], stop["retry_after"], stop["question_id"]) == ("stop", 429, "3600", "A1")


async def test_resume_asks_again_only_what_was_not_run_and_never_an_error(tmp_path: Any) -> None:
    plan = build_plan(load_questions(), load_folders())

    def failing(endpoint: str, tool: str, args: dict) -> dict:
        return {**result_of("", failure="error"), "text": [], "status": 502}

    first = FakeGitmcp(script=failing, stop_at=3)
    await run_plan(plan, ours=FakeOurs(), gitmcp=first, out_dir=tmp_path, day=DAY, only=("A1", "A2"))
    with pytest.raises(RunExists):
        await run_plan(plan, ours=FakeOurs(), gitmcp=FakeGitmcp(), out_dir=tmp_path, day=DAY, only=("A1", "A2"))
    ours, second = FakeOurs(), FakeGitmcp()
    summary = await run_plan(
        plan, ours=ours, gitmcp=second, out_dir=tmp_path, day="2026-12-03", only=("A1", "A2"), resume=True
    )
    # Two answers were errors and stay errors; the one that drew the 429 and the one after it are asked now.
    assert ours.asked == []
    assert [(question, tool) for question, _, tool in second.asked] == [
        ("A2", "search_documentation"),
        ("A2", "search_code"),
    ]
    assert summary == {"made": 2, "skipped": 6, "not_run": 0, "stopped": False}
    rows = [row for row in read_lines(tmp_path / "results.jsonl") if row["arm"] == "gitmcp"]
    final = {(row["question_id"], row["n"]): row for row in rows}  # the last line of a call wins
    assert all(row["not_run"] is None for row in final.values())
    assert {row["day"] for row in final.values()} == {DAY, "2026-12-03"}
    assert [len(session["events"]) for session in json.loads((tmp_path / "run.json").read_text())["sessions"]] == [1, 0]


async def test_the_run_file_records_versions_and_digests(tmp_path: Any) -> None:
    plan = build_plan(load_questions(), load_folders())
    await run_plan(plan, ours=FakeOurs(), gitmcp=FakeGitmcp(), out_dir=tmp_path, day=DAY, only=("A1",))
    [session] = json.loads((tmp_path / "run.json").read_text())["sessions"]
    assert session["day"] == DAY and session["ours_version"] == "0.1.0"
    assert session["gitmcp_servers"] == {"https://gitmcp.io/sindresorhus/ky": {"name": "GitMCP", "version": "1.1.0"}}
    assert len(session["questions_sha256"]) == 64 and len(session["runner_sha256"]) == 64
    assert session["plan"] == {"ours": 25, "ours-keywords": 25, "gitmcp": 52}


async def test_an_arm_left_out_is_not_asked_and_not_recorded(tmp_path: Any) -> None:
    plan = build_plan(load_questions(), load_folders())
    summary = await run_plan(plan, ours=FakeOurs(), gitmcp=None, out_dir=tmp_path, day=DAY, only=("A1",))
    assert summary["made"] == 2
    assert {row["arm"] for row in read_lines(tmp_path / "results.jsonl")} == {"ours", "ours-keywords"}


# ---------------------------------------------------------------- scoring: tokens, calls, citations, tables


async def scored_run(tmp_path: Any) -> list[dict]:
    plan = build_plan(load_questions(), load_folders())
    permalink = f"https://github.com/sindresorhus/ky/blob/{SHA}/source/core/Ky.ts#L10-L20"
    hits = [{"repo": KY, "path": "source/core/Ky.ts", "commit": SHA}]

    def ours_script(arguments: dict, context: dict) -> dict:
        return result_of(f'{{"permalink": "{permalink}", "private": "OURS-BODY"}}', hits=hits)

    def gitmcp_script(endpoint: str, tool: str, args: dict) -> dict:
        text = "GITMCP-BODY https://github.com/sindresorhus/ky/blob/main/readme.md and https://ky.example.org/docs"
        return {**result_of(text), "status": 200, "latency_ms": 2000.0, "tool": "t"}

    await run_plan(
        plan,
        ours=FakeOurs(ours_script),
        gitmcp=FakeGitmcp(script=gitmcp_script),
        out_dir=tmp_path,
        day=DAY,
        only=("A1",),
    )
    files = Files(
        {
            (KY, "source/core/Ky.ts", SHA): ["x"] * 30,
            (KY, "readme.md", "main"): ["x"] * 30,
        }
    )
    return score_run(tmp_path, plan, load_questions(), files, day=DAY, commit_date=lambda repo, sha: "2026-10-20")


async def test_a_scored_answer_has_tokens_calls_seconds_status_citations_and_freshness(tmp_path: Any) -> None:
    rows = {(row["question_id"], row["arm"]): row for row in await scored_run(tmp_path)}
    assert set(rows) == {("A1", "ours"), ("A1", "ours-keywords"), ("A1", "gitmcp")}
    ours, theirs = rows[("A1", "ours")], rows[("A1", "gitmcp")]
    assert ours["pool"] == "A" and ours["status"] == "ok" and ours["calls_planned"] == 1 and ours["calls_made"] == 1
    assert ours["tokens"] > 0 and ours["seconds"] == pytest.approx(0.05)
    assert ours["citations"] == {
        "a": 1,
        "b": 0,
        "c": 0,
        "a_resolving": 1,
        "b_resolving": 0,
        "a_pinned_resolving": 1,
        "unchecked": 0,
    }
    # Ours states its pin: 43 days before the run day. GitMCP states nothing.
    assert ours["freshness_days"] == 43 and theirs["freshness_days"] is None
    assert theirs["calls_planned"] == 2 and theirs["calls_made"] == 2 and theirs["seconds"] == pytest.approx(4.0)
    # Two calls return the same readme link and the same docs URL: each counts once.
    assert theirs["citations"]["b"] == 1 and theirs["citations"]["c"] == 1 and theirs["citations"]["b_resolving"] == 1


async def test_failures_and_limits_are_counted_per_answer(tmp_path: Any) -> None:
    plan = build_plan(load_questions(), load_folders())

    def script(endpoint: str, tool: str, args: dict) -> dict:
        if tool == "search_code":
            return {**result_of("", failure="error"), "text": [], "status": 503, "attempts": [{}, {}]}
        return {**result_of("docs"), "status": 200}

    await run_plan(
        plan,
        ours=FakeOurs(),
        gitmcp=FakeGitmcp(script=script, stop_at=None),
        out_dir=tmp_path,
        day=DAY,
        only=("A1", "A2"),
    )
    rows = {
        (row["question_id"], row["arm"]): row for row in score_run(tmp_path, plan, load_questions(), Files({}), day=DAY)
    }
    first = rows[("A1", "gitmcp")]
    assert (
        first["status"] == "partial"
        and first["calls_failed"] == 1
        and first["failures"] == [{"tool": "search_code", "failure": "error", "status": 503}]
    )
    stopped_plan = FakeGitmcp(stop_at=1)
    other = tmp_path / "other"
    await run_plan(plan, ours=FakeOurs(), gitmcp=stopped_plan, out_dir=other, day=DAY, only=("A1",))
    limited = score_run(other, plan, load_questions(), Files({}), day=DAY)
    assert {row["status"] for row in limited if row["arm"] == "gitmcp"} == {"not run (limit)"}


async def test_gitmcps_own_failure_texts_in_a_good_answer_are_failed_calls_and_no_matches_is_an_answer(
    tmp_path: Any,
) -> None:
    # `searchRepositoryCode` reports a GitHub failure as ordinary text, not as a protocol error (its source), so the
    # status and the stop rule cannot see it: the scoring reads it, and the answer still counts as asked and failed.
    plan = build_plan(load_questions(), load_folders())

    def script(endpoint: str, tool: str, args: dict) -> dict:
        text = {
            "search_documentation": '## Query\n\nretry.\n\n## Response\n\nNo results found for: "retry"',
            "search_code": '### Code Search Results for: "x"\n\nFailed to search code in a/b. GitHub API '
            "request failed.",
        }[tool]
        return {**result_of(text), "status": 200, "tool": "t"}

    await run_plan(plan, ours=FakeOurs(), gitmcp=FakeGitmcp(script=script), out_dir=tmp_path, day=DAY, only=("A1",))
    row = next(r for r in score_run(tmp_path, plan, load_questions(), Files({}), day=DAY) if r["arm"] == "gitmcp")
    assert row["status"] == "partial" and row["calls_failed"] == 1 and row["calls_empty"] == 1
    assert row["failures"] == [{"tool": "search_code", "failure": "tool-text", "status": 200}]


async def test_the_published_results_hold_counts_and_no_answer_text(tmp_path: Any) -> None:
    rows = await scored_run(tmp_path)
    out = tmp_path / "published"
    write_results(rows, out, day=DAY, questions_sha256="f" * 64)
    published = (out / f"results-{DAY}.json").read_text()
    table = (out / f"results-{DAY}.md").read_text()
    assert "GITMCP-BODY" not in published + table and "OURS-BODY" not in published + table
    doc = json.loads(published)
    assert doc["day"] == DAY and doc["questions_sha256"] == "f" * 64 and len(doc["answers"]) == 3
    assert "Pool A" in table and "ours-keywords" in table and "not graded" in table
    assert "interim" in table.lower()


async def test_grades_add_usefulness_tokens_per_must_have_and_the_coverage_free_mean(tmp_path: Any) -> None:
    rows = await scored_run(tmp_path)
    grades = {
        "A1": {
            "ours": {"grade": 3, "found": ["A1.1", "A1.2", "A1.3"], "contradicting": 0},
            "ours-keywords": {"grade": 2, "found": ["A1.1", "A1.2"], "contradicting": 0},
            "gitmcp": {"grade": 1, "found": ["A1.1"], "contradicting": 1},
        }
    }
    out = tmp_path / "published"
    write_results(rows, out, day=DAY, questions_sha256="f" * 64, grades=grades)
    doc = json.loads((out / f"results-{DAY}.json").read_text())
    by_arm = {row["arm"]: row for row in doc["answers"]}
    assert by_arm["ours"]["grade"] == 3 and by_arm["ours"]["must_haves_found"] == 3
    assert by_arm["gitmcp"]["contradicting"] == 1
    summary = {(item["pool"], item["arm"]): item for item in doc["summary"]}
    ours = summary[("A", "ours")]
    assert ours["tokens_per_must_have_found"] == pytest.approx(by_arm["ours"]["tokens"] / 3)
    assert ours["mean_grade"] == 3 and summary[("A", "gitmcp")]["mean_grade"] == 1
    assert "not graded" not in (out / f"results-{DAY}.md").read_text().split("Pool A")[1].split("Pool B")[0]


def test_the_pins_are_read_from_the_two_index_configs(tmp_path: Any) -> None:
    (tmp_path / "bakeoff").mkdir()
    (tmp_path / "eval").mkdir()
    (tmp_path / "bakeoff" / "corpus.toml").write_text(
        '[[repos]]\nurl = "https://github.com/Pallets/ItsDangerous"\ncommit = "' + "a" * 40 + '"\n'
    )
    (tmp_path / "eval" / "compare.toml").write_text(
        '[[repos]]\nurl = "https://github.com/schollz/croc"\ncommit = "' + "b" * 40 + '"\n'
    )
    pins = load_pins(tmp_path)
    assert pins["github.com/pallets/itsdangerous"] == (
        "a" * 40,
        tmp_path / "data/repos/github.com/pallets/itsdangerous.git",
    )
    assert pins["github.com/schollz/croc"] == ("b" * 40, tmp_path / "data/compare/repos/github.com/schollz/croc.git")


def test_the_command_line_prints_the_plan_and_refuses_a_run_that_does_not_name_the_wheels_python(
    capsys: Any, tmp_path: Any, monkeypatch: Any
) -> None:
    assert main(["plan"]) == 0
    assert "gitmcp 52" in capsys.readouterr().out
    monkeypatch.delenv("CORPUS_BENCH_SERVER_PYTHON", raising=False)
    assert main(["run", "--folder", "gate", "--out", str(tmp_path / "run"), "--data-dir", str(tmp_path)]) == 2
    assert "CORPUS_BENCH_SERVER_PYTHON" in capsys.readouterr().err
    assert not (tmp_path / "run").exists()


def test_a_pass_pointed_at_the_wrong_folder_is_refused_before_a_model_loads(tmp_path: Any) -> None:
    import sqlite3

    folders = {"github.com/a/one": "gate", "github.com/a/two": "gate", "github.com/b/three": "night"}

    def folder_with(name: str, repos: list[str]) -> Any:
        path = tmp_path / name
        path.mkdir()
        connection = sqlite3.connect(path / "registry.sqlite")
        connection.execute("create table repos (canonical_id text primary key)")
        connection.executemany("insert into repos values (?)", [(repo,) for repo in repos])
        connection.commit()
        connection.close()
        return path

    gate = folder_with("gate", ["github.com/a/one", "github.com/a/two"])
    night = folder_with("night", ["github.com/b/three", "github.com/a/one"])
    assert check_folder(gate, "gate", folders) == [] and check_folder(night, "night", folders) == []
    assert check_folder(night, "gate", folders) == ["github.com/a/two"]
    assert check_folder(gate, "night", folders) == ["github.com/b/three"]
    assert check_folder(tmp_path / "missing", "night", folders) == ["github.com/b/three"]


def test_the_command_line_refuses_a_data_dir_that_is_not_the_folder_it_is_told(
    capsys: Any, tmp_path: Any, monkeypatch: Any
) -> None:
    monkeypatch.setenv("CORPUS_BENCH_SERVER_PYTHON", "/nonexistent/python")
    out = tmp_path / "run"
    assert main(["run", "--folder", "night", "--out", str(out), "--data-dir", str(tmp_path)]) == 2
    assert "is not the night folder" in capsys.readouterr().err
    assert not out.exists()


def test_the_run_folder_must_be_under_the_untracked_data_folder(tmp_path: Any) -> None:
    check_out(tmp_path / "data" / "bench" / "tool-comparison" / "2026-12-02", tmp_path)
    for elsewhere in (tmp_path / "eval" / "tool-comparison" / "results", tmp_path / "data" / ".." / "eval", tmp_path):
        with pytest.raises(ValueError, match="third-party text"):
            check_out(elsewhere, tmp_path)


async def test_the_score_command_reads_a_run_folder_and_writes_both_result_files(tmp_path: Any, capsys: Any) -> None:
    # The glue around `score_run` and `write_results`: the run file, the pins, the file source and the grades. The fake
    # answers hold no URL and no path, so nothing reaches `gh` or a clone.
    run_dir = tmp_path / "run"
    plan = build_plan(load_questions(), load_folders())
    await run_plan(plan, ours=FakeOurs(), gitmcp=FakeGitmcp(), out_dir=run_dir, day=DAY, only=("A1",))
    engine = tmp_path / "engine"
    (engine / "bakeoff").mkdir(parents=True)
    (engine / "eval").mkdir()
    (engine / "bakeoff" / "corpus.toml").write_text(
        '[[repos]]\nurl = "https://github.com/a/one"\ncommit = "' + "a" * 40 + '"\n'
    )
    (engine / "eval" / "compare.toml").write_text(
        '[[repos]]\nurl = "https://github.com/b/two"\ncommit = "' + "b" * 40 + '"\n'
    )
    grades = tmp_path / "grades.json"
    grades.write_text(json.dumps({"A1": {"ours": {"grade": 3, "found": ["A1.1", "A1.2", "A1.3"], "contradicting": 0}}}))
    out = tmp_path / "published"
    code = main(["score", "--run", str(run_dir), "--out", str(out), "--engine", str(engine), "--grades", str(grades)])
    assert code == 0 and "3 answers scored" in capsys.readouterr().out
    document = json.loads((out / f"results-{DAY}.json").read_text())
    run_file = json.loads((run_dir / "run.json").read_text())["sessions"][-1]
    assert document["questions_sha256"] == run_file["questions_sha256"] and document["status"] == "interim"
    by_arm = {row["arm"]: row for row in document["answers"]}
    assert set(by_arm) == {"ours", "ours-keywords", "gitmcp"} and by_arm["ours"]["grade"] == 3
    assert by_arm["gitmcp"]["grade"] is None and by_arm["gitmcp"]["tokens"] > 0
    assert (out / f"results-{DAY}.md").read_text().startswith("# Engineering Corpus against GitMCP: results of")


def test_another_question_file_gives_another_plan_and_the_frozen_set_is_the_default(tmp_path: Any, capsys: Any) -> None:
    # For a path check on the checkout that must not touch the frozen questions: two throwaway questions of the same
    # shape (one repo of each folder, a pool-C question that asks both).
    small = tmp_path / "smoke.json"
    small.write_text(
        json.dumps(
            {
                "questions": [
                    {
                        "id": "X1",
                        "pool": "A",
                        "repos": ["sindresorhus/ky"],
                        "question": "How does a client retry?",
                        "keywords": "retry",
                        "must_have": [{"id": "X1.1"}],
                    },
                    {
                        "id": "X2",
                        "pool": "C",
                        "repos": ["sindresorhus/ky", "bytedance/deer-flow"],
                        "question": "How do projects back off?",
                        "keywords": "backoff",
                        "must_have": [{"id": "X2.1"}],
                    },
                ]
            }
        )
    )
    assert main(["plan", "--questions", str(small)]) == 0
    printed = capsys.readouterr().out
    assert "calls: ours 3, ours-keywords 3, gitmcp 6" in printed and "ours by folder: gate 4, night 2" in printed
    assert main(["plan"]) == 0
    assert "gitmcp 52" in capsys.readouterr().out


async def test_the_run_file_records_the_digest_of_the_question_file_it_was_given(tmp_path: Any) -> None:
    small = tmp_path / "smoke.json"
    small.write_text(
        json.dumps(
            {
                "questions": [
                    {
                        "id": "X1",
                        "pool": "A",
                        "repos": ["sindresorhus/ky"],
                        "question": "q?",
                        "keywords": "k",
                        "must_have": [{"id": "X1.1"}],
                    }
                ]
            }
        )
    )
    plan = build_plan(load_questions(small), load_folders())
    await run_plan(plan, ours=FakeOurs(), gitmcp=None, out_dir=tmp_path / "run", day=DAY, questions_file=small)
    [session] = json.loads((tmp_path / "run" / "run.json").read_text())["sessions"]
    import hashlib

    assert session["questions_sha256"] == hashlib.sha256(small.read_bytes()).hexdigest()


def test_a_used_run_folder_is_refused_before_a_server_starts(tmp_path: Any, monkeypatch: Any, capsys: Any) -> None:
    # Found by the smoke run: the refusal came as a traceback from inside the server's task group, after the model had
    # loaded. It is now a usage error (exit 2) raised before the server is started.
    import sqlite3

    from engineering_corpus.bench import tool_comparison

    monkeypatch.setattr(tool_comparison, "ENGINE", tmp_path)
    gate_index = tmp_path / "data" / "gate-index"
    gate_index.mkdir(parents=True)
    connection = sqlite3.connect(gate_index / "registry.sqlite")
    connection.execute("create table repos (canonical_id text primary key)")
    connection.executemany(
        "insert into repos values (?)", [(repo,) for repo, where in load_folders().items() if where == "gate"]
    )
    connection.commit()
    connection.close()
    out = tmp_path / "data" / "run"
    out.mkdir()
    (out / "results.jsonl").write_text('{"arm": "ours"}\n')
    monkeypatch.setenv("CORPUS_BENCH_SERVER_PYTHON", sys.executable)

    def started(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the server must not be started")

    monkeypatch.setattr(tool_comparison, "OursArm", started)
    arguments = ["run", "--folder", "gate", "--data-dir", str(gate_index), "--out", str(out)]
    assert main(arguments) == 2
    assert "already holds results" in capsys.readouterr().err


def test_a_citation_that_names_no_repo_and_has_no_default_repo_is_not_counted() -> None:
    # Found by the smoke run: our pool-C answer has no default repo, and a path in backticks inside a quoted chunk
    # (`subagents/executor.py`) was counted as a file with no repo, which can never resolve.
    text = "`subagents/executor.py` and src/x.py:3 and the line\nFile: docs/guide.md\n"
    assert cites(text, None) == []
    assert len(cites(text, FMT)) == 3
    # A link names its own repo and still counts without a default.
    assert len(cites("https://github.com/o/r/blob/main/a.py#L1", None)) == 1


async def test_ours_freshness_is_read_from_the_permalink_when_a_hit_has_no_commit_field(tmp_path: Any) -> None:
    # Found by the smoke run: the shipped answer's hits carry the commit only inside `permalink`.
    plan = build_plan(load_questions(), load_folders())
    link = f"https://github.com/sindresorhus/ky/blob/{SHA}/readme.md#L1-L9"
    hits = [{"repo": KY, "path": "readme.md", "permalink": link}]

    def script(arguments: dict, context: dict) -> dict:
        return result_of(f"hit {link}", hits=hits)

    await run_plan(plan, ours=FakeOurs(script), gitmcp=None, out_dir=tmp_path, day=DAY, only=("A1",))
    asked: list[tuple[str, str]] = []

    def commit_date(repo: str, sha: str) -> str:
        asked.append((repo, sha))
        return "2026-10-20"

    rows = score_run(
        tmp_path, plan, load_questions(), Files({(KY, "readme.md", SHA): ["x"] * 20}), day=DAY, commit_date=commit_date
    )
    assert {row["freshness_days"] for row in rows if row["arm"] == "ours"} == {43}
    assert asked and set(asked) == {(KY, SHA)}
