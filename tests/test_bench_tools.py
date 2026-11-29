"""Benchmark tools: each tool's raw answer is recorded as it came, then parsed into one envelope (ok, empty or
error, with ranked files), so a failed call is never scored as zero hits."""

from dataclasses import dataclass

import pytest

from engineering_corpus.bench.store import request_key
from engineering_corpus.bench.tools import Answer, McpTool, ours_request, parse_ours, scope_of, track_a
from engineering_corpus.evaluate import SeedQuery
from engineering_corpus.registry import LicenceClass, SecretScan
from engineering_corpus.server import build_server

pytestmark = pytest.mark.anyio

COMMIT = "672971d0c0ffee672971d0c0ffee672971d0c0ff"
REPO = "github.com/pallets/itsdangerous"
SIGNER = f"{REPO}/src/itsdangerous/signer.py"
QUERY = SeedQuery("sign", "sign a value with HMAC and verify the signature", (SIGNER,))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@dataclass(frozen=True)
class FakeHit:
    path: str
    start_line: int = 10
    repo: str = REPO
    end_line: int = 20
    commit: str = COMMIT
    licence_class: str = "P"
    licence_spdx: str | None = "BSD-3-Clause"
    licence_source: str = "config"
    text: str = "def sign(self, value):\n    return value + self.sep + self.get_signature(value)\n"
    score: float = 0.9
    dense_rank: int | None = 1
    keyword_rank: int | None = None
    matched_terms: tuple[str, ...] = ("sign",)
    similarity: float | None = 0.9


@dataclass(frozen=True)
class FakeRepo:
    canonical_id: str
    head_commit: str | None = COMMIT
    licence_class: LicenceClass = LicenceClass.P
    licence_spdx: str | None = "BSD-3-Clause"
    licence_source: str = "config"
    secret_scan: SecretScan | None = SecretScan.BETTERLEAKS
    head_commit_date: str | None = None
    newest_tag: str | None = None
    newest_tag_commit: str | None = None
    upstream_checked_at: str | None = None
    archived: bool | None = None
    pushed_at: str | None = None
    labels_checked_at: str | None = None


def _no_read(*_: object) -> tuple[str, str]:
    raise AssertionError("no read expected")


def _no_grep(*_: object) -> tuple[list[tuple[str, int, str]], int, int, bool]:
    raise AssertionError("no grep expected")


def server(hits: list[FakeHit]):
    return build_server(lambda query, k, repos: hits, lambda: [FakeRepo(REPO)], _no_read, _no_grep)


def test_track_a_keeps_queries_asked_in_one_repo() -> None:
    cross = SeedQuery("x", "retry with backoff", (SIGNER, "github.com/sindresorhus/ky/source/b.ts"))
    assert track_a([QUERY, cross]) == [QUERY]


def test_track_a_asks_each_query_in_the_repos_its_proofs_live_in() -> None:
    cross = SeedQuery("x", "q", (SIGNER, "github.com/burntsushi/walkdir/src/lib.rs", f"{REPO}/docs/index.rst"))
    assert scope_of(QUERY) == [REPO]
    assert scope_of(cross) == ["github.com/burntsushi/walkdir", REPO]
    assert ours_request(QUERY) == {
        "tool": "engineering-corpus",
        "query_id": "sign",
        "form": "query",
        "args": {"query": QUERY.query, "k": 20, "repos": [REPO]},
    }


def test_our_request_can_name_a_list_arm_and_keeps_the_default_form_otherwise() -> None:
    default, semantic = ours_request(QUERY), ours_request(QUERY, "semantic")
    assert default["form"] == "query" and semantic["form"] == "semantic"
    assert {**semantic, "form": "query"} == default, "only the form differs, so the store keys the arms apart"
    assert request_key(default) != request_key(semantic)


def test_an_unscoped_request_drops_the_repos_and_keeps_every_other_field() -> None:
    scoped, unscoped = ours_request(QUERY), ours_request(QUERY, scoped=False)
    assert unscoped == {
        "tool": "engineering-corpus",
        "query_id": "sign",
        "form": "query",
        "args": {"query": QUERY.query, "k": 20},
    }
    assert ours_request(QUERY, scoped=True) == scoped, "scoped stays the default"
    assert request_key(scoped) != request_key(unscoped), "the store keeps the two apart by their own key"
    assert ours_request(QUERY, "semantic", scoped=False)["form"] == "semantic"


async def test_our_answer_is_recorded_whole_and_parsed_into_ranked_files() -> None:
    hits = [FakeHit("src/itsdangerous/signer.py"), FakeHit("src/itsdangerous/signer.py", 40), FakeHit("docs/a.rst")]
    async with McpTool(server(hits), "corpus_search") as tool:
        raw = await tool.call(ours_request(QUERY)["args"])
    assert raw["is_error"] is False
    assert raw["latency_ms"] >= 0
    assert "signer.py" in "".join(raw["text"])
    answer = parse_ours(raw)
    assert answer == Answer(status="ok", files=(SIGNER, f"{REPO}/docs/a.rst"), text="\n".join(raw["text"]))


async def test_one_session_asks_several_tools_so_the_model_loads_once() -> None:
    hits = [FakeHit("src/itsdangerous/signer.py")]
    async with McpTool(server(hits), "corpus_search") as tool:
        other = tool.named("corpus_no_such_tool")
        missing = await other.call({"query": "x"})
        again = await tool.call(ours_request(QUERY)["args"])
        same = await tool.named("corpus_search").call(ours_request(QUERY)["args"])
    assert (tool.tool, other.tool) == ("corpus_search", "corpus_no_such_tool")
    assert missing["is_error"] is True  # the view asked the other tool, on the same session
    assert again["is_error"] is False
    assert parse_ours(same).files == parse_ours(again).files


async def test_no_hits_is_an_empty_answer_not_an_error() -> None:
    async with McpTool(server([]), "corpus_search") as tool:
        raw = await tool.call({"query": "nothing like it", "k": 20, "repos": [REPO]})
    assert parse_ours(raw).status == "empty"


async def test_a_repo_that_is_not_indexed_is_an_error_not_an_empty_answer() -> None:
    # Nothing was searched, so scoring it as zero hits would be wrong, and it must be asked again once indexed.
    async with McpTool(server([]), "corpus_search") as tool:
        raw = await tool.call({"query": "walk a tree", "k": 20, "repos": ["github.com/burntsushi/walkdir"]})
    answer = parse_ours(raw)
    assert (answer.status, answer.error) == ("error", "not indexed: github.com/burntsushi/walkdir")


async def test_a_tool_error_is_an_error() -> None:
    async with McpTool(server([]), "corpus_search") as tool:
        raw = await tool.call({"query": "x", "k": 99})
    answer = parse_ours(raw)
    assert (answer.status, answer.files) == ("error", ())
    assert answer.error


@pytest.mark.parametrize(
    "raw",
    [
        {"is_error": False, "text": ["{}"], "structured": None, "latency_ms": 1.0},
        {"is_error": False, "text": [], "structured": {"hits": [{"repo": REPO}]}, "latency_ms": 1.0},
        {"is_error": False, "text": [], "structured": {"hits": "many"}, "latency_ms": 1.0},
        {"text": []},
    ],
)
def test_a_malformed_answer_is_an_error_not_zero_hits(raw: dict[str, object]) -> None:
    answer = parse_ours(raw)
    assert (answer.status, answer.error) == ("error", "malformed answer")
