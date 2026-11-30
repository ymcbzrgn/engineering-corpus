"""`corpus serve --tools`: the twelve tools cost about 9,200 tokens in every conversation (CHANGELOG), so a user can
serve the core four (search, read, grep, context) and opt in to any other by name. The default stays all twelve."""

import json
from pathlib import Path

import pytest
from mcp import Client

from engineering_corpus import cli
from engineering_corpus.server import CORE_TOOLS, INSTRUCTIONS, TOOL_NAMES, build_server
from test_server import _no_grep, _no_read

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def served(**options: object):
    return build_server(lambda q, k, r: [], list, _no_read, _no_grep, **options)


async def names_of(server) -> set[str]:
    async with Client(server, raise_exceptions=True) as client:
        return {tool.name for tool in (await client.list_tools()).tools}


async def test_the_default_serves_every_tool() -> None:
    assert await names_of(served()) == set(TOOL_NAMES)
    assert len(TOOL_NAMES) == 12


async def test_the_core_four_are_search_read_grep_and_context() -> None:
    assert set(CORE_TOOLS) == {"corpus_search", "corpus_read", "corpus_grep", "corpus_context"}
    assert await names_of(served(tools=CORE_TOOLS)) == set(CORE_TOOLS)


async def test_other_tools_opt_in_by_name() -> None:
    chosen = (*CORE_TOOLS, "corpus_compare", "corpus_usage")
    assert await names_of(served(tools=chosen)) == set(chosen)


async def test_a_tool_that_is_not_served_is_unknown_to_the_client() -> None:
    async with Client(served(tools=CORE_TOOLS), raise_exceptions=False) as client:
        refused = await client.call_tool("corpus_compare", {"problem": "retry with backoff"})
    assert refused.is_error
    assert "corpus_compare" in "".join(block.text for block in refused.content if block.type == "text")


async def test_a_tool_the_server_does_not_have_cannot_be_asked_for() -> None:
    with pytest.raises(ValueError, match="corpus_nope"):
        served(tools=("corpus_search", "corpus_nope"))


async def test_the_listing_of_the_core_four_is_a_fraction_of_the_whole() -> None:
    async def listing_bytes(server) -> int:
        async with Client(server, raise_exceptions=True) as client:
            return len(json.dumps([tool.model_dump(mode="json") for tool in (await client.list_tools()).tools]))

    whole, core = await listing_bytes(served()), await listing_bytes(served(tools=CORE_TOOLS))
    assert core < whole * 0.6


async def test_a_restricted_server_says_which_tools_it_serves_and_offers_no_agent_prompts() -> None:
    async with Client(served(tools=CORE_TOOLS), raise_exceptions=True) as client:
        instructions = client.instructions or ""
        prompts = (await client.list_prompts()).prompts
    assert instructions.startswith(INSTRUCTIONS)
    assert "serves only corpus_search, corpus_read, corpus_grep and corpus_context" in instructions
    assert prompts == []  # the pack's agents call tools a core server does not have
    assert len(instructions) <= 4096  # Claude Code's cap on a server's instructions


async def test_a_server_with_every_tool_keeps_the_instructions_and_the_prompts_as_they_were() -> None:
    async with Client(served(), raise_exceptions=True) as client:
        instructions = client.instructions
        prompts = (await client.list_prompts()).prompts
    assert instructions == INSTRUCTIONS
    assert len(prompts) > 0


def test_the_cli_knows_the_tool_names_the_server_registers() -> None:
    assert tuple(sorted(cli.TOOL_NAMES)) == tuple(sorted(TOOL_NAMES))
    assert set(cli.CORE_TOOLS) == set(CORE_TOOLS)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("all", None),
        ("core", CORE_TOOLS),
        ("core,corpus_compare", (*CORE_TOOLS, "corpus_compare")),
        ("corpus_usage,core", ("corpus_usage", *CORE_TOOLS)),
        ("corpus_search", ("corpus_search",)),
        ("core,corpus_search", CORE_TOOLS),
    ],
)
def test_the_cli_reads_a_profile_and_names(value: str, expected: tuple[str, ...] | None) -> None:
    assert cli._tools(value) == expected


@pytest.mark.parametrize(
    "value", ["", ",", "core,", "everything", "corpus_nope", "core,corpus_nope", "all,core", "ALL"]
)
def test_the_cli_refuses_what_is_not_a_profile_or_a_tool(value: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as refused:
        cli._parser().parse_args(["serve", "--tools", value])
    assert refused.value.code == 2
    assert "corpus_search" in capsys.readouterr().err  # the message lists what is valid


def test_serve_passes_the_tools_it_is_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from engineering_corpus import server

    calls: list[dict[str, object]] = []
    monkeypatch.setattr(server, "serve", lambda data_dir, **options: calls.append(options))
    assert cli.main(["serve", "--data-dir", str(tmp_path)]) == 0
    assert cli.main(["serve", "--tools", "core", "--data-dir", str(tmp_path)]) == 0
    assert [options["tools"] for options in calls] == [None, CORE_TOOLS]


def test_engine_server_hands_its_tools_to_the_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from engineering_corpus import server as server_module

    seen: dict[str, object] = {}

    def build(*args: object, **kwargs: object) -> str:
        seen.update(kwargs)
        return "the server"

    monkeypatch.setattr(server_module, "build_server", build)
    server_module.engine_server(tmp_path, tools=CORE_TOOLS)
    assert seen["tools"] == CORE_TOOLS
