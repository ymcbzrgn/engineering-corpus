"""`repos_planned`: how many repos the operator means the library to hold once it is built. A hosted node fills its
library over days, so "no hits" can mean "not indexed yet"; an agent reads this number beside `repos_indexed` in
`corpus_status`, and `/healthz` carries it for a front end. The operator writes `library.json` in the data folder
(`{"planned": 1049}`); the engine reads it at the boundary, as a stranger's file: anything but an integer from 0 to
100,000 is ignored, with one line on stderr that does not repeat the file."""

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from mcp import Client
from starlette.testclient import TestClient

from engineering_corpus import server as server_module
from engineering_corpus.registry import MAX_PLANNED, read_planned
from engineering_corpus.server import build_chatgpt_server, build_server, http_app
from test_hostile_inputs import Engine
from test_server import FakeRepo

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def write(tmp_path: Path, content: str | bytes) -> None:
    path = tmp_path / "library.json"
    path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))


@pytest.mark.parametrize("planned", [0, 1, 1049, MAX_PLANNED])
def test_a_planned_count_in_range_is_read(tmp_path: Path, planned: int) -> None:
    write(tmp_path, json.dumps({"planned": planned}))
    assert read_planned(tmp_path) == planned


def test_extra_keys_are_ignored_so_a_later_file_still_reads(tmp_path: Path) -> None:
    write(tmp_path, json.dumps({"planned": 7, "written_at": "2026-12-03T10:00:00Z"}))
    assert read_planned(tmp_path) == 7


def test_no_file_is_no_plan_and_says_nothing(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        assert read_planned(tmp_path) is None
    assert caplog.text == ""


@pytest.mark.parametrize(
    "content",
    [
        json.dumps({"planned": MAX_PLANNED + 1}),
        json.dumps({"planned": -1}),
        json.dumps({"planned": True}),
        json.dumps({"planned": 12.5}),
        json.dumps({"planned": 1e3}),
        json.dumps({"planned": "1049"}),
        json.dumps({"planned": None}),
        json.dumps({"planned": [1]}),
        json.dumps({}),
        json.dumps({"planed": 5}),
        json.dumps([1049]),
        json.dumps(1049),
        json.dumps("secret-canary"),
        "not json at all secret-canary",
        '{"planned": 1049',
        "",
        '{"planned": NaN}',
        '{"planned": 1, "planned": 2000000}',
        "x" * 5_000,
        "[" * 1_000,
        b"\xff\xfe{}".decode("latin-1"),
    ],
)
def test_anything_but_an_integer_in_range_is_ignored_with_one_line_that_does_not_echo_the_file(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, content: str
) -> None:
    write(tmp_path, content)
    with caplog.at_level(logging.WARNING):
        assert read_planned(tmp_path) is None
    lines = [record.getMessage() for record in caplog.records]
    assert len(lines) == 1
    assert "library.json" in lines[0] and "0 to 100,000" in lines[0]
    assert "secret-canary" not in lines[0] and "xxxx" not in lines[0]


def test_a_file_that_is_not_utf8_or_is_a_folder_is_ignored_too(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write(tmp_path, b'{"planned": 5}\xff\xfe')
    with caplog.at_level(logging.WARNING):
        assert read_planned(tmp_path) is None
    (tmp_path / "library.json").unlink()
    (tmp_path / "library.json").mkdir()
    with caplog.at_level(logging.WARNING):
        assert read_planned(tmp_path) is None
    assert len(caplog.records) == 2


def test_only_the_start_of_a_huge_file_is_read(tmp_path: Path) -> None:
    write(tmp_path, b'{"planned": 5}' + b" " * 100_000)
    assert read_planned(tmp_path) is None  # over the size the file can have: refused unread, not parsed


def served(planned: Any = None) -> Any:
    """A server whose operator gave a source for the planned count, or none (the default)."""
    engine = Engine()
    options = {} if planned is None else {"planned": planned}
    return build_server(
        engine.search,
        lambda: [FakeRepo("github.com/pallets/itsdangerous")],
        engine.read,
        engine.grep,
        **options,
    )


@pytest.mark.parametrize("planned", [1049, 0, None])
async def test_corpus_status_reports_the_planned_count_or_null(planned: int | None) -> None:
    async with Client(served(lambda: planned), raise_exceptions=True) as client:
        status = (await client.call_tool("corpus_status", {})).structured_content
    assert status is not None
    assert status["repos_planned"] == planned
    assert status["repos_indexed"] == 1


async def test_a_server_with_no_plan_source_says_null() -> None:
    async with Client(served(None), raise_exceptions=True) as client:
        status = (await client.call_tool("corpus_status", {})).structured_content
    assert status is not None and status["repos_planned"] is None


async def test_the_planned_field_is_described_for_the_agents_that_read_it() -> None:
    server = served(None)
    tools = {tool.name: tool for tool in await server.full_tools()}
    schema = tools["corpus_status"].output_schema
    assert schema is not None
    described = schema["properties"]["repos_planned"]["description"]
    assert "operator" in described and "null" in described


def test_healthz_carries_it_beside_the_indexed_count(tmp_path: Path) -> None:
    server = served(None)
    app = http_app(server, build_chatgpt_server(server), repos_indexed=lambda: 3, repos_planned=lambda: 1049)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/healthz").json()["repos_planned"] == 1049
    app = http_app(server, build_chatgpt_server(server), repos_indexed=lambda: 3)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/healthz").json()["repos_planned"] is None


def test_the_engine_server_reads_library_json_from_its_data_folder_each_time_it_is_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: dict[str, Any] = {}
    monkeypatch.setattr(server_module, "build_server", lambda *args, **kwargs: seen.update(kwargs) or "the server")
    server_module.engine_server(tmp_path)
    assert seen["planned"]() is None
    write(tmp_path, json.dumps({"planned": 42}))
    assert seen["planned"]() == 42  # a loop that rewrites the file shows at once, with no restart
    write(tmp_path, json.dumps({"planned": 43}))
    assert seen["planned"]() == 43


def test_the_changelog_and_the_architecture_page_describe_the_file_and_the_field() -> None:
    root = Path(__file__).resolve().parent.parent
    architecture = " ".join((root / "ARCHITECTURE.md").read_text(encoding="utf-8").split())
    unreleased = (
        (root / "CHANGELOG.md").read_text(encoding="utf-8").split("## [Unreleased]", 1)[1].split("\n## [", 1)[0]
    )
    for page in (architecture, " ".join(unreleased.split())):
        assert "`library.json`" in page and "`repos_planned`" in page
    assert '"repos_planned": T, "in_flight": n}' in " ".join(unreleased.split())  # the health answer lists it
