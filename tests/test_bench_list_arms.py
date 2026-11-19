"""Our own engine's semantic list and keyword list, made into arms of the second held-out set."""

import json
from pathlib import Path

import pytest

from engineering_corpus.bench.list_arms import ListArmsError, file_lists, parity, record_arms
from engineering_corpus.bench.store import ReplayError, Store
from engineering_corpus.bench.tools import ours_request, parse_ours
from engineering_corpus.evaluate import SeedQuery

REPO = "github.com/pallets/itsdangerous"
NOW = "2026-11-16T09:00:00Z"
QUERIES = [SeedQuery("sign", "verify the HMAC signature of a value", (f"{REPO}/src/itsdangerous/signer.py",))]


def hit(path: str, dense: int | None, keyword: int | None, score: float = 0.5) -> dict[str, object]:
    return {
        "repo": REPO,
        "path": path,
        "start_line": 1,
        "end_line": 60,
        "score": score,
        "dense_rank": dense,
        "keyword_rank": keyword,
        "language": "Python",
    }


# The server's file order scores a file by its best chunk plus 0.2 of its second:
# a.py 0.9, b.py 0.5 + 0.08, c.py 0.3, d.py 0.2.
HITS = [
    hit("a.py", 4, 1, 0.9),
    hit("b.py", 9, None, 0.5),
    hit("c.py", None, 2, 0.3),
    hit("b.py", 2, 7, 0.4),
    hit("d.py", 1, None, 0.2),
]


def test_each_list_orders_the_files_by_the_best_rank_any_of_their_chunks_has_in_it() -> None:
    lists = file_lists(HITS)
    prefix = f"{REPO}/"
    assert lists["query"] == [prefix + p for p in ("a.py", "b.py", "c.py", "d.py")], (
        "the server's file order, each file once"
    )
    assert lists["semantic"] == [prefix + p for p in ("d.py", "b.py", "a.py")], "b.py's best dense rank is 2, not 9"
    assert lists["keyword"] == [prefix + p for p in ("a.py", "c.py", "b.py")], "a chunk with no keyword rank adds none"


def test_a_file_with_no_rank_in_a_list_is_not_in_that_list() -> None:
    lists = file_lists([hit("only-dense.py", 3, None)])
    assert lists["keyword"] == [] and lists["semantic"] == [f"{REPO}/only-dense.py"]


def test_the_arms_are_stored_under_their_own_forms_and_read_back_as_ranked_files(tmp_path: Path) -> None:
    store = Store(tmp_path / "answers")
    assert record_arms(store, QUERIES, {"sign": {"hits": HITS}}, now=NOW) == 2
    for form, want in (("semantic", ("d.py", "b.py", "a.py")), ("keyword", ("a.py", "c.py", "b.py"))):
        raw = store.get(ours_request(QUERIES[0], form))
        assert isinstance(raw, dict)
        answer = parse_ours(raw)
        assert answer.status == "ok" and answer.files == tuple(f"{REPO}/{p}" for p in want)
        assert "100 chunks" in raw["derived"]  # type: ignore[index]
    with pytest.raises(ReplayError):
        store.get(ours_request(QUERIES[0], "query"))


def test_a_query_with_no_recorded_hits_is_an_error_not_an_empty_arm(tmp_path: Path) -> None:
    with pytest.raises(ListArmsError, match="sign"):
        record_arms(Store(tmp_path / "answers"), QUERIES, {}, now=NOW)


def test_the_recorded_chunks_must_reproduce_the_answer_the_server_gave(tmp_path: Path) -> None:
    store = Store(tmp_path / "answers")
    served = {
        "is_error": False,
        "text": ["hits"],
        "structured": {"hits": [{"repo": REPO, "path": p} for p in ("a.py", "b.py", "c.py", "d.py")]},
        "latency_ms": 5.0,
    }
    store.put(ours_request(QUERIES[0]), served, now=NOW)
    assert parity(store, QUERIES, {"sign": {"hits": HITS}}) == []
    changed = {"sign": {"hits": [hit("d.py", 1, None, 0.99), *HITS[:-1]]}}
    assert parity(store, QUERIES, changed) == ["sign"]
    assert json.dumps(parity(Store(tmp_path / "other"), QUERIES, {"sign": {"hits": HITS}})) == '["sign"]', (
        "no served answer to compare with is a failure of parity, not a pass"
    )
