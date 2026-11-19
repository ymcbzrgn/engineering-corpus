"""The benchmark run: ask a tool what the store lacks, then score only what the store holds."""

from pathlib import Path

import pytest

from engineering_corpus.bench.run import StratumScore, merged_queries, pending, record, report
from engineering_corpus.bench.store import ReplayError, Store
from engineering_corpus.bench.tools import Throttled, ours_request, parse_ours
from engineering_corpus.evaluate import SeedQuery

pytestmark = pytest.mark.anyio

REPO = "github.com/pallets/itsdangerous"
SIGNER = f"{REPO}/src/itsdangerous/signer.py"
TIMED = f"{REPO}/src/itsdangerous/timed.py"
QUERIES = [SeedQuery("sign", "sign a value", (SIGNER,)), SeedQuery("age", "reject old signatures", (TIMED,))]
NOW = "2026-11-04T18:30:00Z"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def raw(*paths: str, latency: float = 10.0, error: bool = False) -> dict[str, object]:
    hits = [{"repo": REPO, "path": path} for path in paths]
    return {"is_error": error, "text": [f"{len(hits)} hits"], "structured": {"hits": hits}, "latency_ms": latency}


class FakeTool:
    """Answers from a table by query, and records what it was asked."""

    def __init__(self, answers: dict[str, dict[str, object]]) -> None:
        self.answers = answers
        self.asked: list[str] = []

    async def call(self, arguments: dict[str, object]) -> dict[str, object]:
        query = str(arguments["query"])
        self.asked.append(query)
        return self.answers[query]


async def test_only_what_the_store_lacks_or_holds_as_an_error_is_asked(tmp_path: Path) -> None:
    store = Store(tmp_path)
    requests = [ours_request(q) for q in QUERIES]
    tool = FakeTool({"sign a value": raw("src/itsdangerous/signer.py"), "reject old signatures": raw(error=True)})
    todo = pending(requests, store, parse_ours)
    assert todo == requests
    assert await record(tool, todo, store, now=lambda: NOW) == 2
    # An answer recorded as an error (a timeout, a repo not indexed yet) is asked again; an empty one is not.
    assert pending(requests, store, parse_ours) == [requests[1]]
    assert pending(requests, store, parse_ours, refresh=True) == requests
    assert tool.asked == ["sign a value", "reject old signatures"]


async def test_a_damaged_entry_stops_the_run_before_anything_is_asked(tmp_path: Path) -> None:
    store = Store(tmp_path)
    requests = [ours_request(QUERIES[0])]
    await record(FakeTool({"sign a value": raw("src/itsdangerous/signer.py")}), requests, store, now=lambda: NOW)
    [path] = (tmp_path / "engineering-corpus").iterdir()
    path.write_text("{broken", encoding="utf-8")
    with pytest.raises(ReplayError) as damaged:
        pending(requests, store, parse_ours)
    assert damaged.value.kind == "corrupt"
    assert pending(requests, store, parse_ours, refresh=True) == requests


async def test_the_report_scores_answers_and_counts_errors_apart(tmp_path: Path) -> None:
    store = Store(tmp_path)
    requests = [ours_request(q) for q in QUERIES]
    tool = FakeTool(
        {
            "sign a value": raw("README.md", "src/itsdangerous/signer.py", latency=20.0),
            "reject old signatures": raw(latency=40.0, error=True),
        }
    )
    await record(tool, requests, store, now=lambda: NOW)
    result = report("engineering-corpus", QUERIES, {}, requests, store, parse_ours)
    assert (result.queries, result.answered, result.errors) == (2, 1, 1)
    # Scored over the answered query only: an error is not zero recall.
    assert result.metrics == pytest.approx({"recall@20": 1.0, "ndcg@10": 0.6309, "mrr": 0.5}, abs=1e-4)
    assert result.unjudged_at_10 == pytest.approx(0.5)
    assert (result.latency_p50_ms, result.latency_p95_ms) == pytest.approx((30.0, 39.0))
    assert result.failed == ("age",)


async def test_tokens_per_relevant_hit_divides_answer_tokens_by_relevant_files_in_the_top_ten(tmp_path: Path) -> None:
    store = Store(tmp_path)
    requests = [ours_request(q) for q in QUERIES]
    answers = {
        "sign a value": {**raw("src/itsdangerous/signer.py"), "text": ["one two three four"]},
        "reject old signatures": {**raw("README.md"), "text": ["five six"]},
    }
    await record(FakeTool(answers), requests, store, now=lambda: NOW)
    words = lambda text: len(text.split())  # noqa: E731  # stands in for the tokenizer
    result = report("engineering-corpus", QUERIES, {}, requests, store, parse_ours, tokens=words)
    # Six tokens in all, and one relevant file in the top ten (signer.py).
    assert result.answer_tokens_mean == pytest.approx(3.0)
    assert result.tokens_per_relevant_hit == pytest.approx(6.0)
    plain = report("engineering-corpus", QUERIES, {}, requests, store, parse_ours)
    assert (plain.answer_tokens_mean, plain.tokens_per_relevant_hit) == (None, None)


def test_later_query_files_replace_queries_by_id(tmp_path: Path) -> None:
    # The gate's Turkish queries go out in English (eval/bakeoff_turkish_en.toml): the engine is English-only.
    gate, english = tmp_path / "gate.toml", tmp_path / "en.toml"
    entry = '[[queries]]\nid = "{id}"\nquery = "{query}"\nrelevant = ["github.com/a/b/c.py"]\n'
    gate.write_text(entry.format(id="one", query="first") + entry.format(id="tr", query="imzala"), encoding="utf-8")
    english.write_text(entry.format(id="tr", query="sign") + entry.format(id="new", query="added"), encoding="utf-8")
    assert [(q.id, q.query) for q in merged_queries([gate, english])] == [
        ("one", "first"),
        ("tr", "sign"),
        ("new", "added"),
    ]


def test_the_report_fails_closed_on_a_missing_answer(tmp_path: Path) -> None:
    requests = [ours_request(q) for q in QUERIES]
    with pytest.raises(ReplayError, match="missing"):
        report("engineering-corpus", QUERIES, {}, requests, Store(tmp_path), parse_ours)


async def test_a_throttled_tool_stops_the_run_and_keeps_the_answers_already_given(tmp_path: Path) -> None:
    class Throttling(FakeTool):
        async def call(self, arguments: dict[str, object]) -> dict[str, object]:
            if arguments["query"] == "reject old signatures":
                raise Throttled("sourcegraph", 429, 60.0)
            return await super().call(arguments)

    store = Store(tmp_path)
    requests = [ours_request(q) for q in QUERIES]
    tool = Throttling({"sign a value": raw("src/itsdangerous/signer.py")})
    with pytest.raises(Throttled):
        await record(tool, requests, store, now=lambda: NOW)
    assert parse_ours(store.get(requests[0])).files == (SIGNER,)
    # The blocked request is not stored as an error: it stays missing and is asked again after the wait.
    with pytest.raises(ReplayError, match="missing"):
        store.get(requests[1])


async def test_the_report_scores_each_stratum_apart_and_counts_its_errors(tmp_path: Path) -> None:
    queries = [
        SeedQuery("sign", "sign a value", (SIGNER,), "how-to"),
        SeedQuery("age", "reject old signatures", (TIMED,), "identifier"),
        SeedQuery("miss", "find nothing useful", (TIMED,), "identifier"),
        SeedQuery("plain", "no stratum here", (SIGNER,)),
    ]
    store = Store(tmp_path)
    requests = [ours_request(q) for q in queries]
    answers = {
        "sign a value": raw("src/itsdangerous/signer.py"),
        "reject old signatures": raw(error=True),
        "find nothing useful": raw("README.md"),
        "no stratum here": raw("src/itsdangerous/signer.py"),
    }
    await record(FakeTool(answers), requests, store, now=lambda: NOW)
    result = report("engineering-corpus", queries, {}, requests, store, parse_ours)
    perfect = {"recall@20": 1.0, "ndcg@10": 1.0, "mrr": 1.0}
    assert result.strata == {
        "how-to": StratumScore(1, 1, perfect),
        # "age" is an error, so only "miss" is scored: an error is not zero recall, in a stratum either.
        "identifier": StratumScore(2, 1, {"recall@20": 0.0, "ndcg@10": 0.0, "mrr": 0.0}),
        "unlabelled": StratumScore(1, 1, perfect),
    }
