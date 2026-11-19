"""`corpus_usage` takes the API as code writes it, with or without its qualifier: `pytest.raises` finds what
`raises` finds. Only the last name is searched, since a qualifier can be a module, an alias or an object and the core
cannot filter on it; the answer says what was searched. When nothing turns up and no module was given, a qualifier that
is not the package's own name is tried once as the module (`yaml.safe_load` for `pypi:pyyaml`)."""

from typing import Any

import pytest
from mcp import Client

from engineering_corpus.server import build_server
from test_server import INDEXED, FakeCallSite, FakeRepo, FakeUsage, _no_grep, _no_read

pytestmark = pytest.mark.anyio

SITES = FakeUsage(call_sites=(FakeCallSite(),), dependents=2)
NONE = FakeUsage(dependents=2)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def ask(
    api: str, answers: dict[str | None, FakeUsage], package: str = "pypi:pytest", **arguments: Any
) -> tuple[Any, list[tuple[str, str | None]]]:
    """The tool's answer, and each call the engine got as (api, module); `answers` is its reply for each module."""
    calls: list[tuple[str, str | None]] = []

    def usage(spec: str, name: str, module: str | None, repos: list[str] | None, limit: int) -> FakeUsage:
        calls.append((name, module))
        return answers.get(module, NONE)

    repos = [FakeRepo(r) for r in INDEXED]
    server = build_server(lambda q, k, r: [], lambda: repos, _no_read, _no_grep, usage=usage)
    async with Client(server, raise_exceptions=False) as client:
        result = await client.call_tool("corpus_usage", {"package": package, "api": api, **arguments})
    return result, calls


@pytest.mark.parametrize(
    ("typed", "name", "qualifier"),
    [
        ("pytest.raises", "raises", "pytest"),
        ("requests.Session.get", "get", "requests.Session"),
        ("serde_json::from_str", "from_str", "serde_json"),
        ("std::vec::Vec::push", "push", "std::vec::Vec"),
        ("a.b::c", "c", "a.b"),
    ],
)
async def test_a_qualified_name_searches_its_last_name_and_says_so(typed: str, name: str, qualifier: str) -> None:
    result, calls = await ask(typed, {None: SITES})
    assert not result.is_error
    out = result.structured_content
    assert calls == [(name, None)]
    assert (out["api"], out["status"]) == (name, "ok")
    assert f"Searched the called name {name!r}" in out["note"]
    assert f"the qualifier {qualifier!r} is not a filter" in out["note"]


async def test_a_plain_name_is_searched_as_it_is_with_no_note() -> None:
    result, calls = await ask("raises", {None: SITES})
    out = result.structured_content
    assert calls == [("raises", None)]
    assert (out["api"], out["note"]) == ("raises", None)


async def test_the_qualifier_is_tried_as_the_module_when_nothing_turns_up_without_it() -> None:
    result, calls = await ask("yaml.safe_load", {None: NONE, "yaml": SITES}, package="pypi:pyyaml")
    out = result.structured_content
    assert calls == [("safe_load", None), ("safe_load", "yaml")]
    assert (out["api"], out["status"]) == ("safe_load", "ok")
    assert "Searched the called name 'safe_load' through the module 'yaml'" in out["note"]


async def test_the_first_root_of_a_longer_qualifier_is_the_module_tried() -> None:
    _, calls = await ask("yaml.nodes.Node.get", {None: NONE, "yaml": SITES}, package="pypi:pyyaml")
    assert calls == [("get", None), ("get", "yaml")]


async def test_a_qualifier_that_finds_nothing_either_way_keeps_the_first_answer_and_its_note() -> None:
    result, calls = await ask("np.array", {None: NONE, "np": NONE}, package="pypi:numpy")
    out = result.structured_content
    assert calls == [("array", None), ("array", "np")]
    assert (out["status"], out["dependents"]) == ("no_call_sites", 2)
    assert "the qualifier 'np' is not a filter" in out["note"]


@pytest.mark.parametrize(
    ("typed", "answers", "arguments"),
    [
        ("pytest.raises", {None: SITES}, {}),  # found at once
        ("yaml.safe_load", {None: NONE, "yaml": SITES}, {"module": "yaml"}),  # the caller named the module
        ("yaml.safe_load", {None: NONE, "other": SITES}, {"module": "other"}),
        ("raises", {None: NONE}, {}),  # no qualifier to try
        ("yaml.safe_load", {None: FakeUsage(dependents=0)}, {"package": "pypi:pyyaml"}),  # no dependents
        ("yaml.safe_load", {None: NONE}, {"package": "pypi:pyyaml", "module": "zzz"}),  # a module was given
        # The qualifier is the package's own name, so trying it as the module would repeat the first search.
        ("pytest.raises", {None: NONE}, {}),
        ("httpx.AsyncClient", {None: NONE}, {"package": "pypi:httpx@0.27"}),
        ("flask_cors.CORS", {None: NONE}, {"package": "pypi:Flask-Cors@4"}),
        ("@types/node.readFile", {None: NONE}, {"package": "npm:@types/node@20"}),
        ("serde_json::from_str", {None: NONE}, {"package": "cargo:serde_json"}),
    ],
)
async def test_no_second_call_unless_dependents_have_no_call_and_no_module_was_given(
    typed: str, answers: dict[str | None, FakeUsage], arguments: dict[str, Any]
) -> None:
    _, calls = await ask(typed, answers, **arguments)
    assert len(calls) == 1


async def test_no_second_call_when_the_repos_asked_for_are_not_indexed() -> None:
    result, calls = await ask("yaml.safe_load", {None: NONE}, repos=["github.com/nobody/nothing"])
    assert calls == []
    assert result.structured_content["status"] == "not_indexed"


@pytest.mark.parametrize("typed", [".", "..", ".x", "x.", "::", "a::", "::a", "a..b", "a.::b", "x.y."])
async def test_a_name_with_an_empty_part_is_refused_before_the_engine(typed: str) -> None:
    result, calls = await ask(typed, {None: SITES})
    assert result.is_error
    assert calls == []
    assert "called name" in result.content[0].text
    assert "httpx.AsyncClient" in result.content[0].text
