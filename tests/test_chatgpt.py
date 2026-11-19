"""The ChatGPT path: `search` and `fetch`, the two tools ChatGPT's deep research and company knowledge call,
served on their own path and backed by corpus_search and corpus_read, so the licence policy holds."""

import json

import pytest
from mcp import Client

from engineering_corpus.licence import LicenceClass
from engineering_corpus.server import build_chatgpt_server, build_server, parse_permalink
from test_server import COMMIT, FakeHit, FakeRepo, _no_grep

pytestmark = pytest.mark.anyio

FILE = "".join(f"line {n}\n" for n in range(1, 41))
PERMALINK = f"https://github.com/pallets/itsdangerous/blob/{COMMIT}/src/itsdangerous/signer.py#L10-L20"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def corpus(licence_class: LicenceClass = LicenceClass.P):
    repos = [FakeRepo("github.com/pallets/itsdangerous", licence_class=licence_class)]

    def read(repo: str, commit: str, path: str) -> tuple[str, str]:
        assert (repo, commit, path) == ("github.com/pallets/itsdangerous", COMMIT, "src/itsdangerous/signer.py")
        return "blob", FILE

    hits = [FakeHit(licence_class=licence_class.value)]
    return build_server(lambda q, k, r: hits, lambda: repos, read, _no_grep)


async def call(server, name: str, arguments: dict) -> dict:
    async with Client(server, raise_exceptions=True) as client:
        result = await client.call_tool(name, arguments)
    # ChatGPT reads the one text block, a JSON string; the structured content says the same.
    assert len(result.content) == 1
    payload = json.loads(result.content[0].text)
    assert payload == result.structured_content
    return payload


async def test_the_path_offers_only_search_and_fetch_read_only() -> None:
    async with Client(build_chatgpt_server(corpus()), raise_exceptions=True) as client:
        tools = (await client.list_tools()).tools
    assert sorted(tool.name for tool in tools) == ["fetch", "search"]
    for tool in tools:
        assert tool.annotations is not None
        hints = (tool.annotations.read_only_hint, tool.annotations.destructive_hint, tool.annotations.open_world_hint)
        assert hints == (True, False, False), tool.name
        assert tool.title


async def test_search_returns_ids_titles_and_permalinks() -> None:
    out = await call(build_chatgpt_server(corpus()), "search", {"query": "verify an HMAC signature"})
    assert out == {
        "results": [
            {
                "id": PERMALINK,
                "title": "pallets/itsdangerous src/itsdangerous/signer.py:10-20 (BSD-3-Clause)",
                "url": PERMALINK,
            }
        ]
    }


async def test_fetch_returns_the_lines_with_their_licence() -> None:
    out = await call(build_chatgpt_server(corpus()), "fetch", {"id": PERMALINK})
    assert out["id"] == PERMALINK
    assert out["url"] == PERMALINK
    assert out["title"] == "pallets/itsdangerous src/itsdangerous/signer.py:10-20 (BSD-3-Clause)"
    assert out["text"] == "".join(f"line {n}\n" for n in range(10, 21))
    assert out["metadata"]["licence"] == "BSD-3-Clause"
    assert out["metadata"]["commit"] == COMMIT
    assert "not legal advice" in out["metadata"]["notice"]


async def test_fetch_of_a_restricted_file_gives_the_location_only() -> None:
    out = await call(build_chatgpt_server(corpus(LicenceClass.R)), "fetch", {"id": PERMALINK})
    assert "line 10" not in out["text"]
    assert "open the url" in out["text"]
    assert out["url"] == PERMALINK


async def test_fetch_refuses_an_id_it_did_not_issue() -> None:
    async with Client(build_chatgpt_server(corpus())) as client:
        result = await client.call_tool("fetch", {"id": "https://example.com/not-ours"})
    assert result.is_error


def test_a_permalink_names_repo_commit_path_and_lines() -> None:
    assert parse_permalink(PERMALINK) == (
        "github.com/pallets/itsdangerous",
        COMMIT,
        "src/itsdangerous/signer.py",
        10,
        20,
    )
    assert parse_permalink(PERMALINK.replace("signer.py", "sig%20ner.py")) == (
        "github.com/pallets/itsdangerous",
        COMMIT,
        "src/itsdangerous/sig ner.py",
        10,
        20,
    )
    assert parse_permalink("https://github.com/a/b/tree/main/x") is None


def test_one_http_app_serves_both_paths() -> None:
    from starlette.testclient import TestClient

    from engineering_corpus.server import http_app

    server = corpus()
    app = http_app(server, build_chatgpt_server(server))
    headers = {"accept": "application/json, text/event-stream", "content-type": "application/json"}
    listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        ours = client.post("/mcp", json=listing, headers=headers)
        theirs = client.post("/chatgpt/mcp", json=listing, headers=headers)
    assert ours.status_code == 200, ours.text
    assert theirs.status_code == 200, theirs.text
    assert "corpus_search" in {tool["name"] for tool in ours.json()["result"]["tools"]}
    assert sorted(tool["name"] for tool in theirs.json()["result"]["tools"]) == ["fetch", "search"]
