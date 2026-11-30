"""The queued-work cap of `corpus serve --http --max-queued-seconds`: searches run one at a time, so a burst queues, and
a caller that gave up still has its search run to the end. The cap keeps the service time already admitted under a
budget: a `tools/call` is refused at once, with a 503 and `Retry-After: 1` and no work done, when the calls in flight
plus its own weight would pass the budget. Everything that is not a tool call weighs nothing and is never refused."""

import json
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import anyio
import pytest
from starlette.testclient import TestClient

from engineering_corpus import cli
from engineering_corpus import server as server_module
from engineering_corpus.admission import MIN_SLOTS, TOOL_SECONDS, Admission, Load
from engineering_corpus.server import MAX_REQUEST_BYTES, TOOL_NAMES, build_chatgpt_server, build_server, http_app
from test_hostile_inputs import HEADERS, LISTING
from test_http_token import CURRENT, bearer, token_file
from test_server import FakeRepo

pytestmark = pytest.mark.anyio

# Two searches are the floor of the cap, so the tests state their budgets against a search of 0.5 s.
WEIGHTS = {"corpus_search": 0.5, "corpus_read": 0.25, "corpus_huge": 5.0}
REPO = "github.com/pallets/itsdangerous"
SearchCall = dict[str, Any]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def call(name: str, request_id: int = 1) -> bytes:
    body = {"jsonrpc": "2.0", "id": request_id, "method": "tools/call", "params": {"name": name, "arguments": {}}}
    return json.dumps(body).encode()


class Inner:
    """The app behind the cap: it reads the whole body, notes it, and answers 200 once it is released."""

    def __init__(self) -> None:
        self.bodies: list[bytes] = []
        self.release = anyio.Event()
        self.fail = False

    async def __call__(
        self, scope: Any, receive: Callable[[], Awaitable[Any]], send: Callable[[Any], Awaitable[None]]
    ) -> None:
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        self.bodies.append(body)
        await self.release.wait()
        if self.fail:
            raise RuntimeError("the app failed")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


async def drive(
    app: Any, body: bytes | list[bytes], *, path: str = "/mcp", method: str = "POST"
) -> tuple[int, dict[str, str]]:
    chunks = [body] if isinstance(body, bytes) else body
    queue: list[dict[str, Any]] = [
        {"type": "http.request", "body": chunk, "more_body": index < len(chunks) - 1}
        for index, chunk in enumerate(chunks)
    ]
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return queue.pop(0) if queue else {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {"type": "http", "method": method, "path": path, "headers": [], "query_string": b""}
    await app(scope, receive, send)
    start = next(message for message in sent if message["type"] == "http.response.start")
    return start["status"], {name.decode(): value.decode() for name, value in start["headers"]}


def capped(budget: float | None, inner: Inner) -> tuple[Any, Load]:
    load = Load(budget, WEIGHTS)
    return Admission(inner, load=load, max_body=MAX_REQUEST_BYTES), load


async def settled(inner: Inner, entered: int) -> None:
    with anyio.fail_after(5):
        while len(inner.bodies) < entered:
            await anyio.sleep(0.001)


async def test_a_call_that_would_pass_the_budget_is_refused_at_once_with_retry_after_and_reaches_nothing() -> None:
    inner = Inner()
    app, load = capped(1.0, inner)
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(drive, app, call("corpus_search", 1))
        tasks.start_soon(drive, app, call("corpus_search", 2))
        await settled(inner, 2)  # 0.5 + 0.5 is the whole budget
        refused = await drive(app, call("corpus_search", 3))
        lighter = await drive(app, call("corpus_read", 4))  # 1.25 is over it too
        assert (refused[0], lighter[0]) == (503, 503)
        assert refused[1]["retry-after"] == "1" and lighter[1]["retry-after"] == "1"
        assert len(inner.bodies) == 2  # neither reached the app
        assert load.in_flight == 2
        inner.release.set()
    assert load.in_flight == 0


async def test_a_lighter_call_fits_beside_heavier_ones_and_the_weight_comes_back_when_they_end() -> None:
    inner = Inner()
    app, load = capped(1.25, inner)
    results: list[int] = []

    async def run(name: str, request_id: int) -> None:
        results.append((await drive(app, call(name, request_id)))[0])

    async with anyio.create_task_group() as tasks:
        tasks.start_soon(run, "corpus_search", 1)
        tasks.start_soon(run, "corpus_search", 2)
        tasks.start_soon(run, "corpus_read", 3)  # 0.5 + 0.5 + 0.25 is the budget
        await settled(inner, 3)
        assert load.in_flight == 3
        assert (await drive(app, call("corpus_read", 4)))[0] == 503
        inner.release.set()
    assert results == [200, 200, 200]
    assert (load.in_flight, load.seconds) == (0, 0.0)
    again = Inner()
    again.release.set()
    app, _ = capped(1.25, again)
    assert (await drive(app, call("corpus_search")))[0] == 200  # a free budget admits a search again


async def test_a_server_with_no_budget_never_refuses_but_still_counts() -> None:
    inner = Inner()
    app, load = capped(None, inner)
    async with anyio.create_task_group() as tasks:
        for number in range(20):
            tasks.start_soon(drive, app, call("corpus_search", number))
        await settled(inner, 20)
        assert load.in_flight == 20
        inner.release.set()
    assert load.in_flight == 0


async def test_a_call_heavier_than_the_whole_budget_runs_when_nothing_else_does_and_alone() -> None:
    inner = Inner()
    app, load = capped(1.0, inner)
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(drive, app, call("corpus_huge", 1))
        await settled(inner, 1)  # admitted: nothing else was running
        assert (await drive(app, call("corpus_huge", 2)))[0] == 503
        assert (await drive(app, call("corpus_search", 3)))[0] == 503
        inner.release.set()
    assert load.in_flight == 0


async def test_two_searches_always_run_at_once_whatever_the_budget() -> None:
    assert MIN_SLOTS == 2
    inner = Inner()
    app, load = capped(0.01, inner)
    assert load.ceiling == 2 * WEIGHTS["corpus_search"]
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(drive, app, call("corpus_search", 1))
        tasks.start_soon(drive, app, call("corpus_search", 2))
        await settled(inner, 2)
        assert (await drive(app, call("corpus_search", 3)))[0] == 503
        inner.release.set()
    assert load.in_flight == 0


@pytest.mark.parametrize(
    "body",
    [
        LISTING,
        {"jsonrpc": "2.0", "id": 1, "method": "ping"},
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 1, "method": "prompts/list"},
        {"jsonrpc": "2.0", "id": 1, "method": "server/discover"},
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "corpus_status", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "not_a_tool"}},
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": ["corpus_search"]}},
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": "corpus_search"},
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call"},
        [],
        7,
        "tools/call",
    ],
)
async def test_what_is_not_a_weighted_tool_call_is_never_refused_even_when_the_budget_is_spent(body: Any) -> None:
    inner = Inner()
    app, load = capped(1.0, inner)
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(drive, app, call("corpus_search", 1))
        tasks.start_soon(drive, app, call("corpus_search", 2))
        await settled(inner, 2)
        tasks.start_soon(drive, app, json.dumps(body).encode())
        await settled(inner, 3)  # it reached the app although the budget is spent
        assert load.in_flight == 2  # and it was not counted
        inner.release.set()
    assert load.in_flight == 0


async def test_a_batch_of_calls_weighs_the_sum_and_is_admitted_or_refused_whole() -> None:
    inner = Inner()
    app, load = capped(1.0, inner)
    batch = json.dumps([json.loads(call("corpus_search", 1)), json.loads(call("corpus_search", 2))]).encode()
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(drive, app, batch)
        await settled(inner, 1)
        assert load.in_flight == 2  # one for each call in the batch
        assert (await drive(app, call("corpus_read", 3)))[0] == 503
        assert (await drive(app, batch))[0] == 503
        inner.release.set()
    assert load.in_flight == 0


async def test_the_app_behind_gets_the_same_bytes_however_the_body_was_cut_up() -> None:
    inner = Inner()
    inner.release.set()
    app, _ = capped(1.0, inner)
    body = call("corpus_read")
    assert (await drive(app, [body[:7], body[7:8], b"", body[8:]]))[0] == 200
    assert inner.bodies == [body]


async def test_a_body_over_the_limit_is_passed_on_whole_and_unjudged_for_the_app_to_refuse() -> None:
    inner = Inner()
    app, load = capped(1.0, inner)
    big = call("corpus_search", 3) + b" " * (MAX_REQUEST_BYTES + 10)
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(drive, app, call("corpus_search", 1))
        tasks.start_soon(drive, app, call("corpus_search", 2))
        await settled(inner, 2)  # the budget is spent, so a judged search would be refused
        tasks.start_soon(drive, app, [big[:50_000], big[50_000:100_000], big[100_000:]])
        await settled(inner, 3)
        assert inner.bodies[2] == big
        assert load.in_flight == 2
        inner.release.set()
    assert load.in_flight == 0


async def test_the_weight_comes_back_when_the_app_fails() -> None:
    inner = Inner()
    inner.release.set()
    inner.fail = True
    app, load = capped(1.0, inner)
    with pytest.raises(RuntimeError):
        await drive(app, call("corpus_search"))
    assert (load.in_flight, load.seconds) == (0, 0.0)


async def test_only_posts_to_the_mcp_paths_are_judged() -> None:
    inner = Inner()
    app, load = capped(1.0, inner)
    async with anyio.create_task_group() as tasks:
        tasks.start_soon(drive, app, call("corpus_search", 1))
        tasks.start_soon(drive, app, call("corpus_search", 2))
        await settled(inner, 2)
        for path, method in (("/livez", "GET"), ("/healthz", "GET"), ("/mcp", "GET"), ("/other", "POST")):
            quick = Inner()
            quick.release.set()
            judged = Admission(quick, load=load, max_body=MAX_REQUEST_BYTES)
            assert (await drive(judged, call("corpus_search", 9), path=path, method=method))[0] == 200, (path, method)
        with anyio.fail_after(2):  # a call that was not judged would wait for the held app and time out
            assert (await drive(app, call("corpus_search", 9), path="/chatgpt/mcp"))[0] == 503
        inner.release.set()


def test_every_tool_the_servers_register_has_a_weight_and_none_is_a_stray() -> None:
    server = build_server(lambda *a, **k: [], lambda: [FakeRepo(REPO)], lambda *a, **k: ("", ""), lambda *a, **k: None)
    registered = {
        tool.name for served in (server, build_chatgpt_server(server)) for tool in anyio.run(served.full_tools)
    }
    assert set(TOOL_SECONDS) == registered | set(TOOL_NAMES)
    assert all(seconds > 0 for seconds in TOOL_SECONDS.values())
    # The embedding tools are the heavy ones; a read of the store or the clones is a fraction of a search.
    assert TOOL_SECONDS["corpus_search"] >= TOOL_SECONDS["corpus_read"] * 5
    assert TOOL_SECONDS["search"] == TOOL_SECONDS["corpus_search"]
    assert TOOL_SECONDS["fetch"] == TOOL_SECONDS["corpus_read"]


def test_the_load_refuses_a_budget_that_is_not_a_positive_number() -> None:
    for bad in (0.0, -1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="max-queued-seconds"):
            Load(bad, WEIGHTS)


# ---------------------------------------------------------------- through the real app

SEARCH = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": "corpus_search", "arguments": {"query": "retry"}},
}


def blocking_app(tmp_path: Path, *, secret: bool = False) -> tuple[TestClient, threading.Event, threading.Semaphore]:
    release, entered = threading.Event(), threading.Semaphore(0)

    def search(query: str, k: int, repos: list[str] | None) -> list[Any]:
        entered.release()
        release.wait(10)
        return []

    server = build_server(search, lambda: [FakeRepo(REPO)], lambda *a, **k: ("", ""), lambda *a, **k: None)
    app = http_app(
        server,
        build_chatgpt_server(server),
        token_file=token_file(tmp_path, CURRENT) if secret else None,
        repos_indexed=lambda: 0,
        max_queued_seconds=0.01,  # under the floor: two searches run, the next is refused
    )
    return TestClient(app, base_url="http://127.0.0.1:8765"), release, entered


def test_through_the_app_a_burst_over_the_cap_gets_503_while_probes_and_listings_stay_open(tmp_path: Path) -> None:
    client, release, entered = blocking_app(tmp_path)
    answers: list[int] = []

    def search() -> None:
        answers.append(client.post("/mcp", json=SEARCH, headers=HEADERS).status_code)

    with client:
        threads = [threading.Thread(target=search) for _ in range(2)]
        for thread in threads:
            thread.start()
        assert entered.acquire(timeout=10) and entered.acquire(timeout=10)
        assert client.get("/healthz").json()["in_flight"] == 2
        third = client.post("/mcp", json=SEARCH, headers=HEADERS)
        assert third.status_code == 503
        assert third.headers["retry-after"] == "1"
        assert client.get("/livez").status_code == 200
        assert client.post("/mcp", json=LISTING, headers=HEADERS).status_code == 200
        release.set()
        for thread in threads:
            thread.join(10)
        assert client.get("/healthz").json()["in_flight"] == 0
    assert answers == [200, 200]


def test_through_the_app_the_token_is_checked_before_the_cap_so_a_stranger_cannot_spend_the_budget(
    tmp_path: Path,
) -> None:
    client, release, entered = blocking_app(tmp_path, secret=True)

    def search() -> None:
        client.post("/mcp", json=SEARCH, headers=bearer(CURRENT))

    with client:
        threads = [threading.Thread(target=search) for _ in range(2)]
        for thread in threads:
            thread.start()
        assert entered.acquire(timeout=10) and entered.acquire(timeout=10)
        stranger = client.post("/mcp", json=SEARCH, headers=HEADERS)
        assert stranger.status_code == 401 and stranger.content == b""
        assert client.post("/mcp", json=SEARCH, headers=bearer(CURRENT)).status_code == 503
        release.set()
        for thread in threads:
            thread.join(10)


# ---------------------------------------------------------------- the command line


def test_the_cli_hands_the_budget_to_serve(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(server_module, "serve", lambda data_dir, **options: calls.append(options))
    assert cli.main(["serve", "--data-dir", str(tmp_path)]) == 0
    assert cli.main(["serve", "--http", "--max-queued-seconds", "12", "--data-dir", str(tmp_path)]) == 0
    assert [options["max_queued_seconds"] for options in calls] == [None, 12.0]


def test_the_cli_refuses_the_budget_without_http(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(server_module, "serve", lambda data_dir, **options: pytest.fail("it must not start"))
    assert cli.main(["serve", "--max-queued-seconds", "12", "--data-dir", str(tmp_path)]) == 2
    assert "--max-queued-seconds applies to the HTTP server: add --http" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "abc", ""])
def test_the_cli_refuses_a_budget_that_is_not_a_positive_number(value: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        cli._parser().parse_args(["serve", "--http", "--max-queued-seconds", value])
    assert stopped.value.code == 2
    assert "--max-queued-seconds" in capsys.readouterr().err


def test_serve_hands_the_budget_to_the_http_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    seen: dict[str, Any] = {}
    monkeypatch.setattr(
        server_module,
        "engine_server",
        lambda data_dir, **options: build_server(
            lambda *a, **k: [], lambda: [], lambda *a, **k: ("", ""), lambda *a, **k: None
        ),
    )
    monkeypatch.setattr(server_module, "http_app", lambda *args, **kwargs: seen.update(kwargs) or "the app")
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: None)
    server_module.serve(tmp_path, http=True, max_queued_seconds=5.0)
    assert seen["max_queued_seconds"] == 5.0


def test_the_architecture_page_and_the_changelog_describe_the_cap_and_the_health_field() -> None:
    root = Path(__file__).resolve().parent.parent
    architecture = " ".join((root / "ARCHITECTURE.md").read_text(encoding="utf-8").split())
    unreleased = (
        (root / "CHANGELOG.md").read_text(encoding="utf-8").split("## [Unreleased]", 1)[1].split("\n## [", 1)[0]
    )
    for page in (architecture, " ".join(unreleased.split())):
        assert "--max-queued-seconds S" in page and "`Retry-After: 1`" in page
    assert '"in_flight": n}' in " ".join(unreleased.split())  # /healthz carries the count the cap works from
